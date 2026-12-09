"""Evaluate each ArchiveAlpha epoch against the current champion."""
import hashlib
import io
import json
from pathlib import Path
import random

import numpy as np
import torch
from ChessNet import ChessNet


def check_paths(candidate, checkpoint, champion):
    champion = Path(champion).resolve()
    if not champion.is_file():
        raise ValueError(f'Champion weights not found: {champion}')
    for path in (candidate, checkpoint, Path(candidate).with_name(Path(candidate).stem + '_best' + Path(candidate).suffix)):
        resolved = Path(path).resolve()
        if resolved == champion or (resolved.exists() and resolved.samefile(champion)):
            raise ValueError('Training outputs must be separate from the champion')


def evaluate_and_promote(candidate_path, champion_path, simulations=64, max_plies=400, seed=1234, epoch=None):
    # Evaluation must not change the next epoch's training randomness.
    python_rng, numpy_rng = random.getstate(), np.random.get_state()
    try:
        with torch.random.fork_rng(devices=[]):
            return _evaluate(candidate_path, champion_path, simulations, max_plies, seed, epoch)
    finally:
        random.setstate(python_rng)
        np.random.set_state(numpy_rng)


def _evaluate(candidate_path, champion_path, simulations, max_plies, seed, epoch):
    from MirrorMatch import gating_match
    from train_csv_danibot import atomic_torch_save

    candidate_path, champion_path = Path(candidate_path), Path(champion_path)
    if candidate_path.resolve() == champion_path.resolve():
        raise ValueError('Candidate and champion must be separate files')
    moves = json.loads(Path('move_mapping.json').read_text())
    original = champion_path.read_bytes()
    original_hash = hashlib.sha256(original).hexdigest()
    champion_weights = torch.load(io.BytesIO(original), map_location='cpu', weights_only=True)
    candidate_weights = torch.load(candidate_path, map_location='cpu', weights_only=True)
    models = []
    for weights in (candidate_weights, champion_weights):
        if any(not torch.isfinite(value).all() for value in weights.values()):
            raise ValueError('Non-finite model weights; promotion aborted')
        model = ChessNet(len(moves)).eval()
        model.load_state_dict(weights, strict=True)
        models.append(model)
    random.seed(seed)
    np.random.seed(seed)
    # CPU-only search; preserve accelerator RNGs used by training.
    torch.random.default_generator.manual_seed(seed)
    print(f'Epoch {epoch}: promotion match, 50 games, minimum 30 wins required.', flush=True)
    _, wins, draws, losses = gating_match(*models, games=50, simulations=simulations,
                                         opening_plies=6, max_plies=max_plies)
    report = dict(epoch=epoch, candidate=str(candidate_path), champion=str(champion_path),
                  champion_sha256=original_hash, games=50, required_wins=30,
                  wins=wins, draws=draws, losses=losses, capped=50-wins-draws-losses,
                  win_rate=wins / 50, simulations=simulations, max_plies=max_plies,
                  seed=seed, promoted=False)
    if hashlib.sha256(champion_path.read_bytes()).hexdigest() != original_hash:
        report['reason'] = 'champion_changed_during_evaluation'
    elif wins >= 30:
        backup = champion_path.with_name(champion_path.stem + '.before_archive_' + original_hash[:12] + '.pth')
        atomic_torch_save(champion_weights, backup)
        atomic_torch_save(candidate_weights, champion_path)
        report.update(promoted=True, backup=str(backup), reason='at_least_30_wins')
    else:
        report['reason'] = 'fewer_than_30_wins'
    suffix = f'.epoch-{epoch}.promotion.json' if epoch is not None else '.promotion.json'
    candidate_path.with_suffix(suffix).write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'archive_promotion': report}), flush=True)
    return report
