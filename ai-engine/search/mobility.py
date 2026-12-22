"""Legal escapes and pawn advances that can trap a piece."""
import chess
from search.tactical_kernels import evaluation as native_eval
from search.tactical_kernels import see
from search.native_search import adaptive


def safe_exits(board, square, deadline=None):
    """Side to move must own the piece. Count exchanges that do not lose material."""
    raw = native_eval(board, 'safe_exits', square, deadline=deadline)
    if raw is not None:
        return [chess.Move(*m) for m in raw]
    return [m for m in board.generate_legal_moves(from_mask=chess.BB_SQUARES[square])
            if see(board, m, deadline) >= 0]


def inactivity(board, deadline=None):
    """Small penalty for a stranded edge minor, never for a forced check evasion."""
    raw = native_eval(board, 'inactivity', deadline=deadline)
    if raw is not None:
        return raw
    if board.is_check():
        return 0.
    edge = chess.BB_FILE_A | chess.BB_FILE_H
    minors = (board.knights | board.bishops) & board.occupied_co[board.turn] & edge
    for sq in chess.scan_forward(minors):
        if not safe_exits(board, sq, deadline):
            return .025
    return 0.


def trapped(board, deadline=None):
    """Immobile pieces attacked by a pawn, excluding removable attackers."""
    raw = native_eval(board, 'trapped', deadline=deadline)
    if raw is not None:
        return list(raw)
    side = board.turn
    if board.is_check():
        return []
    targets = adaptive.pawn_targets(board) if adaptive else board.occupied_co[side] & ~(board.pawns | board.kings)
    result = []
    for sq in chess.scan_forward(targets):
        pawns = chess.BB_PAWN_ATTACKS[side][sq] & board.pieces_mask(chess.PAWN, not side)
        if not pawns or safe_exits(board, sq, deadline):
            continue
        if any(see(board, m, deadline) >= 0 for m in board.generate_legal_captures(to_mask=pawns)):
            continue
        result.append(sq)
    return result


def pawn_attacks(board):
    """Legal quiet pawn pushes attacking an enemy minor or major piece."""
    raw = native_eval(board, 'pawn_attacks')
    if raw is not None:
        yield from (chess.Move(*m) for m in raw)
        return
    side = board.turn
    targets = board.occupied_co[not side] & ~(board.pawns | board.kings)
    destinations = adaptive.push_squares(board) if adaptive else ~board.occupied
    if targets and destinations:
        for m in board.generate_legal_moves(from_mask=board.pawns, to_mask=destinations):
            if chess.BB_PAWN_ATTACKS[side][m.to_square] & targets and not m.promotion and not board.is_capture(m):
                yield m


def trap_threats(board, deadline=None):
    """Scout the opponent's next push without changing the played history."""
    raw = native_eval(board, 'trap_threats', deadline=deadline)
    if raw is not None:
        return [(chess.Move(*m), sq) for m, sq in raw]
    if board.is_check():
        return []
    work = board.copy(stack=False)
    work.push(chess.Move.null())
    threats = []
    for push in pawn_attacks(work):
        work.push(push)
        for sq in trapped(work, deadline):
            if chess.BB_PAWN_ATTACKS[not board.turn][push.to_square] & chess.BB_SQUARES[sq]:
                threats.append((push, sq))
        work.pop()
    return threats


def defenses(board, threats, deadline=None):
    """Rescue moves outside the policy shortlist, including vacating an exit."""
    work = board.copy(stack=False)
    for push, sq in threats:
        exits = board.attacks_mask(sq)
        origins = chess.BB_SQUARES[sq] | (exits & board.occupied_co[board.turn])
        for move in board.generate_legal_moves(from_mask=origins):
            if see(board, move, deadline) < 0:
                continue
            work.push(move)
            try:
                if move.from_square == sq or not work.is_legal(push):
                    yield move
                else:
                    work.push(push)
                    try:
                        if safe_exits(work, sq, deadline):
                            yield move
                    finally:
                        work.pop()
            finally:
                work.pop()
