import json
import random
import sys
import numpy as np
import pytest
import torch
import training.archive_alpha.promotion as promotion
import training.archive_alpha.trainer as aa
import training.mirror_match.trainer as mm


@pytest.mark.parametrize('wins,draws,losses,expected', [(29,21,0,False), (30,0,20,True), (25,25,0,False), (0,0,0,False)])
def test_threshold_and_rng(tmp_path, monkeypatch, wins, draws, losses, expected):
    monkeypatch.chdir(tmp_path)
    from config import paths
    monkeypatch.setattr(paths, "MAPPING", tmp_path / "move_mapping.json")
    (tmp_path/'move_mapping.json').write_text('["e2e4"]')
    monkeypatch.setattr(promotion, 'ChessNet', lambda n: torch.nn.Linear(1,1))
    model = torch.nn.Linear(1,1)
    torch.save(model.state_dict(), 'champion.pth')
    before = (tmp_path/'champion.pth').read_bytes()
    with torch.no_grad(): model.weight.fill_(9)
    torch.save(model.state_dict(), 'candidate.pth')
    def match(*args, **kwargs):
        assert kwargs['games'] == 50
        random.random(); np.random.rand(); torch.rand(3)
        return None, wins, draws, losses
    monkeypatch.setattr(mm, 'gating_match', match)
    rng = torch.get_rng_state().clone(); prng = random.getstate(); nrng = np.random.get_state()
    report = promotion.evaluate_and_promote('candidate.pth', 'champion.pth', epoch=1)
    assert report['promoted'] is expected
    assert torch.equal(rng, torch.get_rng_state()) and prng == random.getstate()
    np.testing.assert_array_equal(nrng[1], np.random.get_state()[1])
    if expected:
        assert torch.load('champion.pth', weights_only=True)['weight'].item() == 9
        assert (tmp_path/report['backup']).is_file()
    else:
        assert (tmp_path/'champion.pth').read_bytes() == before
    assert (tmp_path/'candidate.epoch-1.promotion.json').exists()


def test_each_epoch_evaluates_current_candidate_before_checkpoint_commit(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from config import paths
    monkeypatch.setattr(paths, "MAPPING", tmp_path / "move_mapping.json")
    (tmp_path/'move_mapping.json').write_text('["e2e4", "d2d4"]')
    (tmp_path/'data.pgn').write_text('fixture')
    (tmp_path/'champion.pth').touch()
    class Tiny(torch.nn.Module):
        def __init__(self, n):
            super().__init__(); self.p = torch.nn.Parameter(torch.zeros(n)); self.v = torch.nn.Parameter(torch.zeros(1))
        def forward(self, x):
            return self.p.expand(len(x), -1), self.v.expand(len(x), 1)
    monkeypatch.setattr(aa, 'ChessNet', Tiny)
    monkeypatch.setattr(aa, 'read_game_chunks', lambda *a, **k: iter([(torch.zeros(2,18,8,8,dtype=torch.uint8), torch.zeros(2,dtype=torch.long), torch.ones(2), None, 1)]))
    calls=[]
    def evaluate(candidate, champion, *args, epoch, workers):
        assert candidate == 'candidate.pth'
        if epoch == 2:
            assert torch.load('resume.pt', weights_only=False)['epoch'] == 1
        calls.append(epoch)
    monkeypatch.setattr(promotion, 'evaluate_and_promote', evaluate)
    monkeypatch.setattr(sys, 'argv', ['ArchiveAlpha.py','--pgn','data.pgn','--epochs','2','--batch-size','2',
        '--no-prepared-csv','--device','cpu','--threads','1','--val-games','0','--prefetch','0','--total-steps','2',
        '--model-path','candidate.pth','--checkpoint-path','resume.pt','--champion-path','champion.pth'])
    aa.main()
    assert calls == [1,2]
    assert torch.load('resume.pt', weights_only=False)['epoch'] == 2
