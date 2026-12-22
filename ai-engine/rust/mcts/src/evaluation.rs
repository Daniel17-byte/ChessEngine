//! Standard-chess positional and tactical evaluation shared by policy and MCTS.
use crate::{
    build,
    policy::RawMove,
    tactics::{after, attackers, legal, see},
    Position,
};
use cozy_chess::{get_king_moves, get_pawn_attacks, BitBoard, Board, Color, Piece, Square};
use pyo3::prelude::*;

fn adjacent(x: u64) -> u64 {
    (x & !0x0101010101010101) >> 1 | (x & !0x8080808080808080) << 1
}
fn forward(x: u64, white: bool) -> u64 {
    if white {
        x << 8
    } else {
        x >> 8
    }
}
fn span(mut x: u64, white: bool) -> u64 {
    let mut result = 0;
    for _ in 0..7 {
        x = forward(x, white);
        result |= x;
    }
    result
}
fn activity(k: Position, white: bool) -> i32 {
    let side = if white { k.6 } else { k.7 };
    let ours = k.0 & side;
    let theirs = k.0 & if white { k.7 } else { k.6 };
    let challenge = span(adjacent(theirs), !white);
    let mut passed = ours & !(challenge | span(theirs, !white));
    let files = |x| x | span(x, true) | span(x, false);
    let isolated = ours & !adjacent(files(ours));
    let mut score =
        -9 * (isolated.count_ones() as i32) - 11 * (ours & span(ours, white)).count_ones() as i32;
    while passed != 0 {
        let rank = passed.trailing_zeros() as usize / 8;
        score += [0, 3, 5, 9, 17, 30, 48, 0][if white { rank } else { 7 - rank }];
        passed &= passed - 1;
    }
    let rooks = k.3 & side & !files(ours);
    let knights = k.1 & side & if white { 0xffff << 32 } else { 0xffff << 16 };
    score += 8 * (rooks.count_ones() + (rooks & !files(theirs)).count_ones()) as i32;
    score + 20 * (knights & forward(adjacent(ours), white) & !challenge).count_ones() as i32
}
#[pyfunction]
pub fn positional(key: Position) -> f64 {
    ((activity(key, true) - activity(key, false)) as f64 * 0.00055).clamp(-0.055, 0.055)
}
#[pyfunction]
pub fn material(key: Position, white: bool, centipawns: bool) -> i32 {
    let weights = if centipawns {
        [100, 320, 330, 500, 900]
    } else {
        [1, 3, 3, 5, 9]
    };
    let v: i32 = [key.0, key.1, key.2, key.3, key.4]
        .into_iter()
        .zip(weights)
        .map(|(mask, value)| {
            value * ((mask & key.6).count_ones() as i32 - (mask & key.7).count_ones() as i32)
        })
        .sum();
    if white {
        v
    } else {
        -v
    }
}
#[pyfunction]
pub fn evaluate(key: Position, white: bool) -> Option<f64> {
    let b = build(key)?;
    let check = !b.checkers().is_empty();
    if check && !b.generate_moves(|_| true) {
        return Some(if white == key.8 {
            f64::NEG_INFINITY
        } else {
            f64::INFINITY
        });
    }
    let mut score = 0.;
    let center = 0x1818000000u64;
    for (bits, value) in [key.0, key.1, key.2, key.3, key.4]
        .into_iter()
        .zip([1., 3.2, 3.3, 5., 9.])
    {
        let w = bits & key.6;
        let d = bits & key.7;
        score += value * w.count_ones() as f64;
        score -= value * d.count_ones() as f64;
        score += 0.1 * (w & center).count_ones() as f64;
        score -= 0.1 * (d & center).count_ones() as f64;
    }
    if check {
        score += if white != key.8 { 0.5 } else { -0.5 };
    }
    Some(if white { score } else { -score })
}
pub fn danger(b: &Board, c: Color) -> usize {
    let king = b.king(c);
    let mut hits = 0;
    let mut all = BitBoard::EMPTY;
    for sq in get_king_moves(king) | king.bitboard() {
        let a = attackers(b, !c, sq);
        hits += usize::from(!a.is_empty());
        all |= a;
    }
    hits + (all & !(b.pieces(Piece::Pawn) | b.pieces(Piece::King))).len() as usize
}
#[pyfunction]
pub fn pressure(key: Position, white: bool) -> Option<usize> {
    Some(danger(
        &build(key)?,
        if white { Color::White } else { Color::Black },
    ))
}
#[pyfunction]
pub fn snapshot(key: Position) -> Option<(u64, std::collections::BTreeMap<u8, (u64, u64)>)> {
    let b = build(key)?;
    let side = b.side_to_move();
    let mut ring = 0;
    for sq in get_king_moves(b.king(!side)) {
        ring |= attackers(&b, side, sq).0;
    }
    let targets = b.colors(!side) & !b.pieces(Piece::Pawn);
    Some((
        ring & !key.5,
        targets
            .into_iter()
            .map(|sq| {
                (
                    sq as u8,
                    (attackers(&b, side, sq).0, attackers(&b, !side, sq).0),
                )
            })
            .collect(),
    ))
}
pub(crate) fn capture(b: &Board, m: cozy_chess::Move) -> bool {
    b.colors(!b.side_to_move()).has(m.to)
        || (b.pieces(Piece::Pawn).has(m.from) && m.from.file() != m.to.file())
}
#[pyfunction]
pub fn winning_captures(py: Python<'_>, key: Position) -> Option<Vec<(RawMove, i32)>> {
    let b = build(key)?;
    Some(py.allow_threads(|| {
        legal(&b)
            .filter(|(_, m)| capture(&b, *m))
            .filter_map(|(u, m)| {
                let v = see(&b, m);
                (v > 0).then_some((u, v))
            })
            .collect()
    }))
}
fn exits(b: &Board, s: Square) -> impl Iterator<Item = RawMove> + '_ {
    legal(b)
        .filter(move |(_, m)| m.from == s && see(b, *m) >= 0)
        .map(|(u, _)| u)
}
#[pyfunction]
pub fn safe_exits(key: Position, square: usize) -> Option<Vec<RawMove>> {
    let b = build(key)?;
    let sq = *Square::ALL.get(square)?;
    Some(exits(&b, sq).collect())
}
pub(crate) fn pushes(b: &Board) -> Vec<RawMove> {
    let side = b.side_to_move();
    let targets = b.colors(!side) & !(b.pieces(Piece::Pawn) | b.pieces(Piece::King));
    if targets.is_empty() {
        return vec![];
    }
    legal(b)
        .filter(|(_, m)| {
            b.pieces(Piece::Pawn).has(m.from)
                && m.promotion.is_none()
                && !capture(b, *m)
                && !(get_pawn_attacks(m.to, side) & targets).is_empty()
        })
        .map(|(u, _)| u)
        .collect()
}
#[pyfunction]
pub fn pawn_attacks(key: Position) -> Option<Vec<RawMove>> {
    Some(pushes(&build(key)?))
}
pub(crate) fn stranded(b: &Board) -> Vec<u8> {
    if !b.checkers().is_empty() {
        return vec![];
    }
    let side = b.side_to_move();
    let targets = b.colors(side) & !(b.pieces(Piece::Pawn) | b.pieces(Piece::King));
    let pawns = b.pieces(Piece::Pawn) & b.colors(!side);
    let mut result = vec![];
    for s in targets {
        let threats = get_pawn_attacks(s, side) & pawns;
        if threats.is_empty() || exits(b, s).next().is_some() {
            continue;
        }
        if !legal(b).any(|(_, m)| threats.has(m.to) && see(b, m) >= 0) {
            result.push(s as u8);
        }
    }
    result
}
#[pyfunction]
pub fn trapped(key: Position) -> Option<Vec<u8>> {
    Some(stranded(&build(key)?))
}
#[pyfunction]
pub fn inactivity(key: Position) -> Option<f64> {
    Some(edge_penalty(&build(key)?))
}
fn edge_penalty(b: &Board) -> f64 {
    let edge = BitBoard(0x8181818181818181);
    let pieces =
        (b.pieces(Piece::Knight) | b.pieces(Piece::Bishop)) & b.colors(b.side_to_move()) & edge;
    if b.checkers().is_empty() && pieces.into_iter().any(|sq| exits(b, sq).next().is_none()) {
        0.025
    } else {
        0.
    }
}
#[pyfunction]
pub fn trap_threats(py: Python<'_>, key: Position) -> Option<Vec<(RawMove, u8)>> {
    let b = build(key)?;
    if !b.checkers().is_empty() {
        return Some(vec![]);
    }
    let work = b.null_move()?;
    py.allow_threads(|| {
        let mut threats = vec![];
        for push in pushes(&work) {
            let mv = crate::tactics::convert(&work, push)?;
            let child = after(&work, mv);
            let attacked = get_pawn_attacks(mv.to, work.side_to_move());
            for sq in stranded(&child) {
                if attacked.has(Square::ALL[sq as usize]) {
                    threats.push((push, sq));
                }
            }
        }
        Some(threats)
    })
}

#[pyfunction]
pub fn horizon(key: Position) -> Option<bool> {
    let b = build(key)?;
    let near = if key.8 {
        key.6 & (255 << 48)
    } else {
        key.7 & (255 << 8)
    };
    let forcing = !b.checkers().is_empty()
        || near & key.0 != 0
        || legal(&b).any(|(_, m)| capture(&b, m) && see(&b, m) >= 150);
    Some(forcing)
}

// Preserve Python's policy order at the caller. Only compute membership here.
#[pyfunction]
pub fn forcing_moves(key: Position, reply: bool) -> Option<Vec<RawMove>> {
    let b = build(key)?;
    let threats = if reply { pushes(&b) } else { vec![] };
    let threshold = if reply { 100 } else { 300 };
    Some(
        legal(&b)
            .filter(|(u, m)| {
                (reply && (m.promotion.is_some() || threats.contains(u)))
                    || !after(&b, *m).checkers().is_empty()
                    || (capture(&b, *m) && see(&b, *m) >= threshold)
            })
            .map(|(u, _)| u)
            .collect(),
    )
}

#[pyfunction]
pub fn review_score(
    key: Position,
    white: bool,
    value: f64,
    tactical: i32,
    initial: i32,
) -> Option<f64> {
    let sign = if key.8 == white { 1. } else { -1. };
    if tactical.unsigned_abs() >= 29000 {
        return Some(sign * 9. * tactical.signum() as f64);
    }
    let b = build(key)?;
    let cp = material(key, key.8, true) as f64;
    let swing = ((tactical as f64 - cp) * 0.00065).clamp(-0.35, 0.35);
    let attacks = danger(&b, if white { Color::White } else { Color::Black });
    let risk = (0.015 * attacks.saturating_sub(2) as f64).min(0.09);
    let mobility = if stranded(&b).is_empty() {
        edge_penalty(&b)
    } else {
        0.24
    };
    let structure = if white {
        positional(key)
    } else {
        -positional(key)
    };
    let settled = ((sign * cp - initial as f64) * 0.0002).clamp(-0.10, 0.10);
    Some(sign * (value + swing - mobility) - risk + structure + settled)
}

#[pyfunction]
pub fn review_width(
    key: Position,
    move_number: u32,
    sacrifice: bool,
    post_book: bool,
    clock_ms: Option<f64>,
) -> Option<(usize, &'static str)> {
    if let Some(time) = clock_ms.filter(|&t| t < 15000.) {
        return Some((if time < 5000. { 4 } else { 6 }, "time_pressure"));
    }
    if sacrifice {
        return Some((18, "sacrifice"));
    }
    let b = build(key)?;
    let side = b.side_to_move();
    Some(if !b.checkers().is_empty() || danger(&b, side) >= 3 {
        (16, "king_defense")
    } else if danger(&b, !side) >= 3 {
        (16, "king_attack")
    } else if b.occupied().len() <= 10 {
        (6, "endgame")
    } else if post_book {
        (16, "post_book")
    } else if move_number >= 12 && ((key.6 | key.7) & !(key.0 | key.5)).count_ones() >= 5 {
        (12, "middlegame")
    } else {
        (8, "quiet")
    })
}

// Destination mask for advanced passed pawns, computed once per shortlist.
#[pyfunction]
pub fn passer_targets(key: Position) -> u64 {
    let enemies = key.0 & if key.8 { key.7 } else { key.6 };
    let ranks = if key.8 { 0xffff0000000000 } else { 0xffff00 };
    ranks & !span(enemies | adjacent(enemies), !key.8)
}

#[pyfunction]
pub fn rescue_moves(
    py: Python<'_>,
    key: Position,
    threats: Vec<(RawMove, usize)>,
) -> Option<Vec<RawMove>> {
    let b = build(key)?;
    let side = b.side_to_move();
    py.allow_threads(move || {
        let mut rescues = Vec::new();
        for (push, index) in threats {
            let sq = *Square::ALL.get(index)?;
            for (u, m) in legal(&b) {
                if m.from != sq && !attackers(&b, side, m.from).has(sq) {
                    continue;
                }
                if see(&b, m) < 0 {
                    continue;
                }
                let child = after(&b, m);
                let reply = crate::tactics::convert(&child, push)?;
                if m.from == sq
                    || !child.is_legal(reply)
                    || exits(&after(&child, reply), sq).next().is_some()
                {
                    rescues.push(u);
                }
            }
        }
        Some(rescues)
    })
}
