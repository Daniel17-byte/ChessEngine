from config import paths as layout
from pathlib import Path
import chess
import chess.engine
import random
import time
from typing import Optional
import torch
import numpy as np
import os

# Use Cython-accelerated encoding when available
_USE_CY = os.getenv("CHESS_ENCODE_FORCE_PYTHON", "0") != "1"
try:
    if _USE_CY:
        from fastgame.board_encode import encode_board_array as _cy_encode
    else:
        _cy_encode = None
except ImportError:
    _cy_encode = None

from training.common.encoding import encode_board_array
from models.inference import shared_model
from models.chess_net import ChessNet, load_chessnet_auto
from models.production_models import DEFAULT_MODEL, MODELS, model_path as production_model_path
from search.mcts import MCTS
from search.repetition import tactical_choice, material
from search.endgames import table_move
from search.opening_book import book_move
from fastgame.tactics import ordered
from search.mate_search import DEFAULT_DEPTH, forced_mate

def _fast_encode(board):
    """Use Cython encoding if available, else fallback."""
    if _cy_encode is not None:
        return _cy_encode(board)
    return encode_board_array(board)

# Pre-allocate a reusable input buffer for single-board inference (avoids
# torch.from_numpy + unsqueeze + .to() allocation on every move).
_INFER_BUF = torch.zeros(1, 18, 8, 8, dtype=torch.float32)

import json
with open(layout.MAPPING, 'r', encoding='utf-8') as fmap:
    move_list = json.load(fmap)
w2i = {m: i for i, m in enumerate(move_list)}
b2i = w2i

from integrations.stockfish.stockfish_path import stockfish_path
engine_path = stockfish_path()

PIECE_VALUES = {
    chess.PAWN: 1.0,
    chess.KNIGHT: 3.2,
    chess.BISHOP: 3.3,
    chess.ROOK: 5.0,
    chess.QUEEN: 9.0,
    chess.KING: 0.0,
}
CENTER_SQUARES = {chess.D4, chess.D5, chess.E4, chess.E5}

USE_CYTHON_EVAL = os.getenv("CHESS_EVAL_FORCE_PYTHON", "0") != "1"
if USE_CYTHON_EVAL:
    try:
        from fastgame.game_eval import evaluate_board as cy_evaluate_board
        HAS_CYTHON_EVAL = True
    except ImportError:
        HAS_CYTHON_EVAL = False
else:
    HAS_CYTHON_EVAL = False


def adaptive_widths(seconds, base=3):
    """Expand near the root without multiplying the entire search tree."""
    if seconds >= 8:
        return base + 4, base + 1
    if seconds >= 3:
        return base + 2, base + 1
    if seconds >= 1:
        return base + 1, base
    return base, base


def conversion_value(value, lead, remaining):
    """Small preference for keeping material when both evaluations look winning."""
    if lead < 2 or value < 0.35:
        return value
    loss = max(0, lead - remaining)
    return value - min(0.08, 0.015 * loss, (value - 0.35) * 0.5)


class ChessAI:
    def __init__(self, is_white=True, default_strategy: Optional[str] = None, load_model_from_disk: bool = True, model_id: str = DEFAULT_MODEL, *, shared_inference=False, inference_path=None):
        self.opening_config = ("auto", 8)
        self.is_white = is_white
        self.board = chess.Board()
        # Allow CPU inference when an accelerator is unavailable in the server environment.
        requested_device = os.environ.get('CHESS_INFERENCE_DEVICE', 'auto').lower()
        if requested_device not in ('auto', 'cpu', 'mps', 'cuda'):
            raise ValueError('CHESS_INFERENCE_DEVICE must be auto, cpu, mps or cuda')
        if requested_device != 'auto':
            self.device = torch.device(requested_device)
        elif torch.backends.mps.is_available():
            self.device = torch.device('mps')
        elif torch.cuda.is_available():
            self.device = torch.device('cuda')
        else:
            self.device = torch.device('cpu')

        if inference_path is not None and not (shared_inference and load_model_from_disk):
            raise ValueError("inference_path requires shared inference")
        self.shared_inference = shared_inference and load_model_from_disk
        self._recent_predictions = {}
        self.model_id = model_id
        if self.shared_inference:
            self.model = shared_model(inference_path or production_model_path(model_id), len(move_list), self.device)
        elif load_model_from_disk:
            self.model = load_chessnet_auto(production_model_path(model_id), len(move_list), self.device)
        else:
            # Explicit training-only construction; disk weights always use auto detection.
            self.model = ChessNet(len(move_list)).to(self.device)

        # Only load Stockfish if the strategy might need it
        needs_stockfish = default_strategy in (None, 'stockfish')
        if needs_stockfish and os.path.exists(engine_path):
            self.engine = chess.engine.SimpleEngine.popen_uci(engine_path)
        elif needs_stockfish:
            self.engine = None
            print(f"⚠️ Stockfish nu a fost găsit la {engine_path}. Strategy 'stockfish' nu va fi disponibil.")
        else:
            self.engine = None
            print(f"ℹ️ Stockfish nu e necesar pentru strategia '{default_strategy}' — nu se încarcă.")

        # Reuse already-loaded mapping to avoid duplicate file IO during init.
        self.idx_to_move = move_list
        # Keep mapping fixed to trained output space for faster inference-time lookup.
        self.move_to_idx = {uci: i for i, uci in enumerate(self.idx_to_move)}

        self.model.eval()
        # Optional PyTorch compile for faster repeated inference on supported backends.
        if os.getenv("CHESS_USE_TORCH_COMPILE", "0") == "1" and hasattr(torch, "compile"):
            try:
                self.model = torch.compile(self.model, mode="reduce-overhead")
            except Exception as exc:
                print(f"⚠️ torch.compile disabled: {exc}")

        self.epsilon = 0.05
        self.default_strategy = default_strategy

        # Initialize MCTS engine for search-based play
        self.mcts = MCTS(
            model=self.model,
            device=self.device,
            move_to_idx=self.move_to_idx,
            idx_to_move=self.idx_to_move,
            encode_fn=_fast_encode,
            c_puct=MODELS[model_id][2],
            mate_depth=DEFAULT_DEPTH,
            cache_size=4096 if self.shared_inference else 300_000,
        )
        self.mcts.draw_on_threefold = True

    def change_model(self, model_id):
        # Load fully before replacing the working model; failures leave it intact.
        if getattr(self, "shared_inference", False):
            model = shared_model(production_model_path(model_id), len(move_list), self.device)
        else:
            model = load_chessnet_auto(production_model_path(model_id), len(move_list), self.device)
            model.eval()
        self._recent_predictions = {}
        self.model = model
        self.model_id = model_id
        self.mcts.model = self.model
        self.mcts.c_puct = MODELS[model_id][2]
        self.mcts.reset_tree()
        self.mcts.clear_cache()

    def move_to_index(self, move_uci: str) -> int:
        return self.move_to_idx.get(move_uci, -1)

    def select_move(self, board: chess.Board, strategy: Optional[str] = None, *, depth=DEFAULT_DEPTH) -> Optional[chess.Move]:
        self.board = board
        if strategy is None:
            strategy = self.default_strategy

        if strategy in ('model', 'mcts'):
            opening = book_move(board, getattr(self, 'opening_config', ('off', 8)))
            if opening is not None:
                self.mcts.reset_tree()
                return opening

        if strategy == 'epsilon':
            return random.choice(list(self.board.legal_moves))
        elif strategy == 'model':
            return self.get_best_move_from_model(board, top_n=1, depth=depth)
        elif strategy == 'mcts':
            return self.mcts.search(board, simulations=200, mate_depth=depth)
        elif strategy == 'minimax':
            return self.select_move_minimax(board)
        elif strategy == 'stockfish':
            return self.get_best_move_from_stockfish(board)
        return None

    def get_best_move_from_stockfish(self, board: chess.Board, time_limit: float = 0.01) -> Optional[chess.Move]:
        if self.engine is None:
            return random.choice(list(board.legal_moves))
        if board.is_game_over():
            return None
        result = self.engine.play(board, chess.engine.Limit(time=time_limit))
        return result.move

    def _board_cache_key(self, board: chess.Board):
        # The encoder includes even non-capturable en passant targets.
        return MCTS._position_key(board)

    def _predict_policy(self, board: chess.Board, cache: dict) -> torch.Tensor:
        return self._predict_policy_and_value(board, cache)[0]

    def _predict_policy_and_value(self, board: chess.Board, cache: dict):
        """Cache raw network heads only. Draws and tactical scores depend on history."""
        key = ("pv", self._board_cache_key(board))
        cached = cache.get(key)
        if cached is not None:
            return cached
        recent = self._recent_predictions if self.shared_inference else None
        if recent is not None and key in recent:
            cache[key] = recent[key]
            return cache[key]

        tensor = torch.from_numpy(_fast_encode(board)).unsqueeze(0).to(
            self.device, non_blocking=self.device.type == "cuda")
        with torch.inference_mode():
            output = self.model(tensor)
            if isinstance(output, tuple):
                result = output[0].squeeze(0), output[1].item()
            else:
                result = output.squeeze(0), 0.0
        cache[key] = result
        if recent is not None:
            # At most ~2 MiB of float32 policy data per active game.
            if len(recent) >= 256:
                recent.pop(next(iter(recent)))
            recent[key] = result
        return result

    def _predict_policy_cpu(self, board: chess.Board, cache: dict, cpu_model) -> np.ndarray:
        """Ultra-fast policy prediction on CPU returning numpy array.

        During self-play training, MPS/CUDA transfer overhead for batch=1
        dominates inference time.  Running on CPU with a pre-copied model
        and returning numpy avoids all tensor creation / device transfer.
        """
        cache_key = self._board_cache_key(board)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        board_array = _fast_encode(board)
        # Reuse global buffer to avoid per-call allocation
        buf = _INFER_BUF
        buf_np = buf.numpy()
        buf_np[0] = board_array  # direct memory copy, no tensor creation
        with torch.inference_mode():
            pred_output = cpu_model(buf)
        # Support both (policy, value) and policy-only
        if isinstance(pred_output, tuple):
            pred = pred_output[0].squeeze(0).numpy()
        else:
            pred = pred_output.squeeze(0).numpy()
        cache[cache_key] = pred
        return pred

    def _legal_indices(self, moves, size):
        if self.mcts.move_index is not None:
            return self.mcts.move_index.indices(moves, size)
        return [(move, idx) for move in moves if 0 <= (idx := self.move_to_index(move.uci())) < size]

    def _get_legal_and_top_model_moves(self, board: chess.Board, prediction: torch.Tensor, top_n: int, cache: dict):
        cache_key = (self._board_cache_key(board), top_n)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        legal_moves = list(board.legal_moves)
        if not legal_moves:
            result = ([], [])
            cache[cache_key] = result
            return result

        output_size = prediction.shape[0]
        move_idx_pairs = self._legal_indices(legal_moves, output_size)

        if not move_idx_pairs:
            result = (legal_moves, [])
            cache[cache_key] = result
            return result

        idx_tensor = torch.tensor([idx for _, idx in move_idx_pairs], device=prediction.device, dtype=torch.long)
        legal_scores = prediction.index_select(0, idx_tensor)
        k = min(top_n, legal_scores.shape[0])
        top_pos = torch.topk(legal_scores, k=k).indices.tolist()
        top_moves = [move_idx_pairs[pos][0] for pos in top_pos]
        result = (legal_moves, top_moves)
        cache[cache_key] = result
        return result

    def _top_legal_model_moves(self, board: chess.Board, prediction: torch.Tensor, top_n: int):
        return self._get_legal_and_top_model_moves(board, prediction, top_n, cache={})

    def get_best_move_from_model(self, board: chess.Board, top_n: int = 5, depth: int | None = None,
                                 *, deadline=None, extend_search=False) -> Optional[chess.Move]:
        """Check all legal mating lines before narrowing to neural candidates.

        By default use direct inference with a three-ply mate check. Explicit
        depth also controls the existing minimax when top_n exceeds one.
        """
        self.board = board
        self.last_target = depth or 1
        self.last_depth = 0
        self.last_widths = (0, 0)
        mate_deadline = deadline
        if deadline is not None and top_n > 1 and depth and depth > 1:
            now = time.monotonic()
            mate_deadline = now + (deadline - now) * (0.10 if extend_search else 0.20)
        self.last_mate = forced_mate(board, DEFAULT_DEPTH if depth is None else depth, mate_deadline)
        if self.last_mate:
            return self.last_mate[0]
        exact = table_move(board, deadline)
        if exact is not None:
            return exact
        if depth is None:
            depth = 1

        prediction_cache = {}
        move_cache = {}
        prediction = self._predict_policy(board, prediction_cache)
        legal_moves, top_moves = self._get_legal_and_top_model_moves(board, prediction, top_n, move_cache)

        if not legal_moves:
            return None
        if not top_moves:
            return random.choice(legal_moves)
        def ranked_moves():
            return self._get_legal_and_top_model_moves(
                board, prediction, len(legal_moves), move_cache)[1]

        self.last_depth = 1
        self.last_widths = (1, 0)
        if depth <= 1 or len(top_moves) == 1:
            return tactical_choice(board, top_moves[0], ranked_moves, deadline)

        root_turn = board.turn
        lead = material(board, root_turn)
        root_ply = len(board.move_stack)
        widths = (top_n, top_n)
        if deadline is not None and top_n == 3:
            widths = adaptive_widths(deadline - time.monotonic(), top_n)

        def nn_eval(b):
            """Use neural network value head from root player's perspective."""
            _, val = self._predict_policy_and_value(b, prediction_cache)
            score = val if b.turn == root_turn else -val
            if lead >= 2 and score >= .35:
                score = conversion_value(score, lead, material(b, root_turn))
                # Prefer progress over returning to a known position while ahead.
                if b.halfmove_clock >= 4 and b.is_repetition(2):
                    score -= min(.04, (score - .35) * .5)
            return score

        def model_minimax(board_, depth_, alpha, beta, maximizing):
            if deadline is not None and time.monotonic() >= deadline - 0.055:
                raise TimeoutError
            if board_.is_repetition(3) or board_.is_fifty_moves():
                return (0.0, None)

            if depth_ == 0 or board_.is_game_over():
                if board_.is_checkmate():
                    # Evită matul imediat și preferă matul rapid
                    score = -10.0 - depth_ if board_.turn == root_turn else 10.0 + depth_
                    result = (score, None)
                elif board_.is_stalemate() or board_.is_insufficient_material():
                    result = (0.0, None)
                else:
                    result = (nn_eval(board_), None)
                return result

            ply = len(board_.move_stack) - root_ply
            width = widths[ply] if ply < 2 else top_n
            pred_ = self._predict_policy(board_, prediction_cache)
            moves_, top_moves_ = self._get_legal_and_top_model_moves(board_, pred_, width, move_cache)
            if not moves_:
                result = (nn_eval(board_), None)
                return result
            if not top_moves_:
                top_moves_ = moves_

            best_eval = float('-inf') if maximizing else float('inf')
            best_move_ = None

            candidates = ordered(board_, top_moves_, deadline)
            # Search the previous completed iteration's choice first for pruning.
            if ply == 0 and self.last_depth > 1 and best_move in candidates:
                candidates.remove(best_move)
                candidates.insert(0, best_move)
            for move in candidates:
                board_.push(move)
                try:
                    eval_, _ = model_minimax(board_, depth_ - 1, alpha, beta, not maximizing)
                finally:
                    board_.pop()

                if maximizing:
                    if eval_ > best_eval:
                        best_eval = eval_
                        best_move_ = move
                    alpha = max(alpha, best_eval)
                else:
                    if eval_ < best_eval:
                        best_eval = eval_
                        best_move_ = move
                    beta = min(beta, best_eval)

                if beta <= alpha:
                    break

            result = (best_eval, best_move_)
            return result

        # Only commit a fully searched root. A timeout keeps the previous move.
        best_move = top_moves[0]
        limit = depth + 2 if extend_search and deadline is not None else depth
        iterations = range(2, limit + 1) if deadline is not None else (depth,)
        last_cost = 0.0
        for target in iterations:
            started = time.monotonic() if deadline is not None else 0.0
            if target > depth:
                # Avoid spending the lead on an iteration unlikely to finish.
                if deadline - started < max(.15, 1.5 * last_cost + .055):
                    break
                self.last_target = target
            try:
                _, candidate = model_minimax(board, target, float('-inf'), float('inf'), True)
            except TimeoutError:
                if deadline is None:
                    raise
                break
            if deadline is not None:
                last_cost = time.monotonic() - started
            if candidate is not None:
                best_move = candidate
                self.last_depth = target
                self.last_widths = (min(widths[0], len(legal_moves)), widths[1])
            # A win in the restricted policy tree is not a proven forced mate.
        if best_move and best_move in legal_moves:
            return tactical_choice(board, best_move, ranked_moves, deadline)

        return top_moves[0] if top_moves else random.choice(legal_moves)

    def _evaluate_board_python(self, board: chess.Board) -> float:
        my_color = chess.WHITE if self.is_white else chess.BLACK
        if board.is_checkmate():
            return float('-inf') if board.turn == my_color else float('inf')

        value = 0.0
        for square, piece in board.piece_map().items():
            sign = 1.0 if piece.color == chess.WHITE else -1.0
            val = PIECE_VALUES[piece.piece_type]
            if square in CENTER_SQUARES:
                val += 0.1
            value += sign * val

        if board.is_check():
            value += 0.5 if board.turn != my_color else -0.5

        return value if self.is_white else -value

    def evaluate_board(self, board: chess.Board) -> float:
        if HAS_CYTHON_EVAL:
            return cy_evaluate_board(board, self.is_white)
        return self._evaluate_board_python(board)

    def select_move_minimax(self, board: chess.Board, depth: int = 2) -> Optional[chess.Move]:
        eval_cache = {}

        def move_order_key(board_ctx: chess.Board, move_: chess.Move):
            # Captures/checks first -> better alpha-beta pruning.
            score = 0
            if board_ctx.is_capture(move_):
                score += 100
            if board_ctx.gives_check(move_):
                score += 10
            return score

        def minimax(board_, depth_, alpha, beta, maximizing_player):
            key = (self._board_cache_key(board_), depth_, maximizing_player)
            cached = eval_cache.get(key)
            if cached is not None:
                return cached

            if depth_ == 0 or board_.is_game_over():
                result = (self.evaluate_board(board_), None)
                eval_cache[key] = result
                return result

            ordered_moves = sorted(board_.legal_moves, key=lambda m: move_order_key(board_, m), reverse=True)
            if not ordered_moves:
                result = (self.evaluate_board(board_), None)
                eval_cache[key] = result
                return result

            best_move_ = None
            if maximizing_player:
                max_eval = float('-inf')
                for move in ordered_moves:
                    board_.push(move)
                    eval_, _ = minimax(board_, depth_ - 1, alpha, beta, False)
                    board_.pop()
                    if eval_ > max_eval:
                        max_eval = eval_
                        best_move_ = move
                    alpha = max(alpha, max_eval)
                    if beta <= alpha:
                        break
                result = (max_eval, best_move_)
            else:
                min_eval = float('inf')
                for move in ordered_moves:
                    board_.push(move)
                    eval_, _ = minimax(board_, depth_ - 1, alpha, beta, True)
                    board_.pop()
                    if eval_ < min_eval:
                        min_eval = eval_
                        best_move_ = move
                    beta = min(beta, min_eval)
                    if beta <= alpha:
                        break
                result = (min_eval, best_move_)

            eval_cache[key] = result
            return result

        _, best_move = minimax(board, depth, float('-inf'), float('inf'), board.turn == (chess.WHITE if self.is_white else chess.BLACK))
        return best_move

    def get_fast_move_from_model(
        self,
        board: chess.Board,
        top_n: int = 3,
        sample_top_k: int = 2,
        prediction_cache: Optional[dict] = None,
        move_cache: Optional[dict] = None,
        cpu_model=None,
    ) -> Optional[chess.Move]:
        """Fast policy move for self-play throughput (no minimax search).

        When cpu_model is provided, runs inference entirely on CPU with numpy
        to avoid MPS/CUDA device-transfer overhead for batch-size=1.
        This gives ~3-10x speedup over the default device path.
        """
        prediction_cache = prediction_cache if prediction_cache is not None else {}
        move_cache = move_cache if move_cache is not None else {}

        # --- Fast CPU path (numpy) ---
        if cpu_model is not None:
            pred_np = self._predict_policy_cpu(board, prediction_cache, cpu_model)

            legal_moves = list(board.legal_moves)
            if not legal_moves:
                return None

            output_size = pred_np.shape[0]

            # Build parallel arrays of (move, score) for legal moves
            moves_arr = []
            scores_arr = []
            for move, idx in self._legal_indices(legal_moves, output_size):
                moves_arr.append(move)
                scores_arr.append(pred_np[idx])

            if not moves_arr:
                return random.choice(legal_moves)

            # Numpy argpartition is O(n) vs O(n log n) for full sort
            scores = np.array(scores_arr, dtype=np.float32)
            k = min(top_n, len(scores))
            if k >= len(scores):
                top_indices = np.argsort(scores)[::-1][:k]
            else:
                top_indices = np.argpartition(scores, -k)[-k:]
                # Sort the top-k for consistent ordering
                top_indices = top_indices[np.argsort(scores[top_indices])[::-1]]

            top_moves = [moves_arr[i] for i in top_indices]
            sk = min(max(sample_top_k, 1), len(top_moves))
            return random.choice(top_moves[:sk])

        # --- Standard device path (torch) ---
        prediction = self._predict_policy(board, prediction_cache)
        legal_moves, top_moves = self._get_legal_and_top_model_moves(board, prediction, top_n, move_cache)
        if not legal_moves:
            return None
        if not top_moves:
            return random.choice(legal_moves)

        k = min(max(sample_top_k, 1), len(top_moves))
        return random.choice(top_moves[:k])
