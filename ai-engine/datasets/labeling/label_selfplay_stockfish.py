#!/usr/bin/env python3
"""
Etichetează pozițiile FEN din CSV folosind Stockfish (~3000+ Elo, Skill Level 20):
- Înlocuiește mutarea cu `bestmove` calculat de Stockfish
- Calculează evaluarea în centipioni (`sf_cp`) și valoarea normalizată `sf_value` = tanh(cp / 400)
  din perspectiva jucătorului aflat la mutare.
- Compatibil cu orice CSV (FEN, Move, Result, GameId în orice ordine / majuscule).
- Suportă reluare automată dacă procesul este oprit și repornit.
"""

import argparse
from config import paths as layout
import csv
import math
import multiprocessing as mp
import os
import time
from pathlib import Path

import chess
import chess.engine

DEFAULT_ENGINE_PATH = "/opt/homebrew/bin/stockfish"


def _init_worker(engine_path: str, depth: int, hash_mb: int):
    global _engine, _limit
    _engine = chess.engine.SimpleEngine.popen_uci(engine_path)
    _engine.configure({
        "Threads": 1,
        "Hash": hash_mb,
        "Skill Level": 20,
    })
    _limit = chess.engine.Limit(depth=depth)


def _analyze_batch(rows: list[tuple[str, str, str, str]]) -> list[tuple[str, str, str, str, int, float]]:
    results = []
    for fen, _old_move, result, game_id in rows:
        try:
            board = chess.Board(fen)
        except ValueError:
            continue
        if board.is_game_over():
            continue

        info = _engine.analyse(board, _limit)
        pv = info.get("pv")
        score = info.get("score")

        if not pv or score is None:
            continue

        best_move_uci = pv[0].uci()
        pov_score = score.pov(board.turn)

        if pov_score.is_mate():
            mate_in = pov_score.mate()
            cp = 10000 if (mate_in is not None and mate_in > 0) else -10000
        else:
            cp = pov_score.score(mate_score=10000)
            if cp is None:
                cp = 0

        sf_value = math.tanh(cp / 400.0)
        results.append((fen, best_move_uci, result, game_id, int(cp), round(sf_value, 6)))

    return results


def _count_existing_rows(path: Path) -> int:
    if not path.exists() or path.stat().st_size == 0:
        return 0
    count = 0
    with path.open("r", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if row:
                count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description="Etichetează CSV cu Stockfish (~3000+ Elo: bestmove + evaluare)")
    parser.add_argument("--engine-path", default=DEFAULT_ENGINE_PATH, help="Calea către executabilul Stockfish")
    parser.add_argument("--input", default=str(layout.DATA / "labeled/lichess_2500plus_sf_labeled.csv"), help="CSV de intrare")
    parser.add_argument("--output", default=str(layout.DATA / "labeled/lichess_2500plus_sf10_distilled.csv"), help="CSV de ieșire etichetat")
    parser.add_argument("--depth", type=int, default=10, help="Adâncime Stockfish (default: 10 = ~3050 Elo)")
    parser.add_argument("--workers", type=int, default=5, help="Procese paralele Stockfish (default: 5)")
    parser.add_argument("--hash-mb", type=int, default=64, help="Memorie Hash MB per proces Stockfish")
    parser.add_argument("--batch-size", type=int, default=64, help="Poziții per batch trimis la worker")
    parser.add_argument("--max-rows", type=int, default=0, help="Limită opțională de rânduri noi de procesat (0 = toate)")
    args = parser.parse_args()

    in_path = Path(args.input)
    out_path = Path(args.output)

    if not in_path.exists():
        raise FileNotFoundError(f"Nu am găsit fișierul de intrare: {in_path}")
    if not os.path.exists(args.engine_path):
        raise FileNotFoundError(f"Nu am găsit Stockfish la {args.engine_path}")

    already_done = _count_existing_rows(out_path)
    mode = "a" if already_done > 0 else "w"

    print("=" * 74)
    print(f"♟️  ETICHETARE STOCKFISH (~3000+ ELO | Skill Level 20 | depth={args.depth})")
    print(f"Intrare : {in_path}")
    print(f"Ieșire  : {out_path} (deja procesate: {already_done:,})")
    print(f"Workers : {args.workers} | Hash: {args.hash_mb} MB | Batch: {args.batch_size}")
    print("=" * 74)

    start_time = time.time()
    processed_now = 0
    next_log = 25_000

    with in_path.open("r", encoding="utf-8", errors="replace") as src, out_path.open(mode, newline="", encoding="utf-8") as dst:
        reader = csv.DictReader(src)
        col_map = {c.strip().lower(): c for c in (reader.fieldnames or [])}
        fen_col = col_map.get("fen")
        move_col = col_map.get("move")
        res_col = col_map.get("result")
        gid_col = col_map.get("gameid") or col_map.get("game_id")

        if not fen_col:
            raise ValueError(f"Nu am găsit coloana FEN în {in_path}. Coloane găsite: {reader.fieldnames}")

        if already_done > 0:
            print(f"⏩ Sar peste primele {already_done:,} poziții deja etichetate...")
            for _ in range(already_done):
                if next(reader, None) is None:
                    break

        writer = csv.writer(dst)
        if mode == "w":
            writer.writerow(["FEN", "Move", "Result", "GameId", "sf_cp", "sf_value"])

        def batch_generator():
            batch = []
            yielded = 0
            for row in reader:
                fen = (row.get(fen_col) or "").strip()
                if not fen:
                    continue
                old_mv = (row.get(move_col) or "").strip() if move_col else ""
                res = (row.get(res_col) or "").strip() if res_col else ""
                gid = (row.get(gid_col) or "").strip() if gid_col else ""
                batch.append((fen, old_mv, res, gid))
                yielded += 1
                if len(batch) >= args.batch_size:
                    yield batch
                    batch = []
                if args.max_rows > 0 and yielded >= args.max_rows:
                    break
            if batch:
                yield batch

        ctx = mp.get_context("spawn")
        with ctx.Pool(
                processes=args.workers,
                initializer=_init_worker,
                initargs=(args.engine_path, args.depth, args.hash_mb),
        ) as pool:
            for labeled_batch in pool.imap(_analyze_batch, batch_generator(), chunksize=1):
                if labeled_batch:
                    writer.writerows(labeled_batch)
                    processed_now += len(labeled_batch)

                if processed_now >= next_log:
                    dst.flush()
                    elapsed = time.time() - start_time
                    speed = processed_now / max(elapsed, 1e-6)
                    total_done = already_done + processed_now
                    print(
                        f"Etichetate acum: {processed_now:,} | Total în fișier: {total_done:,} | "
                        f"Viteză: {speed:,.0f} pos/s | Timp: {elapsed/60:.1f} min",
                        flush=True,
                    )
                    next_log += 25_000

        dst.flush()

    elapsed = time.time() - start_time
    print("\n" + "=" * 74)
    print(f"✅ ETICHETARE COMPLETĂ! Procesate în această sesiune: {processed_now:,} ({elapsed/60:.1f} min)")
    print(f"Total în {out_path}: {already_done + processed_now:,}")
    print("=" * 74)


if __name__ == "__main__":
    main()
