"""Read-only production networks, isolated from training and game state."""
from functools import lru_cache
from pathlib import Path
from threading import Lock

import torch

from models.chess_net import load_chessnet_auto


_load_lock = Lock()


def prepare_inference(model, device):
    """Fold batch normalization only on freshly loaded CPU inference copies."""
    model.eval().requires_grad_(False)
    if torch.device(device).type != "cpu":
        return model

    def fold(module, conv, bn):
        fused = torch.nn.utils.fuse_conv_bn_eval(getattr(module, conv), getattr(module, bn))
        setattr(module, conv, fused)
        setattr(module, bn, torch.nn.Identity())

    fold(model, "conv_in", "bn_in")
    for block in model.res_blocks:
        fold(block, "conv1", "bn1")
        fold(block, "conv2", "bn2")
    for head in ("policy", "value"):
        fold(model, head + "_conv", head + "_bn")
    return model.to(memory_format=torch.channels_last)


@lru_cache(maxsize=4)
def _load(path, version, n_moves, device):
    if torch.device(device).type == 'mps':
        # Fold in FP32 before transfer, preserving the channels-last layout.
        return prepare_inference(load_chessnet_auto(path, n_moves, 'cpu'), 'cpu').to(device)
    return prepare_inference(load_chessnet_auto(path, n_moves, device), device)


def shared_model(path, n_moves, device):
    path = Path(path).resolve()
    # Serialize cold misses so simultaneous games cannot duplicate a network.
    with _load_lock:
        info = path.stat()
        return _load(path, (info.st_ino, info.st_mtime_ns, info.st_size), n_moves, str(device))
