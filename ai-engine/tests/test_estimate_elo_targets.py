from types import SimpleNamespace
from unittest.mock import Mock
import chess
import pytest
from evaluation.elo.estimate_elo import estimate_elo_from_results, play_match
from integrations.stockfish.stockfish_strength import configure_elo


def test_score_uses_target_elo_and_requires_completed_games():
    assert estimate_elo_from_results({2000:(5,0,5)})==2000
    assert estimate_elo_from_results({2000:(0,0,0)}) is None


def test_no_skill_fallback_for_unsupported_rating():
    engine=Mock(options={'UCI_Elo':SimpleNamespace(min=1320,max=3190),'UCI_LimitStrength':True})
    with pytest.raises(ValueError): configure_elo(engine,1200)
    engine.configure.assert_not_called()
    configure_elo(engine,2000)
    engine.configure.assert_called_once_with({'UCI_LimitStrength':True,'UCI_Elo':2000,'Threads':1})


def test_unfinished_games_are_not_draws():
    bot=Mock()
    bot.get_best_move_from_model.side_effect=lambda board, *, top_n, depth:next(iter(board.legal_moves))
    engine=Mock(options={'UCI_Elo':SimpleNamespace(min=1320,max=3190),'UCI_LimitStrength':True})
    engine.play.side_effect=lambda board,limit:SimpleNamespace(move=next(iter(board.legal_moves)))
    assert play_match(bot,engine,2000,2,1)==(0,0,0,2)
    assert bot.mcts.reset_tree.call_count==2


@pytest.mark.parametrize('path, expected', [
    ('checkpoints/miguelV2_best.pth', 'Miguel V2'),
    ('norisor.pth', 'Norisor V1'),
    ('norisorV2_best.pth', 'Norisor V2'),
    ('danibot.pth', 'DaniBot'),
    ('checkpoints/custom.v3.pth', 'custom.v3'),
])
def test_verbose_model_identity(path, expected, capsys):
    bot = Mock(model_id=path)
    bot.get_best_move_from_model.side_effect = [
        chess.Move.from_uci('f2f3'), chess.Move.from_uci('g2g4')]
    engine = Mock(options={'UCI_Elo': SimpleNamespace(min=1320, max=3190),
                           'UCI_LimitStrength': True})
    engine.play.side_effect = [SimpleNamespace(move=chess.Move.from_uci(move))
                               for move in ('e7e5', 'd8h4')]
    assert play_match(bot, engine, 2000, 1, 4, verbose=True) == (0, 0, 1, 0)
    assert f'{expected} (White) vs Stockfish UCI Elo 2000 → LOSS' in capsys.readouterr().out
