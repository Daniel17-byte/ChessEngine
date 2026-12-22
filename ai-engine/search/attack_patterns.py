"""Generate attacking ideas. Geometry orders candidates, only full proofs force play."""
import time

import chess

from fastgame.tactics import VALUES
from search.mate_search import forcing_mate
from search import tactical_kernels as kernels


def king_attackers(board, enemy):
    zone = chess.BB_KING_ATTACKS[board.king(enemy)]
    mask = 0
    for square in chess.scan_forward(zone):
        mask |= board.attackers_mask(not enemy, square)
    return mask & ~board.kings


def snapshot(board):
    result = kernels.evaluation(board, 'snapshot')
    if result is not None:
        return result
    side = board.turn
    enemy = not side
    targets = board.occupied_co[enemy] & ~board.pawns
    return (king_attackers(board, enemy),
            {sq: (board.attackers_mask(side, sq), board.attackers_mask(enemy, sq))
             for sq in chess.scan_forward(targets)})


def patterns(board, move, before, captured):
    """Called after push. Keep only threats newly introduced by this move."""
    if kernels.standard(board) and hasattr(kernels.backend, 'motifs'):
        labels = kernels.backend.motifs(kernels.key(board), move.from_square, move.to_square,
                                        *before, captured)
        if labels is not None:
            return labels
    enemy = board.turn
    side = not enemy
    old_ring, previous = before
    src = chess.BB_SQUARES[move.from_square]
    dst = chess.BB_SQUARES[move.to_square]
    labels = set()
    sliders = board.bishops | board.rooks | board.queens
    defenders = {}
    for sq, (old, guards) in previous.items():
        if sq == move.to_square:
            continue
        attackers = board.attackers_mask(side, sq)
        if not attackers:
            continue
        new = attackers & ~old
        if new & sliders & ~dst:
            labels.add("discovery")
        if board.piece_type_at(sq) == chess.KING:
            continue
        current = board.attackers_mask(enemy, sq)
        if captured and guards & dst and not current and (attackers & ~dst):
            labels.add("remove_guard")
        if current.bit_count() == 1:
            count, changed = defenders.get(current, (0, False))
            defenders[current] = count + 1, changed or bool(new)
    if any(n >= 2 and changed for n, changed in defenders.values()):
        labels.add("overload")

    if sliders & dst:
        for first in chess.scan_forward(board.attacks_mask(move.to_square) & board.occupied_co[enemy]):
            ray = chess.ray(move.to_square, first)
            beyond = ray & board.occupied_co[enemy] & ~board.pawns
            for second in chess.scan_forward(beyond):
                if chess.between(move.to_square, second) & board.occupied != chess.BB_SQUARES[first]:
                    continue
                if previous.get(first, (0,))[0] & src and ray & src:
                    continue
                front = board.piece_type_at(first)
                back = board.piece_type_at(second)
                if back == chess.KING or (front != chess.KING and VALUES[front] < VALUES[back]):
                    labels.add("pin")
                elif front == chess.KING or VALUES[front] > VALUES[back]:
                    labels.add("skewer")

    ring = king_attackers(board, enemy)
    if ring.bit_count() >= 2 and ring.bit_count() > old_ring.bit_count():
        labels.add("coordination")
    if (captured and dst & chess.BB_KING_ATTACKS[board.king(enemy)]
            and VALUES[board.piece_type_at(move.to_square)] > VALUES[captured]
            and (board.is_check() or ring.bit_count() >= 2)):
        labels.add("king_sacrifice")
    return sorted(labels)


def prove_attack(board, move, plies, deadline, cancel=None):
    """After the initial idea require a checkmate against every legal reply."""
    if (kernels.standard(board) and hasattr(kernels.backend, 'prove_attack')
            and 3 <= plies <= 31 and 0 <= board.halfmove_clock <= 150):
        try:
            raw = (move.from_square, move.to_square, move.promotion)
            result = kernels.backend.prove_attack(kernels.history(board, plies), board.halfmove_clock,
                                                  raw, plies, kernels.remaining(deadline), cancel)
        except TimeoutError:
            return False
        if result is not None:
            return result
    work = board.copy()
    work.push(move)
    if work.is_repetition(3) or work.is_fifty_moves():
        return False
    if work.is_game_over():
        return work.is_checkmate()
    for defense in list(work.legal_moves):
        if time.monotonic() >= deadline or (cancel and cancel.is_set()):
            return False
        work.push(defense)
        if (work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves()
                or not forcing_mate(work, plies - 2, deadline, cancel)):
            return False
        work.pop()
    return True
