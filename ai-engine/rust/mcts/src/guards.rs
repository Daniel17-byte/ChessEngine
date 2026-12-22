//! Final move guards. Preserve ranked alternatives and the reversible game prefix.
use crate::{
    board::insufficient,
    build,
    policy::RawMove,
    tactics::{after, convert, gain, legal, see},
    Position,
};
use cozy_chess::{Board, Color, Piece};
use pyo3::prelude::*;

fn lead(b: &Board, side: Color) -> i32 {
    Piece::ALL
        .into_iter()
        .zip([1, 3, 3, 5, 9, 0])
        .map(|(p, v)| {
            let mask = b.pieces(p);
            v * ((mask & b.colors(side)).len() as i32 - (mask & b.colors(!side)).len() as i32)
        })
        .sum()
}
fn mate(b: &Board) -> bool {
    !b.checkers().is_empty() && !b.generate_moves(|_| true)
}
fn safe(b: &Board, side: Color, minimum: i32) -> bool {
    !legal(b).any(|(_, m)| {
        let child = after(b, m);
        mate(&child) || (gain(b, m) > 0 && lead(&child, side) < minimum)
    })
}
#[pyfunction]
pub fn safe_replies(key: Position, white: bool, minimum: i32) -> Option<bool> {
    Some(safe(
        &build(key)?,
        if white { Color::White } else { Color::Black },
        minimum,
    ))
}
#[pyfunction]
pub fn exposed_queen(key: Position) -> Option<bool> {
    let b = build(key)?;
    let queens = b.pieces(Piece::Queen) & b.colors(!b.side_to_move());
    let exposed = legal(&b).any(|(_, m)| queens.has(m.to) && see(&b, m) >= 300);
    Some(exposed)
}

#[pyclass]
pub struct Guard {
    root: Board,
    prefix: Vec<Board>,
}
#[pyfunction]
pub fn move_guard(keys: Vec<Position>, half: u32) -> Option<Guard> {
    let mut prefix = keys.into_iter().map(build).collect::<Option<Vec<_>>>()?;
    let mut root = prefix.pop()?;
    root.set_halfmove_clock(half.min(100) as u8);
    Some(Guard { root, prefix })
}

impl Guard {
    fn child(&self, mv: RawMove) -> Option<Board> {
        let m = convert(&self.root, mv)?;
        self.root.is_legal(m).then(|| after(&self.root, m))
    }
    fn repeats(&self, b: &Board, prior: usize) -> bool {
        b.halfmove_clock() >= 4
            && self
                .prefix
                .iter()
                .rev()
                .chain(std::iter::once(&self.root))
                .filter(|old| b.same_position(old))
                .take(prior)
                .count()
                == prior
    }
    fn outcome_of(&self, b: &Board) -> &'static str {
        if !b.generate_moves(|_| true) {
            return if b.checkers().is_empty() {
                "draw"
            } else {
                "win"
            };
        }
        if insufficient(b) || b.halfmove_clock() >= 100 || self.repeats(b, 2) {
            return "draw";
        }
        if legal(b).any(|(_, m)| mate(&after(b, m))) {
            "loss"
        } else {
            "play"
        }
    }
}
#[pymethods]
impl Guard {
    fn outcome(&self, mv: RawMove) -> Option<&'static str> {
        Some(self.outcome_of(&self.child(mv)?))
    }
    fn repetition(&self, mv: RawMove) -> Option<usize> {
        let b = self.child(mv)?;
        Some(if self.repeats(&b, 2) {
            3
        } else if self.repeats(&b, 1) {
            2
        } else {
            1
        })
    }
    fn progress(&self, mv: RawMove) -> Option<bool> {
        let b = self.child(mv)?;
        if !b.generate_moves(|_| true) {
            return Some(!b.checkers().is_empty());
        }
        if insufficient(&b) || b.halfmove_clock() >= 100 || self.repeats(&b, 1) {
            return Some(false);
        }
        let side = self.root.side_to_move();
        let minimum = lead(&self.root, side);
        // Reject even an intended reply that lets the opponent claim a draw.
        for (_, m) in legal(&b) {
            let next = after(&b, m);
            if mate(&next)
                || (gain(&b, m) > 0 && lead(&next, side) < minimum)
                || self.repeats(&next, 2)
                || (next.halfmove_clock() >= 100 && next.generate_moves(|_| true))
            {
                return Some(false);
            }
        }
        Some(true)
    }
    fn avoid_stalemate(&self, chosen: RawMove) -> Option<RawMove> {
        let side = self.root.side_to_move();
        for (u, m) in legal(&self.root) {
            if u == chosen {
                continue;
            }
            let next = after(&self.root, m);
            if mate(&next)
                || (next.generate_moves(|_| true)
                    && next.halfmove_clock() < 100
                    && !insufficient(&next)
                    && !self.repeats(&next, 2)
                    && safe(&next, side, 1))
            {
                return Some(u);
            }
        }
        Some(chosen)
    }
}
