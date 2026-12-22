"""Small positional correction for neural review, in White's perspective."""
from functools import lru_cache

import chess
from search.tactical_kernels import evaluation as native_eval


def _span(mask, white):
    result = 0
    for _ in range(7):
        mask = chess.shift_up(mask) if white else chess.shift_down(mask)
        result |= mask
    return result


@lru_cache(maxsize=16384)
def _pawns(ours, theirs, white):
    adjacent = chess.shift_left(ours) | chess.shift_right(ours)
    support = chess.shift_up(adjacent) if white else chess.shift_down(adjacent)
    challenge = _span(chess.shift_left(theirs) | chess.shift_right(theirs), not white)
    passed = ours & ~(challenge | _span(theirs, not white))
    files = ours | _span(ours, True) | _span(ours, False)
    isolated = ours & ~(chess.shift_left(files) | chess.shift_right(files))
    score = -9 * isolated.bit_count() - 11 * (ours & _span(ours, white)).bit_count()
    for square in chess.scan_forward(passed):
        rank = chess.square_rank(square if white else chess.square_mirror(square))
        score += (0, 3, 5, 9, 17, 30, 48, 0)[rank]
    return score, files, support, challenge


def positional(board):
    result = native_eval(board, 'positional')
    if result is not None:
        return result
    white = board.pawns & board.occupied_co[chess.WHITE]
    black = board.pawns & board.occupied_co[chess.BLACK]
    w = _pawns(white, black, True)
    b = _pawns(black, white, False)

    def activity(color, own, other, ranks):
        score, files, support, challenge = own
        rooks = board.rooks & board.occupied_co[color] & ~files
        knights = board.knights & board.occupied_co[color] & ranks
        score += 8 * (rooks.bit_count() + (rooks & ~other[1]).bit_count())
        return score + 20 * (knights & support & ~challenge).bit_count()

    ranks = chess.BB_RANK_5 | chess.BB_RANK_6
    delta = activity(True, w, b, ranks) - activity(False, b, w, chess.flip_vertical(ranks))
    return max(-.055, min(.055, delta * .00055))
