"""Repetition decisions for competitive play, always using the real move stack."""
import logging
import time
import chess

LOG = logging.getLogger(__name__)


def played_result(board):
    # A claim based on an intended move must not stop play before it is chosen.
    result = board.result()
    if result == '*' and (board.is_repetition(3) or board.is_fifty_moves()):
        return '1/2-1/2'
    return result


def material(board, side):
    return sum(value * (len(board.pieces(piece, side)) - len(board.pieces(piece, not side)))
               for piece, value in enumerate((1, 3, 3, 5, 9), start=1))


def prefer_progress(board, chosen, alternatives, deadline=None):
    """Lazy alternatives are ordered by the engine, not by legal move order."""
    if len(board.move_stack) < 3 or board.halfmove_clock < 3 or board.is_irreversible(chosen):
        return chosen
    side = board.turn
    lead = material(board, side)
    if lead < 0:
        return chosen

    work = board.copy()
    work.push(chosen)
    if not work.is_repetition(2):
        return chosen
    third = work.is_repetition(3)
    if not third and lead == 0:
        return chosen
    work.pop()

    for candidate in alternatives():
        if deadline is not None and time.monotonic() >= deadline:
            break
        if candidate == chosen:
            continue
        work.push(candidate)
        safe = work.is_checkmate() or (
            not work.is_game_over() and not work.is_repetition(2)
            and not work.can_claim_threefold_repetition() and not work.can_claim_fifty_moves()
            and safe_replies(work, side, lead, deadline))
        work.pop()
        if safe:
            LOG.info("Avoided repetition %s -> %s (material %+d)", chosen, candidate, lead)
            return candidate
    return chosen


def safe_replies(board, side, lead, deadline):
    # Conservative guard: don't trade a draw for mate or a lost material edge.
    for reply in board.legal_moves:
        if deadline is not None and time.monotonic() >= deadline:
            return False
        tactical = board.is_capture(reply) or reply.promotion
        if not tactical and not board.gives_check(reply):
            continue
        board.push(reply)
        unsafe = board.is_checkmate() or (tactical and material(board, side) < lead)
        board.pop()
        if unsafe:
            return False
    return True


def protected_move(board, chosen, alternatives, deadline=None, *, rejected=()):
    """Preserve engine ranking unless the chosen move allows immediate mate or pat."""
    from mate_search import forced_mate

    chosen = prefer_progress(board, chosen, lambda: (m for m in alternatives() if m not in rejected), deadline)
    if deadline is not None and time.monotonic() >= deadline:
        return chosen
    work = board.copy()

    def outcome(move):
        work.push(move)
        try:
            if work.is_checkmate():
                return 'win'
            if work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves():
                return 'draw'
            if forced_mate(work, 1):
                return 'loss'
            return 'play'
        finally:
            work.pop()

    danger = outcome(chosen)
    if danger == 'draw':
        work.push(chosen)
        # Repetition was handled separately, including saving draws.
        if not work.is_stalemate() or material(work, board.turn) <= 0:
            return chosen
        work.pop()
    elif danger != 'loss':
        return chosen

    fallback = chosen
    for move in alternatives():
        if deadline is not None and time.monotonic() >= deadline:
            break
        if move == chosen:
            continue
        result = outcome(move)
        if result == 'win':
            return move
        if result == 'draw' and danger == 'loss' and fallback == chosen:
            fallback = move
        if result != 'play':
            continue
        if danger == 'draw':
            work.push(move)
            safe = safe_replies(work, board.turn, 1, deadline)
            work.pop()
            if not safe:
                continue
        LOG.info("Tactical defense %s -> %s (%s)", chosen, move, danger)
        return move
    return fallback
