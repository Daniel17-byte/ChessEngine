#!/usr/bin/env python3
"""Export mainline PGN (or .pgn.zst) positions to a CSV with columns: FEN, Move, Result, GameId."""

from __future__ import annotations
from config import paths as layout

import argparse
import csv
import hashlib
import io
import sys
from pathlib import Path
from typing import Optional, TextIO

import chess
import chess.pgn

try:
    import zstandard as zstd
except ImportError:
    zstd = None


PROJECT_ROOT = layout.ROOT
DEFAULT_INPUT_PGN = layout.DATA / "raw/lichess_2500plus_no_bullet.pgn.zst"
DEFAULT_OUTPUT_CSV = layout.DATA / "processed/lichess_2500plus_fen_move.csv"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Export FEN + move pairs from a PGN or .pgn.zst file into CSV."
    )
    parser.add_argument(
        "--input-pgn",
        type=Path,
        default=DEFAULT_INPUT_PGN,
        help=f"Input PGN or .pgn.zst path (default: {DEFAULT_INPUT_PGN})",
    )
    parser.add_argument(
        "--output-csv",
        type=Path,
        default=DEFAULT_OUTPUT_CSV,
        help=f"Output CSV path (default: {DEFAULT_OUTPUT_CSV})",
    )
    parser.add_argument(
        "--move-format",
        choices=["san", "uci"],
        default="uci",
        help="Move format written to CSV: uci (default, fast) or san",
    )
    parser.add_argument(
        "--max-games",
        type=int,
        default=None,
        help="Optional limit on processed games",
    )
    parser.add_argument(
        "--progress-every",
        type=int,
        default=2000,
        help="Print progress every N valid games (0 disables progress output)",
    )
    parser.add_argument(
        "--result",
        dest="result",
        action="store_true",
        help="Write a Result column (required to train the value head)",
    )
    parser.add_argument(
        "--no-result",
        dest="result",
        action="store_false",
        help="Emit the legacy FEN,Move-only CSV",
    )
    parser.add_argument(
        "--skip-unfinished",
        action="store_true",
        default=True,
        help="Skip games whose Result is not 1-0, 0-1 or 1/2-1/2 (default: True)",
    )
    parser.add_argument(
        "--winner-only",
        action="store_true",
        help="Keep only moves made by the winning side (or both sides on a draw)",
    )
    parser.add_argument(
        "--skip-plies",
        type=int,
        default=0,
        help="Skip the first N half-moves (plies) of each game (e.g., 6 or 8)",
    )
    parser.add_argument(
        "--encoding",
        default="utf-8",
        help="File encoding used for input/output (default: utf-8)",
    )
    parser.set_defaults(result=True)
    return parser


def open_pgn_stream(path: Path, encoding: str) -> TextIO:
    if path.suffix == ".zst":
        if zstd is None:
            raise RuntimeError("zstandard is required to read .zst files (pip install zstandard)")
        fh = path.open("rb")
        dctx = zstd.ZstdDecompressor()
        reader = dctx.stream_reader(fh)
        return io.TextIOWrapper(reader, encoding=encoding, errors="replace")
    return path.open("r", encoding=encoding, errors="replace")


def move_to_text(board: chess.Board, move: chess.Move, move_format: str) -> str:
    if move_format == "uci":
        return move.uci()
    return board.san(move)


def export_fen_moves(
        input_pgn: Path,
        output_csv: Path,
        move_format: str,
        max_games: Optional[int],
        progress_every: int,
        encoding: str,
        with_result: bool = True,
        skip_unfinished: bool = True,
        winner_only: bool = False,
        skip_plies: int = 0,
) -> tuple[int, int, int]:
    scanned_games = 0
    written_games = 0
    written_rows = 0
    skipped_games = 0

    output_csv.parent.mkdir(parents=True, exist_ok=True)

    with open_pgn_stream(input_pgn, encoding) as pgn_file, output_csv.open(
            "w", newline="", encoding=encoding
    ) as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["FEN", "Move", "Result", "GameId"] if with_result else ["FEN", "Move", "GameId"])

        while True:
            if max_games is not None and scanned_games >= max_games:
                break

            game = chess.pgn.read_game(pgn_file)
            if game is None:
                break

            scanned_games += 1
            result = game.headers.get("Result", "*")
            if skip_unfinished and result not in ("1-0", "0-1", "1/2-1/2"):
                skipped_games += 1
                continue

            if game.errors:
                skipped_games += 1
                continue

            board = game.board()
            moves = list(game.mainline_moves())
            if len(moves) <= skip_plies:
                skipped_games += 1
                continue

            signature = board.fen() + "|" + " ".join(m.uci() for m in moves)
            game_id = hashlib.sha256(signature.encode()).hexdigest()
            game_rows: list[tuple[str, ...]] = []

            try:
                for ply_idx, move in enumerate(moves):
                    keep_move = True

                    if ply_idx < skip_plies:
                        keep_move = False
                    elif winner_only:
                        if result == "1-0" and board.turn != chess.WHITE:
                            keep_move = False
                        elif result == "0-1" and board.turn != chess.BLACK:
                            keep_move = False

                    if keep_move:
                        fen = board.fen()
                        move_text = move_to_text(board, move, move_format)
                        game_rows.append(
                            (fen, move_text, result, game_id) if with_result else (fen, move_text, game_id)
                        )

                    board.push(move)
            except Exception as exc:
                skipped_games += 1
                print(
                    f"Skipping malformed game #{scanned_games}: {exc}",
                    file=sys.stderr,
                )
                continue

            if game_rows:
                writer.writerows(game_rows)
                written_games += 1
                written_rows += len(game_rows)

            if progress_every > 0 and written_games > 0 and written_games % progress_every == 0:
                csv_file.flush()
                print(
                    f"Scanned {scanned_games:,} | Written {written_games:,} games | Rows {written_rows:,}",
                    file=sys.stderr,
                )

    return written_games, written_rows, skipped_games


def main() -> None:
    args = build_parser().parse_args()

    if not args.input_pgn.exists():
        print(f"Input PGN not found: {args.input_pgn}", file=sys.stderr)
        raise SystemExit(1)

    written_games, written_rows, skipped_games = export_fen_moves(
        input_pgn=args.input_pgn,
        output_csv=args.output_csv,
        move_format=args.move_format,
        max_games=args.max_games,
        progress_every=args.progress_every,
        encoding=args.encoding,
        with_result=args.result,
        skip_unfinished=args.skip_unfinished,
        winner_only=args.winner_only,
        skip_plies=args.skip_plies,
    )

    print("Done.")
    print(f"Input PGN: {args.input_pgn}")
    print(f"Output CSV: {args.output_csv}")
    print(f"Move format: {args.move_format}")
    print(f"Winner only: {args.winner_only} | Skip plies: {args.skip_plies}")
    print(f"Written games: {written_games:,}")
    print(f"Written rows: {written_rows:,}")
    print(f"Skipped games: {skipped_games:,}")


if __name__ == "__main__":
    main()
