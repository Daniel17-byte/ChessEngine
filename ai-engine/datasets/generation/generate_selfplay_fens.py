#!/usr/bin/env python3
"""
Generează 50.000.000 de poziții FEN unice din partide reale de self-play
(exact 25.000.000 cu Albul la mutare și 25.000.000 cu Negrul la mutare),
folosind batching de 32 de partide simultan per worker, epsilon=0.20 și hash 128-bit.
"""
from config import paths as layout

import argparse
import csv
import hashlib
import json
import multiprocessing as mp
import os
import random
import time
import uuid
from pathlib import Path

import chess
import numpy as np
import torch

from training.common.encoding import encode_board_array
from models.chess_net import load_chessnet_auto

try:
    from fastgame.board_encode import encode_board_batch as cy_encode_board_batch
    HAS_CYTHON_BATCH = True
except ImportError:
    cy_encode_board_batch = None
    HAS_CYTHON_BATCH = False

with open(layout.MAPPING, "r", encoding="utf-8") as f:
    MOVE_LIST = json.load(f)
MOVE_TO_IDX = {m: i for i, m in enumerate(MOVE_LIST)}
N_MOVES = len(MOVE_LIST)


def _init_worker(model_path: str, epsilon: float, max_plies: int, batch_games: int, seed_base: int):
    global _model, _epsilon, _max_plies, _batch_games, _rng
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)

    device = torch.device("cpu")
    _model = load_chessnet_auto(model_path, N_MOVES, device)
    _model.eval()

    _epsilon = epsilon
    _max_plies = max_plies
    _batch_games = batch_games
    _rng = random.Random(seed_base + os.getpid() * 9973)


@torch.inference_mode()
def _play_parallel_games_batch(_task_id: int):
    """Joacă `_batch_games` (ex: 32) partide simultan în batch-uri PyTorch pe CPU."""
    boards = [chess.Board() for _ in range(_batch_games)]
    trajectories = [[] for _ in range(_batch_games)]
    game_ids = [uuid.uuid4().hex for _ in range(_batch_games)]
    plies = [0] * _batch_games
    active = list(range(_batch_games))

    while active:
        still_active = []
        eval_indices = []
        eval_boards = []
        eval_legals = []

        for idx in active:
            b = boards[idx]
            if plies[idx] >= _max_plies or b.is_game_over(claim_draw=True):
                continue
            legal = list(b.legal_moves)
            if not legal:
                continue
            still_active.append(idx)
            eval_indices.append(idx)
            eval_boards.append(b)
            eval_legals.append(legal)

        if not eval_boards:
            break

        # Encodează toate tablele active dintr-o singură trecere (Cython fast path)
        if HAS_CYTHON_BATCH:
            x_np = cy_encode_board_batch(eval_boards)
        else:
            x_np = np.stack([encode_board_array(b) for b in eval_boards], axis=0)

        x_tensor = torch.from_numpy(x_np).to(dtype=torch.float32)
        logits, _ = _model(x_tensor)
        scores_batch = logits.numpy()

        for row_i, g_idx in enumerate(eval_indices):
            b = eval_boards[row_i]
            legal = eval_legals[row_i]
            scores = scores_batch[row_i]

            best_mv = legal[0]
            best_score = -1e9
            for mv in legal:
                m_idx = MOVE_TO_IDX.get(mv.uci())
                if m_idx is not None:
                    sc = float(scores[m_idx])
                    if sc > best_score:
                        best_score = sc
                        best_mv = mv

            # Salvăm poziția curentă (după primele 2 semi-mutări)
            if plies[g_idx] >= 2:
                trajectories[g_idx].append((b.fen(), best_mv.uci(), b.turn == chess.WHITE))

            # Aplicăm epsilon = 20% pentru diversitate în partidă
            if _rng.random() < _epsilon:
                played_mv = _rng.choice(legal)
            else:
                played_mv = best_mv

            b.push(played_mv)
            plies[g_idx] += 1

        active = still_active

    rows = []
    for g_idx in range(_batch_games):
        outcome = boards[g_idx].outcome(claim_draw=True)
        if outcome is None or outcome.winner is None:
            res_str = "1/2-1/2"
        elif outcome.winner == chess.WHITE:
            res_str = "1-0"
        else:
            res_str = "0-1"

        gid = game_ids[g_idx]
        for fen, mv_uci, is_white in trajectories[g_idx]:
            rows.append((fen, mv_uci, res_str, gid, is_white))

    return rows


def main():
    parser = argparse.ArgumentParser(description="Generează 50M poziții FEN unice din self-play (25M Alb + 25M Negru)")
    parser.add_argument("--model-path", default=str(layout.PRODUCTION / "norisor.pth"), help="Modelul folosit (default: norisor.pth)")
    parser.add_argument("--output", default=str(layout.DATA / "selfplay/selfplay_50m_fen_move.csv"), help="Fișierul CSV de ieșire")
    parser.add_argument("--target-white", type=int, default=25_000_000, help="Țintă poziții cu Albul la mutare")
    parser.add_argument("--target-black", type=int, default=25_000_000, help="Țintă poziții cu Negrul la mutare")
    parser.add_argument("--epsilon", type=float, default=0.20, help="Probabilitate mutare exploratorie (default: 0.20)")
    parser.add_argument("--max-plies", type=int, default=180, help="Limită semi-mutări per partidă")
    parser.add_argument("--batch-games", type=int, default=32, help="Partide jucate simultan în batch per worker")
    parser.add_argument("--workers", type=int, default=6, help="Procese paralele CPU (6 = ~55-65%% CPU)")
    args = parser.parse_args()

    out_path = Path(args.output)
    white_count = 0
    black_count = 0
    seen_hashes = set()

    # Reluare automată dacă fișierul există deja
    if out_path.exists() and out_path.stat().st_size > 0:
        print(f"♻️ Fișierul {out_path} există deja — încarc pozițiile existente pentru reluare și unicitate...")
        with out_path.open("r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if not row:
                    continue
                parts = row[0].split()
                if len(parts) >= 4:
                    if parts[1] == "w":
                        white_count += 1
                    elif parts[1] == "b":
                        black_count += 1
                    board_key = " ".join(parts[:4])
                    h = int.from_bytes(hashlib.blake2b(board_key.encode(), digest_size=16).digest(), "little")
                    seen_hashes.add(h)
        print(f"   Reluat de la: Alb = {white_count:,} | Negru = {black_count:,} | Unice în memorie: {len(seen_hashes):,}")

    mode = "a" if out_path.exists() and out_path.stat().st_size > 0 else "w"
    total_target = args.target_white + args.target_black
    start_time = time.time()
    start_total = white_count + black_count
    next_log = start_total + 100_000

    print("=" * 74)
    print(f"🚀 GENERARE SELF-PLAY BATCHED: {args.target_white:,} Alb + {args.target_black:,} Negru = {total_target:,} FEN")
    print(f"Model: {args.model_path} | Epsilon: {args.epsilon*100:.0f}% | Workers: {args.workers} × {args.batch_games} partide | Cython: {HAS_CYTHON_BATCH}")
    print("=" * 74)

    with out_path.open(mode, newline="", encoding="utf-8") as dst:
        writer = csv.writer(dst)
        if mode == "w":
            writer.writerow(["fen", "move", "result", "game_id"])

        ctx = mp.get_context("spawn")
        with ctx.Pool(
                processes=args.workers,
                initializer=_init_worker,
                initargs=(args.model_path, args.epsilon, args.max_plies, args.batch_games, 12345),
        ) as pool:

            def task_generator():
                task_id = 0
                while white_count < args.target_white or black_count < args.target_black:
                    task_id += 1
                    yield task_id

            for batch_rows in pool.imap_unordered(_play_parallel_games_batch, task_generator(), chunksize=1):
                if white_count >= args.target_white and black_count >= args.target_black:
                    break

                to_write = []
                for fen, mv_uci, res_str, game_id, is_white in batch_rows:
                    if is_white and white_count >= args.target_white:
                        continue
                    if not is_white and black_count >= args.target_black:
                        continue

                    board_key = " ".join(fen.split()[:4])
                    h = int.from_bytes(hashlib.blake2b(board_key.encode(), digest_size=16).digest(), "little")
                    if h in seen_hashes:
                        continue
                    seen_hashes.add(h)

                    to_write.append((fen, mv_uci, res_str, game_id))
                    if is_white:
                        white_count += 1
                    else:
                        black_count += 1

                    if white_count >= args.target_white and black_count >= args.target_black:
                        break

                if to_write:
                    writer.writerows(to_write)

                current_total = white_count + black_count
                if current_total >= next_log:
                    dst.flush()
                    elapsed = time.time() - start_time
                    speed = (current_total - start_total) / max(elapsed, 1e-6)
                    rem_min = ((total_target - current_total) / max(speed, 1.0)) / 60.0
                    print(
                        f"Total: {current_total:,}/{total_target:,} ({current_total/total_target*100:.2f}%) | "
                        f"Alb: {white_count:,} | Negru: {black_count:,} | "
                        f"Viteză: {speed:,.0f} pos/s | ETA: {rem_min:.1f} min",
                        flush=True,
                    )
                    next_log += 100_000

        dst.flush()

    elapsed = time.time() - start_time
    print("\n" + "=" * 74)
    print(f"✅ GATA! Timp total: {elapsed/60:.1f} min")
    print(f"Poziții Alb  : {white_count:,}")
    print(f"Poziții Negru: {black_count:,}")
    print(f"Fișier salvat: {out_path}")
    print("=" * 74)


if __name__ == "__main__":
    main()
