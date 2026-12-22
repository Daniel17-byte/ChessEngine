//! Tactical review before MCTS chooses between close candidates.
use super::{after, attackers, balance, convert, legal, see, Search, Uci};
use crate::{
    board::insufficient,
    evaluation::{capture, danger},
    Position,
};
use cozy_chess::{Board, Color, Piece};
use pyo3::prelude::*;

#[pyfunction]
pub fn pawn_options(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    mut moves: Vec<Uci>,
    seconds: f64,
) -> PyResult<Option<Vec<(Uci, Option<i32>)>>> {
    let Some((mut search, b)) = Search::new(keys, half, Some(seconds), None) else {
        return Ok(None);
    };
    py.allow_threads(move || {
        let start = balance(&b);
        for (u, m) in legal(&b) {
            if capture(&b, m) && !moves.contains(&u) && see(&b, m) > 0 {
                moves.push(u);
            }
        }
        search.poll()?;
        let mut results: Vec<_> = moves.into_iter().map(|u| (u, None)).collect();
        search.history.push(b.clone());
        for (u, change) in &mut results {
            let Some(m) = convert(&b, *u).filter(|m| b.is_legal(*m)) else {
                return Ok(None);
            };
            let child = after(&b, m);
            if search.drawn(&child) || !child.generate_moves(|_| true) {
                continue;
            }
            let depth = if capture(&b, m) { 5 } else { 3 };
            // No cancellation callback here, so only a timeout can stop quiet().
            let Ok(score) = search.quiet(&child, depth, -30000, 30000) else {
                break;
            };
            if search.poll().is_err() {
                break;
            }
            let delta = -score - start;
            if delta.abs() < 2000 {
                *change = Some(delta);
            }
        }
        Ok(Some(results))
    })
}

fn battery(b: &Board, m: cozy_chess::Move) -> bool {
    let side = b.side_to_move();
    let rank = if side == Color::White { 7 } else { 0 };
    let heavy = b.pieces(Piece::Queen) | b.pieces(Piece::Rook);
    heavy.has(m.from)
        && m.to.rank() as usize == rank
        && !(attackers(b, side, m.to) & heavy & !m.from.bitboard()).is_empty()
}

// Keep the same reasons as the Python review log, returning a raw move only
// when the actual reply caused the veto.
#[pyfunction]
pub fn counterplay(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    mv: Uci,
    seconds: f64,
) -> Option<(&'static str, Option<Uci>)> {
    let (mut search, root) = Search::new(keys, half, Some(seconds), None)?;
    let m = convert(&root, mv).filter(|m| root.is_legal(*m))?;
    py.allow_threads(move || {
        let side = root.side_to_move();
        let b = after(&root, m);
        search.history.push(root);
        if insufficient(&b)
            || !b.generate_moves(|_| true)
            || half >= 149 && b.halfmove_clock() != 0
            || search
                .history
                .iter()
                .rev()
                .take(b.halfmove_clock() as usize)
                .filter(|old| b.same_position(old))
                .take(2)
                .count()
                == 2
        {
            return Some(("terminal", None));
        }
        if danger(&b, side) >= 3 {
            return Some(("king_pressure", None));
        }
        for (u, reply) in legal(&b) {
            if search.start.elapsed().as_secs_f64() >= seconds {
                return Some(("incomplete", None));
            }
            if battery(&b, reply) {
                return Some(("reply", Some(u)));
            }
            let next = after(&b, reply);
            if next.checkers().is_empty() {
                continue;
            }
            let mut count = 0;
            next.generate_moves(|ms| {
                count += ms.len();
                count > 2
            });
            if count <= 2 || danger(&next, side) >= 3 {
                return Some(("reply", Some(u)));
            }
        }
        Some(("", None))
    })
}
