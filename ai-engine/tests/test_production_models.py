from unittest.mock import Mock
import pytest
from core.chess_ai import ChessAI
from models.production_models import MODELS, DEFAULT_MODEL


@pytest.mark.parametrize('identifier', MODELS)
def test_switch_updates_search_and_invalidates_old_evaluations(monkeypatch, identifier):
    import core.chess_ai as module
    model = Mock()
    loader = Mock(return_value=model)
    monkeypatch.setattr(module, 'load_chessnet_auto', loader)
    monkeypatch.setattr(module, 'production_model_path', lambda name: name)
    bot = ChessAI.__new__(ChessAI)
    bot.device = 'cpu'
    bot.mcts = Mock()
    bot.change_model(identifier)
    assert bot.model is model and bot.mcts.model is model
    assert bot.model_id == identifier
    assert bot.mcts.c_puct == MODELS[identifier][2]
    bot.mcts.reset_tree.assert_called_once()
    bot.mcts.clear_cache.assert_called_once()
    model.eval.assert_called_once()


def test_failed_load_keeps_previous_model(monkeypatch):
    import core.chess_ai as module
    bot = ChessAI.__new__(ChessAI)
    bot.device = 'cpu'
    bot.model = previous = Mock()
    bot.mcts = Mock()
    monkeypatch.setattr(module, 'production_model_path', lambda name: name)
    monkeypatch.setattr(module, 'load_chessnet_auto', Mock(side_effect=RuntimeError('bad weights')))
    with pytest.raises(RuntimeError):
        bot.change_model(DEFAULT_MODEL)
    assert bot.model is previous
    bot.mcts.reset_tree.assert_not_called()
