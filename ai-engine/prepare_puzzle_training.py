#!/usr/bin/env python3
"""
Extrage TOATE puzzle-urile din lichess_db_puzzle.csv într-un CSV de antrenament
compatibil cu train_csv_danibot.py (FEN, Move, Result, GameId, sf_cp, sf_value),
folosind procesare pe blocuri (streaming) pentru consum minim de RAM.
"""

import argparse
import csv
import random
import time
from pathlib import Path
import chess

DEFAULT_PUZZLE_CSV = Path("/Users/daniellungu/Desktop/ChessEngine/ChessEngine/ai-engine/training-data/lichess_db_puzzle.csv")

def main():
    parser = argparse.ArgumentParser(description="Extrage TOATE puzzle-urile din Lichess DB pentru fine-tuning.")
    parser.add_argument("--input", type=Path, default=DEFAULT_PUZZLE_CSV)
    parser.add_argument("--output", type=Path, default=Path("puzzles_all_finetune.csv"))
    parser.add_argument("--chunk-size", type=int, default=500_000, help="Dimensiune bloc pentru shuffle în RAM")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    t0 = time.time()
    rng = random.Random(args.seed)
    buffer = []
    puzzles_used = 0
    total_positions = 0

    print(f"📖 Procesez TOATE puzzle-urile din {args.input} → {args.output}...")
    with args.input.open("r", encoding="utf-8", errors="replace", newline="") as f, \
            args.output.open("w", encoding="utf-8", newline="") as out:

        reader = csv.DictReader(f)
        writer = csv.writer(out)
        writer.writerow(["FEN", "Move", "Result", "GameId", "sf_cp", "sf_value"])

        for row in reader:
            themes_low = row.get("Themes", "").lower()
            is_mate = "mate" in themes_low

            moves = row.get("Moves", "").strip().split()
            if len(moves) < 2:
                continue

            try:
                board = chess.Board(row["FEN"])
                board.push_uci(moves[0])
            except ValueError:
                continue

            pid = row.get("PuzzleId", f"puz_{puzzles_used}")
            valid_puzzle = False

            for step in range(1, len(moves)):
                mv_uci = moves[step]
                try:
                    mv = chess.Move.from_uci(mv_uci)
                except ValueError:
                    break
                if mv not in board.legal_moves:
                    break

                if step % 2 == 1:
                    rem_steps = len(moves) - step
                    if is_mate:
                        sf_val = min(1.0, 0.998 - 0.002 * (rem_steps // 2))
                        sf_cp = 9500
                    else:
                        sf_val = 0.94
                        sf_cp = 700

                    buffer.append([
                        board.fen(),
                        mv_uci,
                        "1-0" if board.turn == chess.WHITE else "0-1",
                        f"puz_{pid}",
                        sf_cp,
                        round(sf_val, 5),
                    ])
                    valid_puzzle = True

                board.push(mv)

            if valid_puzzle:
                puzzles_used += 1
                if puzzles_used % 500_000 == 0:
                    print(
                        f"   Puzzle-uri: {puzzles_used:,} | Poziții generate: {total_positions + len(buffer):,} ({time.time() - t0:.1f}s)",
                        flush=True,
                    )

            if len(buffer) >= args.chunk_size:
                rng.shuffle(buffer)
                writer.writerows(buffer)
                total_positions += len(buffer)
                buffer.clear()

        if buffer:
            rng.shuffle(buffer)
            writer.writerows(buffer)
            total_positions += len(buffer)
            buffer.clear()

    print("=" * 72)
    print(f"✅ GATA! {total_positions:,} poziții din TOATE cele {puzzles_used:,} puzzle-uri → {args.output} ({time.time() - t0:.1f}s)")
    print("=" * 72)

if __name__ == "__main__":
    main()
