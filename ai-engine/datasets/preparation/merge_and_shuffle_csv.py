#!/usr/bin/env python3
"""
Combină intercalat 2M rânduri din CSV-ul de 50M + 1M rânduri din CSV-ul de 17M,
amestecă aleatoriu fiecare bloc de 3M rânduri și scrie rezultatul într-un singur CSV.
"""

import argparse
from config import paths as layout
import csv
import random
import time
from pathlib import Path

STANDARD_HEADER = ["FEN", "Move", "Result", "GameId", "sf_cp", "sf_value"]

def _col_map(fieldnames: list[str] | None) -> dict[str, str]:
    if not fieldnames:
        raise ValueError("CSV fără antet.")
    return {c.strip().lower(): c for c in fieldnames}

def _read_normalized_chunk(reader: csv.DictReader, cmap: dict[str, str], limit: int) -> list[list[str]]:
    fen_c = cmap.get("fen")
    mov_c = cmap.get("move")
    res_c = cmap.get("result")
    gid_c = cmap.get("gameid") or cmap.get("game_id")
    cp_c = cmap.get("sf_cp")
    val_c = cmap.get("sf_value") or cmap.get("stockfishvalue")

    if not fen_c or not mov_c:
        raise ValueError(f"Lipsesc coloanele FEN/Move: {cmap}")

    rows: list[list[str]] = []
    for row in reader:
        fen = (row.get(fen_c) or "").strip()
        mov = (row.get(mov_c) or "").strip()
        if not fen or not mov:
            continue
        res = (row.get(res_c) or "").strip() if res_c else ""
        gid = (row.get(gid_c) or "").strip() if gid_c else ""
        cp = (row.get(cp_c) or "").strip() if cp_c else ""
        val = (row.get(val_c) or "").strip() if val_c else ""
        rows.append([fen, mov, res, gid, cp, val])
        if len(rows) >= limit:
            break
    return rows

def main():
    parser = argparse.ArgumentParser(description="Intercalează și amestecă 50M + 17M CSV într-un singur dataset.")
    parser.add_argument("--csv-50m", type=Path, default=layout.DATA / "labeled/selfplay_sf3000_labeled.csv")
    parser.add_argument("--csv-17m", type=Path, default=layout.DATA / "labeled/lichess_17m_unique_sf8.csv")
    parser.add_argument("--output", type=Path, default=layout.DATA / "labeled/miguel_67m_shuffled.csv")
    parser.add_argument("--chunk-50m", type=int, default=2_000_000, help="Rânduri luate per rundă din 50M")
    parser.add_argument("--chunk-17m", type=int, default=1_000_000, help="Rânduri luate per rundă din 17M")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    t0 = time.time()
    total_written = 0
    round_idx = 0

    print("=" * 72)
    print(f"🔀 COMBINARE & SHUFFLE: {args.chunk_50m:,} (50M) + {args.chunk_17m:,} (17M) per bloc")
    print(f"Ieșire: {args.output}")
    print("=" * 72)

    with args.csv_50m.open("r", encoding="utf-8", errors="replace", newline="") as f50, \
            args.csv_17m.open("r", encoding="utf-8", errors="replace", newline="") as f17, \
            args.output.open("w", encoding="utf-8", newline="") as dst:

        r50 = csv.DictReader(f50)
        r17 = csv.DictReader(f17)
        map50 = _col_map(r50.fieldnames)
        map17 = _col_map(r17.fieldnames)

        writer = csv.writer(dst)
        writer.writerow(STANDARD_HEADER)

        while True:
            batch_50 = _read_normalized_chunk(r50, map50, args.chunk_50m)
            batch_17 = _read_normalized_chunk(r17, map17, args.chunk_17m)

            if not batch_50 and not batch_17:
                break

            round_idx += 1
            combined = batch_50 + batch_17
            rng.shuffle(combined)
            writer.writerows(combined)
            dst.flush()

            total_written += len(combined)
            elapsed = time.time() - t0
            print(
                f"Runda {round_idx:>2} | Scrise în bloc: {len(combined):,} (50M: {len(batch_50):,} + 17M: {len(batch_17):,}) | "
                f"Total: {total_written:,} ({elapsed:.1f}s)",
                flush=True,
            )

    print("\n" + "=" * 72)
    print(f"✅ GATA! Total rânduri amestecate: {total_written:,} → {args.output} ({time.time() - t0:.1f}s)")
    print("=" * 72)

if __name__ == "__main__":
    main()
