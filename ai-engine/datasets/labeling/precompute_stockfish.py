from config import paths as layout
from integrations.stockfish.stockfish_path import stockfish_path
"""
Pre-compute Stockfish best moves for all FEN positions.
Run this ONCE, then stockfish_trainer.py uses the cached results.

Usage:
    python precompute_stockfish.py [--time-limit 0.05] [--input generated_games.json] [--output stockfish_labels.json]
"""
import math
import tempfile
from pathlib import Path
import os
import sys
import json
import argparse
import chess
import chess.engine


def save_labels(results, destination):
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + '.')
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(results, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def analyse_label(engine, board, time_limit):
    info = engine.analyse(board, chess.engine.Limit(time=time_limit))
    move = info['pv'][0]
    if move not in board.legal_moves:
        raise ValueError('Stockfish returned an illegal move')
    score = info['score'].pov(board.turn)
    cp = score.score(mate_score=100000)
    return {'move': move.uci(), 'value': math.tanh(cp / 400.),
            'score_cp': cp, 'depth': info.get('depth'), 'value_pov': 'side_to_move'}


def main():
    parser = argparse.ArgumentParser(description='Pre-compute Stockfish labels for training')
    parser.add_argument('--input', default=str(layout.DATA / "processed/generated_games.json"), help='Input FEN file (normal games)')
    parser.add_argument('--input-endgames', default=str(layout.DATA / "processed/generated_endgames.json"), help='Input FEN file (endgames)')
    parser.add_argument('--output', default=str(layout.DATA / "labeled/stockfish_labels.json"), help='Output labels file')
    parser.add_argument('--time-limit', type=float, default=0.1, help='Stockfish time per move (seconds)')
    parser.add_argument('--engine-path', default=stockfish_path(), help='Path to Stockfish binary')
    parser.add_argument('--resume', action='store_true', help='Resume from existing partial output')
    parser.add_argument('--threads', type=int, default=1, help='Stockfish CPU threads')
    parser.add_argument('--save-every', type=int, default=1000)
    args = parser.parse_args()
    if args.time_limit <= 0 or args.threads < 1 or args.save_every < 1:
        parser.error('time-limit, threads and save-every must be positive')

    # Load FENs from both sources
    fens = []

    if os.path.exists(args.input):
        with open(args.input, 'r') as f:
            normal_fens = json.load(f)
        fens.extend(normal_fens)
        print(f"📋 Loaded {len(normal_fens)} FEN positions from {args.input}")
    else:
        print(f"⚠️ Normal games file not found: {args.input} — skipping")

    if os.path.exists(args.input_endgames):
        with open(args.input_endgames, 'r') as f:
            endgame_fens = json.load(f)
        fens.extend(endgame_fens)
        print(f"📋 Loaded {len(endgame_fens)} endgame positions from {args.input_endgames}")
    else:
        print(f"⚠️ Endgames file not found: {args.input_endgames} — skipping")

    # Remove duplicates
    fens = list(dict.fromkeys(fens))
    print(f"📊 Total unique FEN positions: {len(fens)}")

    if not fens:
        print("❌ No FEN positions found in any input file!")
        sys.exit(1)

    # Load existing results if resuming
    results = {}
    if args.resume and os.path.exists(args.output):
        with open(args.output, 'r') as f:
            results = json.load(f)
        print(f"♻️ Resuming: {len(results)} already computed")

    # Start Stockfish
    if not os.path.exists(args.engine_path):
        print(f"❌ Stockfish not found at {args.engine_path}")
        sys.exit(1)

    engine = chess.engine.SimpleEngine.popen_uci(args.engine_path)
    engine.configure({"Threads": args.threads})
    print(f"♟️ Stockfish started (time limit: {args.time_limit}s per position)")

    total = len(fens)
    skipped = 0
    errors = 0

    try:
        for i, fen in enumerate(fens):
            # Skip already computed
            if isinstance(results.get(fen), dict) and results[fen].get('value') is not None:
                skipped += 1
                continue

            try:
                board = chess.Board(fen)
                if not board.is_valid() or board.is_game_over():
                    continue
                results[fen] = analyse_label(engine, board, args.time_limit)
            except Exception as exc:
                # Failed analyses are not cached as labels; resume retries them.
                errors += 1
                print(f'Analysis failed at position {i + 1}: {exc}', file=sys.stderr)

            # Progress report every 1000
            if (i + 1) % 1000 == 0:
                computed = len(results) - skipped
                pct = (i + 1) / total * 100
                print(f"  Progress: {i+1}/{total} ({pct:.1f}%) | Computed: {computed} | Errors: {errors}")
                sys.stdout.flush()

            # Save checkpoint every 10000
            if (i + 1) % args.save_every == 0:
                save_labels(results, args.output)
                print(f"  💾 Checkpoint saved ({len(results)} entries)")
                sys.stdout.flush()

    except KeyboardInterrupt:
        print(f"\n⚠️ Interrupted! Saving progress...")
    finally:
        try:
            save_labels(results, args.output)
        finally:
            engine.quit()

    # Save final results
    save_labels(results, args.output)

    valid = sum(1 for v in results.values() if v is not None)
    print(f"\n✅ Done! {valid} valid labels saved to {args.output}")
    print(f"   Total FENs: {total} | Computed: {len(results)} | Errors: {errors}")


if __name__ == '__main__':
    main()

