from config import paths as layout
import hashlib
import math
from functools import lru_cache
import os
import json
import sys
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import DataLoader, Dataset
from models.chess_net import ChessNet
from training.common.encoding import encode_board
import chess
import chess.engine
from pathlib import Path
from integrations.stockfish.stockfish_path import stockfish_path
from training.common.checkpoints import atomic_torch_save
from training.supervised.train_csv import choose_device


# ===== Dataset using pre-computed Stockfish labels =====
class PrecomputedDataset(Dataset):
    """Fast dataset that loads pre-computed Stockfish labels (no Stockfish at runtime)."""
    def __init__(self, labels_path=str(layout.DATA / "labeled/stockfish_labels.json"), mapping_path=layout.MAPPING, include_value=False):
        with open(mapping_path) as f:
            self.idx_to_move = json.load(f)
        self.move_to_idx = {uci: i for i, uci in enumerate(self.idx_to_move)}
        self.n_moves = len(self.idx_to_move)

        with open(labels_path) as f:
            raw = json.load(f)

        # Filter: keep only valid (fen → move) pairs
        self.samples = []
        self.values = []
        self.include_value = include_value
        for fen, label in raw.items():
            move = label.get('move') if isinstance(label, dict) else label
            value = label.get('value') if isinstance(label, dict) else None
            if isinstance(label, dict) and label.get('value_pov', 'side_to_move') != 'side_to_move':
                continue
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or not -1 <= value <= 1):
                continue
            if not isinstance(move, str) or move not in self.move_to_idx:
                continue
            try:
                board = chess.Board(fen)
                if board.is_valid() and chess.Move.from_uci(move) in board.legal_moves:
                    self.samples.append((fen, move))
                    self.values.append(float(value) if value is not None else float("nan"))
            except ValueError:
                continue
        if not self.samples:
            raise ValueError('No valid legal Stockfish training labels found')
        print(f"📦 Loaded {len(self.samples)} pre-computed training samples")

    def __len__(self):
        return len(self.samples)

    @lru_cache(maxsize=4096)
    def encoded(self, idx):
        return encode_board(chess.Board(self.samples[idx][0])).to(torch.uint8)

    def __getitem__(self, idx):
        move_idx = self.move_to_idx[self.samples[idx][1]]
        # Bounded compact cache avoids FEN re-parsing for frequently reused positions.
        board_tensor = self.encoded(idx).float()
        if self.include_value:
            return board_tensor, move_idx, self.values[idx]
        return board_tensor, move_idx


# ===== Fallback: live Stockfish dataset (slow but works without pre-computation) =====
class LiveStockfishDataset(Dataset):
    """Slow dataset that queries Stockfish at runtime for each FEN."""
    def __init__(self, fens, engine_path, time_limit=0.05, mapping_path=layout.MAPPING):
        self.fens = []
        for fen in fens:
            try:
                board = chess.Board(fen)
                if board.is_valid() and not board.is_game_over():
                    self.fens.append(fen)
            except ValueError:
                continue
        if not self.fens:
            raise ValueError('No valid nonterminal positions for Stockfish training')
        self.time_limit = time_limit

        with open(mapping_path) as f:
            self.idx_to_move = json.load(f)
        self.move_to_idx = {uci: i for i, uci in enumerate(self.idx_to_move)}
        self.n_moves = len(self.idx_to_move)

        if os.path.exists(engine_path):
            self.engine = chess.engine.SimpleEngine.popen_uci(engine_path)
        else:
            self.engine = None
            raise FileNotFoundError(f"Stockfish not found at {engine_path}; no training labels can be generated")

    def __len__(self):
        return len(self.fens)

    def __getitem__(self, idx):
        fen = self.fens[idx]
        board = chess.Board(fen)
        board_tensor = encode_board(board)

        best_move = self._get_stockfish_move(fen)
        if best_move not in self.move_to_idx or chess.Move.from_uci(best_move) not in board.legal_moves:
            raise ValueError(f'Invalid or unmapped Stockfish label: {best_move}')
        move_idx = self.move_to_idx[best_move]
        return board_tensor, move_idx

    def _get_stockfish_move(self, fen):
        if self.engine is None:
            return "0000"
        board = chess.Board(fen)
        if board.is_game_over():
            return "0000"
        result = self.engine.play(board, chess.engine.Limit(time=self.time_limit))
        return result.move.uci() if result.move else "0000"

    def __del__(self):
        if hasattr(self, "engine") and self.engine is not None:
            self.engine.quit()


# ===== Utils =====
def load_fens_from_files(filepath=str(layout.DATA / "processed/generated_games.json")):
    if os.path.exists(filepath):
        with open(filepath, "r") as file:
            return json.load(file)
    return []


def split_indices(dataset, fraction, seed):
    """Keep identical board states in one split, irrespective of FEN counters."""
    train, val = [], []
    for i, (fen, _) in enumerate(dataset.samples):
        key = ' '.join(chess.Board(fen).fen().split()[:4])
        bucket = int(hashlib.sha256(f'{seed}:{key}'.encode()).hexdigest()[:8], 16) / 2**32
        (val if bucket < fraction else train).append(i)
    if not train or (fraction > 0 and not val):
        raise ValueError('Empty training/validation split; use more labels or --val-fraction 0 for a smoke test')
    return train, val


def training_loss(model, x, y, values, criterion, value_weight):
    logits, predicted = model(x)
    loss = criterion(logits, y)
    observed = torch.isfinite(values)
    if observed.any() and value_weight:
        loss = loss + value_weight * nn.functional.mse_loss(predicted.squeeze(-1)[observed], values[observed])
    return loss, logits


def main(argv=None):
    import argparse
    from torch.utils.data import Subset
    parser = argparse.ArgumentParser(description='Stockfish policy/value distillation')
    parser.add_argument('--model-path', default=str(layout.CHECKPOINTS / 'stockfish_candidate.pth'))
    parser.add_argument('--labels-path', default=str(layout.DATA / "labeled/stockfish_labels.json"))
    parser.add_argument('--device', choices=('auto', 'cpu', 'mps', 'cuda'), default='auto')
    parser.add_argument('--epochs', type=int, default=5)
    parser.add_argument('--batch-size', type=int, default=256)
    parser.add_argument('--lr', type=float, default=0.0003)
    parser.add_argument('--value-weight', type=float, default=1.)
    parser.add_argument('--val-fraction', type=float, default=.1)
    parser.add_argument('--seed', type=int, default=1234)
    parser.add_argument('--threads', type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args(argv)
    if min(args.epochs, args.batch_size, args.threads) < 1 or args.lr <= 0 or args.value_weight < 0 or not 0 <= args.val_fraction < 1:
        parser.error('Invalid training parameters')
    if not Path(args.labels_path).is_file():
        parser.error('Precompute labels first: python precompute_stockfish.py (live generation is no longer repeated every epoch)')
    torch.manual_seed(args.seed)
    torch.set_num_threads(args.threads)
    dataset = PrecomputedDataset(args.labels_path, mapping_path=layout.MAPPING, include_value=True)
    train, val = split_indices(dataset, args.val_fraction, args.seed)
    device = choose_device(args.device)
    generator = torch.Generator().manual_seed(args.seed)
    loader = DataLoader(Subset(dataset, train), batch_size=args.batch_size, shuffle=True,
                        generator=generator, pin_memory=device.type == 'cuda')
    validation = DataLoader(Subset(dataset, val), batch_size=args.batch_size)
    model = ChessNet(dataset.n_moves).to(device)
    optimizer = optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-5)
    scheduler = optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=min(1e-5,args.lr))
    criterion = nn.CrossEntropyLoss()
    output = Path(args.model_path)
    checkpoint = output.with_suffix('.resume.pt')
    contract = {'labels': hashlib.sha256(Path(args.labels_path).read_bytes()).hexdigest(),
                'mapping': hashlib.sha256(layout.MAPPING.read_bytes()).hexdigest(),
                **{k: vars(args)[k] for k in ('epochs','batch_size','lr','value_weight','val_fraction','seed')}}
    start, best = 0, float('inf')
    if args.resume:
        state = torch.load(checkpoint, map_location='cpu', weights_only=False)
        if state['contract'] != contract:
            raise ValueError('Resume settings/dataset differ from checkpoint')
        model.load_state_dict(state['model']); optimizer.load_state_dict(state['optimizer'])
        scheduler.load_state_dict(state['scheduler']); generator.set_state(state['shuffle_rng'])
        torch.set_rng_state(state['torch_rng'])
        start, best = state['epoch'], state['best']
    elif output.exists():
        model.load_state_dict(torch.load(output, map_location='cpu', weights_only=True))
    print(f'Device: {device}; training: {len(train)}; validation: {len(val)}; value labels: {sum(math.isfinite(v) for v in dataset.values)}', flush=True)
    for epoch in range(start, args.epochs):
        model.train(); total = count = correct = 0
        print(f'Epoch {epoch+1}/{args.epochs}', flush=True)
        for batch, (x, y, value) in enumerate(loader, 1):
            x, y, value = x.to(device), y.to(device), value.to(device, dtype=torch.float32)
            optimizer.zero_grad(set_to_none=True)
            loss, logits = training_loss(model, x, y, value, criterion, args.value_weight)
            if not torch.isfinite(loss):
                raise ValueError('Non-finite training loss; checkpoint not replaced')
            loss.backward(); torch.nn.utils.clip_grad_norm_(model.parameters(), 1.)
            optimizer.step()
            total += loss.item() * len(x); count += len(x)
            correct += logits.argmax(1).eq(y).sum().item()
            if batch % 10 == 0 or batch == len(loader):
                print(f'Batch {batch}/{len(loader)} | Avg Loss: {total/count:.4f} | Acc: {100*correct/count:.1f}% | FEN processed: {count}', flush=True)
        model.eval(); val_loss = val_rows = val_correct = 0
        with torch.no_grad():
            for x, y, value in validation:
                x, y, value = x.to(device), y.to(device), value.to(device, dtype=torch.float32)
                loss, logits = training_loss(model, x, y, value, criterion, args.value_weight)
                val_loss += loss.item() * len(x); val_rows += len(x)
                val_correct += logits.argmax(1).eq(y).sum().item()
        if val_rows and val_loss / val_rows < best:
            best = val_loss / val_rows
            atomic_torch_save(model.state_dict(), output.with_name(output.stem + '_best' + output.suffix))
        scheduler.step()
        atomic_torch_save(model.state_dict(), output)
        atomic_torch_save(dict(contract=contract, model=model.state_dict(), optimizer=optimizer.state_dict(),
            scheduler=scheduler.state_dict(), shuffle_rng=generator.get_state(), torch_rng=torch.get_rng_state(),
            epoch=epoch+1, best=best), checkpoint)
        print(f'Epoch {epoch+1}/{args.epochs} - Avg Loss: {total/count:.4f} - Accuracy: {100*correct/count:.1f}%', flush=True)
        print(json.dumps(dict(epoch=epoch+1, loss=total/count, accuracy=correct/count,
            validation_loss=val_loss/val_rows if val_rows else None,
            validation_accuracy=val_correct/val_rows if val_rows else None)), flush=True)


if __name__ == '__main__':
    main()
