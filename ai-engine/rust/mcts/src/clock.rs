//! Clock policies use relative durations. The caller owns the monotonic clock.
use crate::{
    build,
    evaluation::{danger, material, trap_threats},
    tactics::attackers,
    Position,
};
use cozy_chess::{Board, Piece};
use pyo3::prelude::*;

type Clocks = (Option<f64>, Option<f64>, f64, f64);
type Plan = (Option<f64>, i64, i64);
type Limits = (Option<f64>, Option<f64>, i64, i64);

#[pyfunction]
pub fn search_plan(clocks: Clocks, depth: i64, sims: i64, previous: i64) -> Plan {
    let (own, other, increment, opp_increment) = clocks;
    let Some(ms) = own else {
        return (None, depth, sims);
    };
    let usable = (ms - 500.).max(0.) / 1000.;
    let inc = increment / 1000.;
    let base = (usable / 5.).min(usable / 35. + 0.75 * inc);
    let normal = (Some(base), depth, sims);
    let Some(rival) = other.filter(|_| usable >= 30.) else {
        return normal;
    };
    let rival = rival / 1000.;
    let rival_inc = opp_increment / 1000.;
    let lead = usable - rival;
    let ratio = (usable + 10. * inc) / (rival + 10. * rival_inc).max(1.);
    // Separate entry/exit thresholds prevent oscillations between tiers.
    let (factor, extra) = if lead >= 60. && ratio >= 3. {
        (2., 4)
    } else if (lead >= 55. && ratio >= 1.45) || (previous >= 3 && lead >= 40. && ratio >= 1.30) {
        (1.8, 3)
    } else if (lead >= 20_f64.max(3. * rival_inc) && ratio >= 1.20)
        || (previous >= 2 && lead >= 10. && ratio >= 1.08)
    {
        (1.5, 2)
    } else {
        return normal;
    };
    let budget = (usable / 5.)
        .min(base * factor)
        .min(base + 6.)
        .min(base + lead / 8.);
    (
        Some(budget),
        depth.saturating_add(extra),
        (sims as f64 * factor) as i64,
    )
}

fn multiple(b: &Board) -> bool {
    let mut count = 0;
    b.generate_moves(|moves| {
        count += moves.len();
        count > 1
    })
}

#[pyfunction]
pub fn clock_limits(
    clocks: Clocks,
    depth: i64,
    sims: i64,
    previous: i64,
    mcts: bool,
    key: Option<Position>,
) -> Option<Limits> {
    let (base, target, cap) = search_plan(clocks, depth, sims, previous);
    let (Some(base), Some(own)) = (base, clocks.0) else {
        return Some((None, base, target, cap));
    };
    let remaining = own / 1000.;
    let reserve = (remaining - 0.5) / 5.;
    if clocks.2 == 2000. && base >= 0.35 {
        let lead = clocks.1.map_or(0., |r| (remaining - r / 1000.).max(0.));
        let ceiling = 5.
            + 0.1 * lead.min(40.)
            + 0.15 * (lead - 40.).clamp(0., 20.)
            + 0.1 * (lead - 60.).clamp(0., 30.);
        let mut maximum = ceiling
            .min(1.3 + 0.16 * (remaining - 30.).max(0.))
            .min(reserve);
        if remaining <= 30. {
            maximum = maximum.min(remaining / 10.);
        }
        if mcts || depth <= 1 {
            let mut target = if mcts { target } else { depth };
            let mut cap = cap;
            if let Some(key) = key.filter(|_| {
                mcts && clocks.1.is_some_and(|r| r != 0.)
                    && lead > 20.
                    && remaining >= 60.
                    && depth > 1
            }) {
                let b = build(key)?;
                let us = b.side_to_move();
                if multiple(&b)
                    && (b.occupied().len() <= 14
                        || !b.checkers().is_empty()
                        || danger(&b, us) >= 3
                        || danger(&b, !us) >= 3)
                {
                    let extra = 3_f64.min((lead - 20.) * 0.2);
                    maximum =
                        maximum.max((maximum + extra).min(remaining - 45.).min(reserve).min(15.));
                    target = target.max(depth.saturating_add(if lead >= 30. { 3 } else { 2 }));
                    cap = cap.max((sims as f64 * (1.5 + extra / 6.)) as i64);
                }
            }
            return Some((None, Some(maximum), target, cap));
        }
        let extra = [20., 30., 40., 50., 60., 90.]
            .into_iter()
            .filter(|&t| lead >= t)
            .count() as i64;
        let target = if remaining > 30. {
            depth + extra.min((11 - depth).max(0))
        } else {
            depth
        };
        return Some((Some(0.8 * maximum), Some(maximum), target, cap));
    }
    if mcts || depth <= 1 || base < 0.35 {
        return Some((
            None,
            Some(base),
            if depth == 1 && !mcts { depth } else { target },
            cap,
        ));
    }
    Some((
        Some(base),
        Some(reserve.min(base * 1.35).min(base + 3.)),
        target,
        cap,
    ))
}

#[pyfunction]
pub fn opening_budget(clocks: Clocks, budget: Option<f64>) -> Option<f64> {
    let own = clocks.0? / 1000.;
    let rival = clocks.1? / 1000.;
    if clocks.2 != 2000. || own <= 90. || rival <= 0. {
        return None;
    }
    let limit = 18_f64
        .min(own - 90.)
        .min(18. - (rival - own).max(0.) * 0.15);
    (limit > budget?).then_some(limit)
}

#[pyfunction]
pub fn middle_push(
    py: Python<'_>,
    key: Position,
    turn: i64,
    clocks: Clocks,
    used: u8,
    budget: f64,
) -> Option<(u8, f64)> {
    let own = clocks.0? / 1000.;
    let rival = clocks.1? / 1000.;
    if !(16..=40).contains(&turn)
        || clocks.2 != 2000.
        || own < 90.
        || rival <= 0.
        || own < rival
        || key.4 == 0
        || (key.6 | key.7).count_ones() < 12
    {
        return None;
    }
    let phase = if turn <= 27 {
        1
    } else if turn <= 31 {
        2
    } else {
        3
    };
    if used & (1 << phase) != 0 {
        return None;
    }
    let b = build(key)?;
    if !multiple(&b) {
        return None;
    }
    let us = b.side_to_move();
    let risk = danger(&b, us);
    let heavy = (b.pieces(Piece::Queen) | b.pieces(Piece::Rook)) & b.colors(us);
    let critical = !b.checkers().is_empty()
        || risk >= 3
        || (risk >= 2 && danger(&b, !us) >= 2)
        || ((phase == 1 || risk >= 2)
            && heavy
                .into_iter()
                .any(|sq| !attackers(&b, !us, sq).is_empty()))
        || matches!(turn, 27 | 31 | 40)
        || !trap_threats(py, key)?.is_empty();
    critical.then_some((
        phase,
        budget.max(24_f64.min(own - 75.).min(10. + 0.4 * (own - rival))),
    ))
}

#[pyfunction]
pub fn mate_plan(key: Position, depth: i64, seconds: f64) -> (i64, f64) {
    let pieces = (key.6 | key.7).count_ones();
    if depth <= 1 || seconds < 0.5 || pieces > 20 {
        return (depth, 0.25);
    }
    let target = match pieces {
        0..=5 => 17,
        6..=7 => 15,
        8..=10 => 11,
        11..=14 => 9,
        _ => 7,
    };
    let heavy = (key.3 | key.4) & if key.8 { key.6 } else { key.7 };
    let converting = pieces <= 14 && heavy != 0 && material(key, key.8, true) >= 200;
    (
        depth.max(target),
        if converting && seconds >= 3. {
            0.5
        } else {
            0.25
        },
    )
}

#[pyfunction]
pub fn mcts_limits(
    key: Position,
    turn: i64,
    deadline: f64,
    remaining: f64,
    review: bool,
    post_book: bool,
    full: bool,
) -> Option<(f64, Option<f64>)> {
    let stop = deadline - 0.1_f64.min(remaining * 0.1);
    if !review || remaining < 1.5 {
        return Some((stop, None));
    }
    let b = build(key)?;
    let us = b.side_to_move();
    let wide = post_book
        || !b.checkers().is_empty()
        || danger(&b, us) >= 3
        || danger(&b, !us) >= 3
        || (turn >= 12 && b.occupied().len() > 10);
    let share = if wide {
        0.16
    } else if full {
        0.10
    } else {
        0.08
    };
    Some((
        stop - (remaining * share).min(if full { 3. } else { 0.65 }),
        Some(stop),
    ))
}

#[pyfunction]
pub fn model_widths(seconds: f64, base: i32) -> (i64, i64) {
    let n = i64::from(base);
    if seconds >= 8. {
        (n + 4, n + 1)
    } else if seconds >= 3. {
        (n + 2, n + 1)
    } else if seconds >= 1. {
        (n + 1, n)
    } else {
        (n, n)
    }
}

#[pyfunction]
pub fn reply_width(
    strong: bool,
    style: &str,
    danger: bool,
    tactical: bool,
    seconds: f64,
    clock_ms: Option<f64>,
) -> usize {
    if seconds < 0.08 || clock_ms.is_some_and(|c| c < 5000.) {
        return 3;
    }
    if seconds < 0.18 || clock_ms.is_some_and(|c| c < 15000.) {
        return 5;
    }
    let width = if danger || tactical { 8 } else { 5 };
    let extra = match style {
        "unpredictable" => 3,
        "tactical" => 2,
        _ => 0,
    };
    (width + usize::from(strong) + extra).min(if seconds >= 0.45 { 12 } else { 8 })
}
