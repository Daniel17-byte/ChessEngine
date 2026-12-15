import csv
import random
import sys
from pathlib import Path
from types import SimpleNamespace
import chess
import pytest
import torch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import training.supervised.train_csv as t
from datasets.preparation.pgn_to_fen_move_csv import export_fen_moves
from runtime.training_process import TrainingProcess


def test_export_stable_ids(tmp_path):
    pgn, out = tmp_path / 'games.pgn', tmp_path / 'games.csv'
    pgn.write_text('[Result "1-0"]\n\n1. e4 e5 1-0\n\n[Result "*"]\n\n1. d4 *\n')
    assert export_fen_moves(pgn, out, 'uci', None, 0, 'utf-8', skip_unfinished=True) == (1, 2, 1)
    rows = list(csv.DictReader(out.open()))
    assert rows[0]['GameId'] == rows[1]['GameId']
    assert rows[0]['Result'] == '1-0'
    export_fen_moves(pgn, out, 'uci', None, 0, 'utf-8', skip_unfinished=True)
    assert list(csv.DictReader(out.open()))[0]['GameId'] == rows[0]['GameId']


def test_split_and_value_targets(tmp_path, monkeypatch):
    path = tmp_path / 'games.csv'
    rows = []
    for i in range(30):
        board = chess.Board()
        rows.append([board.fen(), 'e2e4', '1-0', str(i)])
        board.push_uci('e2e4')
        rows.append([board.fen(), 'e7e5', '1-0', str(i)])
    rows.append([chess.Board().fen(), 'e2e4', '*', 'unfinished'])
    random.Random(42).shuffle(rows)
    with path.open('w') as out:
        writer = csv.writer(out)
        writer.writerow(['FEN', 'Move', 'Result', 'GameId'])
        writer.writerows(rows)
    monkeypatch.setattr(t, 'build_chunk_tensors', lambda boards, labels, values, *args: (labels, values))
    collected = {}
    for split in ('train', 'val'):
        chunks = list(t.iterate_csv_chunks(path, {'e2e4': 0, 'e7e5': 1}, 2, 128, 'uci', 'utf-8', None, 0, split, .5, 1234, True, False))
        labels, values = chunks[0][0]
        expected = {str(i) for i in range(30) if t.game_is_validation(str(i), 1234, .5) == (split == 'val')}
        assert len(labels) == 2 * len(expected)
        assert all(value == (1 if label == 0 else -1) for label, value in zip(labels, values))
        collected[split] = expected
    assert collected['train'].isdisjoint(collected['val'])
    assert len(collected['train'] | collected['val']) == 30


def test_resume_shuffled_order():
    def ordered():
        return t.shuffled_chunks(iter([((torch.full((2,), i),), {}) for i in range(20)]), 5, random.Random(123))
    full = [payload[0].tolist() for payload, _ in ordered()]
    resumed = [payload[0].tolist() for payload, _ in t.resume_chunks(ordered(), 14)]
    assert full[:7] + resumed == full
    with pytest.raises(ValueError):
        list(t.resume_chunks(ordered(), 3))


def test_checkpoint_rng_and_contract(tmp_path):
    model = torch.nn.Linear(2, 1)
    optimizer = torch.optim.AdamW(model.parameters())
    args = SimpleNamespace(resume_contract={'dataset': 'original'})
    checkpoint, weights = tmp_path / 'resume.pt', tmp_path / 'model.pth'
    t.save_training_state(checkpoint, weights, model, optimizer, 0, 2, 2, 1, .5, args)
    expected = torch.rand(5)
    t.load_training_state(checkpoint, model, optimizer, torch.device('cpu'), args.resume_contract)
    assert torch.equal(torch.rand(5), expected)
    with pytest.raises(ValueError, match='Incompatible'):
        t.load_training_state(checkpoint, model, optimizer, torch.device('cpu'), {'dataset': 'changed'})


def test_failed_save_preserves_checkpoint(tmp_path, monkeypatch):
    path = tmp_path / 'model.pt'
    path.write_bytes(b'original')
    def fail(*args):
        raise OSError('disk full')
    monkeypatch.setattr(torch, 'save', fail)
    with pytest.raises(OSError):
        t.atomic_torch_save({}, path)
    assert path.read_bytes() == b'original'
    assert list(tmp_path.iterdir()) == [path]


def test_stop_silent_process():
    manager = TrainingProcess()
    manager.prepare()
    process = manager.launch([sys.executable, '-c', 'import time; time.sleep(30)'])
    manager.stop()
    process.wait(timeout=8)
    assert process.returncode != 0
    manager.check_exit(process)
    manager.finish()


def test_failed_process_is_not_success():
    manager = TrainingProcess()
    process = manager.launch([sys.executable, '-c', 'raise SystemExit(7)'])
    process.wait(timeout=5)
    with pytest.raises(RuntimeError, match='code 7'):
        manager.check_exit(process)
    manager.finish()

@pytest.mark.parametrize('interrupt_after', [1, 4])
def test_training_resume_matches_uninterrupted_weights(tmp_path, monkeypatch, interrupt_after):
    """Exercise the real optimizer/checkpoint loop, including the last-chunk boundary."""
    class TinyNet(torch.nn.Module):
        def __init__(self, moves):
            super().__init__()
            self.dropout = torch.nn.Dropout(.2)
            self.policy = torch.nn.Linear(2, moves)
            self.value = torch.nn.Linear(2, 1)
        def forward(self, x):
            x = self.dropout(x)
            return self.policy(x), self.value(x)
    def chunks(**kwargs):
        for i in range(4):
            yield (torch.tensor([[i / 4, 1.], [1., i / 4]]), torch.tensor([0, 1]), torch.tensor([1., -1.]), None), {
                'csv_rows_seen': 2 * i + 2, 'games_seen': 1, 'valid_rows_seen': 2 * i + 2,
                'invalid_fen': 0, 'invalid_move': 0, 'unmapped_move': 0,
            }
    monkeypatch.setattr(t, 'ChessNet', TinyNet)
    monkeypatch.setattr(t, 'choose_device', lambda requested='auto': torch.device('cpu'))
    monkeypatch.setattr(t, 'iterate_csv_chunks', chunks)
    csv_path = tmp_path / 'data.csv'
    csv_path.write_text('FEN,Move,Result,GameId\n')
    mapping = tmp_path / 'mapping.json'
    mapping.write_text('["e2e4", "d2d4"]')
    def args(name):
        return ['--csv', str(csv_path), '--mapping', str(mapping), '--epochs', '1', '--batch-size', '2',
                '--chunk-size', '2', '--shuffle-buffer', '3', '--prefetch', '0', '--val-fraction', '0',
                '--checkpoint-every-chunks', '1', '--model-path', str(tmp_path / (name + '.pth')),
                '--checkpoint-path', str(tmp_path / (name + '.pt'))]
    t.main(args('baseline'))
    save = t.save_training_state
    count = 0
    def interrupted_save(**kwargs):
        nonlocal count
        save(**kwargs)
        count += 1
        if count == interrupt_after:
            raise KeyboardInterrupt()
    monkeypatch.setattr(t, 'save_training_state', interrupted_save)
    with pytest.raises(KeyboardInterrupt):
        t.main(args('resumed'))
    monkeypatch.setattr(t, 'save_training_state', save)
    t.main(args('resumed'))
    baseline = torch.load(tmp_path / 'baseline.pt', weights_only=False)
    resumed = torch.load(tmp_path / 'resumed.pt', weights_only=False)
    assert resumed['next_epoch'] == 1
    assert resumed['global_step'] == baseline['global_step']
    for key, value in baseline['model_state'].items():
        assert torch.equal(value, resumed['model_state'][key])


def test_explicit_training_device(monkeypatch):
    monkeypatch.setattr(torch.backends.mps, 'is_available', lambda: False)
    monkeypatch.setattr(torch.cuda, 'is_available', lambda: False)
    assert t.choose_device('cpu').type == 'cpu'
    assert t.choose_device('auto').type == 'cpu'
    for unavailable in ['mps', 'cuda', 'invalid']:
        with pytest.raises(ValueError):
            t.choose_device(unavailable)
