#!/usr/bin/env python3
"""Filtrează un fișier PGN Lichess păstrând doar partidele Blitz/Rapid/Classical (fără Bullet)."""

import argparse
from config import paths as layout
import re
import time
from pathlib import Path

TIME_CONTROL_RE = re.compile(r'^\[TimeControl\s+"(\d+)\+(\d+)"\]')
EVENT_RE = re.compile(r'^\[Event\s+"([^"]*)"\]')
RESULT_RE = re.compile(r'^\[Result\s+"(1-0|0-1|1/2-1/2)"\]')
VARIANT_RE = re.compile(r'^\[Variant\s+"([^"]*)"\]')

def is_valid_game(headers: list[str], min_estimated_seconds: int) -> bool:
    has_valid_result = False
    is_standard = True
    estimated_seconds = None

    for line in headers:
        if line.startswith("[Event "):
            m = EVENT_RE.match(line)
            if m and ("Bullet" in m.group(1) or "UltraBullet" in m.group(1)):
                return False
        elif line.startswith("[Result "):
            if RESULT_RE.match(line):
                has_valid_result = True
        elif line.startswith("[Variant "):
            m = VARIANT_RE.match(line)
            if m and m.group(1) not in ("Standard", "Chess"):
                is_standard = False
        elif line.startswith("[TimeControl "):
            m = TIME_CONTROL_RE.match(line)
            if m:
                base = int(m.group(1))
                inc = int(m.group(2))
                # Formula standard Lichess: timp de bază + 40 * increment
                estimated_seconds = base + 40 * inc

    if not (has_valid_result and is_standard):
        return False
    if estimated_seconds is None or estimated_seconds < min_estimated_seconds:
        return False
    return True

def main():
    parser = argparse.ArgumentParser(description="Filtrează partidele Bullet dintr-un PGN Lichess.")
    parser.add_argument("--input", type=Path, default=layout.DATA / "raw/lichess_2500plus.pgn", help="PGN intrare")
    parser.add_argument("--output", type=Path, default=layout.DATA / "raw/lichess_2500plus_nobullet.pgn", help="PGN ieșire")
    parser.add_argument(
        "--min-seconds",
        type=int,
        default=180,
        help="Durată minimă estimată (base + 40*inc) în secunde (default: 180 = Blitz 3+0+)",
    )
    args = parser.parse_args()

    start = time.time()
    total_games = 0
    kept_games = 0

    with args.input.open("r", encoding="utf-8", errors="replace") as src, args.output.open(
            "w", encoding="utf-8"
    ) as dst:
        headers: list[str] = []
        body: list[str] = []
        in_headers = True

        def flush_game():
            nonlocal total_games, kept_games
            if not headers:
                return
            total_games += 1
            if is_valid_game(headers, args.min_seconds):
                kept_games += 1
                dst.writelines(headers)
                dst.writelines(body)
                if body and not body[-1].endswith("\n\n"):
                    dst.write("\n")

            if total_games % 50_000 == 0:
                elapsed = time.time() - start
                print(
                    f"Procesate: {total_games:,} partide | Păstrate (fără Bullet): {kept_games:,} "
                    f"({kept_games / total_games * 100:.1f}%) | {elapsed:.1f}s",
                    flush=True,
                )

        for line in src:
            if line.startswith("["):
                if not in_headers:
                    flush_game()
                    headers = []
                    body = []
                    in_headers = True
                headers.append(line)
            else:
                if headers:
                    in_headers = False
                body.append(line)

        flush_game()

    elapsed = time.time() - start
    print("\n" + "=" * 62)
    print(f"✅ Gata în {elapsed:.1f} secunde!")
    print(f"Total partide citite : {total_games:,}")
    print(f"Partide păstrate     : {kept_games:,} → {args.output}")
    print("=" * 62)

if __name__ == "__main__":
    main()
