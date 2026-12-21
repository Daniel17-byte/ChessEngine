//! Alpha-beta recursion for standard chess. Keep a synchronized Python board
//! for network callbacks and Syzygy. All stack changes are paired on errors.
use crate::{board::insufficient, build, Position};
use cozy_chess::{Board, Piece};
use pyo3::{
    exceptions::{PyTimeoutError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyTuple},
};
use std::time::Instant;

type ResultMove<'py> = PyResult<(f64, Bound<'py, PyAny>)>;
#[derive(Clone, Copy)]
struct Window {
    lo: f64,
    hi: f64,
    pv: bool,
    probe: bool,
    extended: bool,
}

struct Search<'py> {
    engine: Bound<'py, PyAny>,
    board: Bound<'py, PyAny>,
    cache: Bound<'py, PyDict>,
    order: Bound<'py, PyDict>,
    stats: Bound<'py, PyAny>,
    scores: Bound<'py, PyDict>,
    evaluate: Bound<'py, PyAny>,
    probe: Bound<'py, PyAny>,
    cancel: Bound<'py, PyAny>,
    null_move: Bound<'py, PyAny>,
    start: Instant,
    seconds: Option<f64>,
    mate: f64,
    pvs: bool,
    lmr: bool,
    tactical: bool,
    extensions: bool,
    null_enabled: bool,
    history: Vec<Board>,
}

impl<'py> Search<'py> {
    fn count(&self, name: &str) -> PyResult<()> {
        let n = self.stats.get_item(name)?.extract::<usize>()?;
        self.stats.set_item(name, n + 1)
    }
    fn check(&self) -> PyResult<()> {
        if self
            .seconds
            .is_some_and(|s| self.start.elapsed().as_secs_f64() >= s)
            || (!self.cancel.is_none()
                && self
                    .cancel
                    .call_method0(intern!(self.board.py(), "is_set"))?
                    .is_truthy()?)
        {
            return Err(PyTimeoutError::new_err(()));
        }
        Ok(())
    }
    fn store(
        &self,
        key: &Bound<'py, PyAny>,
        depth: i32,
        value: f64,
        kind: &str,
        mv: &Bound<'py, PyAny>,
    ) -> PyResult<()> {
        if self.cache.len() >= 32768 {
            self.cache.clear();
        }
        self.cache.set_item(key, (depth, value, kind, mv))
    }

    fn child<T>(
        &mut self,
        parent: &Board,
        mv: &Bound<'py, PyAny>,
        visit: impl FnOnce(&mut Self) -> PyResult<T>,
    ) -> PyResult<T> {
        let py = self.board.py();
        self.board.call_method1(intern!(py, "push"), (mv,))?;
        self.history.push(parent.clone());
        let result = visit(self);
        self.history.pop();
        self.board.call_method0(intern!(py, "pop"))?;
        result
    }

    fn run(&mut self, b: &Board, ply: usize, mut depth: i32, mut w: Window) -> ResultMove<'py> {
        self.check()?;
        self.count("nodes")?;
        let py = self.board.py();
        let none = py.None().into_bound(py);
        let max = ply % 2 == 0;
        let check = !b.checkers().is_empty();
        let extend = depth == 0 && !w.extended && !w.probe && self.extensions && check;
        let mut count = 0;
        b.generate_moves(|moves| {
            count += moves.len();
            !extend || count > 2
        });
        if count == 0 {
            let score = if check {
                (self.mate + depth as f64) * if max { -1. } else { 1. }
            } else {
                0.
            };
            return Ok((score, none));
        }
        if insufficient(b)
            || b.halfmove_clock() >= 100
            || (b.halfmove_clock() >= 4
                && self
                    .history
                    .iter()
                    .rev()
                    .take(b.halfmove_clock() as usize)
                    .skip(1)
                    .step_by(2)
                    .filter(|old| b.same_position(old))
                    .take(2)
                    .count()
                    == 2)
        {
            return Ok((0., none));
        }
        if ply > 0 && !self.probe.is_none() && b.occupied().len() <= 7 {
            if let Some(value) = self.probe.call1((&self.board,))?.extract::<Option<f64>>()? {
                self.count("table_hits")?;
                return Ok((value * if max { 2. } else { -2. }, none));
            }
        }
        if extend && count <= 2 {
            depth = 1;
            w.extended = true;
            self.count("check_extensions")?;
        }
        let order_key = self.engine.call_method1(intern!(py, "key"), (ply,))?;
        let key = if w.probe || w.extended {
            order_key.call_method1(intern!(py, "__add__"), ((w.probe, w.extended),))?
        } else {
            order_key.clone()
        };
        let original = w;
        let mut preferred = none.clone();
        if let Some(entry) = self.cache.get_item(&key)? {
            let (d, v, bound, mv): (i32, f64, String, Bound<'py, PyAny>) = entry.extract()?;
            preferred = mv;
            if d == depth {
                self.count("hits")?;
                match bound.as_str() {
                    "exact" => return Ok((v, preferred)),
                    "lower" => w.lo = w.lo.max(v),
                    _ => w.hi = w.hi.min(v),
                }
                if w.lo >= w.hi {
                    return Ok((v, preferred));
                }
            }
        }
        if depth == 0 {
            let value = self.evaluate.call1((&self.board,))?.extract()?;
            self.store(&key, 0, value, "exact", &none)?;
            return Ok((value, none));
        }
        let bound = if max { w.hi } else { w.lo };
        if self.null_enabled
            && !w.pv
            && !w.probe
            && depth >= 4
            && ply > 0
            && self
                .engine
                .call_method1(intern!(py, "null_safe"), (depth, ply, bound))?
                .is_truthy()?
        {
            let eval = self.engine.getattr(intern!(py, "static"))?;
            let estimate = if eval.is_none() {
                None
            } else {
                eval.call1((&self.board,))?.extract::<Option<f64>>()?
            };
            if estimate.is_none_or(|v| {
                if max {
                    v >= w.hi + 0.1
                } else {
                    v <= w.lo - 0.1
                }
            }) {
                if let Some(next) = b.null_move() {
                    self.count("null_probes")?;
                    let window = Window {
                        pv: false,
                        probe: true,
                        ..w
                    };
                    let null = self.null_move.clone();
                    let (score, _) = self.child(b, &null, |s| {
                        s.run(&next, ply + 1, (depth - 3 - depth / 6).max(0), window)
                    })?;
                    let passed = |v: f64| if max { v >= w.hi } else { v <= w.lo };
                    if passed(score) && score.abs() < self.mate * 0.8 {
                        let (verified, mv) = self.run(b, ply, depth - 1, window)?;
                        if mv.is_truthy()? && passed(verified) {
                            self.count("null_cutoffs")?;
                            self.store(
                                &key,
                                depth,
                                bound,
                                if max { "lower" } else { "upper" },
                                &mv,
                            )?;
                            return Ok((bound, mv));
                        }
                        self.count("null_rejected")?;
                    }
                }
            }
        }
        let ordered = if let Some(row) = self.order.get_item(&order_key)? {
            self.count("order_hits")?;
            row
        } else {
            let row = self
                .engine
                .call_method1(intern!(py, "_ordered_candidates"), (ply,))?;
            if self.order.len() >= 8192 {
                self.order.clear();
            }
            self.order.set_item(&order_key, &row)?;
            row
        };
        let (moves, killers): (Vec<Bound<'py, PyAny>>, Bound<'py, PyTuple>) = self
            .engine
            .call_method1(intern!(py, "_rank"), (ordered, ply, &preferred))?
            .extract()?;
        let mut best = none.clone();
        let mut value = if max {
            f64::NEG_INFINITY
        } else {
            f64::INFINITY
        };
        for (index, mv) in moves.into_iter().enumerate() {
            let u = (
                mv.getattr(intern!(py, "from_square"))?.extract()?,
                mv.getattr(intern!(py, "to_square"))?.extract()?,
                mv.getattr(intern!(py, "promotion"))?.extract()?,
            );
            let m = crate::tactics::convert(b, u)
                .filter(|&m| b.is_legal(m))
                .ok_or_else(|| PyValueError::new_err("Illegal alpha-beta candidate"))?;
            let next = crate::tactics::after(b, m);
            let scout = self.pvs && w.pv && index > 0 && depth >= 4;
            let mut narrow = Window {
                pv: w.pv && !scout,
                ..w
            };
            if scout {
                if max {
                    narrow.hi = w.hi.min(w.lo.next_up());
                } else {
                    narrow.lo = w.lo.max(w.hi.next_down());
                }
                self.count("scouts")?;
            }
            let quiet = crate::tactics::gain(b, m) == 0;
            let reduce = self.lmr
                && !w.probe
                && ply > 0
                && depth >= 3
                && index >= 2
                && !check
                && quiet
                && !b.colors(b.side_to_move()).has(m.to)
                && !b.pieces(Piece::Pawn).has(m.from)
                && !(self.tactical && b.pieces(Piece::King).has(m.from))
                && next.checkers().is_empty()
                && !killers.contains(&mv)?
                && !mv.eq(&preferred)?;
            let score = self.child(b, &mv, |s| {
                if reduce {
                    s.count("reductions")?;
                    let (v, _) = s.run(
                        &next,
                        ply + 1,
                        depth - 2,
                        Window {
                            pv: false,
                            probe: true,
                            ..narrow
                        },
                    )?;
                    if if max { v <= w.lo } else { v >= w.hi } {
                        return Ok(v);
                    }
                    s.count("lmr_research")?;
                }
                let (v, _) = s.run(&next, ply + 1, depth - 1, narrow)?;
                if scout && w.lo < v && v < w.hi {
                    s.count("pvs_research")?;
                    return Ok(s.run(&next, ply + 1, depth - 1, w)?.0);
                }
                Ok(v)
            })?;
            if ply == 0 {
                self.scores.set_item(&mv, score)?;
            }
            if best.is_none() || if max { score > value } else { score < value } {
                value = score;
                best = mv.clone();
            }
            if max {
                w.lo = w.lo.max(value);
            } else {
                w.hi = w.hi.min(value);
            }
            if w.hi <= w.lo {
                self.count("cutoffs")?;
                if !w.probe && quiet {
                    self.engine
                        .call_method1(intern!(py, "_cutoff"), (ply, &mv, &killers, depth))?;
                }
                break;
            }
        }
        if best.is_none() {
            return Ok((self.evaluate.call1((&self.board,))?.extract()?, none));
        }
        let kind = if value <= original.lo {
            "upper"
        } else if value >= original.hi {
            "lower"
        } else {
            "exact"
        };
        self.store(&key, depth, value, kind, &best)?;
        Ok((value, best))
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn alpha_beta<'py>(
    py: Python<'py>,
    engine: Bound<'py, PyAny>,
    keys: Vec<Position>,
    half: u32,
    ply: usize,
    depth: i32,
    lo: f64,
    hi: f64,
    flags: (bool, bool, bool),
    null_move: Bound<'py, PyAny>,
    seconds: Option<f64>,
) -> PyResult<Option<(f64, Bound<'py, PyAny>)>> {
    if !(0..=48).contains(&depth) {
        return Ok(None);
    }
    let Some(mut history) = keys.into_iter().map(build).collect::<Option<Vec<_>>>() else {
        return Ok(None);
    };
    let Some(mut root) = history.pop() else {
        return Ok(None);
    };
    root.set_halfmove_clock(half.min(100) as u8);
    let mut s = Search {
        board: engine.getattr(intern!(py, "board"))?,
        cache: engine.getattr("table")?.downcast_into()?,
        order: engine.getattr("order_cache")?.downcast_into()?,
        stats: engine.getattr("stats")?,
        scores: engine.getattr("root_scores")?.downcast_into()?,
        evaluate: engine.getattr("evaluate")?,
        probe: engine.getattr("table_probe")?,
        cancel: engine.getattr("cancel_event")?,
        null_move,
        start: Instant::now(),
        seconds,
        mate: engine.getattr("mate")?.extract()?,
        pvs: engine.getattr("pvs")?.extract()?,
        lmr: engine.getattr("lmr")?.extract()?,
        tactical: engine.getattr("tactical")?.extract()?,
        extensions: engine.getattr("extend_checks")?.extract()?,
        null_enabled: engine.getattr("null_move")?.extract()?,
        history,
        engine,
    };
    let (pv, probe, extended) = flags;
    s.run(
        &root,
        ply,
        depth,
        Window {
            lo,
            hi,
            pv,
            probe,
            extended,
        },
    )
    .map(Some)
}
