//! Search scheduling. Keep root quotas, clock guards and stable tie ordering
//! aligned with the portable search for identical fixed-budget results.
use crate::{
    build,
    evaluation::danger,
    policy::RawMove,
    rollouts::Rollouts,
    tactics::{after, convert, gain},
    Position,
};
use cozy_chess::Board;
use pyo3::{
    exceptions::{PyTimeoutError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::{HashMap, VecDeque};
use std::time::Instant;

pub(crate) fn visits(n: &Bound<'_, PyAny>) -> PyResult<usize> {
    if let Ok(node) = n.downcast::<crate::tree::Node>() {
        return Ok(node.try_borrow()?.visit_count.max(0) as usize);
    }
    n.getattr(intern!(n.py(), "visit_count"))?.extract()
}
pub(crate) fn score(n: &Bound<'_, PyAny>) -> PyResult<f64> {
    if let Ok(node) = n.downcast::<crate::tree::Node>() {
        return Ok(node.try_borrow()?.q_value());
    }
    n.getattr(intern!(n.py(), "q_value"))?.extract()
}
pub(crate) fn prior(n: &Bound<'_, PyAny>) -> PyResult<f64> {
    if let Ok(node) = n.downcast::<crate::tree::Node>() {
        return Ok(node.try_borrow()?.prior);
    }
    n.getattr(intern!(n.py(), "prior"))?.extract()
}
fn movement(n: &Bound<'_, PyAny>) -> PyResult<RawMove> {
    if n.is_instance_of::<crate::tree::Node>() {
        let (from, to, promotion) = crate::tree::Node::step(n)?;
        return Ok((from as u8, to as u8, promotion));
    }
    let py = n.py();
    let m = n.getattr(intern!(py, "move"))?;
    Ok((
        m.getattr(intern!(py, "from_square"))?.extract()?,
        m.getattr(intern!(py, "to_square"))?.extract()?,
        m.getattr(intern!(py, "promotion"))?.extract()?,
    ))
}
fn forcing(b: &Board, u: RawMove) -> bool {
    convert(b, u)
        .is_some_and(|m| b.is_legal(m) && (gain(b, m) > 0 || !after(b, m).checkers().is_empty()))
}
struct Quotas<'py> {
    children: Vec<Bound<'py, PyAny>>,
    initial: Vec<Option<f64>>,
    tactical: Vec<bool>,
    stages: Vec<(usize, usize)>,
    rounds: Vec<(usize, usize)>,
    next: usize,
    target: usize,
    pending: VecDeque<usize>,
}
impl<'py> Quotas<'py> {
    fn new(children: &[Bound<'py, PyAny>], budget: usize) -> PyResult<Self> {
        let mut ordered = children
            .iter()
            .map(|n| Ok((prior(n)?, n.clone())))
            .collect::<PyResult<Vec<_>>>()?;
        ordered.sort_by(|a, b| b.0.total_cmp(&a.0));
        let children: Vec<_> = ordered.into_iter().map(|(_, n)| n).collect();
        let initial = children
            .iter()
            .map(|n| {
                if visits(n)? > 0 {
                    Ok(Some(score(n)?))
                } else {
                    Ok(None)
                }
            })
            .collect::<PyResult<_>>()?;
        let n = children.len();
        let floor = (budget / (12 * n)).clamp(1, 20);
        let mut stages = vec![(n, 1), (n, floor)];
        if budget >= 1024 {
            for (width, target) in [(18, 70usize), (10, 220), (5, 720)] {
                stages.push((
                    width.min(n),
                    floor.max(target.saturating_mul(budget) / 12000),
                ));
            }
        }
        Ok(Self {
            children,
            initial,
            tactical: vec![false; n],
            stages,
            rounds: vec![],
            next: 0,
            target: 0,
            pending: VecDeque::new(),
        })
    }
    fn batch(&mut self, board: &Board, width: usize) -> PyResult<Vec<Bound<'py, PyAny>>> {
        let n = self.children.len();
        while self.pending.is_empty() && self.next < self.stages.len() {
            let (limit, target) = self.stages[self.next];
            self.next += 1;
            if self.next == 2 {
                for (i, c) in self.children.iter().enumerate() {
                    self.initial[i].get_or_insert(score(c)?);
                    self.tactical[i] = forcing(board, movement(c)?);
                }
            }
            let mut ids: Vec<_> = (0..n).collect();
            if limit < n {
                let mut merit = vec![];
                let mut delta = vec![];
                for (i, c) in self.children.iter().enumerate() {
                    let q = score(c)?;
                    merit.push(q + 0.35 * prior(c)?.sqrt());
                    delta.push(q - self.initial[i].unwrap_or(q));
                }
                ids.sort_by(|&a, &b| merit[b].total_cmp(&merit[a]));
                ids.truncate(limit);
                let outsiders: Vec<_> = (0..n).filter(|i| !ids.contains(i)).collect();
                // Python max keeps the first equal candidate.
                if let Some(&i) = outsiders
                    .iter()
                    .rev()
                    .max_by(|&&a, &&b| delta[a].total_cmp(&delta[b]))
                {
                    if delta[i] >= 0.08 {
                        ids[limit - 1] = i;
                    }
                }
                if let Some(&i) = outsiders
                    .iter()
                    .rev()
                    .filter(|&&i| self.tactical[i] && !ids.contains(&i))
                    .max_by(|&&a, &&b| merit[a].total_cmp(&merit[b]))
                {
                    ids[limit - 2] = i;
                }
            }
            for i in ids {
                if visits(&self.children[i])? < target {
                    self.pending.push_back(i);
                }
            }
            if !self.pending.is_empty() {
                self.target = target;
                self.rounds.push((limit, target));
            }
        }
        let max = (width / self.next.clamp(1, 3)).max(1);
        let mut selected = vec![];
        for _ in 0..self.pending.len() {
            let i = self.pending.pop_front().unwrap();
            let count = visits(&self.children[i])?;
            if count >= self.target {
                continue;
            }
            selected.push(self.children[i].clone());
            if count + 1 < self.target {
                self.pending.push_back(i);
            }
            if selected.len() >= max {
                break;
            }
        }
        Ok(selected)
    }
    fn report(&self, dict: &Bound<'py, PyDict>) -> PyResult<()> {
        let counts = self
            .children
            .iter()
            .map(visits)
            .collect::<PyResult<Vec<_>>>()?;
        dict.set_item("legal", counts.len())?;
        dict.set_item("visited", counts.iter().filter(|&&v| v > 0).count())?;
        dict.set_item("minimum", counts.iter().min())?;
        dict.set_item("stages", &self.rounds)?;
        let reached: HashMap<_, _> = self
            .rounds
            .iter()
            .map(|&(_, t)| (t, counts.iter().filter(|&&v| v >= t).count()))
            .collect();
        dict.set_item("reached", reached)
    }
}

#[derive(Default)]
struct Plan {
    width: usize,
    filled: usize,
    peak: f64,
}
impl Plan {
    fn choose(&self, visits: usize, remaining: usize, uncertain: bool, left: f64) -> usize {
        let mut width = if visits < 16 {
            8
        } else if visits < 64 {
            16
        } else if visits < 128 || remaining <= 64 {
            32
        } else if uncertain || remaining <= 192 {
            self.width.min(64)
        } else {
            self.width
        };
        if left < 0.005 || (self.peak > 0. && left < 0.012_f64.max(self.peak * 1.6)) {
            return 0;
        }
        if left < self.peak * 3. {
            width = width.min(16);
        }
        width.min(remaining)
    }
    fn observe(&mut self, request: usize, actual: usize, cost: Option<f64>) {
        if let Some(t) = cost {
            self.peak = (0.9 * self.peak).max(t);
        }
        if actual * 4 < request * 3 {
            self.width = 16.max(request / 2);
            self.filled = 0;
        } else if request >= self.width && actual == request {
            self.filled += 1;
            if self.filled >= 2 {
                self.width = (self.width * 2).min(128);
                self.filled = 0;
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
pub fn run<'py>(
    runner: &mut Rollouts,
    py: Python<'py>,
    engine: &Bound<'py, PyAny>,
    root: &Bound<'py, PyAny>,
    history: &Bound<'py, PyAny>,
    key: Position,
    budget: usize,
    competitive: bool,
    deadline: Option<f64>,
    clock: &Bound<'py, PyAny>,
    cancel: Option<&Bound<'py, PyAny>>,
    callback: Option<&Bound<'py, PyAny>>,
) -> PyResult<usize> {
    let board = build(key).ok_or_else(|| PyValueError::new_err("Invalid search root"))?;
    let children = root
        .getattr("children")?
        .extract::<Vec<Bound<'py, PyAny>>>()?;
    let mut quotas = if competitive && children.len() >= 2 && budget > 0 {
        Some(Quotas::new(&children, budget)?)
    } else {
        None
    };
    let tables = PyDict::new(py);
    let sizes = engine
        .getattr("last_batch_sizes")?
        .downcast_into::<PyDict>()?;
    let cap = engine.getattr("batch_size")?.extract::<usize>()?;
    if cap == 0 {
        return Err(PyValueError::new_err("Empty MCTS batch"));
    }
    let dynamic = engine.getattr("dynamic_batches")?.is_truthy()?;
    let full = engine.getattr("full_search")?.is_truthy()?;
    let check_q = engine.getattr("q_search")?.is_truthy()?;
    let base = engine.getattr("c_puct")?.extract::<f64>()?;
    let tuner = engine.getattr("_tuner")?;
    let adaptive = deadline.is_some() && competitive;
    let coverage = if competitive && budget >= 256 {
        Some(Bound::new(py, Replies::new(board.clone(), budget))?)
    } else {
        None
    };
    // Share the caller's monotonic clock, including virtual clocks in replay tests.
    let left = || -> PyResult<f64> {
        match deadline {
            Some(deadline) => Ok(deadline - clock.call0()?.extract::<f64>()?),
            None => Ok(f64::INFINITY),
        }
    };
    let mut plan = Plan {
        width: 32,
        ..Default::default()
    };
    let mut done = 0;
    let mut stable = 0;
    let mut previous = None;
    let mut recent = VecDeque::with_capacity(16);
    let mut q_batches = 0;
    let mut cost = 0.0_f64;
    let safe = board.checkers().is_empty() && danger(&board, board.side_to_move()) < 3;
    while done < budget {
        if let Some(event) = cancel {
            if event.call_method0(intern!(py, "is_set"))?.is_truthy()? {
                return Err(PyTimeoutError::new_err(()));
            }
        }
        let tick = Instant::now();
        let remaining = budget - done;
        let mut width = cap.min(remaining);
        let seconds_left = left()?;
        if seconds_left <= 0. {
            break;
        }
        if adaptive && !dynamic && seconds_left < cost * 1.25 {
            if seconds_left < 0.005_f64.max(cost * 0.35) {
                break;
            }
            width = ((width as f64 * seconds_left / (cost * 1.25)) as usize).max(1);
        }
        let count = visits(root)?;
        let mut uncertain = false;
        if adaptive && count >= 64 && children.len() >= 2 {
            let leaders = root.call_method1(intern!(py, "leaders"), (check_q,))?;
            let first = leaders.get_item(0)?;
            let second = leaders.get_item(1)?;
            let a = visits(&first)?;
            let b = visits(&second)?;
            let contested = b as f64 >= 0.75 * a as f64;
            let mv = movement(&first)?;
            stable = if previous == Some(mv) { stable + 1 } else { 1 };
            previous = Some(mv);
            let disagreement = !leaders.get_item(2)?.is_none();
            uncertain = contested || disagreement || stable < 2;
            q_batches += usize::from(disagreement);
            engine.setattr(
                intern!(py, "last_puct"),
                base * if disagreement {
                    1.25
                } else if contested {
                    1.15
                } else {
                    1.
                },
            )?;
            if stable == 1 || disagreement || contested {
                recent.clear();
            }
            if recent.len() == 16 {
                recent.pop_front();
            }
            recent.push_back(score(&first)?);
            let ready = if full {
                done >= 1024
                    && done * 4 >= budget * 3
                    && recent.len() == 16
                    && recent.iter().copied().fold(f64::NEG_INFINITY, f64::max)
                        - recent.iter().copied().fold(f64::INFINITY, f64::min)
                        < 0.015
                    && a >= 4 * b
                    && safe
            } else {
                done * 2 >= budget && stable >= 3
            };
            if ready
                && quotas.as_ref().is_none_or(|q| q.next >= 2)
                && !contested
                && !disagreement
                && a.saturating_sub(b) > remaining
            {
                engine.setattr("last_locked", true)?;
                break;
            }
        }
        if dynamic {
            width = width.min(plan.choose(count, remaining, uncertain, left()?));
            if width == 0 {
                break;
            }
        }
        if !tuner.is_none() {
            width = tuner
                .call_method1(intern!(py, "limit"), (width,))?
                .extract()?;
        }
        let forced = PyList::new(
            py,
            match &mut quotas {
                Some(q) => q.batch(&board, width)?,
                None => vec![],
            },
        )?;
        if let Some(cov) = &coverage {
            cov.try_borrow_mut()?
                .prepare(&children, done, &forced, width)?;
        }
        let (actual, evaluated) = runner.batch(
            py,
            engine,
            root,
            history,
            width,
            forced.as_any(),
            coverage.as_ref().map(|v| v.as_any()),
            &tables,
            cancel,
        )?;
        if actual == 0 {
            return Err(PyValueError::new_err("MCTS made no progress"));
        }
        done += actual;
        if let Some(cb) = callback {
            cb.call1((root,))?;
        }
        let elapsed = tick.elapsed().as_secs_f64();
        if dynamic {
            let batches = sizes
                .get_item(actual)?
                .map(|n| n.extract::<usize>())
                .transpose()?
                .unwrap_or(0);
            sizes.set_item(actual, batches + 1)?;
            plan.observe(
                width,
                actual,
                (evaluated && deadline.is_some()).then_some(elapsed),
            );
        } else if adaptive && evaluated {
            cost = (cost * 0.8).max(elapsed);
        }
    }
    engine.setattr("last_q_batches", q_batches)?;
    let report = engine
        .getattr("last_exploration")?
        .downcast_into::<PyDict>()?;
    if let Some(q) = quotas {
        q.report(&report)?;
    }
    if coverage.is_some() {
        report.set_item("replies", Replies::report(&children, py)?)?;
    }
    Ok(done)
}

// Per-search opponent queues. Key by the root move so arena wrappers can be
// recreated freely. Busy replies stay in the queue until their virtual loss clears.
#[pyclass]
struct Replies {
    board: Board,
    target: usize,
    limit: usize,
    remaining: usize,
    #[pyo3(get)]
    allowance: usize,
    refresh: usize,
    focus: Vec<(RawMove, Py<PyAny>)>,
    queues: HashMap<RawMove, VecDeque<Py<PyAny>>>,
}
impl Replies {
    fn new(board: Board, budget: usize) -> Self {
        let limit = budget / 20;
        Self {
            board,
            target: (budget / 4000).clamp(1, 3),
            limit,
            remaining: limit,
            allowance: limit,
            refresh: 0,
            focus: vec![],
            queues: HashMap::new(),
        }
    }
    fn ranked<'py>(children: &[Bound<'py, PyAny>]) -> PyResult<Vec<Bound<'py, PyAny>>> {
        let mut order = children
            .iter()
            .map(|n| Ok((visits(n)?, prior(n)?, n.clone())))
            .collect::<PyResult<Vec<_>>>()?;
        order.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| b.1.total_cmp(&a.1)));
        Ok(order.into_iter().take(5).map(|(_, _, n)| n).collect())
    }
    fn prepare(
        &mut self,
        children: &[Bound<'_, PyAny>],
        done: usize,
        forced: &Bound<'_, PyList>,
        width: usize,
    ) -> PyResult<()> {
        if self.remaining > 0 && done >= self.refresh {
            self.focus = Self::ranked(children)?
                .into_iter()
                .map(|n| Ok((movement(&n)?, n.unbind())))
                .collect::<PyResult<_>>()?;
            self.refresh = done + 64;
            self.allowance = self
                .limit
                .min(32 + done / 3)
                .saturating_sub(self.limit - self.remaining);
        }
        let mut slots = (width / 8)
            .min(width.saturating_sub(forced.len()))
            .min(self.allowance);
        if slots == 0 {
            return Ok(());
        }
        for (_, node) in &self.focus {
            let parent = node.bind(forced.py());
            if forced.contains(parent)? {
                continue;
            }
            let len = parent.getattr("children")?.len()?;
            if len > 0 && visits(parent)? <= len {
                forced.append(parent)?;
                slots -= 1;
                if slots == 0 {
                    break;
                }
            }
        }
        Ok(())
    }
    fn report<'py>(
        children: &[Bound<'py, PyAny>],
        py: Python<'py>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for n in Self::ranked(children)? {
            let replies = n.getattr("children")?.extract::<Vec<Bound<'py, PyAny>>>()?;
            if replies.is_empty() {
                continue;
            }
            let counts = replies.iter().map(visits).collect::<PyResult<Vec<_>>>()?;
            let entry = PyDict::new(py);
            entry.set_item("legal", counts.len())?;
            entry.set_item("visited", counts.iter().filter(|&&v| v > 0).count())?;
            entry.set_item("minimum", counts.iter().min())?;
            result.set_item(n.getattr("move")?.call_method0("uci")?, entry)?;
        }
        Ok(result)
    }
}
#[pymethods]
impl Replies {
    fn select<'py>(
        &mut self,
        py: Python<'py>,
        parent: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Py<PyAny>>> {
        if self.allowance == 0 || self.remaining == 0 {
            return Ok(None);
        }
        let mv = movement(parent)?;
        if !self.focus.iter().any(|(m, _)| *m == mv) {
            return Ok(None);
        }
        if let std::collections::hash_map::Entry::Vacant(slot) = self.queues.entry(mv) {
            let mut work = self.board.clone();
            let Some(m) = convert(&work, mv) else {
                return Ok(None);
            };
            if work.try_play(m).is_err() {
                return Ok(None);
            }
            let children = parent
                .getattr("children")?
                .extract::<Vec<Bound<'py, PyAny>>>()?;
            if children.is_empty() {
                return Ok(None);
            }
            let mut ranked = Vec::new();
            for node in children {
                let bonus = if forcing(&work, movement(&node)?) {
                    0.08
                } else {
                    0.
                };
                ranked.push((visits(&node)?, prior(&node)? + bonus, node.unbind()));
            }
            ranked.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| b.1.total_cmp(&a.1)));
            slot.insert(ranked.into_iter().map(|(_, _, n)| n).collect());
        }
        let queue = self.queues.get_mut(&mv).unwrap();
        for _ in 0..queue.len() {
            let reply = queue.pop_front().unwrap();
            if visits(reply.bind(py))? >= self.target {
                continue;
            }
            let busy = reply
                .bind(py)
                .getattr(intern!(py, "virtual_loss"))?
                .is_truthy()?;
            queue.push_back(reply.clone_ref(py));
            if !busy {
                self.remaining -= 1;
                self.allowance -= 1;
                return Ok(Some(reply));
            }
        }
        Ok(None)
    }
}

// Width selection keeps the first observed bucket on exact throughput ties.
#[pyclass]
#[derive(Default)]
pub struct InferenceTuner {
    samples: Vec<(usize, usize, f64)>,
    rounds: usize,
}
#[pymethods]
impl InferenceTuner {
    #[new]
    fn new() -> Self {
        Self::default()
    }
    fn observe(&mut self, rows: usize, elapsed: f64) {
        if rows < 24 || elapsed <= 0. {
            return;
        }
        let size = if rows >= 96 {
            128
        } else if rows >= 48 {
            64
        } else {
            32
        };
        let rate = rows as f64 / elapsed;
        if let Some((_, n, avg)) = self.samples.iter_mut().find(|r| r.0 == size) {
            *n += 1;
            *avg = 0.8 * *avg + 0.2 * rate;
        } else {
            self.samples.push((size, 1, 0.8 * rate + 0.2 * rate));
        }
    }
    fn limit(&mut self, width: usize) -> usize {
        self.rounds += 1;
        if width < 64 || self.rounds % 12 == 0 {
            return width;
        }
        let Some((_, _, base)) = self.samples.iter().find(|r| r.0 == width && r.1 >= 3) else {
            return width;
        };
        self.samples
            .iter()
            .filter(|r| r.0 <= width && r.1 >= 3)
            .reduce(|a, b| if b.2 > a.2 { b } else { a })
            .filter(|r| r.2 > *base * 1.10)
            .map_or(width, |r| r.0)
    }
}
