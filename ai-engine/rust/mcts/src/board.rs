//! Standard chess only. Keep the reversible game prefix and rewind the
//! simulation suffix to the common ancestor before following the next line.
use crate::{build, Position};
use cozy_chess::{Board, Color, Move, Piece, Square};
use pyo3::{exceptions::PyValueError, intern, prelude::*};

#[derive(Clone)]
struct State {
    board: Board,
    // cozy-chess saturates at 100. Automatic draws require the full clock.
    half: u32,
    full: u32,
    promoted: u64,
}

impl State {
    fn push(&self, mv: &Bound<'_, PyAny>) -> PyResult<Self> {
        let py = mv.py();
        let from: usize = mv.getattr(intern!(py, "from_square"))?.extract()?;
        let to: usize = mv.getattr(intern!(py, "to_square"))?.extract()?;
        let promo: Option<u8> = mv.getattr(intern!(py, "promotion"))?.extract()?;
        self.play((from, to, promo))
    }

    fn play(&self, (from, mut to, promo): Step) -> PyResult<Self> {
        let invalid = || PyValueError::new_err("Invalid move in Rust MCTS path");
        let src = *Square::ALL.get(from).ok_or_else(invalid)?;
        let promotion = match promo {
            None => None,
            Some(p @ 2..=5) => Some(Piece::ALL[p as usize - 1]),
            _ => return Err(invalid()),
        };
        // cozy-chess uses the rook square for castling.
        if matches!(from, 4 | 60)
            && self.board.pieces(Piece::King).has(src)
            && from.abs_diff(to) == 2
            && from / 8 == to / 8
        {
            to = if to > from { from + 3 } else { from - 4 };
        }
        let dest = *Square::ALL.get(to).ok_or_else(invalid)?;
        let mut board = self.board.clone();
        board
            .try_play(Move {
                from: src,
                to: dest,
                promotion,
            })
            .map_err(|_| invalid())?;
        let half = if board.halfmove_clock() == 0 {
            0
        } else {
            self.half + 1
        };
        let full = self.full + u32::from(self.board.side_to_move() == Color::Black);
        let mut promoted = self.promoted & !(src.bitboard().0 | dest.bitboard().0);
        if promotion.is_some() || self.promoted & src.bitboard().0 != 0 {
            promoted |= dest.bitboard().0;
        }
        Ok(Self {
            board,
            half,
            full,
            promoted,
        })
    }

    fn key(&self) -> Position {
        let b = &self.board;
        let [p, n, bishop, r, q, k] = Piece::ALL.map(|piece| b.pieces(piece).0);
        let mut rights = 0;
        for (color, offset) in [(Color::White, 0), (Color::Black, 56)] {
            let flags = b.castle_rights(color);
            if flags.long.is_some() {
                rights |= 1u64 << offset;
            }
            if flags.short.is_some() {
                rights |= 128u64 << offset;
            }
        }
        let white = b.side_to_move() == Color::White;
        let ep = b
            .en_passant()
            .map(|file| file as usize + if white { 40 } else { 16 });
        (
            p,
            n,
            bishop,
            r,
            q,
            k,
            b.colors(Color::White).0,
            b.colors(Color::Black).0,
            white,
            rights,
            ep,
        )
    }
}
pub(crate) fn insufficient(b: &Board) -> bool {
    if [Piece::Pawn, Piece::Rook, Piece::Queen]
        .iter()
        .any(|&p| !b.pieces(p).is_empty())
    {
        return false;
    }
    if !b.pieces(Piece::Knight).is_empty() {
        return b.occupied().len() <= 3;
    }
    let bishops = b.pieces(Piece::Bishop).0;
    const DARK: u64 = 0xaa55aa55aa55aa55;
    bishops & DARK == 0 || bishops & !DARK == 0
}

pub struct Line {
    prefix: Vec<Board>,
    root: State,
    replay_steps: Vec<Step>,
    path: Vec<(Option<Py<PyAny>>, State)>,
    repetitions: usize,
    draw_clock: u32,
}

impl Line {
    pub fn new(
        keys: Vec<Position>,
        half: u32,
        full: u32,
        promoted: u64,
        threefold: bool,
    ) -> Option<Self> {
        let mut prefix = keys.into_iter().map(build).collect::<Option<Vec<_>>>()?;
        let board = prefix.pop()?;
        Some(Self {
            prefix,
            root: State {
                board,
                half,
                full,
                promoted,
            },
            path: Vec::new(),
            replay_steps: Vec::new(),
            repetitions: if threefold { 3 } else { 5 },
            draw_clock: if threefold { 100 } else { 150 },
        })
    }

    fn current(&self) -> &State {
        self.path.last().map_or(&self.root, |(_, state)| state)
    }

    fn terminal(&self) -> Option<f64> {
        let state = self.current();
        let board = &state.board;
        if !board.generate_moves(|_| true) {
            return Some(if board.checkers().is_empty() { 0. } else { -1. });
        }
        if state.half >= self.draw_clock || insufficient(board) {
            return Some(0.);
        }
        if state.half as usize >= 4 * (self.repetitions - 1) {
            let count = self
                .prefix
                .iter()
                .chain(std::iter::once(&self.root.board))
                .chain(self.path.iter().map(|(_, s)| &s.board))
                .rev()
                .take(state.half as usize + 1)
                .step_by(2)
                .filter(|b| board.same_position(b))
                .take(self.repetitions)
                .count();
            if count >= self.repetitions {
                return Some(0.);
            }
        }
        None
    }

    pub fn fork(&self) -> Self {
        Self {
            prefix: self.prefix.clone(),
            root: self.root.clone(),
            path: Vec::new(),
            replay_steps: Vec::new(),
            repetitions: self.repetitions,
            draw_clock: self.draw_clock,
        }
    }

    pub fn replay(&mut self, moves: &[Step]) -> PyResult<Outcome> {
        let common = self
            .replay_steps
            .iter()
            .zip(moves)
            .take_while(|(a, b)| a == b)
            .count();
        self.replay_steps.truncate(common);
        self.path.truncate(common);
        for &mv in &moves[common..] {
            let next = self.current().play(mv)?;
            self.path.push((None, next));
            self.replay_steps.push(mv);
        }
        let end = self.current();
        Ok((end.key(), end.half, end.full, end.promoted, self.terminal()))
    }

    pub fn follow(
        &mut self,
        py: Python<'_>,
        path: &[Bound<'_, PyAny>],
    ) -> PyResult<(Position, u32, u32, u64, Option<f64>)> {
        self.replay_steps.clear();
        let common = self
            .path
            .iter()
            .zip(path)
            .take_while(|((node, _), next)| node.as_ref().is_some_and(|n| n.bind(py).is(*next)))
            .count();
        self.path.truncate(common);
        for node in &path[common..] {
            let next = if node.is_instance_of::<crate::tree::Node>() {
                self.current().play(crate::tree::Node::step(node)?)?
            } else {
                self.current().push(&node.getattr(intern!(py, "move"))?)?
            };
            self.path.push((Some(node.clone().unbind()), next));
        }
        let end = self.current();
        Ok((end.key(), end.half, end.full, end.promoted, self.terminal()))
    }
}

pub type Step = (usize, usize, Option<u8>);
pub type Outcome = (Position, u32, u32, u64, Option<f64>);
