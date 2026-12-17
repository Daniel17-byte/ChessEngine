import random
import chess
import numpy as np
import pytest
import torch
import training.mirror_match.trainer as mm
from training.reinforcement.training_game import TrainingGame
from search.mcts import MCTS

class Search:
    def reset_tree(self): pass
    def advance(self, move): pass
    def get_policy_and_value(self, board, simulations):
        moves = list(board.legal_moves)
        return {moves[0]: 3, moves[1]: 1}, 0.9


def test_capped_game_keeps_soft_policy_without_false_draw_target():
    samples, result = mm.play_selfplay_game(Search(), TrainingGame(), 4, 0, 0, 1)
    assert result == '*'
    assert len(samples) == 1
    assert samples[0][3] is None
    assert sorted(samples[0][2]) == [.25, .75]


def test_real_draw_keeps_zero_value_target():
    samples, result = mm.play_selfplay_game(Search(), TrainingGame(), 4, 0, 0, 1,
        ['8/8/8/8/8/2k5/8/K7 w - - 0 1'])
    assert result == '1/2-1/2'
    assert samples == []


def test_capped_samples_do_not_update_value_head(monkeypatch):
    monkeypatch.setattr(mm, 'N_MOVES', 2)
    class Model(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.policy = torch.nn.Parameter(torch.zeros(2))
            self.value = torch.nn.Parameter(torch.tensor(.7))
        def forward(self, x):
            return self.policy.expand(len(x), 2), self.value.expand(len(x), 1)
    model = Model()
    optimizer = torch.optim.SGD(model.parameters(), lr=.1)
    sample = (np.zeros((18, 8, 8), np.float32), np.array([0, 1]), np.array([.8, .2], np.float32), None)
    _, _, value_loss, batches = mm.train_on_buffer(model, optimizer, [sample], 1, 'cpu', 1., 1.)
    assert value_loss == 0 and batches == 1
    assert model.value.grad is None
    assert model.policy[0] > model.policy[1]


def test_gating_pairs_openings_and_does_not_score_caps(monkeypatch):
    monkeypatch.setattr(mm, 'freeze_for_inference', lambda model: model)
    monkeypatch.setattr(mm, 'make_mcts', lambda *a, **k: None)
    openings = []
    def play(*args):
        openings.append([random.random() for _ in range(6)])
        return '*'
    monkeypatch.setattr(mm, 'play_match_game', play)
    # Execute the real worker synchronously so its mock and captured openings stay local.
    from unittest.mock import MagicMock
    ctx = MagicMock()
    pool = ctx.Pool.return_value.__enter__.return_value
    pool.imap_unordered.side_effect = lambda worker, jobs, chunksize: map(worker, jobs)
    monkeypatch.setattr(mm.mp, 'get_context', lambda method: ctx)
    monkeypatch.setattr(mm, '_gate_settings', (1, 6, 8, False), raising=False)
    monkeypatch.setattr(mm, '_gate_mcts_c', Search(), raising=False)
    monkeypatch.setattr(mm, '_gate_mcts_h', Search(), raising=False)
    assert mm.gating_match(torch.nn.Identity(), torch.nn.Identity(), 4, 1, 6, 8) == (None, 0, 0, 0)
    assert openings[0] == openings[1]
    assert openings[2] == openings[3]
    assert openings[0] != openings[2]


@pytest.mark.parametrize('offset', [1000., -1000.])
def test_mcts_legal_softmax_is_stable(offset):
    moves = list(chess.Board().legal_moves)
    class Model(torch.nn.Module):
        def forward(self, x):
            scores = torch.zeros(1, len(moves)) + offset
            scores[0, 0] += 2
            return scores, torch.zeros(1, 1)
    search = MCTS(Model(), torch.device('cpu'), {m.uci(): i for i, m in enumerate(moves)},
                  [m.uci() for m in moves], lambda b: np.zeros((18, 8, 8), np.float32))
    board = chess.Board()
    key = search._position_key(board)
    search._evaluate_batch([(board, key)])
    probs, _ = search._cache[key]
    assert sum(probs.values()) == pytest.approx(1.)
    assert probs[moves[0]] / probs[moves[1]] == pytest.approx(np.exp(2), rel=1e-5)


def test_stockfish_dataset_rejects_illegal_and_unmapped_labels(tmp_path):
    import json
    from training.supervised.stockfish_trainer import PrecomputedDataset
    mapping = tmp_path / 'moves.json'
    labels = tmp_path / 'labels.json'
    mapping.write_text(json.dumps(['e2e4', 'e2e5']))
    board = chess.Board()
    valid = board.fen()
    board.push_uci('d2d4')
    labels.write_text(json.dumps({valid: 'e2e4', board.fen(): 'e2e5', 'broken': 'e2e4'}))
    dataset = PrecomputedDataset(labels, mapping)
    assert len(dataset) == 1
    assert dataset[0][1] == 0
    labels.write_text(json.dumps({valid: 'e2e5'}))
    with pytest.raises(ValueError, match='No valid'):
        PrecomputedDataset(labels, mapping)


def test_missing_stockfish_never_becomes_move_zero(tmp_path):
    import json
    from training.supervised.stockfish_trainer import LiveStockfishDataset
    mapping = tmp_path / 'moves.json'
    mapping.write_text(json.dumps(['e2e4']))
    with pytest.raises(FileNotFoundError):
        LiveStockfishDataset([chess.Board().fen()], str(tmp_path / 'missing'), mapping_path=mapping)


def test_compact_replay_encoding_is_lossless():
    board = chess.Board()
    for move in ('e2e4', 'a7a5', 'e4e5', 'd7d5'):
        board.push_uci(move)
    encoded = mm.encode_board_array(board)
    compact = encoded.astype(np.uint8)
    np.testing.assert_array_equal(compact.astype(np.float32), encoded)
    assert compact.nbytes * 4 == encoded.nbytes
    samples, _ = mm.play_selfplay_game(Search(), TrainingGame(), 4, 0, 0, 1)
    assert samples[0][0].dtype == np.uint8


def test_worker_refreshes_weights_only_at_epoch_boundary(monkeypatch):
    loads = []
    class Model:
        def load_state_dict(self, state): loads.append(state['weight'])
        def eval(self): return self
    monkeypatch.setattr(mm, '_worker_model', Model(), raising=False)
    monkeypatch.setattr(mm, '_worker_state', {'weight': 1}, raising=False)
    monkeypatch.setattr(mm, '_worker_epoch', None, raising=False)
    monkeypatch.setattr(mm, '_worker_settings', (1, 0, 0, 1, False), raising=False)
    monkeypatch.setattr(mm, 'freeze_for_inference', lambda model: model)
    monkeypatch.setattr(mm, 'make_mcts', lambda *a, **k: Search())
    first, _ = mm._selfplay_worker((0, 42))
    second, _ = mm._selfplay_worker((0, 42))
    assert loads == [1]
    np.testing.assert_array_equal(first[0][0], second[0][0])
    mm._worker_state['weight'] = 2
    mm._selfplay_worker((1, 42))
    assert loads == [1, 2]


def test_available_cpus_respects_container_quota(monkeypatch):
    monkeypatch.setattr(mm.os, 'cpu_count', lambda: 12)
    monkeypatch.setattr(mm.os, 'sched_getaffinity', lambda pid: set(range(8)), raising=False)
    monkeypatch.setattr(mm.Path, 'read_text', lambda self: '200000 100000')
    assert mm.available_cpus() == 2
    monkeypatch.setattr(mm.Path, 'read_text', lambda self: 'max 100000')
    assert mm.available_cpus() == 8
