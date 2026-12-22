//! Iterative root verification. Commit a decision only after every candidate
//! completed the same depth. Indices remain stable when narrowing the pool.
use pyo3::{
    exceptions::{PyTimeoutError, PyValueError},
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::HashMap;

struct Candidate<'py> {
    mv: Bound<'py, PyAny>,
    uci: String,
    visits: i64,
    q: Option<f64>,
    change: Option<f64>,
    risky: bool,
    exposed: bool,
    attack: f64,
    fork: Option<f64>,
    sacrifice: bool,
    worst: Option<(String, f64)>,
    reply: Option<String>,
    confirmed: bool,
    score: f64,
}
impl Candidate<'_> {
    fn clean(&self) -> bool {
        !self.risky && !self.exposed && !self.confirmed
    }
    fn gain(&self) -> f64 {
        self.change.unwrap_or(0.)
    }
    fn q(&self) -> f64 {
        self.q.unwrap_or(0.)
    }
}
fn top(ids: impl Iterator<Item = usize>, score: impl Fn(usize) -> f64) -> Option<usize> {
    ids.reduce(|a, b| if score(b) > score(a) { b } else { a })
}
fn field<T: for<'a> FromPyObject<'a> + Default>(
    stats: &Bound<'_, PyDict>,
    name: &str,
) -> PyResult<T> {
    stats
        .get_item(name)?
        .map(|x| x.extract())
        .transpose()
        .map(Option::unwrap_or_default)
}
#[derive(Default)]
struct Evidence {
    safe: Option<usize>,
    attack: Option<usize>,
    refutation: Option<usize>,
}
struct Context {
    danger: f64,
    check: bool,
    gives: bool,
    capture: bool,
    promotion: bool,
    passer: bool,
    balance: f64,
    coreml: bool,
}
impl Evidence {
    fn decide(
        &mut self,
        c: &[Candidate],
        ids: &[usize],
        depth: usize,
        x: &Context,
    ) -> (usize, usize, f64) {
        let best = top(ids.iter().copied(), |i| c[i].score).unwrap();
        let (a, b) = (&c[0], &c[best]);
        let gap = b.score - a.score;
        let mut margin: f64 = if depth == 2 {
            0.40
        } else if x.danger >= 3. {
            0.16
        } else {
            0.22
        };
        let uncertain = a.score.abs().max(b.score.abs()) < 2.;
        let unsupported = a.visits >= 32.max(4 * b.visits)
            && a.q() > b.q() + 0.05
            && !a.risky
            && a.gain() >= 0.
            && b.gain() <= 0.;
        if depth == 2 && (x.coreml || unsupported || x.gives && x.capture) && uncertain {
            margin = f64::INFINITY;
        }
        if depth >= 3 && x.capture && x.danger >= 2. {
            margin = 0.16;
        }
        let refutation = (gap >= margin).then_some(best);
        // A single horizon reversal cannot discard a supported clean piece win.
        if !a.confirmed
            && !a.risky
            && a.gain() >= 300.
            && b.gain() < 100.
            && uncertain
            && gap < 0.55
        {
            if a.visits >= 4 * b.visits.max(1) {
                margin = margin.max(0.40);
            }
            if refutation != self.refutation {
                margin = f64::INFINITY;
            }
        }
        self.refutation = refutation;
        let mut choice = if gap >= margin { best } else { 0 };
        let quiet = !x.check && !x.gives && !x.promotion && a.score.abs() < 0.9;
        let others = || ids.iter().skip(1).copied();
        if depth >= 3 && choice == 0 && x.danger < 2. && quiet && a.change == Some(0.) {
            choice = top(
                others().filter(|&i| {
                    let m = &c[i];
                    m.clean()
                        && m.gain() >= 500.
                        && m.visits as f64 >= 64f64.max(a.visits as f64 * 0.10)
                        && m.q() >= a.q() - 0.05
                        && m.score.abs() < 0.9
                        && m.score >= a.score - 0.25
                }),
                |i| c[i].score,
            )
            .unwrap_or(0);
        }
        let safe = if choice == 0 && a.change.is_some() && x.danger < 3. && quiet {
            top(
                others().filter(|&i| {
                    let m = &c[i];
                    m.change.is_some()
                        && m.clean()
                        && m.gain() >= a.gain() + 100.
                        && m.gain() >= 0.
                        && m.score.abs() < 0.9
                        && m.score >= a.score - 0.025
                        && (a.gain() <= -100. || x.balance < 0. || m.gain() >= 300.)
                }),
                |i| c[i].score,
            )
        } else {
            None
        };
        if let Some(i) = safe.filter(|_| safe == self.safe) {
            choice = i;
        }
        self.safe = safe;
        let attack = if !x.passer
            && choice == 0
            && x.danger < 3.
            && !x.check
            && a.gain() <= 0.
            && a.score.abs() < 0.9
        {
            top(
                others().filter(|&i| {
                    let m = &c[i];
                    m.clean()
                        && m.attack > a.attack.max(1.)
                        && m.change.is_some_and(|v| v >= 0.)
                        && m.score.abs() < 0.9
                        && m.score
                            >= a.score
                                - if m.fork.unwrap_or(0.) >= 300. {
                                    0.10
                                } else {
                                    0.025
                                }
                }),
                |i| c[i].score + 0.01 * c[i].attack,
            )
        } else {
            None
        };
        if let Some(i) = attack.filter(|&i| {
            depth >= 3
                && attack == self.attack
                && (a.visits == 0 || c[i].q.unwrap_or(-2.) >= a.q() - 0.05)
        }) {
            choice = i;
        }
        self.attack = attack;
        (choice, best, gap)
    }
    fn narrow(
        &self,
        c: &[Candidate],
        ids: &mut Vec<usize>,
        choice: usize,
        best: usize,
        depth: usize,
        extended: bool,
        left: f64,
    ) {
        let limit = match depth {
            2 if extended && left < 0.25 => 5,
            2 => 10,
            3 if ids.len() <= 5 || left < 0.55 => 3,
            3 => 6,
            4 => 3,
            _ => 2,
        };
        if ids.len() <= limit {
            return;
        }
        let ranked = &mut ids[1..];
        ranked.sort_by(|&i, &j| {
            c[j].score
                .partial_cmp(&c[i].score)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        let mut keep = vec![0];
        for i in [Some(choice), self.safe, self.attack, Some(best)]
            .into_iter()
            .flatten()
        {
            if !keep.contains(&i) {
                keep.push(i);
            }
        }
        if depth <= 3 {
            for &i in ranked.iter() {
                if c[i].gain() >= 500. && !c[i].risky && c[i].visits >= 64 && !keep.contains(&i) {
                    keep.push(i);
                }
            }
        }
        if depth == 2 {
            for &i in ranked.iter() {
                if (c[i].fork.is_some() || c[i].sacrifice) && !keep.contains(&i) {
                    keep.push(i);
                }
            }
        }
        for &i in ranked.iter() {
            if keep.len() >= limit {
                break;
            }
            if !keep.contains(&i) {
                keep.push(i);
            }
        }
        *ids = keep;
    }
}

#[pyfunction]
#[pyo3(signature=(search,moves,stats,changes,risky,exposed,context,deadline,clock,cancel))]
pub fn review_iterations<'py>(
    py: Python<'py>,
    search: &Bound<'py, PyAny>,
    moves: Vec<Bound<'py, PyAny>>,
    stats: &Bound<'py, PyDict>,
    changes: &Bound<'py, PyDict>,
    risky: &Bound<'py, PyDict>,
    exposed: &Bound<'py, PyAny>,
    context: (f64, f64, bool, bool),
    deadline: f64,
    clock: &Bound<'py, PyAny>,
    cancel: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyAny>> {
    let (danger, balance, passer, extended) = context;
    let work = search.getattr("board")?;
    let first = moves
        .first()
        .ok_or_else(|| PyValueError::new_err("Empty review"))?;
    let votes: HashMap<String, (i64, f64)> = field(stats, "root")?;
    let attacks: HashMap<String, f64> = field(stats, "attacks")?;
    let forks: HashMap<String, f64> = field(stats, "forks")?;
    let worst: HashMap<String, (String, f64)> = field(stats, "worst")?;
    let motifs = stats.get_item("motifs")?;
    let coreml = field::<String>(stats, "backend")? == "coreml";
    let x = Context {
        danger,
        balance,
        passer,
        coreml,
        check: work.call_method0("is_check")?.is_truthy()?,
        gives: work.call_method1("gives_check", (first,))?.is_truthy()?,
        capture: work.call_method1("is_capture", (first,))?.is_truthy()?,
        promotion: first.getattr("promotion")?.is_truthy()?,
    };
    let mut c = Vec::new();
    for mv in moves {
        let uci: String = mv.call_method0("uci")?.extract()?;
        let sacrifice = match &motifs {
            Some(d) => d.call_method1("get", (&uci,))?,
            None => py.None().into_bound(py),
        };
        c.push(Candidate {
            visits: votes.get(&uci).map_or(0, |v| v.0),
            q: votes.get(&uci).map(|v| v.1),
            change: changes.get_item(&mv)?.map(|v| v.extract()).transpose()?,
            risky: risky.contains(&mv)?,
            exposed: exposed.contains(&mv)?,
            attack: *attacks.get(&uci).unwrap_or(&0.),
            fork: forks.get(&uci).copied(),
            sacrifice: !sacrifice.is_none() && sacrifice.contains("king_sacrifice")?,
            worst: worst.get(&uci).cloned(),
            mv,
            uci,
            reply: None,
            confirmed: false,
            score: 0.,
        });
    }
    let round = py.import("builtins")?.getattr("round")?;
    let now = || clock.call0()?.extract::<f64>();
    let mut ids: Vec<_> = (0..c.len()).collect();
    let mut evidence = Evidence::default();
    let mut choice = 0;
    let max_depth = if coreml {
        7
    } else if extended {
        5
    } else {
        4
    };
    'depth: for depth in 2..=max_depth {
        let confirmed = PyDict::new(py);
        for &i in &ids {
            let m = &mut c[i];
            work.call_method1("push", (&m.mv,))?;
            let result = search.call_method1("run", (depth - 1,));
            work.call_method0("pop")?;
            let result = match result {
                Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                    if let Some(event) = cancel {
                        if event.call_method0("is_set")?.is_truthy()? {
                            return Err(e);
                        }
                    }
                    break 'depth;
                }
                r => r?,
            };
            let (mut score, reply): (f64, Option<Bound<'py, PyAny>>) = result.extract()?;
            let reply = reply
                .map(|v| v.call_method0("uci")?.extract::<String>())
                .transpose()?;
            m.confirmed = false;
            if let (Some((threat, value)), Some(r)) = (&m.worst, &reply) {
                if depth >= 3
                    && reply == m.reply
                    && r == threat
                    && score.abs() < 0.9
                    && score < m.q.unwrap_or(-1.) - 0.08
                {
                    let penalty = ((score - value).max(0.) * 0.35).min(0.12);
                    if penalty > 0. {
                        score -= penalty;
                        m.confirmed = true;
                        confirmed.set_item(&m.uci, r)?;
                    }
                }
            }
            m.reply = reply;
            if m.exposed && depth >= 3 && score.abs() < 0.9 {
                score -= 0.26;
            }
            m.score = score;
        }
        if now()? >= deadline {
            break;
        }
        let (selected, best, gap) = evidence.decide(&c, &ids, depth, &x);
        choice = selected;
        let pawn = evidence.safe == Some(choice);
        let reason = if evidence.attack == Some(choice) {
            "initiative"
        } else if choice == 0 {
            "visits"
        } else if pawn || choice != best {
            "material"
        } else {
            "search"
        };
        let scores = PyDict::new(py);
        for &i in &ids {
            scores.set_item(&c[i].uci, round.call1((c[i].score, 3))?)?;
        }
        stats.set_item("confirmed_replies", confirmed)?;
        stats.set_item("scores", scores)?;
        stats.set_item("reason", reason)?;
        stats.set_item("depth", depth)?;
        stats.set_item("choice", &c[choice].uci)?;
        stats.set_item("gap", round.call1((gap, 3))?)?;
        stats.set_item("pawn_override", pawn)?;
        stats
            .call_method1("setdefault", ("widths", PyList::empty(py)))?
            .call_method1("append", (ids.len(),))?;
        evidence.narrow(
            &c,
            &mut ids,
            choice,
            best,
            depth,
            extended,
            deadline - now()?,
        );
    }
    Ok(c[choice].mv.clone())
}
