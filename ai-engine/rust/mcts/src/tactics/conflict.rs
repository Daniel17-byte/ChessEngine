//! Equal-horizon verification of disputed root moves. No neural or book ordering
//! can hide an opponent reply. Commit only complete rounds for all candidates.
use super::{after, balance, convert, gain, legal, Search, Uci};
use crate::Position;
use cozy_chess::{Board, Color, Piece, Rank};
use pyo3::{exceptions::PyTimeoutError, prelude::*};

impl Search {
    pub(super) fn forcing(
        &mut self,
        b: &Board,
        depth: u8,
        checks: u8,
        first: bool,
        mut alpha: i32,
        beta: i32,
    ) -> PyResult<i32> {
        self.poll()?;
        let check = !b.checkers().is_empty();
        if !b.generate_moves(|_| true) {
            return Ok(if check { -30000 } else { 0 });
        }
        if self.drawn(b) {
            return Ok(0);
        }
        let stand = balance(b);
        // No stand pat in check. Even at the horizon allow a final evasion.
        if depth == 0 && (!check || checks == 0) {
            return Ok(stand);
        }
        // Passing is not a legal defense against an imminent promotion.
        let us = b.side_to_move();
        let rank = if us == Color::White {
            Rank::Second
        } else {
            Rank::Seventh
        };
        let race = !(b.colors(!us) & b.pieces(Piece::Pawn) & rank.bitboard()).is_empty();
        let all_replies = first || check || race;
        if !all_replies {
            if stand >= beta {
                return Ok(stand);
            }
            alpha = alpha.max(stand);
        }
        let mut moves = Vec::new();
        for (_, m) in legal(b) {
            let g = gain(b, m);
            let advance =
                b.pieces(Piece::Pawn).has(m.from) && m.to.rank().relative_to(us) == Rank::Seventh;
            if !all_replies && !advance && g == 0 && checks == 0 {
                continue;
            }
            let child = after(b, m);
            let gives = !child.checkers().is_empty();
            if all_replies || advance || g > 0 || gives {
                moves.push((g + if gives { 1000 } else { 0 }, child, g == 0 && gives));
            }
        }
        moves.sort_unstable_by_key(|r| std::cmp::Reverse(r.0));
        self.history.push(b.clone());
        for (_, child, quiet_check) in moves {
            let budget = checks.saturating_sub(u8::from(quiet_check || depth == 0));
            let score = -self.forcing(
                &child,
                depth.saturating_sub(1),
                budget,
                false,
                -beta,
                -alpha,
            )?;
            alpha = alpha.max(score);
            if alpha >= beta {
                break;
            }
        }
        self.history.pop();
        Ok(alpha)
    }
}

#[pyfunction]
pub fn conflict_scores(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    choices: Vec<Uci>,
    seconds: f64,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Option<(u8, Vec<i32>, u64)>> {
    if !seconds.is_finite()
        || seconds <= 0.
        || choices.is_empty()
        || choices.len() > 6
        || half >= 100
    {
        return Ok(None);
    }
    let Some((mut search, b)) = Search::new(keys, half, Some(seconds), cancel) else {
        return Ok(None);
    };
    let mut children = Vec::new();
    for u in choices {
        let Some(m) = convert(&b, u).filter(|m| b.is_legal(*m)) else {
            return Ok(None);
        };
        let child = after(&b, m);
        // Leave terminal, repetition and 50-move decisions to the exact guards.
        search.history.push(b.clone());
        if search.drawn(&child) || !child.generate_moves(|_| true) {
            return Ok(None);
        }
        search.history.pop();
        children.push(child);
    }
    search.history.push(b);
    let mut result = None;
    let rounds = py.allow_threads(|| -> PyResult<()> {
        for depth in [4, 6, 8] {
            let mut scores = Vec::new();
            for child in &children {
                scores.push(-search.forcing(child, depth, 2, true, -30000, 30000)?);
            }
            result = Some((depth, scores, search.nodes));
        }
        Ok(())
    });
    if let Err(e) = rounds {
        if !e.is_instance_of::<PyTimeoutError>(py)
            || search
                .seconds
                .is_some_and(|s| search.start.elapsed().as_secs_f64() < s)
        {
            return Err(e);
        }
    }
    Ok(result)
}

// Keep independent evidence separate: a positional review may break a tie,
// but a low-visit challenger needs more than a shallow material alarm.
#[pyfunction]
pub fn conflict_vote(
    scores: Vec<i32>,
    depth: u8,
    visits: Vec<u64>,
    leader: usize,
    policy: usize,
    forcing_policy: bool,
    review_only: bool,
) -> Option<(usize, &'static str)> {
    if scores.len() != visits.len() || leader >= scores.len() || policy >= scores.len() || depth < 4
    {
        return None;
    }
    // Slot zero is the proposed final move. Never overrule a winning mate.
    let proposed = scores[0];
    if proposed >= 30000 {
        return Some((0, "mate"));
    }
    let lead = scores[leader];
    let best = if lead >= proposed { leader } else { 0 };
    if depth >= 6
        && scores[policy] >= scores[best] + if forcing_policy { 150 } else { 250 }
        && scores[policy] > -30000
    {
        return Some((policy, "policy_tactic"));
    }
    if leader != 0 && lead > -30000 {
        if lead >= 30000 || (depth >= 6 && lead >= proposed + 150) {
            return Some((leader, "leader_tactic"));
        }
        if review_only
            && depth >= 6
            && visits[leader] >= 64
            && visits[leader] >= visits[0].saturating_mul(4)
            && lead >= proposed
            && scores[policy] <= lead
        {
            return Some((leader, "unsupported_override"));
        }
    }
    Some((0, "keep"))
}
