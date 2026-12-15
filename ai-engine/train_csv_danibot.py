#!/usr/bin/env python3
"""Train DaniBot directly from a FEN/Move CSV dataset.

The CSV is expected to contain columns:
  - FEN
  - Move
  - Result (optional; "1-0" / "0-1" / "1/2-1/2") — used as the value-head target
  - GameId (optional; recommended for deterministic leak-free splits)
"""

from __future__ import annotations

import argparse
from native_search import search as native
import csv
from dataset_split import game_is_validation
import hashlib
import os
import tempfile
import json
import math
import queue
import random
import re
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Optional

import chess
import numpy as np
import torch
import torch.nn as nn

from ArchiveAlpha import HAS_CYTHON_BATCH, cy_encode_board_batch, encode_board_array
from ChessNet import ChessNet


PROJECT_ROOT = Path(__file__).resolve().parent
CHECKPOINTS_DIR = PROJECT_ROOT / "checkpoints"
UCI_MOVE_RE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$")
RESULT_VALUES = {"1-0": 1.0, "0-1": -1.0, "1/2-1/2": 0.0}


def detect_default_csv() -> Path:
    return PROJECT_ROOT / "lichess_2500plus_sf_labeled.csv"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Train DaniBot from a streamed FEN/Move CSV dataset."
    )
    parser.add_argument("--device", choices=("auto", "cpu", "mps", "cuda"), default="auto", help="Training device; cpu avoids unavailable accelerator services")
    parser.add_argument("--json-metrics", action="store_true", help="Emit structured progress for the admin UI")
    parser.add_argument("--csv", type=Path, default=detect_default_csv(), help="Input FEN/Move CSV path")
    parser.add_argument("--mapping", type=Path, default=PROJECT_ROOT / "move_mapping.json", help="move_mapping.json path")
    parser.add_argument("--model-path", type=Path, default=PROJECT_ROOT / "danibot2500_sf.pth", help="Output model path")
    parser.add_argument("--checkpoint-path", type=Path, default=CHECKPOINTS_DIR / "danibot2500_sf_resume.pt", help="Resume checkpoint path")
    parser.add_argument("--epochs", type=int, default=4, help="Number of epochs (3-5 is ideal for 17M rows)")
    parser.add_argument("--batch-size", type=int, default=None, help="Mini-batch size")
    parser.add_argument("--chunk-size", type=int, default=16384, help="CSV samples encoded per chunk")
    parser.add_argument("--lr", type=float, default=1e-3, help="Peak learning rate")
    parser.add_argument("--min-lr", type=float, default=1e-5, help="Final learning rate of the cosine decay")
    parser.add_argument("--warmup-steps", type=int, default=1000, help="Linear LR warmup steps; 0 disables warmup")
    parser.add_argument(
        "--total-steps",
        type=int,
        default=None,
        help="Optimizer steps the cosine decay is spread over. Estimated from the CSV size when omitted.",
    )
    parser.add_argument("--weight-decay", type=float, default=1e-4, help="AdamW weight decay")
    parser.add_argument("--grad-clip", type=float, default=1.0, help="Gradient clipping norm; <=0 disables clipping")
    parser.add_argument("--label-smoothing", type=float, default=0.05, help="Policy cross-entropy label smoothing")
    parser.add_argument(
        "--move-format",
        choices=["auto", "san", "uci"],
        default="auto",
        help="How to parse the Move column",
    )
    parser.add_argument(
        "--value-weight",
        type=float,
        default=1.0,
        help="Weight of the value loss. Ignored (forced to 0) when the CSV has no Result column.",
    )
    parser.add_argument(
        "--legal-mask",
        dest="legal_mask",
        action="store_true",
        help="Mask illegal moves out of the policy softmax (matches inference; costs extra CPU)",
    )
    parser.add_argument("--no-legal-mask", dest="legal_mask", action="store_false")
    parser.add_argument(
        "--val-fraction",
        type=float,
        default=0.015,
        help="Fraction of whole games held out for validation (~250k rows on 17M); 0 disables validation",
    )
    parser.add_argument(
        "--val-max-rows",
        type=int,
        default=250_000,
        help="Cap on held-out positions evaluated per epoch",
    )
    parser.add_argument(
        "--shuffle-buffer",
        type=int,
        default=16,
        help="Chunks held in the reservoir used to decorrelate samples across games",
    )
    parser.add_argument("--prefetch", type=int, default=4, help="Chunks prefetched on the loader thread; 0 disables it")
    parser.add_argument("--seed", type=int, default=1234, help="RNG seed (also fixes the validation split)")
    parser.add_argument(
        "--max-rows",
        type=int,
        default=None,
        help="Optional limit of valid training rows per epoch (useful for smoke tests)",
    )
    parser.add_argument(
        "--checkpoint-every-chunks",
        type=int,
        default=100,
        help="Save checkpoint/model every N chunks",
    )
    parser.add_argument(
        "--progress-every-chunks",
        type=int,
        default=25,
        help="Print training progress every N chunks",
    )
    parser.add_argument("--encoding", default="utf-8", help="CSV file encoding")
    parser.add_argument("--resume", dest="resume", action="store_true", help="Resume from checkpoint if it exists")
    parser.add_argument("--no-resume", dest="resume", action="store_false", help="Ignore resume checkpoint")
    parser.add_argument(
        "--load-weights",
        action="store_true",
        help="Initialize from existing --model-path weights when starting a fresh run without checkpoint",
    )
    parser.add_argument("--amp", dest="amp", action="store_true", help="Enable AMP (default on CUDA; opt-in and usually slower on MPS)")
    parser.add_argument("--no-amp", dest="amp", action="store_false", help="Disable AMP")
    parser.add_argument("--compile", dest="compile_model", action="store_true", help="Enable torch.compile when available")
    parser.add_argument("--no-compile", dest="compile_model", action="store_false", help="Disable torch.compile")
    parser.set_defaults(resume=True, amp=None, compile_model=False, legal_mask=False)
    return parser


def choose_device(requested="auto") -> torch.device:
    if requested not in ("auto", "cpu", "mps", "cuda"):
        raise ValueError("Invalid training device")
    if requested == "mps" and not torch.backends.mps.is_available():
        raise ValueError("MPS is not available; select CPU")
    if requested == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA is not available; select CPU")
    if requested != "auto":
        return torch.device(requested)
    if torch.backends.mps.is_available():
        return torch.device("mps")
    if torch.cuda.is_available():
        return torch.device("cuda")
    return torch.device("cpu")


def choose_batch_size(device: torch.device, explicit: Optional[int]) -> int:
    if explicit is not None:
        return explicit
    if device.type == "mps":
        return 512
    if device.type == "cuda":
        return 512
    return 128


def choose_amp(device: torch.device, explicit: Optional[bool]) -> bool:
    if explicit is not None:
        return explicit
    return device.type == "cuda"


def make_autocast(device: torch.device, enabled: bool):
    """Return (autocast_factory, grad_scaler). Only CUDA fp16 needs loss scaling."""
    if not enabled or device.type == "cpu":
        return nullcontext, torch.amp.GradScaler("cuda", enabled=False)
    if device.type == "cuda":
        return (
            lambda: torch.autocast(device_type="cuda", dtype=torch.float16),
            torch.amp.GradScaler("cuda", enabled=True),
        )
    return (
        lambda: torch.autocast(device_type="mps", dtype=torch.bfloat16),
        torch.amp.GradScaler("cuda", enabled=False),
    )


def lr_at_step(step: int, args) -> float:
    """Linear warmup then cosine decay, evaluated per optimizer step."""
    if args.warmup_steps > 0 and step < args.warmup_steps:
        return args.lr * (step + 1) / args.warmup_steps
    total = max(args.total_steps, args.warmup_steps + 1)
    progress = (step - args.warmup_steps) / max(total - args.warmup_steps, 1)
    progress = min(max(progress, 0.0), 1.0)
    return args.min_lr + 0.5 * (args.lr - args.min_lr) * (1.0 + math.cos(math.pi * progress))


def load_move_mapping(mapping_path: Path) -> tuple[list[str], dict[str, int]]:
    with mapping_path.open("r", encoding="utf-8") as f:
        move_list = json.load(f)
    return move_list, {uci: idx for idx, uci in enumerate(move_list)}


def parse_csv_move(board: chess.Board, move_text: str, move_format: str) -> chess.Move:
    move_text = move_text.strip()

    if move_format in ("auto", "uci") and UCI_MOVE_RE.match(move_text):
        move = chess.Move.from_uci(move_text)
        if move in board.legal_moves:
            return move
        if move_format == "uci":
            raise ValueError(f"Illegal UCI move for board: {move_text}")

    if move_format in ("auto", "san"):
        try:
            return board.parse_san(move_text)
        except ValueError:
            if move_format == "san":
                raise

    raise ValueError(f"Could not parse move '{move_text}' as {move_format}")


def _resolve_col(fieldnames, *candidates) -> str | None:
    if not fieldnames:
        return None
    mapping = {c.lower(): c for c in fieldnames}
    for cand in candidates:
        if cand.lower() in mapping:
            return mapping[cand.lower()]
    return None


def validate_csv_columns(fieldnames) -> None:
    if _resolve_col(fieldnames, "FEN") is None or _resolve_col(fieldnames, "Move") is None:
        print("CSV is missing required columns: FEN, Move (or fen, move)", file=sys.stderr)
        raise SystemExit(1)

def csv_has_result_column(csv_path: Path, encoding: str) -> bool:
    with csv_path.open("r", newline="", encoding=encoding, errors="replace") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        return any(
            _resolve_col(fields, col) is not None
            for col in ("sf_value", "StockfishValue", "Result", "result")
        )


def fen_ply(fen: str) -> int:
    parts = fen.split(" ")
    if len(parts) < 6:
        return -1
    try:
        fullmove = int(parts[5])
    except ValueError:
        return -1
    return 2 * (fullmove - 1) + (0 if parts[1] == "w" else 1)


def build_chunk_tensors(
        boards: list[chess.Board],
        labels: list[int],
        values: list[float],
        move2idx: dict[str, int],
        n_moves: int,
        legal_mask: bool,
        move_index=None,
):
    if HAS_CYTHON_BATCH:
        x_np = cy_encode_board_batch(boards)
    else:
        x_np = np.stack([encode_board_array(board) for board in boards], axis=0)

    y_np = np.asarray(labels, dtype=np.int64)
    v_np = np.asarray(values, dtype=np.float32)

    tensors = [torch.from_numpy(x_np), torch.from_numpy(y_np), torch.from_numpy(v_np)]

    if legal_mask and move_index is not None:
        tensors.append(torch.from_numpy(move_index.mask(boards, n_moves)))
    elif legal_mask:
        mask_np = np.zeros((len(boards), n_moves), dtype=bool)
        for i, board in enumerate(boards):
            for move in board.legal_moves:
                idx = move2idx.get(move.uci())
                if idx is not None:
                    mask_np[i, idx] = True
        tensors.append(torch.from_numpy(mask_np))
    else:
        tensors.append(None)

    return tuple(tensors)


def iterate_csv_chunks(
        csv_path: Path,
        move2idx: dict[str, int],
        n_moves: int,
        chunk_size: int,
        move_format: str,
        encoding: str,
        max_rows: Optional[int],
        skip_valid_rows: int,
        split: str,
        val_fraction: float,
        seed: int,
        use_result: bool,
        legal_mask: bool,
):
    move_index = native.MoveIndex(move2idx) if native and legal_mask else None
    stats = {
        "csv_rows_seen": 0,
        "valid_rows_seen": 0,
        "invalid_fen": 0,
        "invalid_move": 0,
        "unmapped_move": 0,
        "games_seen": 0,
        "invalid_result": 0,
    }

    with csv_path.open("r", newline="", encoding=encoding, errors="replace") as f:
        reader = csv.DictReader(f)
        validate_csv_columns(reader.fieldnames)

        fen_col = _resolve_col(reader.fieldnames, "FEN", "fen")
        move_col = _resolve_col(reader.fieldnames, "Move", "move")
        game_col = _resolve_col(reader.fieldnames, "GameId", "game_id")
        split_col = _resolve_col(reader.fieldnames, "Split", "split")
        sf_col = _resolve_col(reader.fieldnames, "sf_value", "StockfishValue")
        res_col = _resolve_col(reader.fieldnames, "Result", "result")

        boards: list[chess.Board] = []
        labels: list[int] = []
        values: list[float] = []
        explicit_ids = game_col is not None
        prepared_split = split_col is not None
        if prepared_split and not explicit_ids:
            raise ValueError("Prepared splits require GameId")
        game_id = -1
        prev_ply = -1
        skip_game = False

        for row in reader:
            stats["csv_rows_seen"] += 1

            fen = (row.get(fen_col) or "").strip()
            move_text = (row.get(move_col) or "").strip()
            if not fen or not move_text:
                stats["invalid_move"] += 1
                continue

            if explicit_ids:
                explicit_id = (row.get(game_col) or "").strip()
                if not explicit_id:
                    raise ValueError("GameId is empty; regenerate the dataset before training")
                if prepared_split:
                    assigned = (row.get(split_col) or "").strip()
                    if assigned not in {"train", "validation", "test"}:
                        raise ValueError("Invalid prepared Split; expected train, validation or test")
                    skip_game = assigned != ("train" if split == "train" else "validation")
                else:
                    in_val = game_is_validation(explicit_id, seed, val_fraction)
                    skip_game = in_val if split == "train" else not in_val
            else:
                ply = fen_ply(fen)
                if game_id < 0 or ply <= prev_ply:
                    game_id += 1
                    stats["games_seen"] += 1
                    in_val = game_is_validation(game_id, seed, val_fraction)
                    skip_game = in_val if split == "train" else not in_val
                prev_ply = ply

            if skip_game:
                continue

            try:
                board = chess.Board(fen)
            except ValueError:
                stats["invalid_fen"] += 1
                continue

            try:
                move = parse_csv_move(board, move_text, move_format)
            except ValueError:
                stats["invalid_move"] += 1
                continue

            move_idx = move2idx.get(move.uci())
            if move_idx is None:
                stats["unmapped_move"] += 1
                continue

            value = 0.0
            if use_result:
                if sf_col is not None:
                    sf_raw = (row.get(sf_col) or "").strip()
                    try:
                        value = float(sf_raw)
                        if not (-1.0 <= value <= 1.0):
                            stats["invalid_result"] += 1
                            continue
                    except ValueError:
                        stats["invalid_result"] += 1
                        continue
                elif res_col is not None:
                    result = (row.get(res_col) or "").strip()
                    if result not in RESULT_VALUES:
                        stats["invalid_result"] += 1
                        continue
                    value = RESULT_VALUES[result]
                    if board.turn == chess.BLACK:
                        value = -value

            stats["valid_rows_seen"] += 1

            if stats["valid_rows_seen"] <= skip_valid_rows:
                continue

            if max_rows is not None and (stats["valid_rows_seen"] - skip_valid_rows) > max_rows:
                break

            boards.append(board)
            labels.append(move_idx)
            values.append(value)

            if len(labels) >= chunk_size:
                yield build_chunk_tensors(boards, labels, values, move2idx, n_moves, legal_mask, move_index), stats.copy()
                boards, labels, values = [], [], []

        if labels:
            yield build_chunk_tensors(boards, labels, values, move2idx, n_moves, legal_mask, move_index), stats.copy()

def prefetch(iterable, depth: int):
    if depth <= 0:
        yield from iterable
        return

    q: queue.Queue = queue.Queue(maxsize=depth)
    sentinel = object()
    cancelled = threading.Event()

    def enqueue(item):
        while not cancelled.is_set():
            try:
                q.put(item, timeout=0.1)
                return True
            except queue.Full:
                pass
        return False

    def worker():
        try:
            for item in iterable:
                if not enqueue(item):
                    break
        except BaseException as exc:
            enqueue(exc)
        finally:
            if hasattr(iterable, "close"):
                iterable.close()
            enqueue(sentinel)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        while True:
            item = q.get()
            if item is sentinel:
                return
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        cancelled.set()
        thread.join()


def shuffled_chunks(chunk_iter, buffer_chunks: int, rng: random.Random):
    if buffer_chunks <= 1:
        yield from chunk_iter
        return

    buffer: list = []
    for payload in chunk_iter:
        buffer.append(payload)
        if len(buffer) >= buffer_chunks:
            idx = rng.randrange(len(buffer))
            buffer[idx], buffer[-1] = buffer[-1], buffer[idx]
            yield buffer.pop()
    rng.shuffle(buffer)
    yield from buffer


def split_policy_loss(logits, targets, mask, label_smoothing, criterion):
    if mask is None:
        return criterion(logits, targets)

    log_probs = torch.log_softmax(logits.masked_fill(~mask, float("-inf")), dim=1)
    target_lp = log_probs.gather(1, targets.unsqueeze(1)).squeeze(1)
    if label_smoothing <= 0:
        return -target_lp.mean()

    n_legal = mask.sum(dim=1).clamp(min=1)
    legal_lp = log_probs.masked_fill(~mask, 0.0).sum(dim=1) / n_legal
    return -((1.0 - label_smoothing) * target_lp + label_smoothing * legal_lp).mean()


@torch.no_grad()
def evaluate(model, device, args, move2idx, n_moves, criterion, batch_size, use_result):
    model.eval()
    totals = {"rows": 0, "loss": 0.0, "policy": 0.0, "value": 0.0, "top1": 0, "top5": 0}

    chunks = iterate_csv_chunks(
        csv_path=args.csv,
        move2idx=move2idx,
        n_moves=n_moves,
        chunk_size=args.chunk_size,
        move_format=args.move_format,
        encoding=args.encoding,
        max_rows=args.val_max_rows,
        skip_valid_rows=0,
        split="val",
        val_fraction=args.val_fraction,
        seed=args.seed,
        use_result=use_result,
        legal_mask=args.legal_mask,
    )

    for (x_chunk, y_chunk, v_chunk, mask_chunk), _ in prefetch(chunks, args.prefetch):
        for start in range(0, x_chunk.size(0), batch_size):
            end = start + batch_size
            xb = x_chunk[start:end].to(device)
            yb = y_chunk[start:end].to(device)
            vb = v_chunk[start:end].to(device)
            mb = mask_chunk[start:end].to(device) if mask_chunk is not None else None

            logits, value_pred = model(xb)
            policy_loss = split_policy_loss(logits, yb, mb, args.label_smoothing, criterion)
            value_loss = nn.functional.mse_loss(value_pred.squeeze(-1), vb)
            loss = policy_loss + (args.value_weight * value_loss if use_result else 0.0)

            n = xb.size(0)
            totals["rows"] += n
            totals["loss"] += loss.item() * n
            totals["policy"] += policy_loss.item() * n
            totals["value"] += value_loss.item() * n
            scored = logits if mb is None else logits.masked_fill(~mb, float("-inf"))
            totals["top1"] += scored.argmax(1).eq(yb).sum().item()
            top5 = scored.topk(min(5, scored.size(1)), dim=1).indices
            totals["top5"] += top5.eq(yb.unsqueeze(1)).any(dim=1).sum().item()

    model.train()
    rows = max(totals["rows"], 1)
    return {
        "rows": totals["rows"],
        "loss": totals["loss"] / rows,
        "policy": totals["policy"] / rows,
        "value": totals["value"] / rows,
        "top1": 100.0 * totals["top1"] / rows,
        "top5": 100.0 * totals["top5"] / rows,
    }


def atomic_torch_save(value, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            torch.save(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def file_digest(path: Path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def resume_contract(args):
    keys = (
        "seed",
        "chunk_size",
        "shuffle_buffer",
        "val_fraction",
        "max_rows",
        "batch_size",
        "move_format",
        "encoding",
        "legal_mask",
        "label_smoothing",
        "value_weight",
        "lr",
        "min_lr",
        "warmup_steps",
        "total_steps",
        "weight_decay",
        "amp",
        "grad_clip",
        "compile_model",
    )
    return {
        **{key: getattr(args, key) for key in keys},
        "csv_sha256": file_digest(args.csv),
        "mapping_sha256": file_digest(args.mapping),
    }


def resume_chunks(chunks, consumed_rows):
    for payload, stats in chunks:
        size = payload[0].size(0)
        if consumed_rows:
            if consumed_rows < size:
                raise ValueError("Checkpoint is not on a chunk boundary")
            consumed_rows -= size
            continue
        yield payload, stats
    if consumed_rows:
        raise ValueError("Checkpoint offset exceeds the dataset")


def save_training_state(
        checkpoint_path: Path,
        model_path: Path,
        model: nn.Module,
        optimizer: torch.optim.Optimizer,
        next_epoch: int,
        rows_processed_in_epoch: int,
        total_rows_processed: int,
        global_step: int,
        best_val_loss: float,
        args,
        scaler=None,
) -> None:
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    model_path.parent.mkdir(parents=True, exist_ok=True)

    safe_args = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in vars(args).items()
    }

    raw_model = model._orig_mod if hasattr(model, "_orig_mod") else model
    state = {
        "model_state": raw_model.state_dict(),
        "optimizer_state": optimizer.state_dict(),
        "next_epoch": next_epoch,
        "rows_processed_in_epoch": rows_processed_in_epoch,
        "total_rows_processed": total_rows_processed,
        "global_step": global_step,
        "best_val_loss": best_val_loss,
        "args": safe_args,
        "saved_at": time.time(),
        "format_version": 2,
        "contract": args.resume_contract,
        "torch_rng": torch.get_rng_state(),
        "cuda_rng": torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None,
        "mps_rng": torch.mps.get_rng_state() if torch.backends.mps.is_available() else None,
        "scaler": scaler.state_dict() if scaler is not None else None,
    }
    atomic_torch_save(state, checkpoint_path)
    atomic_torch_save(raw_model.state_dict(), model_path)


def load_training_state(
        checkpoint_path: Path,
        model: nn.Module,
        optimizer: torch.optim.Optimizer,
        device: torch.device,
        expected_contract=None,
):
    state = torch.load(checkpoint_path, map_location=device, weights_only=False)
    if state.get("format_version") != 2 or state.get("contract") != expected_contract:
        raise ValueError(
            "Incompatible checkpoint or dataset/configuration changed. Use --no-resume for a new run with separate output paths."
        )
    model.load_state_dict(state["model_state"])
    optimizer.load_state_dict(state["optimizer_state"])
    torch.set_rng_state(state["torch_rng"].cpu())
    if state.get("cuda_rng") is not None and device.type == "cuda":
        torch.cuda.set_rng_state_all([rng.cpu() for rng in state["cuda_rng"]])
    if state.get("mps_rng") is not None and device.type == "mps":
        torch.mps.set_rng_state(state["mps_rng"].cpu())
    return state


def estimate_total_steps(csv_path: Path, args, batch_size: int) -> int:
    """Rough optimizer-step budget for the cosine schedule, from the CSV byte size."""
    if args.max_rows is not None:
        rows_per_epoch = args.max_rows
    else:
        with csv_path.open("r", encoding=args.encoding, errors="replace") as f:
            header = f.readline()
        # CSV-urile cu GameId (SHA-256) au ~145 bytes/rând; cele fără au ~80 bytes/rând
        bytes_per_row = 145 if "GameId" in header else 80
        rows_per_epoch = max(int(csv_path.stat().st_size / bytes_per_row), batch_size)
        rows_per_epoch = int(rows_per_epoch * (1.0 - args.val_fraction))
    return max(int(rows_per_epoch * args.epochs / batch_size), 1)


def main(argv=None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    for key in ("epochs", "chunk_size", "val_max_rows", "progress_every_chunks"):
        if getattr(args, key) < 1:
            parser.error(f"{key} must be positive")
    for key in ("batch_size", "total_steps", "max_rows"):
        if getattr(args, key) is not None and getattr(args, key) < 1:
            parser.error(f"{key} must be positive")
    for key in ("prefetch", "shuffle_buffer", "warmup_steps", "checkpoint_every_chunks"):
        if getattr(args, key) < 0:
            parser.error(f"{key} cannot be negative")
    if not 0 <= args.val_fraction < 1 or not 0 <= args.label_smoothing < 1:
        parser.error("val-fraction and label-smoothing must be in [0, 1)")
    if not 0 <= args.min_lr <= args.lr or args.lr <= 0 or args.value_weight < 0:
        parser.error("Invalid learning rate or value weight")

    if not args.csv.exists():
        print(f"CSV not found: {args.csv}", file=sys.stderr)
        raise SystemExit(1)
    if not args.mapping.exists():
        print(f"Move mapping not found: {args.mapping}", file=sys.stderr)
        raise SystemExit(1)

    torch.manual_seed(args.seed)

    move_list, move2idx = load_move_mapping(args.mapping)
    n_moves = len(move_list)
    device = choose_device(args.device)
    batch_size = choose_batch_size(device, args.batch_size)
    amp_enabled = choose_amp(device, args.amp)
    use_result = csv_has_result_column(args.csv, args.encoding)
    with args.csv.open(newline="", encoding=args.encoding) as source:
        prepared_split = "Split" in (csv.DictReader(source).fieldnames or [])

    if not use_result and args.value_weight > 0:
        print(
            "⚠️ CSV has no Result column — value head disabled for this run. "
            "Regenerate the CSV with a Result column to train it "
            "(training it against all-zero targets teaches the net that every position is a draw)."
        )
        args.value_weight = 0.0

    if args.total_steps is None:
        args.total_steps = estimate_total_steps(args.csv, args, batch_size)
    args.warmup_steps = min(args.warmup_steps, max(args.total_steps // 10, 1))
    if args.max_rows is not None:
        args.val_max_rows = min(args.val_max_rows, args.max_rows)

    print(
        f"Device: {device} | cython_batch: {HAS_CYTHON_BATCH} | moves: {n_moves} | "
        f"batch_size: {batch_size} | chunk_size: {args.chunk_size} | amp: {amp_enabled}"
    )
    print(
        f"CSV: {args.csv} | value_head: {'on' if use_result else 'off'} | "
        f"legal_mask: {args.legal_mask} | val_fraction: {args.val_fraction} | "
        f"shuffle_buffer: {args.shuffle_buffer} chunks | prefetch: {args.prefetch} | "
        f"lr: {args.lr}→{args.min_lr} over ~{args.total_steps} steps (warmup {args.warmup_steps})"
    )
    if prepared_split:
        print(
            "Prepared Split column controls membership; test rows are excluded. "
            "val_fraction only enables/disables epoch validation for this CSV."
        )
    sys.stdout.flush()

    args.batch_size = batch_size
    args.amp = amp_enabled
    args.resume_contract = resume_contract(args)
    model = ChessNet(n_moves).to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=args.lr,
        weight_decay=args.weight_decay,
    )
    criterion = nn.CrossEntropyLoss(label_smoothing=args.label_smoothing)

    start_epoch = 0
    resume_rows = 0
    total_rows_processed = 0
    global_step = 0
    best_val_loss = float("inf")
    best_model_path = args.model_path.with_name(args.model_path.stem + "_best" + args.model_path.suffix)

    state = None
    if args.resume and args.checkpoint_path.exists():
        state = load_training_state(args.checkpoint_path, model, optimizer, device, args.resume_contract)
        start_epoch = int(state.get("next_epoch", 0))
        resume_rows = int(state.get("rows_processed_in_epoch", 0))
        total_rows_processed = int(state.get("total_rows_processed", 0))
        global_step = int(state.get("global_step", 0))
        best_val_loss = float(state.get("best_val_loss", float("inf")))
        print(
            f"♻️ Resumed from checkpoint: epoch={start_epoch}, resume_rows={resume_rows}, "
            f"total_rows={total_rows_processed}, step={global_step}"
        )
    elif args.load_weights and args.model_path.exists():
        try:
            model.load_state_dict(torch.load(args.model_path, map_location=device))
            print(f"✅ Loaded existing DaniBot weights from {args.model_path}")
        except (RuntimeError, KeyError) as exc:
            print(f"⚠️ Could not load existing model weights: {exc}")

    if args.compile_model and hasattr(torch, "compile"):
        try:
            model = torch.compile(model)
            print("✅ torch.compile enabled")
        except Exception as exc:
            print(f"⚠️ torch.compile failed, continuing without it: {exc}")

    autocast_ctx, scaler = make_autocast(device, amp_enabled)
    if state is not None and state.get("scaler") is not None:
        scaler.load_state_dict(state["scaler"])

    for epoch in range(start_epoch, args.epochs):
        epoch_start = time.perf_counter()
        epoch_loss_sum = 0.0
        epoch_policy_sum = 0.0
        epoch_value_sum = 0.0
        epoch_correct = 0
        epoch_rows = 0
        chunk_idx = 0
        stats_snapshot = None
        best_stats = None
        skip_rows = resume_rows if epoch == start_epoch else 0
        rows_processed_this_epoch = skip_rows

        print(f"===== CSV EPOCH {epoch + 1}/{args.epochs} =====")
        sys.stdout.flush()

        chunks = iterate_csv_chunks(
            csv_path=args.csv,
            move2idx=move2idx,
            n_moves=n_moves,
            chunk_size=args.chunk_size,
            move_format=args.move_format,
            encoding=args.encoding,
            max_rows=args.max_rows,
            skip_valid_rows=0,
            split="train",
            val_fraction=args.val_fraction,
            seed=args.seed,
            use_result=use_result,
            legal_mask=args.legal_mask,
        )
        chunks = shuffled_chunks(
            prefetch(chunks, args.prefetch),
            args.shuffle_buffer,
            random.Random(args.seed + epoch),
        )
        chunks = resume_chunks(chunks, skip_rows)

        model.train()
        for (x_chunk, y_chunk, v_chunk, mask_chunk), stats_snapshot in chunks:
            chunk_idx += 1
            if best_stats is None or stats_snapshot["csv_rows_seen"] > best_stats["csv_rows_seen"]:
                best_stats = stats_snapshot
            prep_start = time.perf_counter()
            num_samples = x_chunk.size(0)

            if device.type == "cuda":
                x_chunk = x_chunk.pin_memory()
                y_chunk = y_chunk.pin_memory()
                v_chunk = v_chunk.pin_memory()
                if mask_chunk is not None:
                    mask_chunk = mask_chunk.pin_memory()

            indices = torch.randperm(num_samples)
            prep_time = time.perf_counter() - prep_start
            train_start = time.perf_counter()
            chunk_loss_sum = 0.0
            chunk_policy_sum = 0.0
            chunk_value_sum = 0.0
            chunk_correct = 0

            non_blocking = device.type == "cuda"
            for start in range(0, num_samples, batch_size):
                batch_indices = indices[start : start + batch_size]
                xb = x_chunk.index_select(0, batch_indices).to(device, non_blocking=non_blocking)
                yb = y_chunk.index_select(0, batch_indices).to(device, non_blocking=non_blocking)
                vb = v_chunk.index_select(0, batch_indices).to(device, non_blocking=non_blocking)
                mb = (
                    mask_chunk.index_select(0, batch_indices).to(device, non_blocking=non_blocking)
                    if mask_chunk is not None
                    else None
                )

                lr = lr_at_step(global_step, args)
                for group in optimizer.param_groups:
                    group["lr"] = lr

                optimizer.zero_grad(set_to_none=True)
                with autocast_ctx():
                    logits, value_pred = model(xb)
                    policy_loss = split_policy_loss(logits, yb, mb, args.label_smoothing, criterion)
                    if args.value_weight > 0:
                        value_loss = nn.functional.mse_loss(value_pred.squeeze(-1), vb)
                        loss = policy_loss + args.value_weight * value_loss
                    else:
                        value_loss = torch.zeros((), device=device)
                        loss = policy_loss

                if scaler.is_enabled():
                    scaler.scale(loss).backward()
                    if args.grad_clip > 0:
                        scaler.unscale_(optimizer)
                        torch.nn.utils.clip_grad_norm_(model.parameters(), args.grad_clip)
                    scaler.step(optimizer)
                    scaler.update()
                else:
                    loss.backward()
                    if args.grad_clip > 0:
                        torch.nn.utils.clip_grad_norm_(model.parameters(), args.grad_clip)
                    optimizer.step()

                global_step += 1

                with torch.no_grad():
                    chunk_loss_sum += loss.item() * xb.size(0)
                    chunk_policy_sum += policy_loss.item() * xb.size(0)
                    chunk_value_sum += value_loss.item() * xb.size(0)
                    scored = logits if mb is None else logits.masked_fill(~mb, float("-inf"))
                    chunk_correct += scored.argmax(1).eq(yb).sum().item()

            train_time = time.perf_counter() - train_start
            epoch_loss_sum += chunk_loss_sum
            epoch_policy_sum += chunk_policy_sum
            epoch_value_sum += chunk_value_sum
            epoch_correct += chunk_correct
            epoch_rows += num_samples
            total_rows_processed += num_samples
            rows_processed_this_epoch += num_samples

            if args.progress_every_chunks > 0 and (chunk_idx % args.progress_every_chunks == 0):
                avg_loss = epoch_loss_sum / max(epoch_rows, 1)
                acc = 100.0 * epoch_correct / max(epoch_rows, 1)
                pos_per_sec = num_samples / max(train_time, 1e-9)
                print(
                    f"Chunk {chunk_idx} | Samples: {num_samples} | Prep: {prep_time:.2f}s | "
                    f"Train: {train_time:.2f}s ({pos_per_sec:.0f} pos/s) | "
                    f"LR: {lr_at_step(global_step, args):.2e} | "
                    f"Loss: {chunk_loss_sum / max(num_samples, 1):.4f} | "
                    f"Policy: {chunk_policy_sum / max(num_samples, 1):.4f} | "
                    f"Value: {chunk_value_sum / max(num_samples, 1):.4f} | "
                    f"Avg Loss: {avg_loss:.4f} | Acc: {acc:.1f}% | Rows: {epoch_rows}"
                )
                if args.json_metrics:
                    print(
                        json.dumps(
                            {
                                "event": "training_metrics",
                                "phase": "training",
                                "epoch": epoch + 1,
                                "rows": rows_processed_this_epoch,
                                "loss": avg_loss,
                                "top1": acc,
                                "positions_per_second": pos_per_sec,
                            }
                        ),
                        flush=True,
                    )
                sys.stdout.flush()

            if args.checkpoint_every_chunks > 0 and (chunk_idx % args.checkpoint_every_chunks == 0):
                save_training_state(
                    checkpoint_path=args.checkpoint_path,
                    model_path=args.model_path,
                    model=model,
                    optimizer=optimizer,
                    next_epoch=epoch,
                    rows_processed_in_epoch=rows_processed_this_epoch,
                    total_rows_processed=total_rows_processed,
                    global_step=global_step,
                    best_val_loss=best_val_loss,
                    args=args,
                    scaler=scaler,
                )
                print(f"💾 Checkpoint saved at chunk {chunk_idx}")
                sys.stdout.flush()

        epoch_time = time.perf_counter() - epoch_start

        if epoch_rows == 0 and skip_rows == 0:
            raise ValueError("No trainable rows were found in the CSV")

        acc = 0.0
        if epoch_rows:
            avg_loss = epoch_loss_sum / epoch_rows
            avg_policy = epoch_policy_sum / epoch_rows
            avg_value = epoch_value_sum / epoch_rows
            acc = 100.0 * epoch_correct / epoch_rows

            print(
                f"Epoch {epoch + 1}/{args.epochs} | Avg Loss: {avg_loss:.4f} | "
                f"Policy: {avg_policy:.4f} | Value: {avg_value:.4f} | "
                f"Acc: {acc:.1f}% | Rows: {epoch_rows} | "
                f"Time: {epoch_time:.1f}s ({epoch_rows / max(epoch_time, 1e-9):.0f} pos/s)"
            )
        else:
            print("All training chunks already committed; finishing validation and epoch checkpoint.")
        stats_snapshot = best_stats
        if stats_snapshot is not None:
            print(
                "CSV stats | "
                f"seen={stats_snapshot['csv_rows_seen']} | "
                f"games={stats_snapshot['games_seen']} | "
                f"valid={stats_snapshot['valid_rows_seen']} | "
                f"invalid_fen={stats_snapshot['invalid_fen']} | "
                f"invalid_move={stats_snapshot['invalid_move']} | "
                f"unmapped={stats_snapshot['unmapped_move']}"
            )
        sys.stdout.flush()

        if args.val_fraction > 0:
            val_start = time.perf_counter()
            metrics = evaluate(model, device, args, move2idx, n_moves, criterion, batch_size, use_result)
            print(
                f"Validation | Loss: {metrics['loss']:.4f} | Policy: {metrics['policy']:.4f} | "
                f"Value: {metrics['value']:.4f} | Top-1: {metrics['top1']:.1f}% | "
                f"Top-5: {metrics['top5']:.1f}% | Rows: {metrics['rows']} | "
                f"Time: {time.perf_counter() - val_start:.1f}s"
            )
            if args.json_metrics:
                print(
                    json.dumps(
                        {
                            "event": "training_metrics",
                            "phase": "validation",
                            "epoch": epoch + 1,
                            "validation": metrics,
                        }
                    ),
                    flush=True,
                )
            gap = acc - metrics["top1"]
            if epoch_rows and gap > 5.0:
                print(f"⚠️ Train/val top-1 gap is {gap:.1f}pp — the model is starting to memorize.")
            if metrics["rows"] > 0 and metrics["loss"] < best_val_loss:
                best_val_loss = metrics["loss"]
                raw_model = model._orig_mod if hasattr(model, "_orig_mod") else model
                atomic_torch_save(raw_model.state_dict(), best_model_path)
                print(f"🏆 New best validation loss — saved {best_model_path.name}")
            sys.stdout.flush()

        save_training_state(
            checkpoint_path=args.checkpoint_path,
            model_path=args.model_path,
            model=model,
            optimizer=optimizer,
            next_epoch=epoch + 1,
            rows_processed_in_epoch=0,
            total_rows_processed=total_rows_processed,
            global_step=global_step,
            best_val_loss=best_val_loss,
            args=args,
            scaler=scaler,
        )
        print(f"💾 Epoch checkpoint + model saved → {args.model_path}")
        sys.stdout.flush()
        resume_rows = 0

    print(f"✅ CSV training complete. Model saved to {args.model_path}")
    if args.val_fraction > 0 and best_val_loss < float("inf"):
        print(f"   Best validation loss {best_val_loss:.4f} → {best_model_path}")


if __name__ == "__main__":
    main()
