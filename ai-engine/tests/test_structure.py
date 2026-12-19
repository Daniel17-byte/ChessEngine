import chess

from search.structure import positional


def test_outpost_and_mirror():
    b = chess.Board('6k1/8/8/3N4/2P5/8/8/6K1 w - - 0 1')
    score = positional(b)
    assert score == -positional(b.mirror())
    b.set_piece_at(chess.E7, chess.Piece(chess.PAWN, False))
    challenged = positional(b)
    b.push_san("Nb4")
    assert positional(b) == challenged
    b.remove_piece_at(chess.E7)
    assert positional(b) < score - .01


def test_passed_pawn_and_rook():
    b = chess.Board('6k1/8/8/8/2P5/8/8/2R3K1 w - - 0 1')
    before = positional(b)
    b.push_uci('c1d1')
    assert positional(b) > before
    before = positional(b)
    b.remove_piece_at(chess.C4)
    b.set_piece_at(chess.C6, chess.Piece(chess.PAWN, True))
    assert positional(b) > before
