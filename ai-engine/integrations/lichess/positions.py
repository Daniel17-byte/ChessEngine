"""Reconstruct Lichess positions, including legacy jobs without a variant."""
import chess


def initial_board(fen, variant=None):
    if fen == 'startpos':
        fen = chess.STARTING_FEN
    board = chess.Board(fen, chess960=variant == 'chess960')
    if not variant and fen != chess.STARTING_FEN:
        # Legacy gameFull records stored the initial FEN only. Detect the
        # complete randomized starting array, not arbitrary analysis FENs.
        candidate = chess.Board(fen, chess960=True)
        if candidate.chess960_pos() not in (None, 518):
            return candidate
    return board
