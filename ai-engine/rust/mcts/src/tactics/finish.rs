//! Checking lines and the final tactical veto share one reversible history.
use super::{after, balance, convert, gain, legal, see, Search, Uci};
use crate::{evaluation::capture, Position};
use cozy_chess::{Board, Move};
use pyo3::{exceptions::PyTimeoutError, prelude::*};

impl Search {
    // Restore history even when an inner search times out.
    fn below<T>(
        &mut self,
        parent: &Board,
        visit: impl FnOnce(&mut Self) -> PyResult<T>,
    ) -> PyResult<T> {
        let len = self.history.len();
        self.history.push(parent.clone());
        let result = visit(self);
        self.history.truncate(len);
        result
    }

    // Only the opening move may be quiet in sparse endings. Count attacking
    // moves, taking the longest defense, preserving python-chess tie order.
    fn checking(&mut self, b: &Board, left: u8, first: bool) -> PyResult<Option<(Uci, u8)>> {
        self.poll()?;
        let quiet = first && b.occupied().len() <= 10;
        let mut moves = Vec::new();
        for (u, m) in legal(b) {
            let child = after(b, m);
            let check = !child.checkers().is_empty();
            if check || quiet {
                moves.push((u, child, check));
            }
        }
        if quiet {
            moves.sort_by_key(|r| !r.2);
        }
        self.below(b, |s| {
            for (u, child, check) in moves {
                s.poll()?;
                if !child.generate_moves(|_| true) {
                    if check {
                        return Ok(Some((u, 1)));
                    }
                    continue;
                }
                if left < 3 || s.drawn(&child) {
                    continue;
                }
                if let Some(distance) = s.all_defenses(&child, left - 2, false)? {
                    return Ok(Some((u, distance + 1)));
                }
            }
            Ok(None)
        })
    }

    fn all_defenses(&mut self, b: &Board, left: u8, allow_quiet: bool) -> PyResult<Option<u8>> {
        self.below(b, |s| {
            let mut longest = None;
            for (_, reply) in legal(b) {
                s.poll()?;
                let child = after(b, reply);
                if s.drawn(&child) {
                    return Ok(None);
                }
                let Some((_, distance)) = s.checking(&child, left, allow_quiet)? else {
                    return Ok(None);
                };
                longest = Some(longest.unwrap_or(0).max(distance));
            }
            Ok(longest)
        })
    }

    fn proof(&mut self, b: &Board, m: Move, plies: u8) -> PyResult<bool> {
        self.poll()?;
        let child = after(b, m);
        if !child.generate_moves(|_| true) {
            return Ok(!child.checkers().is_empty());
        }
        self.below(b, |s| {
            if s.drawn(&child) {
                return Ok(false);
            }
            Ok(s.all_defenses(&child, plies - 2, true)?.is_some())
        })
    }

    fn tactical_score(&mut self, b: &Board, m: Move, initial: i32) -> PyResult<Option<i32>> {
        self.poll()?;
        let work = after(b, m);
        if !work.generate_moves(|_| true) {
            return Ok((!work.checkers().is_empty()).then_some(30000));
        }
        self.below(b, |s| {
            if s.drawn(&work) {
                return Ok(None);
            }
            if s.attack(&work, 1)?.is_some() || s.attack(&work, 3)?.is_some() {
                return Ok(Some(-30000));
            }
            if work.checkers().is_empty() {
                let mut profitable = false;
                for (_, reply) in legal(&work) {
                    s.poll()?;
                    if !profitable && gain(&work, reply) > 0 {
                        profitable = see(&work, reply) > 0;
                    }
                    if capture(&work, reply) {
                        continue;
                    }
                    let next = after(&work, reply);
                    if !next.checkers().is_empty() {
                        let score = s.below(&work, |s| s.quiet(&next, 3, -30000, 30000))?;
                        if score <= initial - 300 {
                            return Ok(Some(score));
                        }
                    }
                }
                let settled = -balance(&work);
                if settled >= initial && !profitable {
                    return Ok(Some(settled));
                }
            }
            let quick = -s.quiet(&work, 4, -30000, 30000)?;
            // A checking sacrifice may win material only after the recapture.
            // If time expires, tactical_choice keeps the original move.
            if quick <= initial - 300 && !work.checkers().is_empty() {
                return Ok(Some(-s.forcing(&work, 8, 2, true, -30000, 30000)?));
            }
            Ok(Some(quick))
        })
    }
}

#[pyfunction]
pub fn checking_line(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    plies: u8,
    seconds: Option<f64>,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Option<(Option<(Uci, u8)>, u64)>> {
    if !(1..=31).contains(&plies) {
        return Ok(None);
    }
    let Some((mut search, b)) = Search::new(keys, half, seconds, cancel) else {
        return Ok(None);
    };
    py.allow_threads(move || {
        search
            .checking(&b, plies, true)
            .map(|result| Some((result, search.nodes)))
    })
}

#[pyfunction]
pub fn prove_attack(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    mv: Uci,
    plies: u8,
    seconds: Option<f64>,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Option<bool>> {
    if !(3..=31).contains(&plies) {
        return Ok(None);
    }
    let Some((mut search, b)) = Search::new(keys, half, seconds, cancel) else {
        return Ok(None);
    };
    let Some(m) = convert(&b, mv).filter(|m| b.is_legal(*m)) else {
        return Ok(None);
    };
    py.allow_threads(move || search.proof(&b, m, plies).map(Some))
}

// The policy may be expensive. Request its lazy iterator only when the
// chosen line has a demonstrated material loss or allows forced mate.
#[pyfunction]
pub fn tactical_choice(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    chosen: Uci,
    alternatives: Bound<'_, PyAny>,
    seconds: f64,
) -> PyResult<Option<Uci>> {
    let Some((mut search, b)) = Search::new(keys, half, Some(seconds), None) else {
        return Ok(None);
    };
    let Some(m) = convert(&b, chosen).filter(|m| b.is_legal(*m)) else {
        return Ok(None);
    };
    let initial = balance(&b);
    let mut best = chosen;
    let mut fallback = None;
    let result = (|| -> PyResult<()> {
        let Some(mut score) = py.allow_threads(|| search.tactical_score(&b, m, initial))? else {
            return Ok(());
        };
        if score > initial - 300 {
            return Ok(());
        }
        for item in alternatives.call0()?.try_iter()? {
            let (candidate, rejected): (Uci, bool) = item?.extract()?;
            if candidate == chosen || (rejected && score > -30000) {
                continue;
            }
            let Some(m) = convert(&b, candidate).filter(|m| b.is_legal(*m)) else {
                continue;
            };
            let value = py.allow_threads(|| search.tactical_score(&b, m, initial))?;
            search.poll()?;
            let Some(value) = value else {
                if score == -30000 {
                    fallback.get_or_insert(candidate);
                }
                continue;
            };
            if value >= score + 300 && (score == -30000 || value >= initial - 100) {
                best = candidate;
                score = value;
                if score >= initial - 100 {
                    break;
                }
            }
        }
        Ok(())
    })();
    if let Err(e) = result {
        if !e.is_instance_of::<PyTimeoutError>(py) {
            return Err(e);
        }
    }
    Ok(Some(if best == chosen {
        fallback.unwrap_or(best)
    } else {
        best
    }))
}

// A queen can be exposed even when a different piece moved. Only ask the
// policy for replacements after disproving the tactical justification.
impl Search {
    fn queen_alternative(
        &mut self,
        root: &Board,
        m: Move,
        floor: i32,
        intermezzo: bool,
    ) -> PyResult<bool> {
        self.poll()?;
        let child = after(root, m);
        if !child.generate_moves(|_| true) {
            return Ok(!child.checkers().is_empty());
        }
        let queens = child.pieces(cozy_chess::Piece::Queen) & child.colors(root.side_to_move());
        if intermezzo && legal(&child).any(|(_, r)| queens.has(r.to)) {
            return Ok(false);
        }
        self.below(root, |s| {
            if s.drawn(&child)
                || s.history
                    .iter()
                    .rev()
                    .take(child.halfmove_clock() as usize)
                    .any(|old| child.same_position(old))
            {
                return Ok(false);
            }
            if -s.quiet(&child, 4, -30000, 30000)? < floor {
                return Ok(false);
            }
            let safe = s.attack(&child, 1)?.is_none() && s.attack(&child, 3)?.is_none();
            s.poll()?;
            Ok(safe)
        })
    }
}

#[pyfunction]
pub fn queen_choice(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    chosen: Uci,
    alternatives: Bound<'_, PyAny>,
    seconds: f64,
) -> PyResult<Option<(Uci, bool)>> {
    use cozy_chess::Piece;
    let Some((mut search, b)) = Search::new(keys, half, Some(seconds), None) else {
        return Ok(None);
    };
    let Some(m) = convert(&b, chosen).filter(|m| b.is_legal(*m)) else {
        return Ok(None);
    };
    let unchanged = Some((chosen, false));
    let child = after(&b, m);
    let queens = child.pieces(Piece::Queen) & child.colors(b.side_to_move());
    if !legal(&child).any(|(_, r)| queens.has(r.to) && see(&child, r) >= 300) {
        return Ok(unchanged);
    }
    if search.below(&b, |s| Ok(s.drawn(&child)))? {
        return Ok(unchanged);
    }
    let initial = balance(&b);
    // Expiration of the proof budget is inconclusive. Keep the remaining
    // budget available for exchange analysis, restoring the original history.
    search.seconds = Some(seconds.min(search.start.elapsed().as_secs_f64() + 0.010));
    let proven = py.allow_threads(|| search.proof(&b, m, 7));
    search.seconds = Some(seconds);
    match proven {
        Ok(true) => return Ok(Some((chosen, true))),
        Err(e) if !e.is_instance_of::<PyTimeoutError>(py) => return Err(e),
        _ => {}
    }
    let settled = py.allow_threads(|| search.below(&b, |s| s.quiet(&child, 4, -30000, 30000)))?;
    let settled = -settled;
    if settled >= initial - 200 {
        if m.promotion != Some(Piece::Queen) {
            return Ok(unchanged);
        }
        for (u, mv) in legal(&b) {
            if b.pieces(Piece::Queen).has(mv.from)
                && !after(&b, mv).checkers().is_empty()
                && py.allow_threads(|| search.queen_alternative(&b, mv, settled + 300, true))?
            {
                return Ok(Some((u, false)));
            }
        }
    } else {
        for item in alternatives.call0()?.try_iter()? {
            let u: Uci = item?.extract()?;
            if u == chosen {
                continue;
            }
            let Some(mv) = convert(&b, u).filter(|m| b.is_legal(*m)) else {
                continue;
            };
            if py.allow_threads(|| search.queen_alternative(&b, mv, initial - 100, false))? {
                return Ok(Some((u, false)));
            }
        }
    }
    Ok(unchanged)
}

enum Screen {
    Win,
    Draw,
    Play,
    Threat(Uci),
}
impl Search {
    fn screen(&mut self, root: &Board, m: Move) -> PyResult<Screen> {
        let child = after(root, m);
        self.below(root, |s| {
            s.poll()?;
            if !child.generate_moves(|_| true) {
                return Ok(if child.checkers().is_empty() {
                    Screen::Draw
                } else {
                    Screen::Win
                });
            }
            if s.drawn(&child) {
                return Ok(Screen::Draw);
            }
            let threat = s.checking(&child, 7, true)?;
            s.poll()?;
            Ok(match threat {
                Some((u, _)) => Screen::Threat(u),
                None => Screen::Play,
            })
        })
    }
}
#[pyfunction]
pub fn screen_checks(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    chosen: Uci,
    ranked: Vec<Uci>,
    seconds: f64,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Option<Uci>> {
    let Some((mut s, b)) = Search::new(keys, half, Some(seconds * 0.5), cancel) else {
        return Ok(None);
    };
    let Some(m) = convert(&b, chosen).filter(|m| b.is_legal(*m)) else {
        return Ok(None);
    };
    py.allow_threads(move || {
        let threat = match s.screen(&b, m) {
            Ok(Screen::Threat(u)) => u,
            Ok(_) => return Ok(Some(chosen)),
            Err(e) if Python::with_gil(|py| e.is_instance_of::<PyTimeoutError>(py)) => {
                return Ok(Some(chosen))
            }
            Err(e) => return Err(e),
        };
        s.seconds = Some(seconds);
        let mut defenses = Vec::new();
        for u in ranked {
            if u == chosen {
                continue;
            }
            let Some(m) = convert(&b, u).filter(|m| b.is_legal(*m)) else {
                return Ok(None);
            };
            let next = after(&b, m);
            let priority = if !convert(&next, threat).is_some_and(|a| next.is_legal(a)) {
                2
            } else if super::attackers(
                &next,
                b.side_to_move(),
                cozy_chess::Square::ALL[threat.1 as usize],
            )
            .has(cozy_chess::Square::ALL[u.1 as usize])
            {
                1
            } else {
                0
            };
            defenses.push((priority, u, m));
        }
        defenses.sort_by_key(|r| std::cmp::Reverse(r.0));
        let mut fallback = chosen;
        for (_, u, m) in defenses {
            match s.screen(&b, m) {
                Ok(Screen::Play | Screen::Win) => return Ok(Some(u)),
                Ok(Screen::Draw) => fallback = u,
                Ok(Screen::Threat(_)) => (),
                Err(e) if Python::with_gil(|py| e.is_instance_of::<PyTimeoutError>(py)) => break,
                Err(e) => return Err(e),
            }
        }
        Ok(Some(fallback))
    })
}

impl Search {
    // The defender can claim a draw on the board or by announcing a legal reply.
    fn claim(&self, b: &Board) -> bool {
        if self.drawn(b) || !b.generate_moves(|_| true) {
            return true;
        }
        if b.halfmove_clock() < 7 {
            return false;
        }
        legal(b).any(|(_, m)| {
            let next = after(b, m);
            (next.halfmove_clock() >= 100 && next.generate_moves(|_| true))
                || (next.halfmove_clock() >= 8
                    && self
                        .history
                        .iter()
                        .rev()
                        .take(next.halfmove_clock() as usize)
                        .filter(|old| next.same_position(old))
                        .take(2)
                        .count()
                        == 2)
        })
    }
}

#[pyfunction]
#[pyo3(signature=(keys,half,chosen,ranked,table,seconds,cancel))]
pub fn verify_conversion(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    chosen: Uci,
    ranked: Vec<Uci>,
    table: &Bound<'_, crate::table::Predictions>,
    seconds: f64,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Option<Uci>> {
    let Some((mut search, b)) = Search::new(keys, half, Some(seconds), cancel) else {
        return Ok(None);
    };
    let Some(m) = convert(&b, chosen).filter(|m| b.is_legal(*m)) else {
        return Ok(None);
    };
    let value = |board: &Board| -> PyResult<f64> {
        let Some(entry) = table
            .try_borrow()?
            .get(py, crate::board::position_key(board))
        else {
            return Ok(0.);
        };
        let row = entry.bind(py);
        let score = if let Ok(p) = row.downcast::<crate::policy::Packed>() {
            p.get().value
        } else {
            row.get_item(1)?.extract::<f64>()?
        };
        Ok(if b.side_to_move() == board.side_to_move() {
            score
        } else {
            -score
        })
    };
    let initial = balance(&b);
    let confidence = value(&b)?;
    if confidence < 0.35 {
        return Ok(Some(chosen));
    }
    let child = after(&b, m);
    let mate = |pos: &Board| !pos.checkers().is_empty() && !pos.generate_moves(|_| true);
    if mate(&child) {
        return Ok(Some(chosen));
    }
    search.history.push(b.clone());
    search.poll()?;
    let claim = search.claim(&child);
    if !claim && value(&child)? >= 0. {
        return Ok(Some(chosen));
    }
    let loss =
        !claim && -py.allow_threads(|| search.quiet(&child, 4, -30000, 30000))? <= initial - 200;
    if !claim && !loss && confidence < 0.70 {
        return Ok(Some(chosen));
    }
    let mut options = Vec::new();
    for u in ranked {
        let Some(m) = convert(&b, u).filter(|m| b.is_legal(*m)) else {
            return Ok(None);
        };
        let next = after(&b, m);
        options.push((u, next));
    }
    options
        .sort_by_key(|(u, next)| std::cmp::Reverse((u.2, !claim && !next.checkers().is_empty())));
    let mut best = chosen;
    let mut threshold = if claim { 0.35 } else { 0. };
    for (u, next) in options.into_iter().take(8) {
        search.poll()?;
        if u == chosen {
            continue;
        }
        if mate(&next) {
            return Ok(Some(u));
        }
        if search.claim(&next)
            || search
                .history
                .iter()
                .rev()
                .take(next.halfmove_clock() as usize)
                .any(|old| next.same_position(old))
        {
            continue;
        }
        if !claim && !loss && next.checkers().is_empty() {
            continue;
        }
        let floor = if claim || loss {
            initial - 100
        } else {
            initial + 200
        };
        if -py.allow_threads(|| search.quiet(&next, 4, -30000, 30000))? < floor {
            continue;
        }
        search.poll()?;
        let score = value(&next)?;
        if score > threshold && py.allow_threads(|| search.attack(&next, 3))?.is_none() {
            search.poll()?;
            best = u;
            threshold = score;
            if u.2 == Some(5) && score >= 0.65 {
                break;
            }
        }
    }
    search.poll()?;
    Ok(Some(best))
}

// Search the forcing pool in equal-depth passes with one shared time budget.
#[pyfunction]
pub fn review_mate(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    ideas: Vec<(Uci, bool, bool)>,
    seconds: f64,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Option<(Option<usize>, usize)>> {
    let Some((mut search, b)) = Search::new(keys, half, Some(seconds), cancel) else {
        return Ok(None);
    };
    py.allow_threads(move || {
        let mut forcing = Vec::new();
        for (i, (u, mandatory, motif)) in ideas.into_iter().enumerate() {
            let Some(m) = convert(&b, u).filter(|m| b.is_legal(*m)) else {
                return Ok(None);
            };
            if mandatory
                || (!after(&b, m).checkers().is_empty()
                    && (motif
                        || capture(&b, m)
                        || !super::attackers(
                            &b,
                            !b.side_to_move(),
                            cozy_chess::Square::ALL[u.1 as usize],
                        )
                        .is_empty()))
            {
                forcing.push((i, m));
            }
        }
        for plies in [5, 7, 9] {
            for &(i, m) in &forcing {
                if search.proof(&b, m, plies)? {
                    return Ok(Some((Some(i), (plies as usize + 1) / 2)));
                }
            }
        }
        Ok(Some((None, 0)))
    })
}
