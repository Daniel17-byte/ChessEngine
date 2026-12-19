import chess
import pytest
import torch

from core.chess_ai import ChessAI, _fast_encode, move_list
from models.chess_net import load_chessnet_auto
from models.inference import shared_model
from models.production_models import MODELS, model_path


@pytest.mark.parametrize("name", MODELS)
def test_fused_heads_match_original(name):
    board = chess.Board()
    boards = [_fast_encode(board)]
    for move in ("e2e4", "c7c5", "g1f3"):
        board.push_uci(move)
        boards.append(_fast_encode(board))
    batch = torch.stack([torch.from_numpy(b) for b in boards])
    path = model_path(name)
    original = load_chessnet_auto(path, len(move_list), "cpu").eval()
    fused = shared_model(path, len(move_list), "cpu")
    with torch.inference_mode():
        for actual, expected in zip(fused(batch), original(batch)):
            torch.testing.assert_close(actual, expected, atol=1e-4, rtol=1e-4)


def test_shared_weights_private_search(monkeypatch):
    monkeypatch.setenv("CHESS_INFERENCE_DEVICE", "cpu")
    a, b = [ChessAI(default_strategy="model", shared_inference=True) for _ in range(2)]
    assert a.model is b.model
    assert a.mcts is not b.mcts
    board = chess.Board()
    board.push_uci("e2e4")
    policy = a._predict_policy(board, {})
    assert a._predict_policy_and_value(board, {})[0] is policy
    assert not b._recent_predictions
    board.ep_square = None
    assert a._predict_policy(board, {}) is not policy
    a.change_model("danibot.pth")
    assert a.model is not b.model and a.model is a.mcts.model
    assert not a._recent_predictions
    assert a.mcts.search(board, simulations=16, mate_depth=1) in board.legal_moves
    assert not b.mcts._cache


def test_recommendation_is_machine_specific(tmp_path, monkeypatch):
    from models import accelerated
    import json
    monkeypatch.setattr(accelerated, 'directory', lambda path:tmp_path)
    assert accelerated.recommended('a') == 'torch'
    report = tmp_path / 'benchmark.json'
    for signature, expected in [(accelerated.signature(),'mps'), (['different'],'torch')]:
        report.write_text(json.dumps(dict(signature=signature,recommended='mps')))
        assert accelerated.recommended('a') == expected


def test_inference_config_respects_cpu(monkeypatch):
    from models import accelerated
    monkeypatch.setenv('CHESS_INFERENCE_DEVICE','cpu')
    ai = ChessAI(default_strategy='mcts', shared_inference=True)
    path = model_path(ai.model_id)
    monkeypatch.setattr(accelerated,'recommended',lambda p:'mps')
    assert accelerated.configure_bot(ai,'auto',path) == 'torch'
    assert accelerated.configure_bot(ai,'cpu',path) == 'cpu'
    assert ai.device == ai.mcts.device == torch.device('cpu')
    assert ai.model is ai.mcts.model
