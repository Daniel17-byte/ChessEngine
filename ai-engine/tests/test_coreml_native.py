"""Portable dispatch checks and opt-in comparison against the local CoreML export."""
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from models import accelerated
from search import native_search


def test_native_heads(monkeypatch, tmp_path):
    class Session:
        def __init__(self, path, width):
            assert path.endswith('network.mlpackage')
            assert width == 3

        def predict(self, arr):
            assert arr.flags.c_contiguous and arr.dtype == np.float32
            return bytearray(arr[:, :3, 0, 0].tobytes()), bytearray(arr[:, 3, 0, 0].tobytes())

    monkeypatch.setenv('CHESS_RUST_COREML', '1')
    monkeypatch.setattr(native_search, 'rust', SimpleNamespace(CoreML=Session))
    runtime = accelerated.Runtime('coreml', tmp_path, 3)
    x = torch.arange(129 * 1152).reshape(129, 18, 8, 8).transpose(2, 3)
    policy, value = runtime(x)
    torch.testing.assert_close(policy, x[:, :3, 0, 0].float())
    torch.testing.assert_close(value, x[:, 3:4, 0, 0].float())


@pytest.mark.parametrize('mode', ['disabled', 'old', 'failed'])
def test_coreml_fallback(monkeypatch, tmp_path, mode):
    def load(*args):
        assert mode == 'failed'
        raise RuntimeError('unavailable')

    monkeypatch.setenv('CHESS_RUST_COREML', '0' if mode == 'disabled' else '1')
    monkeypatch.setattr(native_search, 'rust', None if mode == 'old' else SimpleNamespace(CoreML=load))
    marker = object()
    monkeypatch.setitem(sys.modules, 'coremltools', SimpleNamespace(
        ComputeUnit=SimpleNamespace(ALL=1), models=SimpleNamespace(MLModel=lambda *a, **k: marker)))
    assert accelerated.Runtime('coreml', tmp_path, 3).session is marker


@pytest.mark.skipif(not os.getenv('CHESS_TEST_COREML'), reason='requires a local Miguel V2 export and CoreML')
def test_miguel_coreml_parity(monkeypatch):
    path = accelerated.paths.ROOT / 'models/production/miguelV2_best.pth'
    monkeypatch.setenv('CHESS_RUST_COREML', '1')
    native = accelerated.Runtime('coreml', path, 1964)
    assert native.native is not None
    monkeypatch.setenv('CHESS_RUST_COREML', '0')
    reference = accelerated.Runtime('coreml', path, 1964)
    with pytest.raises(ValueError):
        native.native.predict(np.zeros((1, 17, 8, 8), np.float32))
    generator = torch.Generator().manual_seed(12)
    for n in (1, 8, 32, 128, 129):
        x = torch.randint(2, (n, 18, 8, 8), generator=generator).float()
        torch.testing.assert_close(native(x), reference(x))
