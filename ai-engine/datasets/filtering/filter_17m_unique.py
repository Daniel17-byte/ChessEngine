#!/usr/bin/env python3
"""Elimină din CSV-ul de 17M pozițiile FEN care există deja în CSV-ul de 50M."""

import argparse
from config import paths as layout
import csv
import hashlib
import time
from pathlib import Path

def fen_hash(fen: str) -> int:
    board_key = " ".join(fen.split()[:4])
    return int.from_bytes(hashlib.blake2b(board_key.encode("utf-8"), digest_size=16).digest(), "little")

def find_fen_col(fieldnames: list[str] | None) -> str:
    if not fieldnames:
        raise ValueError("CSV-ul nu are antet.")
    for col in fieldnames:
        if col.strip().lower() == "fen":
            return col
    raise ValueError(f"Nu am găsit coloana FEN. Coloane: {fieldnames}")

def main():
    parser = argparse.ArgumentParser(description="Șterge din 17M pozițiile care sunt deja în 50M.")
    parser.add_argument("--base-50m", type=Path, default=layout.DATA / "labeled/selfplay_sf3000_labeled.csv", help="Fișierul de 50M")
    parser.add_argument("--input-17m", type=Path, default=layout.DATA / "labeled/lichess_2500plus_sf_labeled.csv", help="Fișierul de 17M")
    parser.add_argument("--output", type=Path, default=layout.DATA / "labeled/lichess_17m_unique.csv", help="Fișierul rezultat filtrat")
    args = parser.parse_args()

    t0 = time.time()
    seen_50m: set[int] = set()

    print(f"1/2 Încarc hash-urile din {args.base_50m}...")
    with args.base_50m.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        fen_col = find_fen_col(reader.fieldnames)
        for i, row in enumerate(reader, start=1):
            fen = (row.get(fen_col) or "").strip()
            if fen:
                seen_50m.add(fen_hash(fen))
            if i % 5_000_000 == 0:
                print(f"   Citite: {i:,} | Unice indexate: {len(seen_50m):,} ({time.time() - t0:.1f}s)", flush=True)

    print(f"✅ Indexat {len(seen_50m):,} poziții unice în {time.time() - t0:.1f}s.")
    print(f"2/2 Filtrez {args.input_17m} → {args.output}...")

    t1 = time.time()
    total_17m = 0
    kept = 0
    removed = 0

    with args.input_17m.open("r", encoding="utf-8", errors="replace", newline="") as src, \
            args.output.open("w", encoding="utf-8", newline="") as dst:
        reader = csv.DictReader(src)
        fen_col = find_fen_col(reader.fieldnames)
        writer = csv.DictWriter(dst, fieldnames=reader.fieldnames)
        writer.writeheader()

        for row in reader:
            total_17m += 1
            fen = (row.get(fen_col) or "").strip()
            if not fen:
                continue
            if fen_hash(fen) in seen_50m:
                removed += 1
            else:
                writer.writerow(row)
                kept += 1

            if total_17m % 2_000_000 == 0:
                print(
                    f"   Procesate: {total_17m:,} | Păstrate: {kept:,} | Șterse (duplicate): {removed:,} ({time.time() - t1:.1f}s)",
                    flush=True,
                )

    print("\n" + "=" * 68)
    print(f"✅ Gata în {time.time() - t0:.1f} secunde!")
    print(f"Total în 17M         : {total_17m:,}")
    print(f"Șterse (deja în 50M) : {removed:,}")
    print(f"Păstrate (unice noi) : {kept:,} → {args.output}")
    print("=" * 68)

if __name__ == "__main__":
    main()
