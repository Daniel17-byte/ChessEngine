"""Deterministic paired-opening policy benchmark. No Elo conversion or promotion."""
from config import paths as layout
import argparse
import hashlib
import json
import os
import random
from pathlib import Path
import tempfile
import time

import chess
import torch
from training.common.encoding import encode_board_array
from models.chess_net import ChessNet
from models.model_registry import digest
from search.mcts import MCTS

OPENINGS = [[], ['e2e4', 'e7e5', 'g1f3', 'b8c6'],
            ['d2d4', 'd7d5', 'c2c4', 'e7e6'], ['c2c4', 'e7e5', 'b1c3', 'g8f6'],
            ['e2e4', 'c7c5', 'g1f3', 'd7d6'], ['e2e4', 'e7e6', 'd2d4', 'd7d5'],
            ['e2e4', 'c7c6', 'd2d4', 'd7d5'], ['d2d4', 'g8f6', 'c2c4', 'g7g6'],
            ['d2d4', 'd7d5', 'c2c4', 'c7c6'], ['g1f3', 'd7d5', 'g2g3', 'g8f6'],
            ['e2e4', 'e7e5', 'f1c4', 'g8f6'], ['d2d4', 'f7f5', 'g2g3', 'g8f6']]


def save_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(report, output, allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def play_game(board, candidate_white, candidate, baseline, max_plies):
    moves = []
    timings = {'candidate': [], 'baseline': []}
    while not board.is_game_over(claim_draw=True) and len(moves) < max_plies:
        name = 'candidate' if board.turn == candidate_white else 'baseline'
        start = time.perf_counter()
        move = (candidate if name == 'candidate' else baseline)(board)
        timings[name].append(time.perf_counter() - start)
        if move not in board.legal_moves:
            raise ValueError(f'{name} returned an illegal move')
        board.push(move)
        moves.append(move.uci())
    outcome = board.outcome(claim_draw=True)
    capped = outcome is None
    result = 'capped' if capped else ('draw' if outcome.winner is None else 'win' if outcome.winner == candidate_white else 'loss')
    return {'candidate_color': 'white' if candidate_white else 'black', 'result': result,
            'termination': 'ply_limit' if capped else outcome.termination.name.lower(),
            'moves': moves, 'final_fen': board.fen(),
            'timings': {name: {'moves': len(values), 'seconds': sum(values)} for name, values in timings.items()}}


def summarize(games):
    counts = {result: sum(game['result'] == result for game in games) for result in ['win', 'draw', 'loss', 'capped']}
    finished = counts['win'] + counts['draw'] + counts['loss']
    # Capped games are unscored, never silently treated as chess draws.
    return {**counts, 'games_played': len(games), 'scored_games': finished,
            'score': (counts['win'] + .5 * counts['draw']) / finished if finished else None}


def pair_statistics(games):
    groups = {}
    points = {'win': 1.0, 'draw': .5, 'loss': 0.0}
    for game in games:
        if 'opening_index' in game:
            groups.setdefault(game['opening_index'], []).append(game)
    scores = []
    for pair in groups.values():
        if len(pair) == 2 and {g['candidate_color'] for g in pair} == {'white', 'black'} and all(g['result'] in points for g in pair):
            scores.append(sum(points[g['result']] for g in pair) / 2)
    result = {'complete_scored_pairs': len(scores), 'excluded_pairs': len(groups) - len(scores),
              'mean_score': sum(scores) / len(scores) if scores else None,
              'bootstrap_95': None, 'method': 'percentile bootstrap of opening-pair scores; 2000 resamples; seed 1729'}
    if len(scores) >= 4:
        rng = random.Random(1729)
        samples = sorted(sum(rng.choices(scores, k=len(scores))) / len(scores) for _ in range(2000))
        result['bootstrap_95'] = [samples[49], samples[1949]]
    return result


def mcts_player(path, moves, simulations):
    model = ChessNet(len(moves)).eval()
    model.load_state_dict(torch.load(path, map_location='cpu', weights_only=True), strict=True)
    def check_output(module, args, output):
        if any(not torch.isfinite(tensor).all() for tensor in output):
            raise ValueError('Non-finite model output during MCTS')
    model.register_forward_hook(check_output)
    engine = MCTS(model, torch.device('cpu'), {move: i for i, move in enumerate(moves)},
                  moves, encode_board_array, reuse_tree=False)
    def select(board):
        return engine.search(board, simulations=simulations, add_noise=False)
    def reset():
        engine.clear_cache()
        engine.reset_tree()
    select.reset = reset
    return select


def policy_player(path, moves):
    model = ChessNet(len(moves)).eval()
    model.load_state_dict(torch.load(path, map_location='cpu', weights_only=True), strict=True)
    mapping = {uci: i for i, uci in enumerate(moves)}
    def select(board):
        with torch.inference_mode():
            logits, _ = model(torch.from_numpy(encode_board_array(board)).unsqueeze(0))
        if not torch.isfinite(logits).all():
            raise ValueError("Model produced non-finite policy logits")
        legal = sorted(board.legal_moves, key=lambda move: move.uci())
        if any(move.uci() not in mapping for move in legal):
            raise ValueError('Move mapping does not cover legal moves')
        return max(legal, key=lambda move: float(logits[0, mapping[move.uci()]]))
    return select


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--mapping', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--pairs', type=int, default=4, choices=range(1, len(OPENINGS) + 1))
    parser.add_argument('--max-plies', type=int, default=200, choices=range(1, 401))
    parser.add_argument('--mode', choices=['policy', 'mcts'], default='policy')
    parser.add_argument('--simulations', type=int, default=64, choices=range(1, 257))
    args = parser.parse_args()
    torch.set_num_threads(1)
    torch.manual_seed(0)
    random.seed(0)
    torch.use_deterministic_algorithms(True)
    moves = json.loads(args.mapping.read_text())
    factory = (lambda path: mcts_player(path, moves, args.simulations)) if args.mode == 'mcts' else (lambda path: policy_player(path, moves))
    candidate, baseline = factory(args.candidate), factory(args.baseline)
    report = {'protocol': 'paired-search-v2', 'mode': args.mode, 'simulations': args.simulations if args.mode == 'mcts' else None, 'device': 'cpu', 'threads': 1,
              'budget': f'{args.simulations} MCTS simulations per move; no root noise or tree reuse; cache reset per game' if args.mode == 'mcts' else 'one policy forward pass per move; no search',
              'torch_version': str(torch.__version__), 'chess_version': chess.__version__,
              'source_hashes': {name: digest(layout.ROOT / name) for name in ['evaluation/tournaments/compare_models.py', 'models/chess_net.py', 'training/archive_alpha/trainer.py', 'search/mcts.py']},
              'candidate_sha256': digest(args.candidate), 'baseline_sha256': digest(args.baseline),
              'mapping_sha256': digest(args.mapping), 'max_plies': args.max_plies,
              'openings': OPENINGS[:args.pairs], 'games': []}
    report['suite_sha256'] = hashlib.sha256(json.dumps(report['openings']).encode()).hexdigest()
    save_report(args.output, report)
    for opening_index, opening in enumerate(report['openings']):
        for color in [chess.WHITE, chess.BLACK]:
            for player in [candidate, baseline]:
                if hasattr(player, 'reset'): player.reset()
            board = chess.Board()
            for move in opening: board.push_uci(move)
            start_fen = board.fen()
            game = play_game(board, color, candidate, baseline, args.max_plies)
            game['start_fen'] = start_fen
            game['opening_index'] = opening_index
            report['games'].append(game)
            report['summary'] = {**summarize(report['games']), 'pairs': pair_statistics(report['games'])}
            save_report(args.output, report)
    print(json.dumps(report['summary']))


if __name__ == '__main__': main()
