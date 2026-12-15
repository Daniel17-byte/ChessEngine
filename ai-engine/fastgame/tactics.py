"""Compiled with Cython, also usable on installations without a compiler."""
import time
import chess

VALUES = (0, 100, 320, 330, 500, 900, 0)
MATE = 30000


def gain(board, move):
    victim = board.piece_type_at(move.to_square)
    captured = 100 if board.is_en_passant(move) else VALUES[victim or 0]
    return captured + (VALUES[move.promotion] - 100 if move.promotion else 0)


def see(board, move, deadline=None):
    """Static exchange on one square using legal least-valuable recaptures."""
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError
    value = gain(board, move)
    board.push(move)
    try:
        replies = board.generate_legal_captures(to_mask=chess.BB_SQUARES[move.to_square])
        reply = min(replies, key=lambda m: VALUES[board.piece_type_at(m.from_square)] or 20000,
                    default=None)
        return value if reply is None else value - max(0, see(board, reply, deadline))
    finally:
        board.pop()


def ordered(board, moves, deadline=None):
    def priority(move):
        if board.is_capture(move) or move.promotion:
            score = see(board, move, deadline)
            return (3 if score >= 0 else 0, score)
        return (2 if board.gives_check(move) else 1, 0)
    return sorted(moves, key=priority, reverse=True)


def balance(board):
    side = board.turn
    return sum(VALUES[p] * (board.pieces_mask(p, side).bit_count()
                            - board.pieces_mask(p, not side).bit_count()) for p in range(1, 6))


def quiet(board, depth=4, alpha=-MATE, beta=MATE, deadline=None):
    """Negamax quiescence. Search captures, promotions and all evasions in check."""
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError
    if board.is_checkmate():
        return -MATE
    if board.is_game_over() or board.is_repetition(3) or board.is_fifty_moves():
        return 0
    stand = balance(board)
    if depth <= 0:
        return stand
    check = board.is_check()
    if not check:
        if stand >= beta:
            return stand
        alpha = max(alpha, stand)
    moves = [m for m in board.legal_moves if check or m.promotion or board.is_capture(m)]
    for move in ordered(board, moves, deadline):
        board.push(move)
        try:
            score = -quiet(board, depth - 1, -beta, -alpha, deadline)
        finally:
            board.pop()
        if score >= beta:
            return score
        alpha = max(alpha, score)
    return alpha
