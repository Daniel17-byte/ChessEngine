import json
from pathlib import Path
import sys
import pytest
import torch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import models.model_registry as registry_module
from models.model_registry import ModelRegistry, digest


class TinyNet(torch.nn.Module):
    def __init__(self, moves):
        super().__init__()
        self.policy = torch.nn.Linear(18 * 8 * 8, moves)
        self.value = torch.nn.Linear(18 * 8 * 8, 1)
    def forward(self, x):
        x = x.flatten(1)
        return self.policy(x), self.value(x)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(registry_module, 'ChessNet', TinyNet)
    (tmp_path / 'move_mapping.json').write_text('["e2e4", "d2d4"]')
    torch.save(TinyNet(2).state_dict(), tmp_path / 'danibot.pth')
    return ModelRegistry(tmp_path)


def test_promote_and_rollback_preserve_legacy_and_candidate(registry):
    legacy = registry.root / 'danibot.pth'
    original = digest(legacy)
    candidate = registry.root / 'candidate.pth'
    torch.save(TinyNet(2).state_dict(), candidate)
    state = registry.promote(candidate, 'run1', 'best')
    assert digest(legacy) == original
    assert digest(registry.active_path()) == digest(candidate)
    assert state['previous']['sha256'] == original
    candidate.unlink()  # Immutable serving snapshot does not depend on run artifacts.
    state = registry.rollback()
    assert digest(registry.active_path()) == original
    assert state['previous']['run_id'] == 'run1'
    assert ModelRegistry(registry.root).state() == state


@pytest.mark.parametrize('failure', ['architecture', 'nan', 'invalid_file'])
def test_bad_candidate_does_not_change_active_model(registry, failure):
    good = registry.root / 'good.pth'
    torch.save(TinyNet(2).state_dict(), good)
    registry.promote(good, 'good', 'final')
    before = registry.manifest.read_bytes()
    bad = registry.root / 'bad.pth'
    if failure == 'invalid_file':
        bad.write_bytes(b'invalid')
    else:
        weights = TinyNet(3 if failure == 'architecture' else 2).state_dict()
        if failure == 'nan':
            weights['policy.weight'][0, 0] = float('nan')
        torch.save(weights, bad)
    with pytest.raises((ValueError, RuntimeError)):
        registry.promote(bad, 'bad', 'final')
    assert registry.manifest.read_bytes() == before


def test_mapping_and_snapshot_integrity(registry):
    candidate = registry.root / 'candidate.pth'
    torch.save(TinyNet(2).state_dict(), candidate)
    registry.promote(candidate, 'run', 'final')
    active = registry.active_path()
    active.write_bytes(b'damaged')
    with pytest.raises(ValueError, match='damaged'):
        registry.active_path()
    checkpoint = registry.root / 'resume.pt'
    torch.save({'contract': {'mapping_sha256': 'different'}}, checkpoint)
    with pytest.raises(ValueError, match='mapping'):
        registry.verify_training_mapping(checkpoint)
    torch.save({'contract': {'mapping_sha256': digest(registry.mapping)}}, checkpoint)
    registry.verify_training_mapping(checkpoint)


def test_manifest_failure_keeps_previous_selection(registry, monkeypatch):
    candidate = registry.root / 'candidate.pth'
    torch.save(TinyNet(2).state_dict(), candidate)
    original = digest(registry.active_path())
    def fail(state): raise OSError('disk full')
    monkeypatch.setattr(registry, 'write', fail)
    with pytest.raises(OSError):
        registry.promote(candidate, 'run', 'final')
    assert digest(registry.active_path()) == original
