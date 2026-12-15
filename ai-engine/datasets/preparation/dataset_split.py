"""Shared split contract for training and dataset audits."""
import hashlib


def game_is_validation(game_id: int | str, seed: int, val_fraction: float) -> bool:
    if val_fraction <= 0.0:
        return False
    # Deterministic per-game hash so the split is stable across epochs and runs.
    if isinstance(game_id, str):
        h = int.from_bytes(hashlib.sha256(f"{seed}:{game_id}".encode()).digest()[:4], "big")
    else:
        h = (game_id * 2654435761 + seed * 40503) & 0xFFFFFFFF
    return (h / 0x100000000) < val_fraction


