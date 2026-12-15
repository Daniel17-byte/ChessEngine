#!/usr/bin/env python3
"""Evaluează pozițiile FEN din CSV folosind Stockfish în paralel pe toate nucleele CPU.

Adaugă coloana `StockfishValue` (float în [-1.0, +1.0] din perspectiva jucătorului la mutare),
normalizată prin tanh(cp / 400.0), ideală pentru antrenarea Value Head-ului din ChessNet.
"""

from __future__ import annotations
from config import paths as layout

import argparse
import atexit
import csv
import math
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Optional

import chess
import chess.engine

PROJECT_ROOT = layout.ROOT
DEFAULT_INPUT_CSV = layout.DATA / "processed/lichess_2500plus_fen_move.csv"
DEFAULT_OUTPUT_CSV = layout.DATA / "labeled/lichess_2500plus_sf_labeled.csv"
DEFAULT_STOCKFISH = "/opt/homebrew/bin/stockfish"

_WORKER_ENGINE: Optional[chess.engine.SimpleEngine] = None
_WORKER_DEPTH: int = 5


def _close_worker():
    global _WORKER_ENGINE
    if _WORKER_ENGINE is not None:
        try:
            _WORKER_ENGINE.quit()
        except Exception:
            pass
        _WORKER_ENGINE = None


def _init_worker(stockfish_path: str, depth: int):
    global _WORKER_ENGINE, _WORKER_DEPTH
    _WORKER_DEPTH = depth
    _WORKER_ENGINE = chess.engine.SimpleEngine.popen_uci(stockfish_path)
    atexit.register(_close_worker)
    try:
        _WORKER_ENGINE.configure({"Threads": 1, "Hash": 32})
    except Exception:
        pass


def _cp_to_value(score: chess.engine.PovScore) -> float:
    """Convertește scorul Stockfish (din perspectiva jucătorului la mutare) în [-1.0, +1.0]."""
    rel = score.relative
    if rel.is_mate():
        mate_in = rel.mate()
        if mate_in is not None and mate_in > 0:
            return 1.0
        return -1.0

    cp = rel.score(mate_score=10000)
    if cp is None:
        return 0.0
    return round(math.tanh(cp / 400.0), 5)


def _evaluate_chunk(rows: list[list[str]], fen_idx: int) -> list[tuple[list[str], float]]:
    global _WORKER_ENGINE, _WORKER_DEPTH
    results: list[tuple[list[str], float]] = []
    if _WORKER_ENGINE is None:
        return results

    limit = chess.engine.Limit(depth=_WORKER_DEPTH)
    for row in rows:
        fen = row[fen_idx]
        try:
            board = chess.Board(fen)
            if board.is_game_over():
                val = -1.0 if board.is_checkmate() else 0.0
            else:
                info = _WORKER_ENGINE.analyse(board, limit)
                score = info.get("score")
                val = _cp_to_value(score) if score is not None else 0.0
            results.append((row, val))
        except Exception:
            continue
    return results


def build_parser() -> argparse.ArgumentParser:
    cpu_count = os.cpu_count() or 4
    parser = argparse.ArgumentParser(description="Etichetează CSV-ul cu evaluări Stockfish în paralel.")
    parser.add_argument("--input-csv", type=Path, default=DEFAULT_INPUT_CSV, help="CSV-ul de intrare")
    parser.add_argument("--output-csv", type=Path, default=DEFAULT_OUTPUT_CSV, help="CSV-ul rezultat cu StockfishValue")
    parser.add_argument("--stockfish", type=str, default=DEFAULT_STOCKFISH, help="Calea către binarul Stockfish")
    parser.add_argument("--depth", type=int, default=5, help="Adâncimea Stockfish (default: 5)")
    parser.add_argument(
        "--workers",
        type=int,
        default=max(1, cpu_count - 1),
        help=f"Număr de procese paralele Stockfish (default: {max(1, cpu_count - 1)})",
    )
    parser.add_argument(
        "--sample-rate",
        type=float,
        default=1.0,
        help="Procentaj din rânduri păstrat (default: 1.0 = 100%% din CSV)",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=0,
        help="Număr maxim de poziții evaluate (default: 0 = toate pozițiile)",
    )
    parser.add_argument("--batch-size", type=int, default=512, help="Poziții per task trimis la worker")
    parser.add_argument("--seed", type=int, default=42, help="Seed pentru eșantionare")
    return parser


def main():
    args = build_parser().parse_args()

    if not args.input_csv.exists():
        print(f"❌ Nu am găsit CSV-ul de intrare: {args.input_csv}", file=sys.stderr)
        sys.exit(1)
    if not os.path.exists(args.stockfish):
        print(f"❌ Nu am găsit Stockfish la: {args.stockfish}", file=sys.stderr)
        sys.exit(1)

    rng = random.Random(args.seed)
    start_time = time.time()

    print("=" * 66)
    print("⚙️  STOCKFISH POSITION LABELER (MULTI-CORE)")
    print("=" * 66)
    print(f"Input      : {args.input_csv}")
    print(f"Output     : {args.output_csv}")
    print(f"Stockfish  : {args.stockfish} (depth={args.depth})")
    print(f"Workers    : {args.workers} procese paralele")
    print(f"Sample rate: {args.sample_rate * 100:.1f}% | Max rows: {'TOATE' if args.max_rows <= 0 else f'{args.max_rows:,}'}")
    print("=" * 66)

    with args.input_csv.open("r", newline="", encoding="utf-8", errors="replace") as src, args.output_csv.open(
            "w", newline="", encoding="utf-8"
    ) as dst:
        reader = csv.reader(src)
        header = next(reader, None)
        if not header or "FEN" not in header:
            print("❌ CSV-ul nu are coloana FEN.", file=sys.stderr)
            sys.exit(1)

        fen_idx = header.index("FEN")
        writer = csv.writer(dst)
        writer.writerow(header + ["StockfishValue"])

        scanned = 0
        written = 0
        next_log = 100_000
        current_batch: list[list[str]] = []
        max_in_flight = args.workers * 4

        pool = ProcessPoolExecutor(
            max_workers=args.workers,
            initializer=_init_worker,
            initargs=(args.stockfish, args.depth),
        )
        futures = []

        def drain_completed(wait_all: bool = False):
            nonlocal written, next_log
            while futures and (wait_all or len(futures) >= max_in_flight):
                fut = futures.pop(0)
                evaluated_rows = fut.result()
                for r, val in evaluated_rows:
                    writer.writerow(r + [val])
                    written += 1

                if written >= next_log:
                    dst.flush()
                    elapsed = time.time() - start_time
                    speed = written / max(elapsed, 1e-6)
                    print(
                        f"Evaluate: {written:,} poziții (din {scanned:,} citite) | "
                        f"Viteză: {speed:.0f} pos/s | Timp: {elapsed / 60:.1f} min"
                    )
                    sys.stdout.flush()
                    next_log += 100_000

        try:
            for row in reader:
                scanned += 1
                if len(row) <= fen_idx:
                    continue

                if args.sample_rate < 1.0 and rng.random() > args.sample_rate:
                    continue

                current_batch.append(row)
                if len(current_batch) >= args.batch_size:
                    futures.append(pool.submit(_evaluate_chunk, current_batch, fen_idx))
                    current_batch = []
                    drain_completed(wait_all=False)

                if args.max_rows > 0 and (written + len(futures) * args.batch_size) >= args.max_rows:
                    break

            if current_batch:
                futures.append(pool.submit(_evaluate_chunk, current_batch, fen_idx))

            drain_completed(wait_all=True)
            dst.flush()
        finally:
            pool.shutdown(wait=True)

    total_time = time.time() - start_time
    print("\n" + "=" * 66)
    print(f"✅ GATA în {total_time / 60:.2f} minute!")
    print(f"Total poziții evaluate și salvate: {written:,} → {args.output_csv}")
    print("=" * 66)


if __name__ == "__main__":
    main()
