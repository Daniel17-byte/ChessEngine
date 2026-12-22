//! One standard-game search, from exact probes to retention of the played line.
//! Keep Python callbacks for the configured inference provider, clock, board
//! history and optional tactics. Never retry a partially executed search.
use crate::root::{order, rejected, report, rows, Row};
use pyo3::{
    exceptions::PyTimeoutError,
    prelude::*,
    types::{PyDict, PyList},
};

struct Search<'py> {
    engine: Bound<'py, PyAny>,
    board: Bound<'py, PyAny>,
    api: Bound<'py, PyAny>,
    clock: Bound<'py, PyAny>,
    cancel: Bound<'py, PyAny>,
    deadline: Option<f64>,
    noise: bool,
    competitive: bool,
    full: bool,
}

#[pyclass]
struct StaticValue {
    engine: Py<PyAny>,
    side: bool,
}
#[pymethods]
impl StaticValue {
    #[getter]
    fn native_table(&self, py: Python<'_>) -> PyResult<Option<Py<PyAny>>> {
        let cache = self.engine.bind(py).getattr("_cache")?;
        Ok(cache
            .getattr("table")
            .ok()
            .filter(|v| v.is_instance_of::<crate::table::Predictions>())
            .map(Bound::unbind))
    }
    fn __call__(&self, b: &Bound<'_, PyAny>) -> PyResult<f64> {
        let e = self.engine.bind(b.py());
        let k = e.call_method1("_position_key", (b,))?;
        let cache = e.getattr("_cache")?;
        if let Ok(table) = cache.getattr("table") {
            if let Ok(t) = table.downcast::<crate::table::Predictions>() {
                let Some(v) = t.try_borrow()?.get(b.py(), k.extract()?) else {
                    return Ok(0.);
                };
                let v = v.bind(b.py());
                let score = if let Ok(p) = v.downcast::<crate::policy::Packed>() {
                    p.get().value
                } else {
                    v.get_item(1)?.extract::<f64>()?
                };
                return Ok(if b.getattr("turn")?.is_truthy()? == self.side {
                    score
                } else {
                    -score
                });
            }
        }
        let v = cache.call_method1("get", (k,))?;
        if v.is_none() {
            return Ok(0.);
        }
        let score = v.get_item(1)?.extract::<f64>()?;
        Ok(if b.getattr("turn")?.is_truthy()? == self.side {
            score
        } else {
            -score
        })
    }
}
impl<'py> Search<'py> {
    fn now(&self) -> PyResult<f64> {
        self.clock.call0()?.extract()
    }
    fn proof(&self, mut depth: Option<i64>) -> PyResult<Option<Bound<'py, PyAny>>> {
        let e = &self.engine;
        let py = e.py();
        let stats = PyDict::new(py);
        let kw = PyDict::new(py);
        kw.set_item("stats", &stats)?;
        if self.competitive {
            let result = self
                .api
                .getattr("root_solution")?
                .call((&self.board, depth, self.deadline, &self.cancel), Some(&kw))?;
            e.setattr("last_mate", result.get_item(1)?)?;
            for (name, key) in [
                ("last_mate_target", "target"),
                ("last_mate_completed", "completed"),
            ] {
                if let Some(value) = stats.get_item(key)? {
                    e.setattr(name, value)?;
                }
            }
            let exact = result.get_item(0)?;
            if !exact.is_none() {
                e.setattr("last_table_hits", 1)?;
                return Ok(Some(exact));
            }
        }
        let Some(mut target) = depth.take() else {
            return Ok(None);
        };
        let now = self.now()?;
        let mut share = 0.25;
        if let Some(end) = self.deadline.filter(|_| self.competitive) {
            (target, share) = self
                .api
                .call_method1("mate_plan", (&self.board, target, end - now))?
                .extract::<(i64, f64)>()?;
            e.setattr("last_mate_target", target)?;
        }
        let cutoff = self.deadline.map(|d| {
            let t = now + (d - now) * share;
            if self.full {
                t.min(now + 1.)
            } else {
                t
            }
        });
        let split = self.competitive
            && cutoff.is_some()
            && target >= 9
            && self
                .board
                .getattr("occupied")?
                .extract::<u64>()?
                .count_ones()
                <= 14;
        let stop = if split {
            cutoff.map(|v| now + (v - now) * 0.75)
        } else {
            cutoff
        };
        kw.set_item("cancel", &self.cancel)?;
        let mut mate = self
            .api
            .getattr("forced_mate")?
            .call((&self.board, target, stop), Some(&kw))?;
        let completed = stats
            .get_item("completed")?
            .map(|v| v.extract::<i64>())
            .transpose()?
            .unwrap_or(0);
        e.setattr("last_mate_completed", completed)?;
        if split && !mate.is_truthy()? && completed < target - 1 && self.now()? < cutoff.unwrap() {
            mate = self.api.call_method1(
                "forcing_mate",
                (&self.board, target - 1 + target % 2, cutoff, &self.cancel),
            )?;
        }
        e.setattr("last_mate", &mate)?;
        if !self.cancel.is_none() && self.cancel.call_method0("is_set")?.is_truthy()? {
            return Err(PyTimeoutError::new_err(()));
        }
        if mate.is_truthy()? {
            Ok(Some(mate.get_item(0)?))
        } else {
            Ok(None)
        }
    }
    fn vote(
        &self,
        root: &Bound<'py, PyAny>,
        r: &[Row<'py>],
        count: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let e = &self.engine;
        let py = e.py();
        let best = if count == 0 && !e.getattr("last_reused")?.is_truthy()? && !r.is_empty() {
            let priors = PyDict::new(py);
            for row in r {
                priors.set_item(&row.mv, row.p)?;
            }
            let kw = PyDict::new(py);
            kw.set_item("policy", priors)?;
            self.api
                .getattr("emergency_move")?
                .call((&self.board, "no_simulations", self.deadline), Some(&kw))?
        } else {
            let ties = e.getattr("last_exploration")?.is_truthy()?;
            let winner = r.iter().reduce(|a, b| {
                if b.count > a.count || ties && b.count == a.count && (b.q, b.p) > (a.q, a.p) {
                    b
                } else {
                    a
                }
            });
            winner
                .map(|v| v.mv.clone())
                .unwrap_or_else(|| py.None().into_bound(py))
        };
        if !best.is_none() && self.board.call_method1("is_legal", (&best,))?.is_truthy()? {
            return Ok(best);
        }
        let key = e.call_method1("_position_key", (&self.board,))?;
        let entry = e.getattr("_cache")?.call_method1("get", (key,))?;
        let kw = PyDict::new(py);
        kw.set_item("children", root.getattr("children")?)?;
        if !entry.is_none() {
            kw.set_item("policy", entry.get_item(0)?)?;
        }
        self.api
            .getattr("emergency_move")?
            .call((&self.board, "no_mcts_choice", self.deadline), Some(&kw))
    }
    fn verify(
        &self,
        root: &Bound<'py, PyAny>,
        r: &[Row<'py>],
        mut best: Bound<'py, PyAny>,
        stop: Option<f64>,
        search_end: Option<f64>,
        count: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let e = &self.engine;
        let py = e.py();
        let ranked = PyList::new(py, order(r))?;
        let leader = best.clone();
        let policy = r
            .iter()
            .reduce(|a, b| if b.p > a.p { b } else { a })
            .map(|row| row.mv.clone())
            .unwrap_or_else(|| leader.clone());
        let alternatives = ranked.getattr("__iter__")?;
        if let Some(mut end) = stop.filter(|s| *s != 0. && count >= 32) {
            if self.now()? < end {
                let stats = e.getattr("last_review")?;
                let list = PyList::new(py, [&best])?;
                for mv in ranked.iter() {
                    if !mv.eq(&best)? {
                        list.append(mv)?;
                    }
                }
                let locked = self.full && e.getattr("last_locked")?.is_truthy()?;
                let mut seconds = end - self.now()?;
                if locked {
                    seconds = seconds.min(end - search_end.unwrap_or(end));
                }
                stats.set_item("review_cap", ((seconds * 14.) as i32).clamp(8, 18))?;
                let kw = PyDict::new(py);
                kw.set_item("stack", false)?;
                let work = self.board.call_method("copy", (), Some(&kw))?;
                kw.clear();
                kw.set_item("clock_ms", e.getattr("clock_ms")?)?;
                kw.set_item("post_book", e.getattr("post_book")?)?;
                let candidates = match self.api.getattr("tactical_pool")?.call(
                    (work, &list, end.min(self.now()? + 0.01), &stats),
                    Some(&kw),
                ) {
                    Err(err) if err.is_instance_of::<PyTimeoutError>(py) => {
                        list.get_slice(0, 5).into_any()
                    }
                    result => result?,
                };
                if e.getattr("q_search")?.is_truthy()? && crate::control::visits(root)? >= 64 {
                    let challenger = root.call_method1("leaders", (true,))?.get_item(2)?;
                    if !challenger.is_none() {
                        let mv = challenger.getattr("move")?;
                        stats.set_item("q_candidate", mv.call_method0("uci")?)?;
                        if !candidates.contains(&mv)? {
                            candidates.call_method1("append", (mv,))?;
                        }
                    }
                }
                if !candidates.contains(&policy)? {
                    candidates.call_method1("append", (&policy,))?;
                }
                report(py, r, &candidates, &stats)?;
                if locked {
                    end = end.min(self.now()? + (end - search_end.unwrap_or(end)));
                }
                if !leader.eq(&policy)? {
                    // Reserve the last slice for an independent forcing-line comparison.
                    end -= ((end - self.now()?).max(0.) * 0.1).min(0.055);
                }
                best = e.call_method1("review_candidates", (&self.board, candidates, end))?;
            }
        }
        let reviewed = best.clone();
        let stats = e.getattr("last_review")?;
        if !stats.call_method1("get", ("reason",))?.eq("forced_mate")? {
            let side = self.board.getattr("turn")?.is_truthy()?;
            let value = StaticValue {
                engine: e.clone().unbind(),
                side,
            };
            if value.__call__(&self.board)? >= 0.35 {
                best = self.api.call_method1(
                    "verify_finish",
                    (
                        &self.board,
                        best,
                        &alternatives,
                        Py::new(py, value)?,
                        self.deadline,
                        PyDict::new(py),
                        &self.cancel,
                    ),
                )?;
            }
            let finish = best.clone();
            let kw = PyDict::new(py);
            kw.set_item("rejected", rejected(py, r)?)?;
            best = self
                .api
                .getattr("tactical_choice")?
                .call((&self.board, best, &alternatives, self.deadline), Some(&kw))?;
            let tactical = best.clone();
            if self.deadline.is_some()
                && self
                    .api
                    .call_method1("pressure", (&self.board, side))?
                    .extract::<f64>()?
                    >= 3.
            {
                best = self.api.call_method1(
                    "guard_checking_line",
                    (
                        &self.board,
                        best,
                        &alternatives,
                        self.deadline,
                        &self.cancel,
                    ),
                )?;
            }
            best = self.api.call_method1(
                "resolve_conflict",
                (
                    e,
                    &self.board,
                    root,
                    &leader,
                    &policy,
                    &reviewed,
                    &finish,
                    &tactical,
                    &best,
                    self.deadline,
                ),
            )?;
        }
        let exploration = e.getattr("last_exploration")?;
        if exploration.is_truthy()? {
            stats.set_item("exploration", exploration)?;
        }
        if stats.is_truthy()? {
            stats.set_item("final", best.call_method0("uci")?)?;
            if !best.eq(reviewed)? {
                stats.set_item("reason", "safety")?;
            } else {
                stats.call_method1("setdefault", ("reason", "visits"))?;
            }
        }
        Ok(best)
    }
}

#[pyfunction]
#[pyo3(signature=(engine,board,api,simulations,noise,deadline,depth))]
pub fn search_move<'py>(
    py: Python<'py>,
    engine: Bound<'py, PyAny>,
    board: Bound<'py, PyAny>,
    api: Bound<'py, PyAny>,
    simulations: usize,
    noise: bool,
    deadline: Option<f64>,
    depth: Option<i64>,
) -> PyResult<Bound<'py, PyAny>> {
    let e = &engine;
    let draw = e.getattr("draw_on_threefold")?.is_truthy()?;
    let ctx = Search {
        engine: e.clone(),
        board: board.clone(),
        clock: api.getattr("time")?.getattr("monotonic")?,
        cancel: e
            .getattr("cancel_event")
            .unwrap_or_else(|_| py.None().into_bound(py)),
        api,
        deadline,
        noise,
        competitive: draw && !noise,
        full: e.getattr("full_search")?.is_truthy()?,
    };
    for k in [
        "last_table_hits",
        "last_q_batches",
        "last_reused",
        "last_mate_completed",
        "last_coreml_overlaps",
    ] {
        e.setattr(k, 0)?;
    }
    e.setattr("last_locked", false)?;
    e.setattr("last_exploration", PyDict::new(py))?;
    e.setattr("last_review", PyDict::new(py))?;
    e.setattr("last_puct", e.getattr("c_puct")?)?;
    e.setattr("last_mate", py.None())?;
    e.setattr("last_mate_target", depth.unwrap_or(0))?;
    if let Some(mv) = ctx.proof(depth)? {
        e.setattr("last_simulations", 0)?;
        e.call_method0("reset_tree")?;
        return Ok(mv);
    }
    let root = e.call_method1("_acquire_root", (&board, ctx.noise))?;
    let (end, stop) = if let Some(limit) = deadline.filter(|_| draw) {
        let remaining = (limit - ctx.now()?).max(0.);
        let review = ctx.competitive && remaining >= 1.5 && root.getattr("children")?.len()? > 1;
        ctx.api
            .getattr("timing")?
            .call_method1(
                "mcts_limits",
                (
                    &board,
                    limit,
                    remaining,
                    review,
                    e.getattr("post_book")?,
                    ctx.full,
                ),
            )?
            .extract::<(Option<f64>, Option<f64>)>()?
    } else {
        (deadline, None)
    };
    let kw = PyDict::new(py);
    kw.set_item("competitive", ctx.competitive)?;
    let count = e
        .call_method(
            "_run_simulations",
            (&root, &board, simulations, end),
            Some(&kw),
        )?
        .extract::<usize>()?;
    e.setattr("last_simulations", count)?;
    let r = rows(&root)?;
    let mut best = ctx.vote(&root, &r, count)?;
    if best.is_none() {
        return Ok(best);
    }
    if ctx.competitive {
        best = ctx.verify(&root, &r, best, stop, end, count)?;
    }
    if e.getattr("reuse_tree")?.is_truthy()? && !e.getattr("retain_root")?.is_truthy()? {
        e.call_method1("advance", (&best,))?;
        if ctx.competitive {
            let expected = board.call_method0("copy")?;
            expected.call_method1("push", (&best,))?;
            e.setattr("_expected", expected)?;
        }
    }
    Ok(best)
}
