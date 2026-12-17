import chess
import pytest
from core.chess_ai import ChessAI
from search.alpha_beta import Search


@pytest.mark.parametrize('enabled', [False, True])
def test_forcing_moves_survive_policy_cut(monkeypatch, enabled):
    monkeypatch.setenv('CHESS_TACTICAL', str(int(enabled)))
    board = chess.Board('7k/pb1qn1rn/1p2R2Q/2p2p2/2Pp4/3B4/PP3P1P/4RK2 w - - 2 28')
    original = board.fen()
    sacrifice = board.parse_uci('h6g7')
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = lambda *_: None
    def ranked(b, pred, width, cache):
        legal = list(b.legal_moves)
        if not b.move_stack:
            legal = [b.parse_uci(m) for m in ('h6h3','a2a3','h6g7')] + [
                m for m in legal if m.uci() not in ('h6h3','a2a3','h6g7')]
        return legal, legal[:width]
    bot._get_legal_and_top_model_moves = ranked

    def inspect(search, depth, previous):
        candidates = search.candidates(board, 0)
        assert (sacrifice in candidates) == enabled
        assert len(set(candidates)) == len(candidates) <= 4
        return 0., candidates[0]
    monkeypatch.setattr(Search, 'iteration', inspect)
    bot.get_best_move_from_model(board, top_n=2, depth=2)
    assert board.fen() == original and not board.move_stack


def test_king_opposition_no_reduction():
    board = chess.Board('8/1p6/1p1p1k2/2p1p2K/P1P1P3/1P1P4/8/8 w - - 1 39')
    search = Search(board, lambda b, ply: list(b.legal_moves), lambda b: 0.)
    search.run(4)
    assert not search.stats['reductions']
    assert not board.move_stack
