#!/usr/bin/env python3
"""Deduplicate a FEN/Move CSV with low RAM usage using 64-bit blake2b hashes."""

from __future__ import annotations
from config import paths as layout

import argparse
import csv
import hashlib
import shutil
import sys
import time
from pathlib import Path
from typing import Iterable, Optional


PROJECT_ROOT = layout.ROOT
DEFAULT_INPUT_CSV = layout.DATA / "processed/lichess_2500plus_fen_move.csv"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Keep only unique rows from a FEN/Move CSV (low-memory version)."
    )
    parser.add_argument(
        "--input-csv",
        type=Path,
        default=DEFAULT_INPUT_CSV,
        help=f"Input CSV path (default: {DEFAULT_INPUT_CSV})",
    )
    parser.add_argument(
        "--output-csv",
        type=Path,
        default=None,
        help="Output CSV path. If omitted, writes <input>_unique.csv unless --in-place is used.",
    )
    parser.add_argument(
        "--dedupe-by",
        choices=["fen_move", "fen", "move"],
        default="fen_move",
        help="How uniqueness is determined: fen_move (default), fen, or move.",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="Replace the input file safely via a temporary file.",
    )
    parser.add_argument(
        "--backup",
        action="store_true",
        help="Create a .bak copy before replacing the input file when using --in-place.",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=500_000,
        help="Print progress every N scanned rows (0 disables progress output).",
    )
    parser.add_argument(
        "--encoding",
        default="utf-8",
        help="File encoding used for input/output (default: utf-8)",
    )
    return parser


def default_output_path(input_csv: Path) -> Path:
    return input_csv.with_name(f"{input_csv.stem}_unique{input_csv.suffix}")


def hash_key(fen: str, move: str, mode: str) -> int:
    """Generează un hash întreg de 64 de biți (8 bytes) pentru consum minim de RAM."""
    if mode == "fen":
        payload = fen.encode("utf-8")
    elif mode == "move":
        payload = move.encode("utf-8")
    else:
        payload = f"{fen}|{move}".encode("utf-8")
    digest = hashlib.blake2b(payload, digest_size=8).digest()
    return int.from_bytes(digest, "little")


def validate_columns(header: Optional[Iterable[str]]) -> tuple[int, int]:
    cols = list(header or [])
    if "FEN" not in cols or "Move" not in cols:
        print("Input CSV is missing required columns: FEN, Move", file=sys.stderr)
        raise SystemExit(1)
    return cols.index("FEN"), cols.index("Move")


def dedupe_csv(
        input_csv: Path,
        output_csv: Path,
        mode: str,
        progress_every: int,
        encoding: str,
) -> tuple[int, int]:
    start_time = time.time()
    scanned_rows = 0
    kept_rows = 0
    seen: set[int] = set()

    output_csv.parent.mkdir(parents=True, exist_ok=True)

    with input_csv.open("r", newline="", encoding=encoding, errors="replace") as src, output_csv.open(
            "w", newline="", encoding=encoding
    ) as dst:
        reader = csv.reader(src)
        header = next(reader, None)
        fen_idx, move_idx = validate_columns(header)

        writer = csv.writer(dst)
        writer.writerow(header)

        for row in reader:
            scanned_rows += 1
            if len(row) <= max(fen_idx, move_idx):
                continue

            key_hash = hash_key(row[fen_idx], row[move_idx], mode)
            if key_hash not in seen:
                seen.add(key_hash)
                writer.writerow(row)
                kept_rows += 1

            if progress_every > 0 and scanned_rows % progress_every == 0:
                elapsed = time.time() - start_time
                print(
                    f"Scanned {scanned_rows:,} | Kept {kept_rows:,} | "
                    f"Removed {scanned_rows - kept_rows:,} | {elapsed:.1f}s",
                    file=sys.stderr,
                )

    return scanned_rows, kept_rows


def main() -> None:
    args = build_parser().parse_args()

    if not args.input_csv.exists():
        print(f"Input CSV not found: {args.input_csv}", file=sys.stderr)
        raise SystemExit(1)

    if args.in_place:
        output_csv = args.input_csv.with_suffix(args.input_csv.suffix + ".tmp")
    else:
        output_csv = args.output_csv or default_output_path(args.input_csv)

    t0 = time.time()
    scanned_rows, kept_rows = dedupe_csv(
        input_csv=args.input_csv,
        output_csv=output_csv,
        mode=args.dedupe_by,
        progress_every=args.progress_every,
        encoding=args.encoding,
    )

    final_output = output_csv
    if args.in_place:
        if args.backup:
            backup_path = args.input_csv.with_suffix(args.input_csv.suffix + ".bak")
            shutil.copy2(args.input_csv, backup_path)
            print(f"Backup created: {backup_path}")
        output_csv.replace(args.input_csv)
        final_output = args.input_csv

    print("-" * 50)
    print(f"Done in {time.time() - t0:.1f}s!")
    print(f"Input CSV: {args.input_csv}")
    print(f"Output CSV: {final_output}")
    print(f"Dedupe by: {args.dedupe_by}")
    print(f"Scanned rows: {scanned_rows:,}")
    print(f"Kept rows: {kept_rows:,}")
    print(f"Removed duplicates: {scanned_rows - kept_rows:,}")


if __name__ == "__main__":
    main()
