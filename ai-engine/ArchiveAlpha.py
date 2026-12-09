import argparse
import atexit
import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor
import random
import hashlib
from pathlib import Path
import sys
import chess
import chess.pgn
import numpy as np
import torch
import torch.nn as nn
import torch.nn.utils
from ChessNet import ChessNet
from contextlib import nullcontext
import os
import json
import math
import queue
import threading
import time

def atomic_torch_save(value, path):
    # Lazy import: the CSV trainer itself imports this module's board encoder.
    from train_csv_danibot import atomic_torch_save as save
    save(value, path)


USE_CYTHON_ENCODE = os.getenv("CHESS_ENCODE_FORCE_PYTHON", "0") != "1"
if USE_CYTHON_ENCODE:
    try:
        from fastgame.board_encode import encode_board_array as cy_encode_board_array
        HAS_CYTHON_ENCODE = True
    except ImportError:
        cy_encode_board_array = None
        HAS_CYTHON_ENCODE = False
    try:
        from fastgame.board_encode import encode_board_batch as cy_encode_board_batch
        HAS_CYTHON_BATCH = True
    except ImportError:
        cy_encode_board_batch = None
        HAS_CYTHON_BATCH = False
else:
    cy_encode_board_array = None
    HAS_CYTHON_ENCODE = False
    cy_encode_board_batch = None
    HAS_CYTHON_BATCH = False

try:
    from numba import njit
    HAS_NUMBA = True
except ImportError:
    njit = None
    HAS_NUMBA = False

# ── dataset utilities ─────────────────────────────────────────────────────────

# Removed per-sample FEN parsing dataset; chunk tensors are built directly
# from live board states to avoid expensive board reconstruction in __getitem__.

def _encode_board_numpy(board):
    """Fast NumPy encoding using bitboards."""
    arr = np.zeros((18, 8, 8), dtype=np.float32)

    # Piece planes from bitboards (python-chess stores them as uint64 masks)
    piece_specs = (
        (chess.PAWN, chess.WHITE, 0),
        (chess.KNIGHT, chess.WHITE, 1),
        (chess.BISHOP, chess.WHITE, 2),
        (chess.ROOK, chess.WHITE, 3),
        (chess.QUEEN, chess.WHITE, 4),
        (chess.KING, chess.WHITE, 5),
        (chess.PAWN, chess.BLACK, 6),
        (chess.KNIGHT, chess.BLACK, 7),
        (chess.BISHOP, chess.BLACK, 8),
        (chess.ROOK, chess.BLACK, 9),
        (chess.QUEEN, chess.BLACK, 10),
        (chess.KING, chess.BLACK, 11),
    )

    for piece_type, color, plane in piece_specs:
        bb = board.pieces_mask(piece_type, color)
        while bb:
            lsb = bb & -bb
            sq = lsb.bit_length() - 1
            arr[plane, sq // 8, sq % 8] = 1.0
            bb ^= lsb

    # Turn indicator
    if board.turn == chess.WHITE:
        arr[12, :, :] = 1.0

    # Castling rights
    if board.has_kingside_castling_rights(chess.WHITE):
        arr[13, :, :] = 1.0
    if board.has_queenside_castling_rights(chess.WHITE):
        arr[14, :, :] = 1.0
    if board.has_kingside_castling_rights(chess.BLACK):
        arr[15, :, :] = 1.0
    if board.has_queenside_castling_rights(chess.BLACK):
        arr[16, :, :] = 1.0

    # En passant
    if board.ep_square is not None:
        arr[17, board.ep_square // 8, board.ep_square % 8] = 1.0

    return arr


if HAS_NUMBA:
    @njit(cache=True)
    def _fill_piece_planes_numba(arr, masks):
        for plane in range(12):
            bb = masks[plane]
            for sq in range(64):
                if (bb >> sq) & np.uint64(1):
                    arr[plane, sq // 8, sq % 8] = 1.0


    def _encode_board_numba(board):
        arr = np.zeros((18, 8, 8), dtype=np.float32)
        masks = np.array([
            board.pieces_mask(chess.PAWN, chess.WHITE),
            board.pieces_mask(chess.KNIGHT, chess.WHITE),
            board.pieces_mask(chess.BISHOP, chess.WHITE),
            board.pieces_mask(chess.ROOK, chess.WHITE),
            board.pieces_mask(chess.QUEEN, chess.WHITE),
            board.pieces_mask(chess.KING, chess.WHITE),
            board.pieces_mask(chess.PAWN, chess.BLACK),
            board.pieces_mask(chess.KNIGHT, chess.BLACK),
            board.pieces_mask(chess.BISHOP, chess.BLACK),
            board.pieces_mask(chess.ROOK, chess.BLACK),
            board.pieces_mask(chess.QUEEN, chess.BLACK),
            board.pieces_mask(chess.KING, chess.BLACK),
        ], dtype=np.uint64)

        _fill_piece_planes_numba(arr, masks)

        if board.turn == chess.WHITE:
            arr[12, :, :] = 1.0
        if board.has_kingside_castling_rights(chess.WHITE):
            arr[13, :, :] = 1.0
        if board.has_queenside_castling_rights(chess.WHITE):
            arr[14, :, :] = 1.0
        if board.has_kingside_castling_rights(chess.BLACK):
            arr[15, :, :] = 1.0
        if board.has_queenside_castling_rights(chess.BLACK):
            arr[16, :, :] = 1.0
        if board.ep_square is not None:
            arr[17, board.ep_square // 8, board.ep_square % 8] = 1.0

        return arr


def encode_board_array(board):
    """18-plane feature encoding with Cython/Numba/NumPy fallback (NumPy array)."""
    if HAS_CYTHON_ENCODE:
        arr = cy_encode_board_array(board)
    elif HAS_NUMBA:
        arr = _encode_board_numba(board)
    else:
        arr = _encode_board_numpy(board)
    return arr.astype(np.float32, copy=False)


def encode_board(board):
    """Backward-compatible tensor helper used by gameplay/training scripts."""
    return torch.from_numpy(encode_board_array(board))


def _result_to_value(result_str: str, turn_is_white: bool) -> float:
    """Convert game result to value from perspective of side to move."""
    if result_str == '1-0':
        return 1.0 if turn_is_white else -1.0
    elif result_str == '0-1':
        return -1.0 if turn_is_white else 1.0
    else:
        return 0.0


def build_chunk_tensors(games, move2idx, legal_mask=False, n_moves=0):
    """Encode one chunk of games into contiguous tensors once, then train from them.

    Uses Cython batch encoding when available for ~3-5x speedup on the encoding step.
    Returns (x, y_policy, y_value, legal_mask_or_None) or (None, None, None, None).
    """
    # Collect boards and labels first, then batch-encode
    boards = []
    y_list = []
    v_list = []

    for game in games:
        if game.errors or game.headers.get("Variant", "Standard") not in ("Standard", "Chess"):
            continue
        result_str = game.headers.get("Result", "*")
        if result_str not in ("1-0", "0-1", "1/2-1/2"):
            continue
        board = game.board()
        for move in game.mainline_moves():
            idx = move2idx.get(move.uci())
            if idx is not None:
                boards.append(board.copy(stack=False))
                y_list.append(idx)
                v_list.append(_result_to_value(result_str, board.turn == chess.WHITE))
            board.push(move)

    if not boards:
        return None, None, None, None

    # Batch encode all boards at once (Cython fast path)
    if HAS_CYTHON_BATCH:
        x_np = cy_encode_board_batch(boards)
    else:
        x_list = [encode_board_array(b) for b in boards]
        x_np = np.stack(x_list, axis=0)

    y_np = np.asarray(y_list, dtype=np.int64)
    v_np = np.asarray(v_list, dtype=np.float32)

    mask_t = None
    if legal_mask:
        mask_np = np.zeros((len(boards), n_moves), dtype=bool)
        for i, b in enumerate(boards):
            for mv in b.legal_moves:
                j = move2idx.get(mv.uci())
                if j is not None:
                    mask_np[i, j] = True
        mask_t = torch.from_numpy(mask_np)

    return (torch.from_numpy(x_np.astype(np.uint8, copy=False)), torch.from_numpy(y_np),
            torch.from_numpy(v_np), mask_t)

def synchronize_device(device):
    if device.type == 'mps':
        torch.mps.synchronize()
    elif device.type == 'cuda':
        torch.cuda.synchronize()


def lr_at_step(step, peak_lr, min_lr, warmup_steps, total_steps):
    """Linear warmup then cosine decay, evaluated per optimizer step.

    The old schedule was a constant LR for the whole run, which leaves accuracy
    on the table late in training.
    """
    if warmup_steps > 0 and step < warmup_steps:
        return peak_lr * (step + 1) / warmup_steps
    total = max(total_steps, warmup_steps + 1)
    progress = (step - warmup_steps) / max(total - warmup_steps, 1)
    progress = min(max(progress, 0.0), 1.0)
    return min_lr + 0.5 * (peak_lr - min_lr) * (1.0 + math.cos(math.pi * progress))


def prefetch_iter(iterable, depth):
    """Run `iterable` on a background thread so PGN parsing overlaps with training."""
    if depth <= 0:
        yield from iterable
        return

    q = queue.Queue(maxsize=depth)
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
            if hasattr(iterable, 'close'):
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


def game_is_validation(game_id, seed, val_fraction):
    """Deterministic per-game split, stable across epochs and runs."""
    if val_fraction <= 0.0:
        return False
    h = (game_id * 2654435761 + seed * 40503) & 0xFFFFFFFF
    return (h / 0x100000000) < val_fraction


def eligible_headers(headers, min_elo=0):
    if headers.get('Result') not in ('1-0', '0-1', '1/2-1/2'):
        return False
    if headers.get('Variant', 'Standard') not in ('Standard', 'Chess'):
        return False
    if min_elo:
        try:
            return min(int(headers.get('WhiteElo', '')), int(headers.get('BlackElo', ''))) >= min_elo
        except ValueError:
            return False
    return True


def resume_contract(args):
    source = Path(args.pgn).resolve()
    stat = source.stat()
    keys = ('chunk_size', 'batch_size', 'seed', 'val_fraction', 'val_games',
            'val_max_positions', 'min_elo', 'legal_mask', 'lr', 'min_lr',
            'warmup_steps', 'total_steps', 'label_smoothing', 'value_weight', 'grad_clip')
    return {'dataset': str(source), 'bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
            'mapping': hashlib.sha256(Path('move_mapping.json').read_bytes()).hexdigest(),
            'settings': {key: getattr(args, key) for key in keys}}


def read_game_chunks(pgn_path, chunk_size, move2idx, encoding='utf-8',
                     split='train', val_fraction=0.0, seed=1234,
                     legal_mask=False, n_moves=0, min_elo=0):
    """Yield (x, y, v, mask, n_games) chunks for one split of the PGN.

    Games are assigned to train/val by a hash of their sequential index, not by
    position in the file. Taking the head of the file instead would validate on
    the oldest games only — Lichess databases are chronological, so that holdout
    is not a representative sample.
    """
    with open(pgn_path, 'r', encoding=encoding, errors='replace') as f:
        game_id = -1
        while True:
            games = []
            while len(games) < chunk_size:
                offset = f.tell()
                headers = chess.pgn.read_headers(f)
                if headers is None:
                    break
                game_id += 1
                in_val = game_is_validation(game_id, seed, val_fraction)
                if in_val != (split == 'val') or not eligible_headers(headers, min_elo):
                    continue
                f.seek(offset)
                g = chess.pgn.read_game(f)
                if g is not None and not g.errors:
                    games.append(g)
            if not games:
                return
            x, y, v, m = build_chunk_tensors(games, move2idx, legal_mask, n_moves)
            yield x, y, v, m, len(games)


def count_training_steps(args, move2idx, batch_size):
    """Count actual mapped positions and chunk batches, without encoding boards."""
    positions = games = steps = total_positions = total_games = 0
    with open(args.pgn, encoding='utf-8', errors='replace') as source:
        game_id = -1
        while True:
            offset = source.tell()
            headers = chess.pgn.read_headers(source)
            if headers is None:
                break
            game_id += 1
            if game_is_validation(game_id, args.seed, args.val_fraction) or not eligible_headers(headers, args.min_elo):
                continue
            source.seek(offset)
            game = chess.pgn.read_game(source)
            if game is None or game.errors:
                continue
            positions += sum(move.uci() in move2idx for move in game.mainline_moves())
            games += 1
            total_games += 1
            if games == args.chunk_size:
                steps += math.ceil(positions / batch_size)
                total_positions += positions
                games = positions = 0
    steps += math.ceil(positions / batch_size)
    total_positions += positions
    if not steps:
        raise ValueError('No eligible training positions after Elo/result/split filtering')
    print(f'Training data: {total_games} games, {total_positions} positions, {steps} steps/epoch', flush=True)
    return steps * args.epochs


def masked_policy_loss(logits, targets, mask, label_smoothing, criterion):
    """Cross-entropy restricted to legal moves.

    -inf logits cannot go through nn.CrossEntropyLoss with label smoothing: the
    smoothing puts weight on every class, so the illegal ones make the loss inf.
    Spread the smoothing mass over the legal moves instead.
    """
    if mask is None:
        return criterion(logits, targets)
    log_probs = torch.log_softmax(logits.masked_fill(~mask, float('-inf')), dim=1)
    target_lp = log_probs.gather(1, targets.unsqueeze(1)).squeeze(1)
    if label_smoothing <= 0:
        return -target_lp.mean()
    n_legal = mask.sum(dim=1).clamp(min=1)
    legal_lp = log_probs.masked_fill(~mask, 0.0).sum(dim=1) / n_legal
    return -((1.0 - label_smoothing) * target_lp + label_smoothing * legal_lp).mean()


@torch.no_grad()
def evaluate_holdout(model, holdout, device, criterion, batch_size, value_weight,
                     label_smoothing=0.0):
    """Policy/value metrics on games the trainer never sees."""
    if not holdout:
        return None
    model.eval()
    rows = loss_sum = policy_sum = value_sum = 0.0
    top1 = top5 = 0
    for x_chunk, y_chunk, v_chunk, m_chunk in holdout:
        for start in range(0, x_chunk.size(0), batch_size):
            xb = x_chunk[start:start + batch_size].to(device, dtype=torch.float32)
            yb = y_chunk[start:start + batch_size].to(device)
            vb = v_chunk[start:start + batch_size].to(device)
            mb = m_chunk[start:start + batch_size].to(device) if m_chunk is not None else None
            logits, value_pred = model(xb)
            policy_loss = masked_policy_loss(logits, yb, mb, label_smoothing, criterion)
            value_loss = nn.functional.mse_loss(value_pred.squeeze(-1), vb)
            n = xb.size(0)
            rows += n
            loss_sum += (policy_loss + value_weight * value_loss).item() * n
            policy_sum += policy_loss.item() * n
            value_sum += value_loss.item() * n
            scored = logits if mb is None else logits.masked_fill(~mb, float('-inf'))
            top1 += scored.argmax(1).eq(yb).sum().item()
            top5 += scored.topk(min(5, scored.size(1)), dim=1).indices.eq(yb.unsqueeze(1)).any(1).sum().item()
    model.train()
    rows = max(rows, 1)
    return {
        'rows': int(rows),
        'loss': loss_sum / rows,
        'policy': policy_sum / rows,
        'value': value_sum / rows,
        'top1': 100.0 * top1 / rows,
        'top5': 100.0 * top5 / rows,
    }


def save_resume_state(path, model, optimizer, epoch, chunks_done, global_step,
                      best_val_loss, args, scaler=None):
    """Persist enough to continue a long PGN run after an interruption."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    raw = model._orig_mod if hasattr(model, '_orig_mod') else model
    atomic_torch_save({
        'version': 2,
        'contract': resume_contract(args),
        'rng': {'python': random.getstate(), 'numpy': np.random.get_state(), 'torch': torch.get_rng_state(),
                'cuda': torch.cuda.get_rng_state_all() if torch.cuda.is_available() else None},
        'scaler': scaler.state_dict() if scaler is not None else None,
        'model_state': raw.state_dict(),
        'optimizer_state': optimizer.state_dict(),
        'epoch': epoch,
        'chunks_done_in_epoch': chunks_done,
        'global_step': global_step,
        'best_val_loss': best_val_loss,
        'args': {k: str(v) for k, v in vars(args).items()},
        'saved_at': time.time(),
    }, Path(path))


def load_resume_state(path, model, optimizer, device, args=None, scaler=None):
    state = torch.load(path, map_location=device, weights_only=False)
    if args is not None and state.get('contract') != resume_contract(args):
        raise ValueError('Checkpoint incompatible with dataset/settings; use a new checkpoint path and --no-resume.')
    raw = model._orig_mod if hasattr(model, '_orig_mod') else model
    raw.load_state_dict(state['model_state'])
    optimizer.load_state_dict(state['optimizer_state'])
    if state.get('rng'):
        rng = state['rng']
        random.setstate(rng['python'])
        np.random.set_state(rng['numpy'])
        torch.set_rng_state(rng['torch'].cpu())
        if rng['cuda'] is not None and torch.cuda.is_available():
            torch.cuda.set_rng_state_all([item.cpu() for item in rng['cuda']])
    if scaler is not None and state.get('scaler') is not None:
        scaler.load_state_dict(state['scaler'])
    return state


# ── main ─────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description='Train on Lichess PGN archive')
    p.add_argument('--pgn',          default='lichess_2350plus.pgn', help='PGN file of games')
    p.add_argument('--epochs',       type=int, default=10, help='Number of training epochs')
    p.add_argument('--batch-size',   type=int, default=None, help='Positions per batch (auto-tuned per device when omitted)')
    p.add_argument('--chunk-size',   type=int, default=300, help='Games per chunk')
    p.add_argument('--lr',           type=float, default=1e-3)
    p.add_argument('--model-path',   default='checkpoints/archivealpha_candidate.pth', help='Separate candidate model output; never the champion')
    p.add_argument('--amp', dest='amp', action='store_true', help='Enable mixed precision on CUDA/MPS')
    p.add_argument('--no-amp', dest='amp', action='store_false', help='Disable mixed precision')
    p.add_argument('--compile', dest='compile_model', action='store_true', help='Enable torch.compile for model')
    p.add_argument('--no-compile', dest='compile_model', action='store_false', help='Disable torch.compile')
    p.add_argument('--chunk-on-device', dest='chunk_on_device', action='store_true', help='Move whole chunk to device before batching')
    p.add_argument('--no-chunk-on-device', dest='chunk_on_device', action='store_false', help='Keep chunk on CPU and copy per batch')
    p.add_argument('--grad-clip', type=float, default=1.0, help='Gradient norm clip value; <=0 disables clipping')
    p.add_argument('--val-games', type=int, default=2000, help='Games held out for validation; 0 disables validation')
    p.add_argument('--val-max-positions', type=int, default=60000, help='Cap on held-out positions kept in memory')
    p.add_argument('--val-fraction', type=float, default=0.02, help='Fraction of games held out (deterministic per-game hash)')
    p.add_argument('--seed', type=int, default=1234, help='RNG seed; also fixes the train/val split')
    p.add_argument('--legal-mask', dest='legal_mask', action='store_true', help='Mask illegal moves out of the policy softmax')
    p.add_argument('--no-legal-mask', dest='legal_mask', action='store_false')
    p.add_argument('--checkpoint-path', default='checkpoints/archivealpha_resume.pt', help='Resume checkpoint path')
    p.add_argument('--checkpoint-every-chunks', type=int, default=100, help='Save model + resume state every N chunks')
    p.add_argument('--resume', dest='resume', action='store_true', help='Resume from checkpoint if present')
    p.add_argument('--no-resume', dest='resume', action='store_false', help='Ignore the resume checkpoint')
    p.add_argument('--min-lr', type=float, default=1e-5, help='Final LR of the cosine decay')
    p.add_argument('--warmup-steps', type=int, default=500, help='Linear LR warmup steps; 0 disables warmup')
    p.add_argument('--total-steps', type=int, default=None, help='Optimizer steps the cosine decay spans (estimated from PGN size when omitted)')
    p.add_argument('--label-smoothing', type=float, default=0.05, help='Policy cross-entropy label smoothing')
    p.add_argument('--value-weight', type=float, default=1.0, help='Weight of the value loss')
    p.add_argument('--prefetch', type=int, default=3, help='Chunks parsed/encoded ahead on a loader thread; 0 disables it')
    p.add_argument('--training-only', dest='training_only', action='store_true', help='Use throughput-focused training mode (skip accuracy metrics)')
    p.add_argument('--full-metrics', dest='training_only', action='store_false', help='Compute full accuracy metrics during training')
    p.set_defaults(amp=None, compile_model=False, chunk_on_device=None, training_only=True,
                   legal_mask=False, resume=True)
    p.add_argument('--device', choices=['auto', 'cpu', 'mps', 'cuda'], default='auto')
    p.add_argument('--threads', type=int, default=min(4, os.cpu_count() or 1))
    p.add_argument('--min-elo', type=int, default=0, help='Minimum rating of BOTH players; unrated games excluded when >0')
    p.add_argument('--no-promotion-match', action='store_true', help='Skip the 50-game evaluation/promotion after each epoch')
    p.add_argument('--champion-path', default='danibot.pth')
    p.add_argument('--promotion-simulations', type=int, default=64)
    p.add_argument('--promotion-max-plies', type=int, default=400)
    p.add_argument('--init-model', type=Path, help='Initialize a NEW candidate from existing weights; incompatible with existing candidate/resume')
    p.add_argument('--data-workers', type=int, default=0, help='Parallel CSV encoding processes; 0 uses loader thread only')
    p.add_argument('--promotion-workers', type=int, default=min(8, os.cpu_count() or 1), help='Parallel promotion processes')
    p.add_argument('--prepared-csv', type=Path, help='Reusable CSV cache (default: <PGN>.archive.csv)')
    p.add_argument('--no-prepared-csv', action='store_true', help='Read PGN directly instead of preparing/reusing CSV')
    args = p.parse_args()
    if args.data_workers < 0 or args.promotion_workers < 1:
        p.error('data-workers must be nonnegative and promotion-workers positive')
    if args.promotion_simulations < 1 or args.promotion_max_plies <= 6:
        p.error('Promotion requires positive simulations and max-plies > 6')
    if not args.no_promotion_match:
        from archive_promotion import check_paths
        try:
            check_paths(args.model_path, args.checkpoint_path, args.champion_path)
        except ValueError as exc:
            p.error(str(exc))

    for key in ('epochs', 'chunk_size', 'threads'):
        if getattr(args, key) < 1:
            p.error(f'{key} must be positive')
    if args.batch_size is not None and args.batch_size < 1:
        p.error('batch-size must be positive')
    if not 0 <= args.val_fraction < 1 or not 0 <= args.label_smoothing < 1:
        p.error('val-fraction and label-smoothing must be in [0, 1)')
    if args.lr <= 0 or not 0 <= args.min_lr <= args.lr or args.value_weight < 0:
        p.error('Invalid learning rate or value weight')
    for key in ('min_elo', 'prefetch', 'val_games', 'warmup_steps', 'checkpoint_every_chunks'):
        if getattr(args, key) < 0:
            p.error(f'{key} cannot be negative')
    if args.val_max_positions < 1 or (args.total_steps is not None and args.total_steps < 1):
        p.error('val-max-positions and total-steps must be positive')
    if args.val_games == 0:
        args.val_fraction = 0.0
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.set_num_threads(args.threads)


    # ── Load move mapping ─────────────────────────────────────────────────
    print("Loading move mappings from move_mapping.json...")
    sys.stdout.flush()
    with open('move_mapping.json', 'r', encoding='utf-8') as fmap:
        move_list = json.load(fmap)
    move2idx = {m: i for i, m in enumerate(move_list)}
    n_moves = len(move_list)
    print(f"Loaded {n_moves} moves from mapping file.")
    sys.stdout.flush()

    # ── Check PGN file ────────────────────────────────────────────────────
    if not os.path.exists(args.pgn):
        print(f"❌ PGN file not found: {args.pgn}")
        print("Download a Lichess database from https://database.lichess.org/")
        sys.stdout.flush()
        sys.exit(1)

    # ── Device ────────────────────────────────────────────────────────────
    if args.device != 'auto':
        device = torch.device(args.device)
    elif torch.backends.mps.is_available():
        device = torch.device('mps')
    elif torch.cuda.is_available():
        device = torch.device('cuda')
    else:
        device = torch.device('cpu')

    if device.type == 'cuda':
        torch.backends.cudnn.benchmark = True

    # Device-aware defaults for no-argument runs; explicit CLI values still win.
    if device.type == 'mps':
        default_batch_size = 384
        default_amp = False
        default_chunk_on_device = False
    elif device.type == 'cuda':
        default_batch_size = 256
        default_amp = True
        default_chunk_on_device = True
    else:
        default_batch_size = 256
        default_amp = False
        default_chunk_on_device = False

    batch_size = args.batch_size if args.batch_size is not None else default_batch_size
    args.batch_size = batch_size
    amp_enabled = args.amp if args.amp is not None else default_amp
    chunk_on_device = args.chunk_on_device if args.chunk_on_device is not None else default_chunk_on_device
    print(
        f"Device: {device}, moves: {n_moves}, batch_size: {batch_size}, amp: {amp_enabled}, "
        f"compile: {args.compile_model}, chunk_on_device: {chunk_on_device}, training_only: {args.training_only}"
    )
    sys.stdout.flush()

    # ── Single shared model (consistent with rest of app) ─────────────────
    print(f'Resources: training threads={args.threads}, data workers={args.data_workers}, promotion workers={args.promotion_workers}', flush=True)
    model = ChessNet(n_moves).to(device)

    adam_kwargs = dict(lr=args.lr, weight_decay=1e-5)
    if device.type == 'cuda':
        try:
            optimizer = torch.optim.Adam(model.parameters(), fused=True, **adam_kwargs)
        except TypeError:
            optimizer = torch.optim.Adam(model.parameters(), **adam_kwargs)
    else:
        optimizer = torch.optim.Adam(model.parameters(), **adam_kwargs)

    criterion = nn.CrossEntropyLoss(label_smoothing=args.label_smoothing)

    data_pool = None
    if args.data_workers and not args.no_prepared_csv:
        from archive_dataset import init_data_worker
        data_pool = ProcessPoolExecutor(args.data_workers, mp_context=mp.get_context('spawn'), initializer=init_data_worker)
        atexit.register(data_pool.shutdown, wait=True, cancel_futures=True)
    prepared = metadata = None
    if not args.no_prepared_csv:
        from archive_dataset import prepare_csv, csv_chunks, steps_per_epoch
        prepared, metadata = prepare_csv(args.pgn, args.prepared_csv or Path(args.pgn).with_suffix('.archive.csv'),
                                         move2idx, args.min_elo, args.seed, args.val_fraction, args.legal_mask)

    def chunks(split, skip=0):
        if prepared is not None:
            raw_skip = 0
            usable = 0
            counts = metadata['game_positions'][split]
            while usable < skip and raw_skip * args.chunk_size < len(counts):
                if sum(counts[raw_skip * args.chunk_size:(raw_skip+1) * args.chunk_size]):
                    usable += 1
                raw_skip += 1
            return csv_chunks(prepared, args.chunk_size, move2idx, split, args.legal_mask, n_moves, raw_skip, data_pool, args.data_workers or 1)
        return read_game_chunks(args.pgn, args.chunk_size, move2idx, split=split,
                                val_fraction=args.val_fraction, seed=args.seed,
                                legal_mask=args.legal_mask, n_moves=n_moves, min_elo=args.min_elo)

    if args.total_steps is None:
        print('Counting eligible training positions for the LR schedule...', flush=True)
        args.total_steps = steps_per_epoch(metadata, args.chunk_size, batch_size) * args.epochs if metadata is not None else count_training_steps(args, move2idx, batch_size)
        if args.total_steps < 1:
            p.error("No eligible training positions")
    args.warmup_steps = min(args.warmup_steps, max(args.total_steps // 10, 1))
    print(f"LR schedule: {args.lr} -> {args.min_lr} over {args.total_steps} steps (warmup {args.warmup_steps})")
    sys.stdout.flush()

    if args.init_model is not None:
        if Path(args.model_path).exists() or (args.resume and Path(args.checkpoint_path).exists()):
            p.error('--init-model requires a new candidate and no existing resume checkpoint')
        model.load_state_dict(torch.load(args.init_model, map_location=device, weights_only=True))
        print(f'Initialized candidate from {args.init_model}', flush=True)

    # Load existing model if available
    if os.path.exists(args.model_path):
        try:
            model.load_state_dict(torch.load(args.model_path, map_location=device))
            print(f"✅ Existing model loaded from {args.model_path}")
        except (RuntimeError, KeyError) as e:
            print(f"⚠️ Could not load old model: {e}")
            print("Architecture changed — training from scratch.")
    sys.stdout.flush()

    if args.compile_model and hasattr(torch, 'compile'):
        try:
            model = torch.compile(model)
            print("✅ torch.compile enabled")
        except Exception as e:
            print(f"⚠️ torch.compile failed, continuing without it: {e}")
        sys.stdout.flush()

    if amp_enabled and device.type == 'cuda':
        autocast_ctx = lambda: torch.autocast(device_type='cuda', dtype=torch.float16)
    elif amp_enabled and device.type == 'mps':
        # fp16 on MPS runs without a GradScaler, so gradients can underflow to zero.
        # bf16 has the range to be safe; note it measures slower than fp32 here.
        autocast_ctx = lambda: torch.autocast(device_type='mps', dtype=torch.bfloat16)
    else:
        autocast_ctx = nullcontext

    # Use the newer GradScaler API when available to avoid deprecation warnings.
    if hasattr(torch, 'amp') and hasattr(torch.amp, 'GradScaler'):
        scaler = torch.amp.GradScaler('cuda', enabled=amp_enabled and device.type == 'cuda')
    else:
        scaler = torch.cuda.amp.GradScaler(enabled=amp_enabled and device.type == 'cuda')

    # ── Hold out whole games for validation ───────────────────────────────
    # Whole games, not random positions: consecutive positions come from the same
    # game, so a positional split would leak near-duplicates and inflate accuracy.
    holdout = []
    holdout_games = 0
    holdout_rows = 0
    if args.val_games > 0 and args.val_fraction > 0:
        print(f"Collecting up to {args.val_games} validation games "
              f"({args.val_fraction:.1%} of the file, by game hash)...")
        sys.stdout.flush()
        for x_c, y_c, v_c, m_c, n_g in chunks('val'):
            holdout_games += n_g
            if x_c is not None and holdout_rows < args.val_max_positions:
                room = args.val_max_positions - holdout_rows
                if x_c.size(0) > room:
                    x_c, y_c, v_c = x_c[:room], y_c[:room], v_c[:room]
                    m_c = m_c[:room] if m_c is not None else None
                # The encoding is strictly 0/1, so uint8 is lossless and cuts the
                # resident set 4x.
                holdout.append((x_c.to(torch.uint8), y_c, v_c, m_c))
                holdout_rows += x_c.size(0)
            if holdout_games >= args.val_games or holdout_rows >= args.val_max_positions:
                break
        print(f"Held out {holdout_games} games / {holdout_rows} positions")
        sys.stdout.flush()

    start_epoch = 0
    resume_chunks = 0
    if args.resume and os.path.exists(args.checkpoint_path):
        st = load_resume_state(args.checkpoint_path, model, optimizer, device, args, scaler)
        start_epoch = int(st.get('epoch', 0))
        resume_chunks = int(st.get('chunks_done_in_epoch', 0))
        _resumed = st
        print(f"♻️ Resumed: epoch={start_epoch}, chunks_done={resume_chunks}, "
              f"step={st.get('global_step', 0)}")
        sys.stdout.flush()

    global_step = 0
    best_val_loss = float('inf')
    best_model_path = os.path.splitext(args.model_path)[0] + '_best' + os.path.splitext(args.model_path)[1]

    # ── Chunked training over PGN ─────────────────────────────────────────
    if args.resume and os.path.exists(args.checkpoint_path):
        global_step = int(_resumed.get('global_step', 0))
        best_val_loss = float(_resumed.get('best_val_loss', float('inf')))

    for epoch in range(start_epoch, args.epochs):
        print(f"===== EPOCH {epoch+1}/{args.epochs} =====")
        sys.stdout.flush()

        epoch_start = time.perf_counter()
        epoch_loss = 0.0
        epoch_correct = 0
        epoch_total = 0
        epoch_batches = 0
        chunk_idx = 0
        resumed_positions = sum(metadata["game_positions"]["train"][:resume_chunks * args.chunk_size]) if metadata is not None and epoch == start_epoch else 0

        skip_chunks = resume_chunks if epoch == start_epoch else 0
        chunk_source = chunks('train', skip_chunks)
        seen_chunks = skip_chunks if prepared is not None else 0
        already_skipped = skip_chunks if prepared is not None else 0
        wait_start = time.perf_counter()
        for x_chunk, y_chunk, v_chunk, m_chunk, n_games in prefetch_iter(chunk_source, args.prefetch):
                # Parsing/encoding happens on the loader thread, so this is only
                # the time we actually sat waiting for it.
                prep_time = time.perf_counter() - wait_start
                if x_chunk is None:      # chunk had no usable games
                    wait_start = time.perf_counter()
                    continue
                seen_chunks += 1
                if seen_chunks <= skip_chunks and not already_skipped:   # already trained before the interruption
                    wait_start = time.perf_counter()
                    continue
                chunk_idx += 1

                # Pin host memory for faster H2D copies when batching from CPU tensors.
                if device.type == 'cuda' and not chunk_on_device:
                    x_chunk = x_chunk.pin_memory()
                    y_chunk = y_chunk.pin_memory()
                    v_chunk = v_chunk.pin_memory()
                    if m_chunk is not None:
                        m_chunk = m_chunk.pin_memory()

                x_chunk_dev = None
                y_chunk_dev = None
                v_chunk_dev = None
                m_chunk_dev = None
                used_chunk_on_device = False
                move_start = time.perf_counter()
                if chunk_on_device and device.type in ('cuda', 'mps'):
                    try:
                        x_chunk_dev = x_chunk.to(device, dtype=torch.float32, non_blocking=(device.type == 'cuda'))
                        y_chunk_dev = y_chunk.to(device, non_blocking=(device.type == 'cuda'))
                        v_chunk_dev = v_chunk.to(device, non_blocking=(device.type == 'cuda'))
                        m_chunk_dev = m_chunk.to(device) if m_chunk is not None else None
                        used_chunk_on_device = True
                    except RuntimeError as e:
                        print(f"⚠️ chunk-on-device disabled for this chunk (OOM/fallback): {e}")
                        x_chunk_dev = y_chunk_dev = v_chunk_dev = m_chunk_dev = None
                        if device.type == 'cuda':
                            torch.cuda.empty_cache()
                move_time = time.perf_counter() - move_start

                model.train()
                chunk_total = 0
                chunk_loss_tensor = torch.zeros((), device=device)
                chunk_correct_tensor = torch.zeros((), device=device, dtype=torch.int64) if not args.training_only else None

                num_samples = x_chunk.size(0)
                n_batches = (num_samples + batch_size - 1) // batch_size
                perm_device = device if used_chunk_on_device else torch.device('cpu')
                indices = torch.randperm(num_samples).to(perm_device)
                synchronize_device(device)
                train_start = time.perf_counter()

                for start in range(0, num_samples, batch_size):
                    batch_indices = indices[start:start + batch_size]

                    mb = (m_chunk_dev.index_select(0, batch_indices) if used_chunk_on_device and m_chunk_dev is not None
                          else m_chunk.index_select(0, batch_indices.cpu()).to(device) if m_chunk is not None else None)
                    if used_chunk_on_device:
                        xb = x_chunk_dev.index_select(0, batch_indices).to(dtype=torch.float32)
                        yb = y_chunk_dev.index_select(0, batch_indices)
                        vb = v_chunk_dev.index_select(0, batch_indices)
                    else:
                        xb = x_chunk.index_select(0, batch_indices)
                        yb = y_chunk.index_select(0, batch_indices)
                        vb = v_chunk.index_select(0, batch_indices)
                        xb = xb.to(device, dtype=torch.float32, non_blocking=(device.type == 'cuda'))
                        yb = yb.to(device, non_blocking=(device.type == 'cuda'))
                        vb = vb.to(device, non_blocking=(device.type == 'cuda'))

                    lr_now = lr_at_step(global_step, args.lr, args.min_lr,
                                        args.warmup_steps, args.total_steps)
                    for group in optimizer.param_groups:
                        group['lr'] = lr_now
                    global_step += 1

                    optimizer.zero_grad(set_to_none=True)

                    with autocast_ctx():
                        output = model(xb)
                        # Support both (policy, value) and policy-only models
                        if isinstance(output, tuple):
                            logits, value_pred = output
                            policy_loss = masked_policy_loss(
                                logits, yb, mb, args.label_smoothing, criterion)
                            value_loss = nn.functional.mse_loss(value_pred.squeeze(-1), vb)
                            loss = policy_loss + args.value_weight * value_loss
                        else:
                            logits = output
                            loss = criterion(logits, yb)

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

                    chunk_total += xb.size(0)
                    chunk_loss_tensor += loss.detach() * xb.size(0)
                    if not args.training_only:
                        with torch.no_grad():
                            scored = logits if mb is None else logits.masked_fill(~mb, float('-inf'))
                            chunk_correct_tensor += scored.argmax(1).eq(yb).sum()

                synchronize_device(device)
                train_time = time.perf_counter() - train_start
                chunk_loss = chunk_loss_tensor.item()
                chunk_correct = int(chunk_correct_tensor.item()) if not args.training_only else 0

                epoch_loss += chunk_loss
                if not args.training_only:
                    epoch_correct += chunk_correct
                epoch_total += chunk_total
                epoch_batches += n_batches

                # Print progress every chunk
                if chunk_idx % 10 == 0 or n_games < args.chunk_size:
                    total_avg_loss = epoch_loss / max(epoch_total, 1)
                    chunk_avg_loss = chunk_loss / max(chunk_total, 1)
                    pos_per_sec = chunk_total / max(train_time, 1e-9)
                    if args.training_only:
                        print(
                            f"Chunk {seen_chunks} (this run: {chunk_idx}) | "
                            f"Chunk: {n_games} games, {num_samples} positions | "
                            f"Prep: {prep_time:.2f}s | "
                            f"Move: {move_time:.2f}s | "
                            f"Train: {train_time:.2f}s ({pos_per_sec:.0f} pos/s) | "
                            f"Loss: {chunk_avg_loss:.4f} | "
                            f"Avg Loss: {total_avg_loss:.4f} | "
                            f"Positions: {epoch_total}"
                        )
                    else:
                        total_acc = 100.0 * epoch_correct / max(epoch_total, 1)
                        print(
                            f"Chunk {seen_chunks} (this run: {chunk_idx}) | "
                            f"Chunk: {n_games} games, {num_samples} positions | "
                            f"Prep: {prep_time:.2f}s | "
                            f"Move: {move_time:.2f}s | "
                            f"Train: {train_time:.2f}s ({pos_per_sec:.0f} pos/s) | "
                            f"Loss: {chunk_avg_loss:.4f} | "
                            f"Avg Loss: {total_avg_loss:.4f} | "
                            f"Acc: {total_acc:.1f}% | "
                            f"Positions: {epoch_total}"
                        )
                    sys.stdout.flush()

                if metadata is not None and (chunk_idx % 10 == 0 or n_games < args.chunk_size):
                    total_positions = sum(metadata['game_positions']['train'])
                    completed = resumed_positions + epoch_total
                    elapsed = time.perf_counter() - epoch_start
                    speed = epoch_total / max(elapsed, 1e-9)
                    eta = (total_positions - completed) / max(speed, 1e-9)
                    print(f'Progress epoch {epoch+1}: {completed}/{total_positions} ({completed/max(total_positions,1):.1%}) | remaining training ~{eta/60:.1f} min (validation/matches excluded)', flush=True)

                # Periodic committed training checkpoint
                if args.checkpoint_every_chunks > 0 and chunk_idx % args.checkpoint_every_chunks == 0:
                    atomic_torch_save((model._orig_mod if hasattr(model, '_orig_mod') else model).state_dict(), Path(args.model_path))
                    save_resume_state(args.checkpoint_path, model, optimizer, epoch,
                                      seen_chunks, global_step, best_val_loss, args, scaler)
                    print(f"💾 Checkpoint saved: epoch {epoch+1}, chunk {seen_chunks}, step {global_step}")
                    sys.stdout.flush()

                wait_start = time.perf_counter()

        # End of epoch
        epoch_time = time.perf_counter() - epoch_start
        if epoch_total > 0:
            avg_loss = epoch_loss / max(epoch_total, 1)
            pos_per_sec = epoch_total / max(epoch_time, 1e-9)
            if args.training_only:
                print(
                    f"Epoch {epoch+1}/{args.epochs} - "
                    f"Avg Loss: {avg_loss:.4f} - "
                    f"Positions: {epoch_total} - "
                    f"Time: {epoch_time:.1f}s ({pos_per_sec:.0f} pos/s)"
                )
            else:
                acc = 100.0 * epoch_correct / epoch_total
                print(
                    f"Epoch {epoch+1}/{args.epochs} - "
                    f"Avg Loss: {avg_loss:.4f} - "
                    f"Accuracy: {acc:.1f}% - "
                    f"Positions: {epoch_total} - "
                    f"Time: {epoch_time:.1f}s ({pos_per_sec:.0f} pos/s)"
                )
        else:
            print(f"Epoch {epoch+1}/{args.epochs} - No positions processed")
        sys.stdout.flush()

        validation_start = time.perf_counter()
        metrics = evaluate_holdout(model, holdout, device, criterion, batch_size,
                                   args.value_weight, args.label_smoothing)
        print(f'Validation duration: {time.perf_counter()-validation_start:.1f}s', flush=True)
        if metrics is not None:
            print(
                f"Validation | Loss: {metrics['loss']:.4f} | Policy: {metrics['policy']:.4f} | "
                f"Value: {metrics['value']:.4f} | Top-1: {metrics['top1']:.1f}% | "
                f"Top-5: {metrics['top5']:.1f}% | Rows: {metrics['rows']}"
            )
            if metrics['loss'] < best_val_loss:
                best_val_loss = metrics['loss']
                atomic_torch_save((model._orig_mod if hasattr(model, '_orig_mod') else model).state_dict(), Path(best_model_path))
                print(f"🏆 New best validation loss — saved {best_model_path}")
            sys.stdout.flush()

        # Save after each epoch
        atomic_torch_save((model._orig_mod if hasattr(model, '_orig_mod') else model).state_dict(), Path(args.model_path))
        # Commit the next epoch only after evaluation has finished. An interrupted
        # match resumes from the latest training checkpoint and retries evaluation.
        if not args.no_promotion_match:
            from archive_promotion import evaluate_and_promote
            evaluate_and_promote(args.model_path, args.champion_path,
                                 args.promotion_simulations, args.promotion_max_plies,
                                 args.seed + epoch, epoch=epoch + 1, workers=args.promotion_workers)
        save_resume_state(args.checkpoint_path, model, optimizer, epoch + 1, 0,
                          global_step, best_val_loss, args, scaler)
        print(f"💾 Model saved to {args.model_path}")
        print(f'Epoch {epoch+1} completed including validation/promotion/checkpoint: {(time.perf_counter()-epoch_start)/60:.1f} min', flush=True)
        sys.stdout.flush()
        resume_chunks = 0

    if data_pool is not None:
        data_pool.shutdown(wait=True)
    print(f"✅ Training complete! Model saved to '{args.model_path}'")
    if best_val_loss < float('inf'):
        print(f"   Best validation loss {best_val_loss:.4f} -> {best_model_path}")
    sys.stdout.flush()


if __name__ == '__main__':
    main()

