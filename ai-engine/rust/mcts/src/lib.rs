mod alpha;
mod alpha_table;
mod arena;
mod board;
mod clock;
mod control;
#[cfg(all(target_os = "macos", feature = "buffer"))]
mod coreml;
mod driver;
mod evaluation;
mod features;
mod guards;
mod paths;
mod policy;
mod review;
mod rollouts;
mod root;
#[cfg(feature = "syzygy")]
mod syzygy;
mod table;
mod tactics;
mod tree;
mod workers;
// Standard chess move generation for MCTS leaves. Keep python-chess ordering
// because PUCT tie breaks and seeded self-play noise depend on it.
use cozy_chess::{BitBoard, Board, BoardBuilder, Color, File, Piece, Square};
use pyo3::prelude::*;
use pyo3::types::PyList;

type Position = (
    u64,
    u64,
    u64,
    u64,
    u64,
    u64,
    u64,
    u64,
    bool,
    u64,
    Option<usize>,
);

fn build((p, n, b, r, q, k, white, black, turn, rights, ep): Position) -> Option<Board> {
    let mut builder = BoardBuilder::empty();
    let mut occupied = 0;
    for (piece, bits) in Piece::ALL.into_iter().zip([p, n, b, r, q, k]) {
        if occupied & bits != 0 {
            return None;
        }
        occupied |= bits;
        for sq in BitBoard(bits) {
            let color = if BitBoard(white).has(sq) {
                Color::White
            } else {
                Color::Black
            };
            *builder.square_mut(sq) = Some((piece, color));
        }
    }
    if white & black != 0 || occupied != (white | black) || rights & !0x8100000000000081 != 0 {
        return None;
    }
    builder.side_to_move = if turn { Color::White } else { Color::Black };
    for (color, offset) in [(Color::White, 0), (Color::Black, 56)] {
        let flags = builder.castle_rights_mut(color);
        if rights & (1u64 << offset) != 0 {
            flags.long = Some(File::A);
        }
        if rights & (128u64 << offset) != 0 {
            flags.short = Some(File::H);
        }
        if rights & (129u64 << offset) != 0 && k & (16u64 << offset) == 0 {
            return None;
        }
    }
    if let Some(index) = ep {
        if index / 8 != if turn { 5 } else { 2 } {
            return None;
        }
        builder.en_passant = Some(Square::ALL[index]);
    }
    builder.build().ok()
}

fn generate(board: &Board, ep: Option<usize>) -> Vec<(u8, u8, Option<u8>)> {
    let mut moves = Vec::with_capacity(48);
    let us = board.colors(board.side_to_move());
    let in_check = !board.checkers().is_empty();
    board.generate_moves(|group| {
        for mv in group {
            let from = mv.from as u8;
            let mut to = mv.to as u8;
            let category = match group.piece {
                Piece::King if us.has(mv.to) => {
                    to = if to > from { from + 2 } else { from - 2 };
                    2
                }
                Piece::King if in_check => 0,
                Piece::Pawn if ep == Some(to as usize) => 6,
                Piece::Pawn if from % 8 != to % 8 => 3,
                Piece::Pawn if from.abs_diff(to) == 8 => 4,
                Piece::Pawn => 5,
                _ => 1,
            };
            let promotion = mv.promotion.map(|piece| piece as u8 + 1);
            moves.push((
                (category, 63 - from, 63 - to, 5 - promotion.unwrap_or(0)),
                (from, to, promotion),
            ));
        }
        false
    });
    moves.sort_unstable_by_key(|m| m.0);
    moves.into_iter().map(|m| m.1).collect()
}

#[pyfunction]
fn legal_batch<'py>(
    py: Python<'py>,
    positions: Vec<Position>,
    move_type: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let result = PyList::empty(py);
    for position in positions {
        if let Some(board) = build(position) {
            let row = PyList::empty(py);
            for (from, to, promotion) in generate(&board, position.10) {
                row.append(move_type.call1((from, to, promotion))?)?;
            }
            result.append(row)?;
        } else {
            result.append(py.None())?;
        }
    }
    Ok(result)
}

/// Fast leaf termination. Repetition and move clocks stay with the caller.
#[pyfunction]
fn has_moves(position: Position) -> Option<bool> {
    build(position).map(|board| board.generate_moves(|_| true))
}

#[pymodule]
fn mcts_rust(m: &Bound<'_, PyModule>) -> PyResult<()> {
    #[cfg(all(target_os = "macos", feature = "buffer"))]
    m.add_class::<coreml::CoreML>()?;
    #[cfg(all(target_os = "macos", feature = "buffer"))]
    m.add_class::<coreml::ReviewNet>()?;
    m.add_function(wrap_pyfunction!(tactics::defense::review_replies, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::defense::review_leaf, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::defense::review_exposure, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::finish::verify_conversion, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::finish::screen_checks, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::rescue_moves, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::finish::review_mate, m)?)?;
    m.add_function(wrap_pyfunction!(driver::search_move, m)?)?;
    m.add_function(wrap_pyfunction!(root::advance_root, m)?)?;
    m.add_function(wrap_pyfunction!(root::acquire_root, m)?)?;
    m.add_function(wrap_pyfunction!(root::root_order, m)?)?;
    m.add_function(wrap_pyfunction!(root::visit_policy, m)?)?;
    m.add_function(wrap_pyfunction!(review::review_iterations, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::review_score, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::forcing_moves, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::horizon, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::review_width, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::passer_targets, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::positional, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::material, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::evaluate, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::pressure, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::winning_captures, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::safe_exits, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::pawn_attacks, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::trapped, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::inactivity, m)?)?;
    m.add_function(wrap_pyfunction!(evaluation::trap_threats, m)?)?;
    m.add("BUFFER", cfg!(feature = "buffer"))?;
    m.add_function(wrap_pyfunction!(features::encode_delta, m)?)?;
    m.add_function(wrap_pyfunction!(features::encode_batch, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::exchange, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::order_moves, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::quiescence, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::mate_iteration, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::finish::checking_line, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::finish::prove_attack, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::conflict::conflict_vote, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::conflict::conflict_scores, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::finish::tactical_choice, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::finish::queen_choice, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::motifs, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::fork, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::review_pool, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::defense::counterplay, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::defense::pawn_options, m)?)?;
    m.add_function(wrap_pyfunction!(tactics::scan_attacks, m)?)?;
    #[cfg(feature = "syzygy")]
    m.add_class::<syzygy::Syzygy>()?;
    m.add_function(wrap_pyfunction!(clock::search_plan, m)?)?;
    m.add_function(wrap_pyfunction!(clock::clock_limits, m)?)?;
    m.add_function(wrap_pyfunction!(clock::opening_budget, m)?)?;
    m.add_function(wrap_pyfunction!(clock::middle_push, m)?)?;
    m.add_function(wrap_pyfunction!(clock::mate_plan, m)?)?;
    m.add_function(wrap_pyfunction!(clock::mcts_limits, m)?)?;
    m.add_function(wrap_pyfunction!(clock::model_widths, m)?)?;
    m.add_function(wrap_pyfunction!(clock::reply_width, m)?)?;
    m.add_class::<guards::Guard>()?;
    m.add_function(wrap_pyfunction!(guards::move_guard, m)?)?;
    m.add_function(wrap_pyfunction!(guards::safe_replies, m)?)?;
    m.add_function(wrap_pyfunction!(guards::exposed_queen, m)?)?;
    m.add_class::<alpha_table::AlphaTable>()?;
    m.add_function(wrap_pyfunction!(alpha::alpha_beta, m)?)?;
    m.add_class::<policy::Policy>()?;
    m.add_class::<policy::Packed>()?;
    m.add_class::<workers::LeafPool>()?;
    m.add_class::<workers::LeafBatch>()?;
    m.add_class::<table::Predictions>()?;
    m.add_class::<arena::ArenaNode>()?;
    m.add_class::<tree::Node>()?;
    m.add_class::<rollouts::Rollouts>()?;
    m.add_class::<control::InferenceTuner>()?;
    m.add_function(wrap_pyfunction!(rollouts::simulate, m)?)?;
    m.add_function(wrap_pyfunction!(legal_batch, m)?)?;
    m.add_function(wrap_pyfunction!(has_moves, m)?)?;
    Ok(())
}
