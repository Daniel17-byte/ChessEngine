"""Evaluate each ArchiveAlpha epoch against the current champion."""
from config import paths as layout
import time
import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import random

import numpy as np
import torch
from models.chess_net import ChessNet


def check_paths(candidate, checkpoint, champion):
    champion = Path(champion).resolve()
    if not champion.is_file():
        raise ValueError(f'Champion weights not found: {champion}')
    for path in (candidate, checkpoint, Path(candidate).with_name(Path(candidate).stem + '_best' + Path(candidate).suffix)):
        resolved = Path(path).resolve()
        if resolved == champion or (resolved.exists() and resolved.samefile(champion)):
            raise ValueError('Training outputs must be separate from the champion')


def evaluate_and_promote(candidate_path, champion_path, simulations=64, max_plies=400, seed=1234, epoch=None, workers=1):
    # Evaluation must not change the next epoch's training randomness.
    python_rng, numpy_rng = random.getstate(), np.random.get_state()
    previous_threads = torch.get_num_threads()
    try:
        torch.set_num_threads(1)
        with torch.random.fork_rng(devices=[]):
            return _evaluate(candidate_path, champion_path, simulations, max_plies, seed, epoch, workers)
    finally:
        torch.set_num_threads(previous_threads)
        random.setstate(python_rng)
        np.random.set_state(numpy_rng)


def _evaluate(candidate_path, champion_path, simulations, max_plies, seed, epoch, workers):
    from training.mirror_match.trainer import gating_match
    from training.common.checkpoints import atomic_torch_save

    candidate_path, champion_path = Path(candidate_path), Path(champion_path)
    if candidate_path.resolve() == champion_path.resolve():
        raise ValueError('Candidate and champion must be separate files')
    moves = json.loads(layout.MAPPING.read_text())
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
    started = time.perf_counter()
    if workers == 1:
        _, wins, draws, losses = gating_match(*models, games=50, simulations=simulations,
                                             opening_plies=6, max_plies=max_plies)
    else:
        wins = draws = losses = capped = 0
        with ProcessPoolExecutor(max_workers=min(workers,25), mp_context=mp.get_context('spawn'),
                                 initializer=_init_match_worker,
                                 initargs=(candidate_weights,champion_weights,len(moves),simulations,max_plies)) as pool:
            for i, results in enumerate(pool.map(_play_pair, [seed + pair for pair in range(25)])):
                for color,result in zip((True,False),results):
                    if result == '*': capped += 1
                    elif result == '1/2-1/2': draws += 1
                    elif (result == '1-0') == color: wins += 1
                    else: losses += 1
                elapsed=time.perf_counter()-started
                print(json.dumps({'gating_progress':dict(played=(i+1)*2,of=50,w=wins,d=draws,l=losses,capped=capped,
                    elapsed_s=round(elapsed,1),eta_s=round(elapsed/(i+1)*(24-i),1))}),flush=True)
    report = dict(duration_s=round(time.perf_counter()-started,2), workers=workers, epoch=epoch, candidate=str(candidate_path), champion=str(champion_path),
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


def _init_match_worker(candidate, champion, n_moves, simulations, max_plies):
    global _searches, _settings
    from training.mirror_match.trainer import freeze_for_inference, make_mcts
    torch.set_num_threads(1)
    _searches=[]
    for weights in (candidate,champion):
        model=ChessNet(n_moves).eval();model.load_state_dict(weights)
        _searches.append(make_mcts(freeze_for_inference(model)))
    _settings=(simulations,max_plies)


def _play_pair(seed):
    from training.mirror_match.trainer import play_match_game
    from training.reinforcement.training_game import TrainingGame
    results=[]
    for color in (True,False):
        random.seed(seed);np.random.seed(seed);torch.manual_seed(seed)
        results.append(play_match_game(*_searches,TrainingGame(),_settings[0],color,6,_settings[1]))
    return results
