#!/usr/bin/env python3
"""
Evaluează modelul (miguelV2_best.pth) pe TOATE puzzle-urile din lichess_db_puzzle.csv
în mod streaming (fără consum de RAM) și cu inferență batched pe GPU (MPS/CUDA).
"""
from config import paths as layout

import argparse
import csv
import json
import math
import time
from collections import defaultdict
from pathlib import Path

import chess
import numpy as np
import torch

from training.common.encoding import HAS_CYTHON_BATCH, cy_encode_board_batch, encode_board_array
from core.chess_ai import ChessAI, inference_policy, move_list
from models.chess_net import load_chessnet_auto

DEFAULT_PUZZLE_CSV = layout.PUZZLE_CSV

def estimate_puzzle_elo_from_buckets(buckets: dict[int, list[int]]) -> int:
    """Estimează ratingul tactic (MLE) din bucket-urile de rating [solved, total]."""
    if not buckets:
        return 1000
    best_elo = 1000
    best_ll = float("-inf")
    for candidate in range(400, 3501, 5):
        ll = 0.0
        for mid_rating, (solved, total) in buckets.items():
            if total == 0:
                continue
            expected = 1.0 / (1.0 + 10.0 ** ((mid_rating - candidate) / 400.0))
            expected = min(max(expected, 1e-6), 1.0 - 1e-6)
            ll += solved * math.log(expected) + (total - solved) * math.log(1.0 - expected)
        if ll > best_ll:
            best_ll = ll
            best_elo = candidate
    return best_elo

@torch.inference_mode()
def predict_batch_moves(model, device, move2idx: dict[str, int], idx2move: list[str], boards: list[chess.Board]) -> list[chess.Move | None]:
    if not boards:
        return []
    if HAS_CYTHON_BATCH:
        x_np = cy_encode_board_batch(boards)
    else:
        x_np = np.stack([encode_board_array(b) for b in boards], axis=0)

    x = torch.from_numpy(x_np).to(device)
    logits, _ = model(x)
    logits_cpu = logits.cpu().numpy()

    chosen: list[chess.Move | None] = []
    extend = idx2move is move_list or idx2move == move_list
    if extend:
        move2idx = inference_policy.mapping
    for i, board in enumerate(boards):
        row_logits = inference_policy.extend(board, logits_cpu[i]) if extend else logits_cpu[i]
        best_mv = None
        best_score = -1e30
        for mv in board.legal_moves:
            idx = move2idx.get(mv.uci())
            if idx is not None and 0 <= idx < len(row_logits):
                sc = row_logits[idx]
                if sc > best_score:
                    best_score = sc
                    best_mv = mv
        chosen.append(best_mv)
    return chosen

def run_batched_model(csv_path: Path, bot: ChessAI, batch_size: int, min_rating: int, max_rating: int, theme: str | None, max_puzzles: int, log_every: int, out_json: Path):
    t0 = time.time()
    solved_total = 0
    processed_total = 0
    moves_ok_total = 0
    moves_all_total = 0
    buckets: dict[int, list[int]] = defaultdict(lambda: [0, 0])  # mid_rating -> [solved, total]
    next_log = log_every

    # Starea fiecărui puzzle activ din batch-ul curent
    active = []

    def finalize_puzzle(p_state: dict):
        nonlocal solved_total, processed_total, next_log
        processed_total += 1
        if p_state["solved"]:
            solved_total += 1
        b_mid = (p_state["rating"] // 100) * 100 + 50
        buckets[b_mid][1] += 1
        if p_state["solved"]:
            buckets[b_mid][0] += 1

        if processed_total >= next_log:
            elapsed = time.time() - t0
            speed = processed_total / max(elapsed, 1e-6)
            acc = (solved_total / processed_total) * 100.0
            elo = estimate_puzzle_elo_from_buckets(buckets)
            print(
                f"Puzzle-uri: {processed_total:,} | Rezolvate: {solved_total:,} ({acc:5.2f}%) | "
                f"Mutări: {moves_ok_total:,}/{moves_all_total:,} | Puzzle ELO: {elo} | "
                f"Viteză: {speed:,.0f} puz/s | Timp: {elapsed/60:.1f} min",
                flush=True,
            )
            next_log += log_every

    with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        enqueued = 0

        while True:
            # Umplem batch-ul până la batch_size
            while len(active) < batch_size and (max_puzzles <= 0 or enqueued < max_puzzles):
                row = next(reader, None)
                if row is None:
                    break
                try:
                    rating = int(row["Rating"])
                except (ValueError, KeyError):
                    continue
                if not (min_rating <= rating <= max_rating):
                    continue
                if theme and theme.lower() not in row.get("Themes", "").lower():
                    continue
                moves = row.get("Moves", "").strip().split()
                if len(moves) < 2:
                    continue

                board = chess.Board(row["FEN"])
                board.push_uci(moves[0])
                enqueued += 1
                active.append({
                    "board": board,
                    "moves": moves,
                    "step": 1,
                    "rating": rating,
                    "solved": True,
                })

            if not active:
                break

            boards = [p["board"] for p in active]
            preds = predict_batch_moves(bot.model, bot.device, bot.move_to_idx, bot.idx_to_move, boards)

            still_active = []
            for p, pred in zip(active, preds):
                expected_uci = p["moves"][p["step"]]
                moves_all_total += 1
                if pred is None or pred not in p["board"].legal_moves:
                    p["solved"] = False
                    finalize_puzzle(p)
                    continue

                p["board"].push(pred)
                if pred.uci() == expected_uci or p["board"].is_checkmate():
                    moves_ok_total += 1
                    if p["board"].is_checkmate() or p["step"] + 1 >= len(p["moves"]):
                        p["solved"] = True
                        finalize_puzzle(p)
                    else:
                        # Aplicăm răspunsul adversarului (step + 1) și trecem la următoarea mutare a botului
                        p["board"].push_uci(p["moves"][p["step"] + 1])
                        p["step"] += 2
                        if p["step"] >= len(p["moves"]):
                            p["solved"] = True
                            finalize_puzzle(p)
                        else:
                            still_active.append(p)
                else:
                    p["solved"] = False
                    finalize_puzzle(p)

            active = still_active

    final_elo = estimate_puzzle_elo_from_buckets(buckets)
    elapsed = time.time() - t0
    print("\n" + "=" * 78)
    print(f"🏆 REZULTAT FINAL PE TOATE PUZZLE-URILE — {bot.model_path}")
    print("=" * 78)
    print(f"Total puzzle-uri  : {processed_total:,}")
    print(f"Rezolvate complet : {solved_total:,} / {processed_total:,} ({solved_total / max(processed_total, 1) * 100:.2f}%)")
    print(f"Acuratețe mutări  : {moves_ok_total:,} / {moves_all_total:,} ({moves_ok_total / max(moves_all_total, 1) * 100:.2f}%)")
    print(f"Rating Puzzle ELO : {final_elo}")
    print(f"Timp total        : {elapsed/60:.1f} min ({processed_total / max(elapsed, 1e-6):,.0f} puzzle-uri/s)")
    print("-" * 78)

    # Grupare pe intervale de 200 Elo pentru afișare curată
    merged_200 = defaultdict(lambda: [0, 0])
    for mid, (s, t) in buckets.items():
        low = ((mid - 50) // 200) * 200
        merged_200[low][0] += s
        merged_200[low][1] += t

    print(f"{'Interval Rating':<18} {'Rezolvate':<18} {'Procent'}")
    for low in sorted(merged_200.keys()):
        s, t = merged_200[low]
        print(f"{low}-{low+199:<13} {s:>8,} / {t:<8,} {s / max(t, 1) * 100:5.1f}%")
    print("=" * 78)

    out_json.parent.mkdir(exist_ok=True, parents=True)
    out_json.write_text(
        json.dumps(
            {
                "model": str(bot.model_path),
                "strategy": "model_batched",
                "total": processed_total,
                "solved": solved_total,
                "puzzle_elo": final_elo,
                "buckets": {f"{k}-{k+199}": {"solved": v[0], "total": v[1]} for k, v in sorted(merged_200.items())},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        )

def main():
    parser = argparse.ArgumentParser(description="Rezolvă toate puzzle-urile din Lichess DB cu inferență batched.")
    parser.add_argument("--csv", type=Path, default=DEFAULT_PUZZLE_CSV, help="Calea către lichess_db_puzzle.csv")
    parser.add_argument("--model-path", type=str, default=str(layout.PRODUCTION / "miguelV2_best.pth"), help="Modelul .pth")
    parser.add_argument("--batch-size", type=int, default=512, help="Poziții evaluate simultan pe GPU (default: 512)")
    parser.add_argument("--min-rating", type=int, default=0, help="Rating minim puzzle")
    parser.add_argument("--max-rating", type=int, default=4000, help="Rating maxim puzzle")
    parser.add_argument("--theme", type=str, default=None, help="Filtru opțional pe temă (ex: mateIn2, fork)")
    parser.add_argument("--max-puzzles", type=int, default=0, help="Limită opțională (0 = TOATE din CSV)")
    parser.add_argument("--log-every", type=int, default=25_000, help="Frecvență afișare progres")
    parser.add_argument("--output", type=Path, default=layout.OUTPUTS / "reports/puzzle_all_results.json", help="Raport final JSON")
    args = parser.parse_args()

    if not args.csv.exists():
        raise FileNotFoundError(f"Nu am găsit CSV-ul: {args.csv}")

    bot = ChessAI(default_strategy="model", load_model_from_disk=False)
    bot.model_path = args.model_path
    bot.model = load_chessnet_auto(args.model_path, len(bot.idx_to_move), bot.device)
    bot.model.eval()
    bot.epsilon = 0.0

    print("=" * 78)
    print(f"🧩 LICHESS FULL PUZZLE BENCHMARK — {args.model_path} (Device: {bot.device})")
    print(f"Fișier: {args.csv} | Batch size: {args.batch_size}")
    print("=" * 78)

    run_batched_model(
        csv_path=args.csv,
        bot=bot,
        batch_size=args.batch_size,
        min_rating=args.min_rating,
        max_rating=args.max_rating,
        theme=args.theme,
        max_puzzles=args.max_puzzles,
        log_every=args.log_every,
        out_json=args.output,
    )

if __name__ == "__main__":
    main()

