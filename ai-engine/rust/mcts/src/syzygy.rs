//! Local standard-chess tablebases. Missing data is unknown, never a draw.
use crate::{
    board::{insufficient, position_key},
    build,
    policy::RawMove,
    tactics::{after, legal},
    Position,
};
use cozy_chess::Piece;
use pyo3::prelude::*;
use shakmaty::{CastlingMode, Chess, Color, Role, Setup, Square};
use shakmaty_syzygy::Tablebase;
use std::{path::PathBuf, time::Instant};

#[pyclass(frozen)]
pub struct Syzygy {
    tables: Tablebase<Chess>,
    #[pyo3(get)]
    files: usize,
}

fn position(k: Position) -> Option<Chess> {
    if k.9 != 0 || k.6 & k.7 != 0 || (k.6 | k.7).count_ones() > 7 {
        return None;
    }
    let mut setup = Setup::empty();
    setup.turn = if k.8 { Color::White } else { Color::Black };
    if let Some(s) = k.10 {
        if s >= 64 {
            return None;
        }
        setup.ep_square = Some(Square::new(s as u32));
    }
    let mut seen = 0;
    for (mut mask, role) in [k.0, k.1, k.2, k.3, k.4, k.5].into_iter().zip([
        Role::Pawn,
        Role::Knight,
        Role::Bishop,
        Role::Rook,
        Role::Queen,
        Role::King,
    ]) {
        if mask & seen != 0 {
            return None;
        }
        seen |= mask;
        while mask != 0 {
            let index = mask.trailing_zeros();
            let color = if k.6 & (1u64 << index) != 0 {
                Color::White
            } else {
                Color::Black
            };
            setup
                .board
                .set_piece_at(Square::new(index), shakmaty::Piece { color, role });
            mask &= mask - 1;
        }
    }
    if seen != k.6 | k.7 {
        return None;
    }
    setup.position(CastlingMode::Standard).ok()
}

impl Syzygy {
    fn wdl(&self, p: &Chess) -> Option<i32> {
        self.tables
            .probe_wdl_after_zeroing(p)
            .ok()
            .map(|w| w as i32)
    }
    fn dtz(&self, p: &Chess) -> Option<i32> {
        self.tables.probe_dtz(p).ok().map(|d| d.ignore_rounding().0)
    }
    pub fn outcome(&self, key: Position, half: u32) -> Option<i32> {
        let p = position(key)?;
        let w = self.wdl(&p)?;
        if w.abs() < 2 || (half != 0 && self.dtz(&p)?.unsigned_abs().saturating_add(half) > 100) {
            return Some(0);
        }
        Some(w / 2)
    }
    fn choose(
        &self,
        keys: Vec<Position>,
        half: u32,
        seconds: Option<f64>,
    ) -> Option<(RawMove, i32)> {
        let start = Instant::now();
        let k = *keys.last()?;
        let root_pos = position(k)?;
        let mut history = keys.into_iter().map(build).collect::<Option<Vec<_>>>()?;
        let mut root = history.pop()?;
        root.set_halfmove_clock(half.min(100) as u8);
        let mut incomplete = self.wdl(&root_pos).is_none();
        let mut moves: Vec<_> = legal(&root).collect();
        moves.sort_by_key(|(_, m)| !crate::evaluation::capture(&root, *m));
        let tiny = root.occupied().len() <= 4;
        let us = root.side_to_move();
        let mut best = None;
        for (u, m) in moves {
            if !tiny && seconds.is_some_and(|s| start.elapsed().as_secs_f64() >= s) {
                incomplete = true;
                break;
            }
            let child = after(&root, m);
            let terminal = !child.generate_moves(|_| true);
            if terminal && !child.checkers().is_empty() {
                return Some((u, 1));
            }
            let clock = child.halfmove_clock() as i32;
            let repeated = history
                .iter()
                .rev()
                .take(clock.saturating_sub(1).max(0) as usize)
                .filter(|old| child.same_position(old))
                .take(2)
                .count();
            let distance = if terminal || insufficient(&child) || repeated >= 2 || clock >= 100 {
                Some(0)
            } else {
                position(position_key(&child)).and_then(|p| {
                    if clock == 0 {
                        self.wdl(&p).map(|w| -w / 2)
                    } else {
                        self.dtz(&p).map(|d| -d)
                    }
                })
            };
            let Some(d) = distance else {
                incomplete = true;
                continue;
            };
            let outcome = if d.abs() + clock <= 100 {
                d.signum()
            } else {
                0
            };
            let queens = child.pieces(Piece::Queen) & child.colors(us);
            let exposed = outcome > 0
                && half < 80
                && !(root.pieces(Piece::Queen) & root.colors(us)).is_empty()
                && legal(&child).any(|(_, reply)| queens.has(reply.to));
            let rank = (
                outcome,
                !exposed,
                -outcome * if clock == 0 { 1 } else { d.abs() },
                repeated == 0,
            );
            if best.is_none_or(|(prev, _)| rank > prev) {
                best = Some((rank, u));
            }
        }
        let (rank, mv) = best?;
        if incomplete && rank.0 != 1 {
            None
        } else {
            Some((mv, rank.0))
        }
    }
}

#[pymethods]
impl Syzygy {
    #[new]
    fn new(py: Python<'_>, folders: Vec<PathBuf>) -> PyResult<Self> {
        py.allow_threads(move || {
            let mut tables = Tablebase::new();
            let mut files = 0;
            for folder in folders {
                files += tables.add_directory(folder)?;
            }
            Ok(Self { tables, files })
        })
    }
    fn value(&self, py: Python<'_>, key: Position, half: u32) -> Option<i32> {
        py.allow_threads(|| self.outcome(key, half))
    }
    fn root(
        &self,
        py: Python<'_>,
        keys: Vec<Position>,
        half: u32,
        seconds: Option<f64>,
    ) -> Option<(RawMove, i32)> {
        py.allow_threads(|| self.choose(keys, half, seconds))
    }
}
