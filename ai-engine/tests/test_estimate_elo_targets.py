from types import SimpleNamespace
from unittest.mock import Mock
import chess
import pytest
from estimate_elo import estimate_elo_from_results, play_match
from stockfish_strength import configure_elo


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
    bot.get_best_move_from_model.side_effect=lambda board:next(iter(board.legal_moves))
    engine=Mock(options={'UCI_Elo':SimpleNamespace(min=1320,max=3190),'UCI_LimitStrength':True})
    engine.play.side_effect=lambda board,limit:SimpleNamespace(move=next(iter(board.legal_moves)))
    assert play_match(bot,engine,2000,2,1)==(0,0,0,2)
    assert bot.mcts.reset_tree.call_count==2
