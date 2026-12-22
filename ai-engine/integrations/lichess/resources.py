"""Per-move resource limits. Torch threads and the Rust leaf pool stay process-wide."""
from dataclasses import dataclass

import chess


@dataclass(frozen=True)
class Allocation:
    priority: int
    simulations: int
    tree_workers: int


def allocate(board, speed, clock_ms, simulations, workers, active, searching):
    # A clock emergency outranks a tactical position. Correspondence can wait.
    critical = board.is_check() or bool(board.peek().promotion if board.move_stack else False)
    if not critical and board.move_stack:
        last = board.peek()
        critical = board.is_attacked_by(board.turn, last.to_square) and (
            board.piece_type_at(last.to_square) in (chess.ROOK, chess.QUEEN)
            or board.halfmove_clock == 0 and board.piece_type_at(last.to_square) != chess.PAWN)
    if speed == 'correspondence':
        priority = 0
    elif clock_ms is not None and clock_ms <= 15000:
        priority = 4
    elif critical:
        priority = 3
    elif speed == 'bullet' or (clock_ms is not None and clock_ms <= 45000):
        priority = 2
    else:
        priority = 1
    # The first game can continue at full speed when other clocks aren't running.
    # Split the bounded per-tree worker budget up front because a running Rust
    # search cannot change its number of workers halfway through a batch.
    workers = max(1, workers // max(1, active))
    if searching > 1:
        share = (0.50, 1., 1.15, 1.5, 1.25)[priority] / searching
        simulations = max(1, min(simulations, round(simulations * share)))
    return Allocation(priority, simulations, workers)
