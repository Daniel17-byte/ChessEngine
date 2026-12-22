from config import paths as layout
from pathlib import Path
import chess
from search.tactical_kernels import evaluation as native_eval
import logging
import chess.engine
import random
import time
from typing import Optional
import torch
import numpy as np
import os

from search.native_search import rust
from search import clock as timing
from training.common.encoding import encode_board_array
from models.inference import shared_model
from models.chess_net import ChessNet, load_chessnet_auto
from models.production_models import DEFAULT_MODEL, MODELS, model_path as production_model_path
from search.mcts import MCTS
from search.policy_recovery import PolicyExtension, emergency_move
from search.repetition import tactical_choice, material
from search.endgames import root_solution, table_value
from search.mobility import defenses, inactivity, pawn_attacks, trap_threats, trapped
from search.opening_book import book_move, validate_book
from search.tactical_kernels import quiet, balance, see
from search.alpha_beta import Search
from search.mate_search import DEFAULT_DEPTH, forced_mate, forcing_mate

_rust_encode = (getattr(rust, "encode_batch", None)
                if os.getenv("CHESS_ENCODE_FORCE_PYTHON", "0") != "1" else None)


def _fast_encode(board):
    if _rust_encode and type(board) is chess.Board and not board.chess960:
        data = _rust_encode([MCTS._position_key(board)])
        return np.frombuffer(data, dtype=np.float32).reshape(18, 8, 8)
    return encode_board_array(board)


# Pre-allocate a reusable input buffer for single-board inference (avoids
# torch.from_numpy + unsqueeze + .to() allocation on every move).
_INFER_BUF = torch.zeros(1, 18, 8, 8, dtype=torch.float32)

import json
with open(layout.MAPPING, 'r', encoding='utf-8') as fmap:
    move_list = json.load(fmap)
inference_policy = PolicyExtension(move_list)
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
    if timing.backend is not None:
        return timing.backend.model_widths(seconds, base)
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


PLAY_STRATEGIES = ("model", "pure_model", "tactical", "mcts", "hybrid")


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
        self.move_to_idx = w2i.copy()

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
            move_to_idx=inference_policy.mapping.copy(),
            idx_to_move=self.idx_to_move,
            encode_fn=encode_board_array,
            c_puct=MODELS[model_id][2],
            mate_depth=DEFAULT_DEPTH,
            cache_size=4096 if self.shared_inference else 300_000,
        )
        self.mcts.extension = inference_policy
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
        self.mcts.review_model = None
        self.mcts.model = self.model
        self.mcts.c_puct = MODELS[model_id][2]
        self.mcts.reset_tree()
        self.mcts.clear_cache()

    def move_to_index(self, move_uci: str) -> int:
        return self.move_to_idx.get(move_uci, -1)

    def select_move(self, board: chess.Board, strategy: Optional[str] = None, *, depth=DEFAULT_DEPTH) -> Optional[chess.Move]:
        self.board = board
        self.last_search = {}
        if strategy is None:
            strategy = self.default_strategy

        if strategy in ('model', 'mcts', 'tactical', 'hybrid'):
            opening = book_move(board, getattr(self, 'opening_config', ('off', 8)), getattr(self, 'model_id', None))
            if opening is not None:
                self.mcts.reset_tree()
                return validate_book(self, board, self.opening_config, opening)

        if strategy == 'pure_model':
            if board.is_game_over():
                return None
            policy = self._predict_policy(board, {})
            _, top = self._top_legal_model_moves(board, policy, 1)
            return top[0] if top else emergency_move(board, "empty_policy")

        if strategy == 'epsilon':
            return random.choice(list(self.board.legal_moves))
        elif strategy == 'tactical':
            return self.get_best_move_from_model(board, top_n=1, depth=depth)
        elif strategy == 'hybrid':
            # MCTS selects candidates, then alpha-beta checks their continuations.
            if board.is_game_over():
                return None
            exact, self.last_mate = root_solution(board, depth)
            if exact is not None:
                self.mcts.reset_tree()
                return exact
            shortlist = self.mcts.shortlist(board, simulations=96, count=3)
            return self.get_best_move_from_model(board, top_n=3, depth=depth, shortlist=shortlist)
        elif strategy == 'model':
            return self.get_best_move_from_model(board, top_n=3 if depth > 1 else 1, depth=depth)
        elif strategy == 'mcts':
            return self.mcts.search(board, simulations=200, mate_depth=depth)
        elif strategy == 'minimax':
            return self.select_move_minimax(board)
        elif strategy == 'stockfish':
            return self.get_best_move_from_stockfish(board)
        return None

    def get_best_move_from_stockfish(self, board: chess.Board, time_limit: float = 1.0) -> Optional[chess.Move]:
        if self.engine is None:
            return emergency_move(board, "stockfish_unavailable")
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
        mapping = self.mcts.move_to_idx if size > len(move_list) else self.move_to_idx
        return [(move, idx) for move in moves if 0 <= (idx := mapping.get(move.uci(), -1)) < size]

    def _native_ranking(self, board, row, top_n, cache, position):
        engine = self.mcts
        if (type(board) is not chess.Board or board.chess960 or top_n < 1
                or not engine.compact_policy or engine.extension is not inference_policy
                or not hasattr(getattr(engine.rust, 'Policy', None), 'rank')
                or row.ndim != 1 or len(row) != inference_policy.size):
            return None
        policy = engine._policy()
        if policy.trained != inference_policy.size:
            return None
        # The network output is fixed throughout one move search. Keep indices
        # into the same legal list for later full-width tactical requests.
        cache_key = (position, 'native-ranking')
        if cache_key not in cache:
            if torch.is_tensor(row):
                if row.dtype != torch.float32:
                    return None
                view = row.detach().cpu().numpy()
            elif row.dtype == np.float32:
                view = row
            else:
                return None
            data = (view if engine.zero_copy and getattr(engine.rust, 'BUFFER', False)
                    and view.flags.c_contiguous else view.tobytes())
            cache[cache_key] = policy.rank(position, data, chess.Move)
        result = cache[cache_key]
        if result is None:
            return None
        legal, order = result
        return legal, [legal[i] for i in order[:top_n]]

    def _get_legal_and_top_model_moves(self, board: chess.Board, prediction: torch.Tensor, top_n: int, cache: dict):
        cache_key = (self._board_cache_key(board), top_n)
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        result = self._native_ranking(board, prediction, top_n, cache, cache_key[0])
        if result is not None:
            cache[cache_key] = result
            return result
        legal_moves = list(board.legal_moves)
        if not legal_moves:
            result = ([], [])
            cache[cache_key] = result
            return result

        prediction = inference_policy.extend(board, prediction)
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
                                 *, deadline=None, extend_search=False, shortlist=None, soft_deadline=None) -> Optional[chess.Move]:
        """Check all legal mating lines before narrowing to neural candidates.

        By default use direct inference with a three-ply mate check. Explicit
        depth also controls the existing minimax when top_n exceeds one.
        """
        self.board = board
        self.last_search = {}
        self.last_iterations = []
        self.last_target = depth or 1
        self.last_depth = 0
        self.last_widths = (0, 0)
        mate_deadline = deadline
        if deadline is not None and top_n > 1 and depth and depth > 1:
            now = time.monotonic()
            mate_deadline = now + (deadline - now) * (0.10 if extend_search else 0.20)
        cancel = getattr(self, "cancel_event", None)
        exact, self.last_mate = root_solution(board, depth or DEFAULT_DEPTH, deadline, cancel)
        if exact is not None:
            self.last_search['table_hits'] = 1
            return exact
        self.last_mate = forced_mate(board, DEFAULT_DEPTH if depth is None else depth, mate_deadline, **({"cancel": cancel} if cancel else {}))
        if cancel is not None and cancel.is_set():
            raise TimeoutError
        if self.last_mate:
            return self.last_mate[0]
        improve = os.getenv("CHESS_CONVERSION", "1") != "0"
        if depth is None:
            depth = 1

        prediction_cache = {}
        move_cache = {}
        prediction = self._predict_policy(board, prediction_cache)
        legal_moves, top_moves = self._get_legal_and_top_model_moves(board, prediction, top_n, move_cache)

        if not legal_moves:
            return None
        if shortlist:
            top_moves = list(dict.fromkeys([m for m in shortlist if m in legal_moves] + top_moves[:1]))
        if not top_moves:
            return emergency_move(board, "empty_policy", deadline)
        def ranked_moves():
            return self._get_legal_and_top_model_moves(
                board, prediction, len(legal_moves), move_cache)[1]

        self.last_depth = 1
        self.last_widths = (1, 0)
        if depth <= 1 or len(top_moves) == 1:
            return tactical_choice(board, top_moves[0], ranked_moves, deadline)

        root_turn = board.turn
        lead = material(board, root_turn)
        timed = deadline is not None and soft_deadline is not None
        normal_stop = min(deadline, soft_deadline) - .055 if timed else None
        stop = normal_stop if timed else (None if deadline is None else deadline - .055)
        converting = improve and lead >= 2
        cycle = improve and board.halfmove_clock >= 3 and (
            board.is_repetition(2) or board.can_claim_threefold_repetition())
        if improve and depth >= 3 and (converting or cycle) and (board.queens or board.rooks):
            now = time.monotonic()
            extra = .045 if stop is None else min(.16, (stop - now) * .09)
            if extra > .004:
                self.last_mate = forcing_mate(board, min(11, depth + 4), now + extra, cancel)
                if self.last_mate:
                    return self.last_mate[0]
        enemy_pieces = board.occupied_co[not root_turn] & ~(board.kings | board.pawns)
        widths = (top_n, top_n)
        if deadline is not None and top_n == 3:
            widths = adaptive_widths(deadline - time.monotonic(), top_n)

        if improve and top_n >= 3 and (stop is None or stop - time.monotonic() > .25):
            # Examine quiet exits from cycles and defenses against advanced passed pawns.
            near = ((board.occupied_co[chess.WHITE] & chess.BB_RANK_7) |
                    (board.occupied_co[chess.BLACK] & chess.BB_RANK_2))
            critical = bool(board.pawns & near) or cycle or board.is_check()
            if critical or converting:
                widths = (min(10, widths[0] + (3 if critical else 1)), widths[1] + int(critical))

        rescues = []
        if improve and top_n >= 3 and (stop is None or stop - time.monotonic() > .025):
            try:
                threats = trap_threats(board, stop)
                rescues = list(dict.fromkeys(defenses(board, threats, stop)))[:3]
            except TimeoutError:
                pass

        def nn_eval(b):
            """Use neural network value head from root player's perspective."""
            _, val = self._predict_policy_and_value(b, prediction_cache)
            score = val if b.turn == root_turn else -val
            if lead >= 2 and score >= .35:
                remaining = material(b, root_turn)
                score = conversion_value(score, lead, remaining)
                if converting and remaining >= lead and score >= .6:
                    # Prefer simplifying equal exchanges only if the material edge survives.
                    pieces = b.occupied_co[not root_turn] & ~(b.kings | b.pawns)
                    traded = max(0, enemy_pieces.bit_count() - pieces.bit_count())
                    score += min(.025, .012 * traded, (1 - score) * .5)
                # Prefer progress over returning to a known position while ahead.
                if b.halfmove_clock >= 4 and b.is_repetition(2):
                    score -= min(.04, (score - .35) * .5)
            # Resolve hanging pieces and checks at the horizon, not every quiet leaf.
            noisy = native_eval(b, 'horizon', deadline=stop)
            if noisy is None:
                promotion_rank = chess.BB_RANK_7 if b.turn else chess.BB_RANK_2
                noisy = (b.is_check() or b.pieces_mask(chess.PAWN, b.turn) & promotion_rank
                         or any(see(b, m, stop) >= 150 for m in b.generate_legal_captures()))
            if noisy:
                search.stats['qnodes'] += 1
                tactical = quiet(b, depth=3, deadline=stop)
                side = 1 if b.turn == root_turn else -1
                if abs(tactical) >= 29000:
                    return side * (9 if tactical > 0 else -9)
                swing = (tactical - balance(b)) / 100
                score = max(-1., min(1., score + side * max(-.35, min(.35, swing * .065))))
            if improve and abs(score) < .9:
                penalty = .24 if trapped(b, stop) else inactivity(b, stop)
                score += -penalty if b.turn == root_turn else penalty
            return score

        def candidates(b, ply):
            width = widths[ply] if ply < 2 else top_n
            pred = self._predict_policy(b, prediction_cache)
            legal, top = self._get_legal_and_top_model_moves(b, pred, width, move_cache)
            # Forced replies and promotions must survive the policy cut.
            if ply == 0 and shortlist:
                top = top_moves
            if ply == 0 and rescues:
                top = list(dict.fromkeys([*top, *rescues]))
            if b.is_check() or not top:
                return legal
            if search.tactical and ply == 1:
                # The opponent may have a checking sacrifice or a winning
                # capture far below the policy cutoff. Include every such reply.
                raw = native_eval(b, 'forcing_moves', True, deadline=stop)
                if raw is not None:
                    forcing = {chess.Move(*m) for m in raw}
                    extras = [m for m in legal if m not in top and m in forcing]
                else:
                    pushes = set(pawn_attacks(b))
                    extras = [m for m in legal if m not in top and
                              (m in pushes or m.promotion or b.gives_check(m) or
                               (b.is_capture(m) and see(b, m, stop) >= 100))]
                search.stats['extra_candidates'] += len(extras)
                return top + extras
            if b.pieces_mask(chess.PAWN, b.turn) & (chess.BB_RANK_7 if b.turn else chess.BB_RANK_2):
                return top + [m for m in legal if m.promotion and m not in top]
            if search.tactical and ply <= 1 and not (ply == 0 and shortlist):
                # Rescue forcing moves beyond the policy cutoff, including sacrifices.
                extras = []
                raw = native_eval(b, 'forcing_moves', False, deadline=stop)
                forcing = {chess.Move(*m) for m in raw} if raw is not None else None
                for move in self._get_legal_and_top_model_moves(b, pred, len(legal), move_cache)[1]:
                    if move in top:
                        continue
                    if (move in forcing if forcing is not None else
                            b.gives_check(move) or (b.is_capture(move) and see(b, move, stop) >= 300)):
                        extras.append(move)
                        if len(extras) >= 2 - ply + int(improve and ply == 0 and top_n >= 3):
                            break
                search.stats['extra_candidates'] += len(extras)
                return top + extras
            return top

        def static_value(b):
            _, value = self._predict_policy_and_value(b, prediction_cache)
            return value if b.turn == root_turn else -value

        search = Search(board, candidates, nn_eval, stop)
        search.table_probe = table_value
        search.static = static_value
        search.cancel_event = getattr(self, "cancel_event", None)
        self.last_search = search.stats
        previous = None
        # Only commit a fully searched root. A timeout keeps the previous move.
        best_move = top_moves[0]
        limit = depth + 2 if extend_search and deadline is not None else depth
        if timed:
            limit = depth + 2
        iterations = range(2, limit + 1) if deadline is not None else (depth,)
        last_cost = 0.0
        stable = 0
        verify = False
        prior_choice = None
        for target in iterations:
            started = time.monotonic() if deadline is not None else 0.0
            if target > depth:
                # Avoid spending the lead on an iteration unlikely to finish.
                if timed:
                    if stop - started < max(.025, (1.0 if verify else 1.6) * last_cost):
                        break
                elif deadline - started < max(.15, 1.5 * last_cost + .055):
                    break
                self.last_target = target
            try:
                before = previous
                previous, candidate = search.iteration(target, previous)
            except TimeoutError:
                if deadline is None or (search.cancel_event is not None and search.cancel_event.is_set()):
                    raise
                break
            if deadline is not None:
                last_cost = time.monotonic() - started
            if candidate is not None:
                self.last_iterations.append((target, candidate.uci(), round(previous, 4)))
                if timed and target >= 3:
                    stable = stable + 1 if candidate == best_move else 0
                    swing = before is not None and abs(previous - before) >= .22
                    close = any(m != candidate and v >= previous - .055
                                for m, v in search.root_scores.items())
                    oscillating = (candidate != best_move and len(self.last_iterations) >= 3
                                   and self.last_iterations[-3][1] == candidate.uci())
                    tactical = (board.is_check() or board.is_capture(candidate)
                                or candidate.promotion or board.gives_check(candidate))
                    verify = oscillating or swing or (target == depth and tactical)
                    if verify or close or candidate != best_move:
                        search.stats['swings'] += int(swing)
                        search.stats['close_calls'] += int(close)
                        search.stats['time_extensions'] += 1
                        stop = search.deadline = deadline - .055
                if self.last_depth >= 2 and candidate != best_move:
                    prior_choice = best_move
                    search.stats['root_changes'] += 1
                best_move = candidate
                self.last_depth = target
                self.last_widths = (min(widths[0], len(legal_moves)), widths[1])
                if timed and target >= max(3, depth) and stable >= 2 and not verify and not close:
                    search.stats['stable_stop'] += 1
                    break
            # A win in the restricted policy tree is not a proven forced mate.
        if deadline is not None and self.last_depth == 1:
            logging.getLogger(__name__).info("Policy fallback: no completed search iteration")
        if best_move and best_move in legal_moves:
            if improve and top_n >= 3 and not shortlist:
                # A draw by repetition may be one opponent reply away. Look at
                # alternatives using the actual game history, even when down material.
                from search.repetition import verify_finish
                best_move = verify_finish(board, best_move, ranked_moves, static_value, deadline,
                                          search.stats, cancel)
            def verification_order():
                ranked = ranked_moves()
                if prior_choice is None:
                    return ranked
                return list(dict.fromkeys([prior_choice, *ranked]))
            result = tactical_choice(board, best_move, verification_order, deadline)
            if result != best_move:
                search.stats['safety_changes'] += 1
            return result

        return tactical_choice(board, top_moves[0], ranked_moves, deadline)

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
        if USE_CYTHON_EVAL:
            score = native_eval(board, 'evaluate', self.is_white)
            if score is not None:
                return score
        if HAS_CYTHON_EVAL:
            return cy_evaluate_board(board, self.is_white)
        return self._evaluate_board_python(board)

    def select_move_minimax(self, board: chess.Board, depth: int = 2) -> Optional[chess.Move]:
        if depth < 1:
            raise ValueError("depth must be positive")
        root = board.turn

        def evaluate(b):
            value = self.evaluate_board(b) * (1 if root == self.is_white else -1)
            if b.is_check() or any(b.generate_legal_captures()):
                value += (quiet(b, depth=3) - balance(b)) / 100 * (1 if b.turn == root else -1)
            return value

        search = Search(board, lambda b, _: list(b.legal_moves), evaluate, mate=1000.)
        self.last_search = search.stats
        return search.run(depth)[1]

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
            ranked = self._native_ranking(board, pred_np, top_n, move_cache, self._board_cache_key(board))
            if ranked is not None:
                legal, top = ranked
                if not legal:
                    return None
                if not top:
                    return emergency_move(board, "empty_fast_policy")
                return random.choice(top[:max(sample_top_k, 1)])

            legal_moves = list(board.legal_moves)
            if not legal_moves:
                return None

            pred_np = inference_policy.extend(board, pred_np)
            output_size = pred_np.shape[0]

            # Build parallel arrays of (move, score) for legal moves
            moves_arr = []
            scores_arr = []
            for move, idx in self._legal_indices(legal_moves, output_size):
                moves_arr.append(move)
                scores_arr.append(pred_np[idx])

            if not moves_arr:
                return emergency_move(board, "empty_fast_policy")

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
            return emergency_move(board, "empty_fast_policy")

        k = min(max(sample_top_k, 1), len(top_moves))
        return random.choice(top_moves[:k])
