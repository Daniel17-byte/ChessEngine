import chess
import pytest
from evaluation.tournaments.compare_models import play_game, summarize


def test_checkmate_from_both_candidate_perspectives():
    board = chess.Board()
    for move in ['f2f3', 'e7e5', 'g2g4', 'd8h4']:
        board.push_uci(move)
    def unused(board): raise AssertionError('Terminal position must not request a move')
    assert play_game(board.copy(), True, unused, unused, 10)['result'] == 'loss'
    assert play_game(board.copy(), False, unused, unused, 10)['result'] == 'win'


def test_cap_is_unscored_not_a_draw():
    select = lambda board: sorted(board.legal_moves, key=lambda m: m.uci())[0]
    game = play_game(chess.Board(), True, select, select, 1)
    assert game['result'] == 'capped'
    assert len(game['moves']) == 1
    assert summarize([game]) == {'win': 0, 'draw': 0, 'loss': 0, 'capped': 1, 'games_played': 1, 'scored_games': 0, 'score': None}


def test_actual_draw_and_score():
    board = chess.Board('8/8/8/8/8/8/2k5/K7 w - - 0 1')
    game = play_game(board, True, None, None, 10)
    assert game['result'] == 'draw'
    summary = summarize([game, {'result': 'win'}, {'result': 'loss'}, {'result': 'capped'}])
    assert summary['scored_games'] == 3
    assert summary['score'] == .5


def test_illegal_move_is_a_failure_not_a_fallback():
    with pytest.raises(ValueError, match='illegal'):
        play_game(chess.Board(), True, lambda board: chess.Move.from_uci('e2e5'), None, 4)


def test_expanded_openings_are_legal_and_distinct():
    from evaluation.tournaments.compare_models import OPENINGS
    positions = set()
    for opening in OPENINGS:
        board = chess.Board()
        for text in opening:
            move = chess.Move.from_uci(text)
            assert move in board.legal_moves
            board.push(move)
        assert not board.is_game_over()
        positions.add(board.fen())
    assert len(positions) == 12


def test_pair_statistics_excludes_capped_and_incomplete_pairs():
    from evaluation.tournaments.compare_models import pair_statistics
    games = []
    for i in range(4):
        for color, result in [('white', 'win'), ('black', 'loss')]:
            games.append({'opening_index': i, 'candidate_color': color, 'result': result})
    games += [{'opening_index': 4, 'candidate_color': 'white', 'result': 'win'},
              {'opening_index': 5, 'candidate_color': 'white', 'result': 'capped'},
              {'opening_index': 5, 'candidate_color': 'black', 'result': 'draw'}]
    stats = pair_statistics(games)
    assert stats['complete_scored_pairs'] == 4
    assert stats['excluded_pairs'] == 2
    assert stats['mean_score'] == .5
    assert stats['bootstrap_95'] == [.5, .5]
    assert pair_statistics(games) == stats
    assert pair_statistics(games[:6])['bootstrap_95'] is None


def test_mcts_budget_noise_and_reset(monkeypatch):
    import evaluation.tournaments.compare_models as benchmark
    calls = []
    class Network:
        def eval(self): return self
        def load_state_dict(self, weights, strict): assert strict
        def register_forward_hook(self, hook): pass
    class Engine:
        def __init__(self, *args, **kwargs): assert kwargs['reuse_tree'] is False
        def search(self, board, simulations, add_noise):
            calls.append((simulations, add_noise))
            return chess.Move.from_uci('e2e4')
        def clear_cache(self): calls.append('clear')
        def reset_tree(self): calls.append('reset')
    monkeypatch.setattr(benchmark, 'ChessNet', lambda n: Network())
    monkeypatch.setattr(benchmark.torch, 'load', lambda *args, **kwargs: {})
    monkeypatch.setattr(benchmark, 'MCTS', Engine)
    select = benchmark.mcts_player('unused', ['e2e4'], 32)
    assert select(chess.Board()).uci() == 'e2e4'
    select.reset()
    assert calls == [(32, False), 'clear', 'reset']
