//! Alpha-beta recursion for standard chess. Keep a synchronized Python board
//! for network callbacks and Syzygy. All stack changes are paired on errors.
use crate::{
    alpha_table::{AlphaTable, Entry, Key},
    board::{insufficient, position_key},
    build, Position,
};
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

// Accumulate search counters without a Python Counter round trip per node.
// Merge even on timeout so completed work remains visible to the caller.
#[derive(Default)]
struct Counters {
    order_hits: usize,
    nodes: usize,
    table_hits: usize,
    check_extensions: usize,
    hits: usize,
    null_probes: usize,
    null_cutoffs: usize,
    null_rejected: usize,
    scouts: usize,
    reductions: usize,
    lmr_research: usize,
    pvs_research: usize,
    cutoffs: usize,
}

impl Counters {
    fn flush(&self, stats: &Bound<'_, PyAny>) -> PyResult<()> {
        for (name, delta) in [
            ("order_hits", self.order_hits),
            ("nodes", self.nodes),
            ("table_hits", self.table_hits),
            ("check_extensions", self.check_extensions),
            ("hits", self.hits),
            ("null_probes", self.null_probes),
            ("null_cutoffs", self.null_cutoffs),
            ("null_rejected", self.null_rejected),
            ("scouts", self.scouts),
            ("reductions", self.reductions),
            ("lmr_research", self.lmr_research),
            ("pvs_research", self.pvs_research),
            ("cutoffs", self.cutoffs),
        ] {
            if delta != 0 {
                let old = stats.get_item(name)?.extract::<usize>()?;
                stats.set_item(name, old + delta)?;
            }
        }
        Ok(())
    }
}

struct Search<'py> {
    engine: Bound<'py, PyAny>,
    board: Bound<'py, PyAny>,
    cache: PyRefMut<'py, AlphaTable>,
    path: Vec<Option<cozy_chess::Move>>,
    pending: Vec<Bound<'py, PyAny>>,
    synced: usize,
    counters: Counters,
    scores: Bound<'py, PyDict>,
    candidates: Bound<'py, PyAny>,
    bonuses: Bound<'py, PyDict>,
    killers: Bound<'py, PyDict>,
    evaluate: Bound<'py, PyAny>,
    #[cfg(feature = "syzygy")]
    syzygy: Option<Py<crate::syzygy::Syzygy>>,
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
        &mut self,
        key: Key,
        depth: i32,
        value: f64,
        kind: &'static str,
        mv: &Bound<'py, PyAny>,
    ) -> PyResult<()> {
        // Preserve the public root diagnostic without materializing internal nodes.
        if key.ply == 0 && !key.probe && !key.extended {
            let root = self.engine.call_method1("key", (0,))?;
            self.engine
                .getattr("table")?
                .set_item(root, (depth, value, kind, mv))?;
        }
        if self.cache.values.len() >= 32768 {
            self.cache.values.clear();
        }
        self.cache.values.insert(
            key,
            Entry {
                depth,
                value,
                kind,
                mv: mv.clone().unbind(),
            },
        );
        Ok(())
    }

    // Only replay pending moves for a Python callback. A terminal or cached
    // child needs no python-chess push/pop at all.
    fn sync(&mut self) -> PyResult<()> {
        while self.synced < self.pending.len() {
            self.board.call_method1(
                intern!(self.board.py(), "push"),
                (&self.pending[self.synced],),
            )?;
            self.synced += 1;
        }
        Ok(())
    }
    fn child<T>(
        &mut self,
        parent: &Board,
        mv: &Bound<'py, PyAny>,
        step: Option<cozy_chess::Move>,
        visit: impl FnOnce(&mut Self) -> PyResult<T>,
    ) -> PyResult<T> {
        self.pending.push(mv.clone());
        self.path.push(step);
        self.history.push(parent.clone());
        let result = visit(self);
        self.history.pop();
        self.path.pop();
        self.pending.pop();
        if self.synced > self.pending.len() {
            self.board.call_method0(intern!(self.board.py(), "pop"))?;
            self.synced -= 1;
        }
        result
    }

    fn null_safe(&self, b: &Board, depth: i32, bound: f64) -> bool {
        if bound.abs() >= self.mate * 0.8
            || !b.checkers().is_empty()
            || i32::from(b.halfmove_clock()) + depth >= 95
            || b.occupied().len() < 12
        {
            return false;
        }
        let pieces = b.colors(b.side_to_move()) & !(b.pieces(Piece::King) | b.pieces(Piece::Pawn));
        if pieces.len() < 2
            || (pieces & (b.pieces(Piece::Queen) | b.pieces(Piece::Rook))).is_empty()
        {
            return false;
        }
        // A double push only blocks null pruning if the en passant capture is legal.
        if b.en_passant().is_some()
            && b.generate_moves(|moves| {
                b.pieces(Piece::Pawn).has(moves.from)
                    && moves
                        .into_iter()
                        .any(|m| m.from.file() != m.to.file() && !b.occupied().has(m.to))
            })
        {
            return false;
        }
        !self
            .history
            .iter()
            .rev()
            .take(b.halfmove_clock() as usize)
            .skip(1)
            .step_by(2)
            .any(|old| b.same_position(old))
    }

    fn decode(b: &Board, mv: &Bound<'py, PyAny>) -> PyResult<cozy_chess::Move> {
        let py = mv.py();
        let u = (
            mv.getattr(intern!(py, "from_square"))?.extract()?,
            mv.getattr(intern!(py, "to_square"))?.extract()?,
            mv.getattr(intern!(py, "promotion"))?.extract()?,
        );
        crate::tactics::convert(b, u)
            .filter(|&m| b.is_legal(m))
            .ok_or_else(|| PyValueError::new_err("Illegal alpha-beta candidate"))
    }

    fn ranked(
        &mut self,
        b: &Board,
        key: &Key,
        ply: usize,
        preferred: &Bound<'py, PyAny>,
        killers: &[Bound<'py, PyAny>],
    ) -> PyResult<Vec<(Bound<'py, PyAny>, cozy_chess::Move, bool)>> {
        let py = self.board.py();
        let mut order_key = key.clone();
        order_key.probe = false;
        order_key.extended = false;
        if self.cache.orders.contains_key(&order_key) {
            self.counters.order_hits += 1;
        } else {
            self.sync()?;
            let row = self.candidates.call1((&self.board, ply))?;
            let mut ordered = Vec::new();
            for item in row.try_iter()? {
                let mv = item?;
                let m = Self::decode(b, &mv)?;
                ordered.push((mv.unbind(), m));
            }
            ordered.sort_by_cached_key(|(_, m)| std::cmp::Reverse(crate::tactics::priority(b, *m)));
            if self.cache.orders.len() >= 8192 {
                self.cache.orders.clear();
            }
            self.cache.orders.insert(order_key.clone(), ordered);
        }
        let white = b.side_to_move() == cozy_chess::Color::White;
        let mut moves = Vec::new();
        for (item, m) in &self.cache.orders[&order_key] {
            let mv = item.bind(py).clone();
            let rank = if !preferred.is_none() && mv.eq(preferred)? {
                (3, 0)
            } else if !killers.is_empty() && mv.eq(&killers[0])? {
                (2, 0)
            } else if killers.len() > 1 && mv.eq(&killers[1])? {
                (2, -1)
            } else {
                (
                    1,
                    self.bonuses
                        .get_item((white, &mv))?
                        .map(|v| v.extract::<i64>())
                        .transpose()?
                        .unwrap_or(0),
                )
            };
            moves.push((mv, *m, rank));
        }
        moves.sort_by_key(|r| std::cmp::Reverse(r.2));
        Ok(moves
            .into_iter()
            .map(|(mv, m, rank)| (mv, m, rank.0 > 1))
            .collect())
    }

    fn cutoff(
        &self,
        b: &Board,
        ply: usize,
        depth: i32,
        mv: &Bound<'py, PyAny>,
        killers: &[Bound<'py, PyAny>],
    ) -> PyResult<()> {
        let mut updated = vec![mv];
        for old in killers {
            if !mv.eq(old)? {
                updated.push(old);
                break;
            }
        }
        self.killers
            .set_item(ply, PyTuple::new(mv.py(), updated)?)?;
        let key = (b.side_to_move() == cozy_chess::Color::White, mv);
        let old = self
            .bonuses
            .get_item(key)?
            .map(|v| v.extract::<i64>())
            .transpose()?
            .unwrap_or(0);
        self.bonuses.set_item(key, old + i64::from(depth * depth))
    }

    fn run(&mut self, b: &Board, ply: usize, mut depth: i32, mut w: Window) -> ResultMove<'py> {
        self.check()?;
        self.counters.nodes += 1;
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
            #[cfg(feature = "syzygy")]
            if let Some(tb) = &self.syzygy {
                let tb = tb.get();
                if let Some(value) =
                    py.allow_threads(|| tb.outcome(position_key(b), b.halfmove_clock() as u32))
                {
                    self.counters.table_hits += 1;
                    return Ok((value as f64 * if max { 2. } else { -2. }, none));
                }
            }
            self.sync()?;
            if let Some(value) = self.probe.call1((&self.board,))?.extract::<Option<f64>>()? {
                self.counters.table_hits += 1;
                return Ok((value * if max { 2. } else { -2. }, none));
            }
        }
        if extend && count <= 2 {
            depth = 1;
            w.extended = true;
            self.counters.check_extensions += 1;
        }
        let half = b.halfmove_clock();
        let key = Key {
            position: position_key(b),
            half,
            ply,
            path: self.path[self.path.len().saturating_sub(half as usize)..].into(),
            probe: w.probe,
            extended: w.extended,
        };
        let original = w;
        let mut preferred = none.clone();
        if let Some(entry) = self.cache.values.get(&key) {
            preferred = entry.mv.bind(py).clone();
            if entry.depth == depth {
                let v = entry.value;
                self.counters.hits += 1;
                match entry.kind {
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
            self.sync()?;
            let value = self.evaluate.call1((&self.board,))?.extract()?;
            self.store(key, 0, value, "exact", &none)?;
            return Ok((value, none));
        }
        let bound = if max { w.hi } else { w.lo };
        if self.null_enabled
            && !w.pv
            && !w.probe
            && depth >= 4
            && ply > 0
            && self.null_safe(b, depth, bound)
        {
            let eval = self.engine.getattr(intern!(py, "static"))?;
            let estimate = if eval.is_none() {
                None
            } else {
                self.sync()?;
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
                    self.counters.null_probes += 1;
                    let window = Window {
                        pv: false,
                        probe: true,
                        ..w
                    };
                    let null = self.null_move.clone();
                    let (score, _) = self.child(b, &null, None, |s| {
                        s.run(&next, ply + 1, (depth - 3 - depth / 6).max(0), window)
                    })?;
                    let passed = |v: f64| if max { v >= w.hi } else { v <= w.lo };
                    if passed(score) && score.abs() < self.mate * 0.8 {
                        let (verified, mv) = self.run(b, ply, depth - 1, window)?;
                        if mv.is_truthy()? && passed(verified) {
                            self.counters.null_cutoffs += 1;
                            self.store(
                                key,
                                depth,
                                bound,
                                if max { "lower" } else { "upper" },
                                &mv,
                            )?;
                            return Ok((bound, mv));
                        }
                        self.counters.null_rejected += 1;
                    }
                }
            }
        }
        let killers: Vec<Bound<'py, PyAny>> = self
            .killers
            .get_item(ply)?
            .map(|v| v.extract())
            .transpose()?
            .unwrap_or_default();
        let moves = self.ranked(b, &key, ply, &preferred, &killers)?;
        let mut best = none.clone();
        let mut value = if max {
            f64::NEG_INFINITY
        } else {
            f64::INFINITY
        };
        for (index, (mv, m, protected)) in moves.into_iter().enumerate() {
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
                self.counters.scouts += 1;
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
                && !protected;
            let score = self.child(b, &mv, Some(m), |s| {
                if reduce {
                    s.counters.reductions += 1;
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
                    s.counters.lmr_research += 1;
                }
                let (v, _) = s.run(&next, ply + 1, depth - 1, narrow)?;
                if scout && w.lo < v && v < w.hi {
                    s.counters.pvs_research += 1;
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
                self.counters.cutoffs += 1;
                if !w.probe && quiet {
                    self.cutoff(b, ply, depth, &mv, &killers)?;
                }
                break;
            }
        }
        if best.is_none() {
            self.sync()?;
            return Ok((self.evaluate.call1((&self.board,))?.extract()?, none));
        }
        let kind = if value <= original.lo {
            "upper"
        } else if value >= original.hi {
            "lower"
        } else {
            "exact"
        };
        self.store(key, depth, value, kind, &best)?;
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
    // A review can start on a child. Include real reversible edges already
    // played since Search was created, using the same castling convention.
    let mut path = Vec::new();
    let prefix = ply.min(history.len());
    if prefix > 0 {
        let stack = engine.getattr("board")?.getattr("move_stack")?;
        for i in 0..prefix {
            let mv = stack.get_item(stack.len()? - prefix + i)?;
            path.push(if mv.is_truthy()? {
                Some(Search::decode(&history[history.len() - prefix + i], &mv)?)
            } else {
                None
            });
        }
    }
    let mut s = Search {
        board: engine.getattr(intern!(py, "board"))?,
        cache: engine.getattr("_native_table")?.extract()?,
        path,
        pending: Vec::new(),
        synced: 0,
        counters: Counters::default(),
        scores: engine.getattr("root_scores")?.downcast_into()?,
        candidates: engine.getattr("candidates")?,
        bonuses: engine.getattr("history")?.downcast_into()?,
        killers: engine.getattr("killers")?.downcast_into()?,
        evaluate: engine.getattr("evaluate")?,
        #[cfg(feature = "syzygy")]
        syzygy: engine.getattr("_syzygy")?.extract()?,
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
    let result = s
        .run(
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
        .map(Some);
    s.counters.flush(&s.engine.getattr("stats")?)?;
    result
}
