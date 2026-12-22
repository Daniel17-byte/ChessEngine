//! Standard chess tactics. Preserve python-chess tie order in exchange sequences.
pub mod conflict;
pub mod defense;
pub mod finish;
use crate::{build, generate, Position};
use cozy_chess::{Board, Color, Move, Piece, Square};
use pyo3::{exceptions::PyTimeoutError, intern, prelude::*};
use std::time::Instant;

type Uci = (u8, u8, Option<u8>);
const V: [i32; 6] = [100, 320, 330, 500, 900, 0];

pub(crate) fn convert(b: &Board, (from, to, p): Uci) -> Option<Move> {
    let src = *Square::ALL.get(from as usize)?;
    let mut dst = *Square::ALL.get(to as usize)?;
    if matches!(from, 4 | 60) && b.pieces(Piece::King).has(src) && from.abs_diff(to) == 2 {
        dst = Square::ALL[if to > from { from + 3 } else { from - 4 } as usize];
    }
    let promotion = match p {
        None => None,
        Some(n @ 2..=5) => Some(Piece::ALL[n as usize - 1]),
        _ => return None,
    };
    Some(Move {
        from: src,
        to: dst,
        promotion,
    })
}

pub(crate) fn legal(b: &Board) -> impl Iterator<Item = (Uci, Move)> + '_ {
    let ep = b.en_passant().map(|f| {
        f as usize
            + if b.side_to_move() == Color::White {
                40
            } else {
                16
            }
    });
    generate(b, ep)
        .into_iter()
        .map(|u| (u, convert(b, u).unwrap()))
}
pub(crate) fn after(b: &Board, m: Move) -> Board {
    let mut child = b.clone();
    child.play_unchecked(m);
    child
}
pub(crate) fn gain(b: &Board, m: Move) -> i32 {
    let victim = if b.colors(!b.side_to_move()).has(m.to) {
        V[b.piece_on(m.to).unwrap() as usize]
    } else if b.pieces(Piece::Pawn).has(m.from) && m.from.file() != m.to.file() {
        100
    } else {
        0
    };
    victim + m.promotion.map_or(0, |p| V[p as usize] - 100)
}
pub(crate) fn see(b: &Board, m: Move) -> i32 {
    let next = after(b, m);
    let reply = legal(&next)
        .map(|(_, r)| r)
        .filter(|r| r.to == m.to && gain(&next, *r) > 0)
        .min_by_key(|r| match next.piece_on(r.from).unwrap() {
            Piece::King => 20000,
            p => V[p as usize],
        });
    gain(b, m) - reply.map_or(0, |r| see(&next, r).max(0))
}
pub(crate) fn priority(b: &Board, m: Move) -> (i32, i32) {
    if gain(b, m) > 0 {
        let v = see(b, m);
        (if v >= 0 { 3 } else { 0 }, v)
    } else {
        (
            if after(b, m).checkers().is_empty() {
                1
            } else {
                2
            },
            0,
        )
    }
}
#[pyfunction]
pub fn exchange(key: Position, mv: Uci) -> Option<i32> {
    let b = build(key)?;
    let m = convert(&b, mv)?;
    if !b.is_legal(m) {
        return None;
    }
    Some(see(&b, m))
}
#[pyfunction]
pub fn order_moves(key: Position, moves: Vec<Uci>) -> Option<Vec<usize>> {
    let b = build(key)?;
    let mut ranked = Vec::with_capacity(moves.len());
    for (i, u) in moves.into_iter().enumerate() {
        let m = convert(&b, u)?;
        if !b.is_legal(m) {
            return None;
        }
        ranked.push((i, priority(&b, m)));
    }
    ranked.sort_by_key(|(_, p)| std::cmp::Reverse(*p));
    Some(ranked.into_iter().map(|(i, _)| i).collect())
}
fn balance(b: &Board) -> i32 {
    let us = b.colors(b.side_to_move());
    let them = b.colors(!b.side_to_move());
    Piece::ALL
        .iter()
        .map(|&p| {
            let mask = b.pieces(p);
            V[p as usize] * ((us & mask).len() as i32 - (them & mask).len() as i32)
        })
        .sum()
}

struct Search {
    history: Vec<Board>,
    start: Instant,
    seconds: Option<f64>,
    cancel: Option<Py<PyAny>>,
    nodes: u64,
}
impl Search {
    fn new(
        keys: Vec<Position>,
        half: u32,
        seconds: Option<f64>,
        cancel: Option<Py<PyAny>>,
    ) -> Option<(Self, Board)> {
        let mut history = keys.into_iter().map(build).collect::<Option<Vec<_>>>()?;
        let mut root = history.pop()?;
        root.set_halfmove_clock(half.min(100) as u8);
        Some((
            Self {
                history,
                start: Instant::now(),
                seconds,
                cancel,
                nodes: 0,
            },
            root,
        ))
    }
    fn poll(&mut self) -> PyResult<()> {
        self.nodes += 1;
        if self
            .seconds
            .is_some_and(|s| self.start.elapsed().as_secs_f64() >= s)
        {
            return Err(PyTimeoutError::new_err(()));
        }
        if self.nodes % 128 == 1 {
            if let Some(cancel) = &self.cancel {
                if Python::with_gil(|py| {
                    cancel
                        .bind(py)
                        .call_method0(intern!(py, "is_set"))?
                        .is_truthy()
                })? {
                    return Err(PyTimeoutError::new_err(()));
                }
            }
        }
        Ok(())
    }
    fn drawn(&self, b: &Board) -> bool {
        b.halfmove_clock() >= 100
            || crate::board::insufficient(b)
            || (b.halfmove_clock() >= 8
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
    }
    fn quiet(&mut self, b: &Board, depth: u8, mut alpha: i32, beta: i32) -> PyResult<i32> {
        self.poll()?;
        let check = !b.checkers().is_empty();
        if !b.generate_moves(|_| true) {
            return Ok(if check { -30000 } else { 0 });
        }
        if self.drawn(b) {
            return Ok(0);
        }
        let stand = balance(b);
        if depth == 0 {
            return Ok(stand);
        }
        if !check {
            if stand >= beta {
                return Ok(stand);
            }
            alpha = alpha.max(stand);
        }
        let mut moves: Vec<_> = legal(b)
            .map(|(_, m)| m)
            .filter(|&m| check || gain(b, m) > 0)
            .collect();
        moves.sort_by_cached_key(|&m| std::cmp::Reverse(priority(b, m)));
        self.history.push(b.clone());
        for m in moves {
            let score = -self.quiet(&after(b, m), depth - 1, -beta, -alpha)?;
            if score >= beta {
                self.history.pop();
                return Ok(score);
            }
            alpha = alpha.max(score);
        }
        self.history.pop();
        Ok(alpha)
    }
    fn attack(&mut self, b: &Board, depth: u8) -> PyResult<Option<Uci>> {
        self.poll()?;
        if depth == 1 {
            for (u, m) in legal(b) {
                let child = after(b, m);
                if !child.checkers().is_empty() && !child.generate_moves(|_| true) {
                    return Ok(Some(u));
                }
            }
            return Ok(None);
        }
        let mut moves: Vec<_> = legal(b).collect();
        if depth >= 5 {
            moves.sort_by_cached_key(|&(_, m)| {
                std::cmp::Reverse((
                    !after(b, m).checkers().is_empty(),
                    m.promotion.is_some(),
                    gain(b, m) > 0,
                ))
            });
        }
        self.history.push(b.clone());
        for (u, m) in moves {
            self.poll()?;
            if self.defend(&after(b, m), depth - 1)? {
                self.history.pop();
                return Ok(Some(u));
            }
        }
        self.history.pop();
        Ok(None)
    }
    fn defend(&mut self, b: &Board, depth: u8) -> PyResult<bool> {
        if !b.generate_moves(|_| true) {
            return Ok(!b.checkers().is_empty());
        }
        if self.drawn(b) {
            return Ok(false);
        }
        self.history.push(b.clone());
        for (_, reply) in legal(b) {
            let next = after(b, reply);
            if self.drawn(&next) || self.attack(&next, depth - 1)?.is_none() {
                self.history.pop();
                return Ok(false);
            }
        }
        self.history.pop();
        Ok(true)
    }
}
#[pyfunction]
pub fn quiescence(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    depth: u8,
    alpha: i32,
    beta: i32,
    seconds: Option<f64>,
) -> PyResult<Option<i32>> {
    if depth > 32 || alpha == i32::MIN || beta == i32::MIN {
        return Ok(None);
    }
    let Some((mut search, b)) = Search::new(keys, half, seconds, None) else {
        return Ok(None);
    };
    py.allow_threads(move || search.quiet(&b, depth, alpha, beta).map(Some))
}
#[pyfunction]
pub fn mate_iteration(
    py: Python<'_>,
    keys: Vec<Position>,
    half: u32,
    depth: u8,
    seconds: Option<f64>,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Option<(Option<Uci>, u64)>> {
    if depth % 2 == 0 || depth > 31 {
        return Ok(None);
    }
    let Some((mut search, b)) = Search::new(keys, half, seconds, cancel) else {
        return Ok(None);
    };
    py.allow_threads(move || search.attack(&b, depth).map(|mv| Some((mv, search.nodes))))
}

use cozy_chess::{
    get_between_rays, get_bishop_moves, get_king_moves, get_knight_moves, get_line_rays,
    get_pawn_attacks, get_rook_moves, BitBoard,
};
use std::collections::HashMap;

pub(crate) fn attackers(b: &Board, c: Color, s: Square) -> BitBoard {
    let occ = b.occupied();
    let queens = b.pieces(Piece::Queen);
    b.colors(c)
        & ((get_pawn_attacks(s, !c) & b.pieces(Piece::Pawn))
            | (get_knight_moves(s) & b.pieces(Piece::Knight))
            | (get_king_moves(s) & b.pieces(Piece::King))
            | (get_rook_moves(s, occ) & (b.pieces(Piece::Rook) | queens))
            | (get_bishop_moves(s, occ) & (b.pieces(Piece::Bishop) | queens)))
}

#[pyfunction]
pub fn motifs(
    key: Position,
    src: u8,
    dst: u8,
    old_ring: u64,
    previous: HashMap<u8, (u64, u64)>,
    captured: Option<u8>,
) -> Option<Vec<&'static str>> {
    let b = build(key)?;
    labels(&b, src, dst, old_ring, &previous, captured)
}

fn labels(
    b: &Board,
    src: u8,
    dst: u8,
    old_ring: u64,
    previous: &HashMap<u8, (u64, u64)>,
    captured: Option<u8>,
) -> Option<Vec<&'static str>> {
    let src = Square::ALL.get(src as usize)?.bitboard();
    let to = *Square::ALL.get(dst as usize)?;
    let dst = to.bitboard();
    let enemy = b.side_to_move();
    let sliders = b.pieces(Piece::Rook) | b.pieces(Piece::Bishop) | b.pieces(Piece::Queen);
    let mut labels = Vec::new();
    let mut defenders = [(0, false); 64];
    for (&target, &(old, guards)) in previous {
        let sq = *Square::ALL.get(target as usize)?;
        if sq == to {
            continue;
        }
        let attack = attackers(&b, !enemy, sq);
        if attack.is_empty() {
            continue;
        }
        let new = attack & !BitBoard(old);
        if !(new & sliders & !dst).is_empty() {
            labels.push("discovery");
        }
        if b.pieces(Piece::King).has(sq) {
            continue;
        }
        let current = attackers(&b, enemy, sq);
        if captured.is_some()
            && guards & dst.0 != 0
            && current.is_empty()
            && !(attack & !dst).is_empty()
        {
            labels.push("remove_guard");
        }
        if current.len() == 1 {
            let d = &mut defenders[current.0.trailing_zeros() as usize];
            d.0 += 1;
            d.1 |= !new.is_empty();
            if d.0 >= 2 && d.1 {
                labels.push("overload");
            }
        }
    }
    if sliders.has(to) {
        let mut attacks = BitBoard::EMPTY;
        if !b.pieces(Piece::Bishop).has(to) {
            attacks |= get_rook_moves(to, b.occupied());
        }
        if !b.pieces(Piece::Rook).has(to) {
            attacks |= get_bishop_moves(to, b.occupied());
        }
        for first in attacks & b.colors(enemy) {
            let ray = get_line_rays(to, first);
            if previous
                .get(&(first as u8))
                .is_some_and(|p| p.0 & src.0 & ray.0 != 0)
            {
                continue;
            }
            for second in ray & b.colors(enemy) & !b.pieces(Piece::Pawn) {
                if get_between_rays(to, second) & b.occupied() != first.bitboard() {
                    continue;
                }
                let front = b.piece_on(first)?;
                let back = b.piece_on(second)?;
                if back == Piece::King
                    || (front != Piece::King && V[front as usize] < V[back as usize])
                {
                    labels.push("pin");
                } else if front == Piece::King || V[front as usize] > V[back as usize] {
                    labels.push("skewer");
                }
            }
        }
    }
    let zone = get_king_moves(b.king(enemy));
    let mut ring = BitBoard::EMPTY;
    for sq in zone {
        ring |= attackers(&b, !enemy, sq);
    }
    ring &= !b.pieces(Piece::King);
    if ring.len() >= 2 && ring.len() > old_ring.count_ones() {
        labels.push("coordination");
    }
    if let Some(piece) = captured {
        if zone.has(to)
            && V[b.piece_on(to)? as usize] > *V.get(piece.checked_sub(1)? as usize)?
            && (!b.checkers().is_empty() || ring.len() >= 2)
        {
            labels.push("king_sacrifice");
        }
    }
    labels.sort_unstable();
    labels.dedup();
    Some(labels)
}

#[pyfunction]
pub fn fork(
    keys: Vec<Position>,
    half: u32,
    square: u8,
    targets: u64,
    seconds: f64,
) -> PyResult<Option<i32>> {
    let Some((mut search, b)) = Search::new(keys, half, Some(seconds), None) else {
        return Ok(None);
    };
    let Some(&src) = Square::ALL.get(square as usize) else {
        return Ok(None);
    };
    fork_score(&mut search, &b, src, targets).map(Some)
}
fn fork_score(search: &mut Search, b: &Board, src: Square, targets: u64) -> PyResult<i32> {
    let mut worst = None;

    for (_, reply) in legal(&b) {
        search.poll()?;
        let next = after(&b, reply);
        if !next.colors(next.side_to_move()).has(src)
            || !next.generate_moves(|_| true)
            || crate::board::insufficient(&next)
        {
            return Ok(0);
        }
        let remaining = BitBoard(targets) & !reply.from.bitboard();
        let best = legal(&next)
            .map(|(_, m)| m)
            .filter(|m| m.from == src && remaining.has(m.to) && gain(&next, *m) > 0)
            .map(|m| see(&next, m))
            .max()
            .unwrap_or(0);
        let net = best - gain(&b, reply);
        if net <= 0 {
            return Ok(0);
        }
        worst = Some(net.min(worst.unwrap_or(net)));
    }
    Ok(worst.unwrap_or(0))
}

type Attack = (usize, Vec<&'static str>, i32, u8);

/// Analyze the full ranked list against a single immutable pre-move snapshot.
/// A timeout returns only completed candidates, in policy order.
#[pyfunction]
pub fn scan_attacks(
    py: Python<'_>,
    key: Position,
    ranked: Vec<Uci>,
    seconds: f64,
) -> PyResult<Option<Vec<Attack>>> {
    let Some((mut search, b)) = Search::new(vec![key], 0, Some(seconds), None) else {
        return Ok(None);
    };
    let Some((ring, targets)) = crate::evaluation::snapshot(key) else {
        return Ok(None);
    };
    let previous = targets.into_iter().collect::<HashMap<_, _>>();
    let enemy = !b.side_to_move();
    let king = b.king(enemy);
    let zone = get_king_moves(king);
    py.allow_threads(move || {
        let mut result = Vec::new();
        for (i, u) in ranked.into_iter().enumerate() {
            if search.start.elapsed().as_secs_f64() >= seconds {
                break;
            }
            let Some(m) = convert(&b, u).filter(|m| b.is_legal(*m)) else {
                return Ok(None);
            };
            let child = after(&b, m);
            let dst = Square::ALL[u.1 as usize];
            let captured = b.piece_on(dst).map(|p| p as u8 + 1);
            let Some(mut tags) = labels(&child, u.0, u.1, ring, &previous, captured) else {
                return Ok(None);
            };
            let mut weight = if tags.contains(&"king_sacrifice") {
                4
            } else if tags.is_empty() {
                0
            } else {
                3
            };
            let occ = child.occupied();
            let attacks = match child.piece_on(dst) {
                Some(Piece::Pawn) => get_pawn_attacks(dst, !enemy),
                Some(Piece::Knight) => get_knight_moves(dst),
                Some(Piece::Bishop) => get_bishop_moves(dst, occ),
                Some(Piece::Rook) => get_rook_moves(dst, occ),
                Some(Piece::Queen) => get_rook_moves(dst, occ) | get_bishop_moves(dst, occ),
                Some(Piece::King) => get_king_moves(dst),
                None => return Ok(None),
            };
            let targets = attacks & child.colors(enemy) & !child.pieces(Piece::Pawn);
            let mut net = 0;
            if targets.len() >= 2 {
                match fork_score(&mut search, &child, dst, targets.0) {
                    Ok(value) => net = value,
                    Err(_) => break,
                }
            }
            if net > 0 {
                weight = 6;
            } else if !child.checkers().is_empty() {
                let mut count = 0;
                child.generate_moves(|moves| {
                    count += moves.len();
                    count > 2
                });
                if count <= 2
                    && attacks.has(king)
                    && !(attackers(&child, enemy, dst)).is_empty()
                    && (child.pieces(Piece::Queen) | child.pieces(Piece::Rook)).has(dst)
                {
                    tags.push("king_sacrifice");
                    weight = 5;
                } else {
                    weight = if count <= 2 { 4 } else { weight.max(2) };
                }
            } else if !(attacks & zone).is_empty() {
                if let Some(null) = child.null_move() {
                    if legal(&null).any(|(_, reply)| {
                        let end = after(&null, reply);
                        !end.checkers().is_empty() && !end.generate_moves(|_| true)
                    }) {
                        weight = 5;
                    }
                }
            }
            if weight > 0 {
                result.push((i, tags, net, weight));
            }
        }
        Ok(Some(result))
    })
}

// Keep MCTS visit order in the result. Mandatory tactical ideas may enlarge
// the review beyond the cap, even when absent from the neural shortlist.
#[pyfunction]
#[pyo3(signature=(key,ranked,captures,threats,attacks,width))]
pub fn review_pool(
    key: Position,
    ranked: Vec<Uci>,
    mut captures: Vec<(Uci, i32)>,
    threats: u64,
    mut attacks: Vec<(Uci, u8)>,
    width: usize,
) -> Vec<Uci> {
    if ranked.is_empty() {
        return Vec::new();
    }
    let mut selected = Vec::new();
    let mut add = |m| {
        if !selected.contains(&m) {
            selected.push(m);
        }
    };
    add(ranked[0]);
    captures.sort_by_key(|r| std::cmp::Reverse(r.1));
    for (m, _) in captures {
        add(m);
    }
    for &(m, v) in &attacks {
        if v >= 5 {
            add(m);
        }
    }
    let passers = crate::evaluation::passer_targets(key);
    for &m in &ranked {
        if m.0 < 64
            && m.1 < 64
            && m.2.is_none()
            && key.0 & (1u64 << m.0) != 0
            && passers & (1u64 << m.1) != 0
        {
            add(m);
        }
    }
    let mandatory = selected.len();
    let limit = width.max(mandatory);
    attacks.sort_by_key(|r| std::cmp::Reverse(r.1));
    let rescue = ranked
        .iter()
        .filter(|m| m.2.is_some() || (m.0 < 64 && threats & (1u64 << m.0) != 0))
        .take(2);
    for &m in ranked
        .iter()
        .take((width / 2).clamp(2, 5))
        .chain(rescue)
        .chain(attacks.iter().take(2).map(|p| &p.0))
        .chain(&ranked)
    {
        if selected.len() >= limit {
            break;
        }
        if !selected.contains(&m) {
            selected.push(m);
        }
    }
    let mut output = Vec::new();
    for &m in ranked.iter().chain(&selected[..mandatory]) {
        if selected.contains(&m) && !output.contains(&m) {
            output.push(m);
        }
    }
    output
}
