"""
============================================================================
  DaniBot Batched MCTS — Monte Carlo Tree Search (Apple Silicon MPS Optimized)
============================================================================
"""

from collections import deque
import copy
import math
import sys
import os
import time
import numpy as np
import torch
import chess
import logging
from search import clock as timing
from search.batching import BatchPlan, InferenceTuner
from search.transpositions import Predictions
from search.mate_search import forced_mate, mate_plan, forcing_mate
from search.policy_recovery import PolicyExtension, emergency_move
from search.opponent import ReplyCoverage, worst_replies
from search.root_exploration import RootExploration
from search.mcts_conflict import resolve_conflict
from search.mcts_defense import pressure, review, tactical_pool
from search.repetition import guard_checking_line, tactical_choice, verify_finish
from search.endgames import root_solution, table_value, native_tables
from search.native_search import adaptive as kernels, search as native, rust

try:
    from training.common.encoding import HAS_CYTHON_BATCH, cy_encode_board_batch, encode_board_array
except ImportError:
    encode_board_array = None
    HAS_CYTHON_BATCH = False
    cy_encode_board_batch = None


def _add_dirichlet_noise(priors: dict, alpha=0.3, epsilon=0.25, rng=None):
    """Adaugă noise Dirichlet la root node (AlphaZero-style)."""
    if not priors:
        return priors
    moves = list(priors.keys())
    noise = (np.random if rng is None else rng).dirichlet([alpha] * len(moves))
    return {
        m: (1 - epsilon) * priors[m] + epsilon * n
        for m, n in zip(moves, noise)
    }


def _terminal_value(board: chess.Board) -> float:
    """Valoarea unei poziții terminale din perspectiva jucătorului LA MUTARE."""
    if board.is_checkmate():
        return -1.0
    return 0.0


class _PythonNode:
    """Un nod în arborele MCTS (cu suport pentru Virtual Loss la batching)."""
    __slots__ = (
        'parent', 'move', 'children', 'visit_count', 'total_value',
        'virtual_loss', 'prior', 'is_expanded'
    )

    def __init__(self, parent=None, move=None, prior=0.0):
        self.parent = parent
        self.move = move
        self.children = []
        self.visit_count = 0
        self.total_value = 0.0
        self.virtual_loss = 0
        self.prior = prior
        self.is_expanded = False

    @property
    def q_value(self):
        effective_visits = self.visit_count + self.virtual_loss
        if effective_visits == 0:
            return 0.0
        # Virtual loss penalizează temporar nodurile aflate deja în evaluare în batch-ul curent
        return (self.total_value - self.virtual_loss) / effective_visits

    def ucb_score(self, c_puct=1.5):
        if self.parent is None:
            return 0.0
        parent_visits = self.parent.visit_count + self.parent.virtual_loss
        effective_visits = self.visit_count + self.virtual_loss
        exploration = c_puct * self.prior * math.sqrt(max(parent_visits, 1)) / (1 + effective_visits)
        return self.q_value + exploration

    def best_child(self, c_puct=1.5):
        return max(self.children, key=lambda c: c.ucb_score(c_puct))

    def best_move_by_visits(self):
        if not self.children:
            return None
        return max(self.children, key=lambda c: c.visit_count).move


_Node = native.Node if native else _PythonNode


def q_challenger(root, leader):
    """Ignore optimistic leaves with too little support to justify extra search."""
    minimum = max(8, math.ceil(root.visit_count * .025))
    return max((child for child in root.children
                if child is not leader and child.visit_count >= minimum
                and child.q_value > leader.q_value + .01),
               key=lambda child: child.q_value, default=None)


class ReviewInferenceError(RuntimeError):
    """Optional Core ML inference failed."""


class MCTS:
    """
    Batched Monte Carlo Tree Search folosind ChessNet (policy + value).
    """

    def __init__(
            self,
            model,
            device,
            move_to_idx,
            idx_to_move,
            encode_fn,
            c_puct=0.75,
            cache_size=300_000,
            reuse_tree=True,
            batch_size=16,
            mate_depth=None,
    ):
        self.review_model = None
        self.rust = rust
        self.rng = None
        self.shared_queue = None
        self.leaf_pool = None
        self.compact_policy = os.getenv("CHESS_RUST_POLICY", "1") != "0"
        self._policy_index = None
        self.zero_copy = os.getenv("CHESS_ZERO_COPY", "1") != "0"
        self.incremental = os.getenv("CHESS_DELTA", "0") == "1"
        self.arena = os.getenv("CHESS_ARENA", "0") == "1"
        self.tree_workers = 1
        self.double_buffer = False
        self.tune_batches = False
        self._tuner = None
        self.last_buffered = 0
        self.overlap_mps = os.getenv("CHESS_MPS_OVERLAP", "0") == "1"
        default_native = "1" if hasattr(getattr(rust, "Rollouts", None), "run") else "0"
        self.coreml_chunk = int(os.getenv("CHESS_COREML_CHUNK", "128"))
        self.direct_coreml = os.getenv("CHESS_DIRECT_COREML", "1") != "0"
        self.direct_batches = os.getenv("CHESS_DIRECT_BATCHES", "1") != "0"
        self.last_native_driver = self.last_native_runner = self.last_native_review = False
        self.rust_driver = os.getenv("CHESS_RUST_DRIVER", "1") != "0"
        self.rust_control = os.getenv("CHESS_RUST_CONTROL", "1") != "0"
        self.last_native_control = False
        self.rust_pipeline = os.getenv("CHESS_RUST_PIPELINE", "1") != "0"
        self.rust_board = os.getenv("CHESS_RUST_BOARD", default_native) == "1"
        self.rust_tree = os.getenv("CHESS_RUST_TREE", default_native) == "1"
        self.rust_rollouts = os.getenv("CHESS_RUST_ROLLOUTS", default_native) == "1"
        self.model = model
        self.device = device
        self.extension = None
        self.move_to_idx = move_to_idx
        self.move_index = native.MoveIndex(move_to_idx) if native else None
        self.idx_to_move = idx_to_move
        self.encode_fn = encode_fn
        self.c_puct = c_puct
        self.batch_size = batch_size
        self.mate_depth = mate_depth
        self.last_simulations = 0
        self.last_table_hits = 0
        self.last_q_batches = 0
        self.last_locked = False
        self.last_exploration = {}
        self.last_reused = 0
        self.last_puct = c_puct
        self.draw_on_threefold = False
        self.full_search = False
        self.clock_ms = None
        self.opponent_profile = {}
        self.post_book = False
        self.dynamic_batches = False
        self.last_batch_sizes = {}
        self.q_search = True

        self._cache_size = cache_size
        self.rust_tt = os.getenv("CHESS_RUST_TT", default_native) == "1"
        self._cache = self.new_cache()
        self.cache_hits = 0
        self.cache_misses = 0

        self.reuse_tree = reuse_tree
        self.retain_root = False
        self._root = None
        self._root_key = None
        self._expected = None

        self.model.eval()

    @staticmethod
    def _position_key(board: chess.Board):
        return (
            board.pawns, board.knights, board.bishops, board.rooks,
            board.queens, board.kings,
            board.occupied_co[True], board.occupied_co[False],
            board.turn, board.castling_rights, board.ep_square,
        )

    def new_cache(self):
        backend = getattr(self.rust, "Predictions", None)
        if self.rust_tt and backend is not None and self._cache_size > 0:
            return Predictions(backend, self._cache_size)
        return {}

    def clear_cache(self):
        self._cache.clear()
        self.cache_hits = 0
        self.cache_misses = 0

    def reset_tree(self):
        self._root = None
        self._root_key = None
        self._expected = None

    def advance(self, move):
        if self.rust_driver and self.rust_tree and hasattr(self.rust, 'advance_root'):
            return self.rust.advance_root(self, move)
        if not self.reuse_tree or self._root is None:
            return
        for child in self._root.children:
            if child.move == move:
                if hasattr(child, 'detached'):
                    # Preserve existing handles for small trees. Reclaim discarded
                    # branches on large searches before the next turn.
                    if child.arena_size >= 32768:
                        child = child.detached()
                    else:
                        child.detach_parent()
                else:
                    child.parent = None
                self._root = child
                self._root_key = None
                return
        self.reset_tree()

    def _apply_virtual_loss(self, node: _Node):
        if not isinstance(node, _PythonNode):
            return node.adjust_loss(1)
        curr = node
        while curr is not None:
            curr.virtual_loss += 1
            curr = curr.parent

    def _revert_virtual_loss(self, node: _Node):
        if not isinstance(node, _PythonNode):
            return node.adjust_loss(-1)
        curr = node
        while curr is not None:
            curr.virtual_loss = max(0, curr.virtual_loss - 1)
            curr = curr.parent

    def set_leaf_workers(self, count):
        if not 1 <= count <= 16:
            raise ValueError('Expected 1..16 MCTS workers')
        if count > 1 and not hasattr(self.rust, 'LeafPool'):
            raise RuntimeError('Rebuild the Rust module for parallel MCTS')
        self.leaf_pool = self.rust.LeafPool(count) if count > 1 else None

    def _legal_batch(self, boards):
        if self.rust and all(type(b) is chess.Board and not b.chess960 for b in boards):
            return self.rust.legal_batch([self._position_key(b) for b in boards], chess.Move)
        return None

    def _evaluate_batch(self, items: list[tuple[chess.Board, tuple]]):
        """
        Evaluează o listă de poziții necunoscute într-un singur forward pass pe GPU/CPU.
        items: listă de (board, position_key)
        """
        if not items:
            return

        boards = [b for b, _ in items]
        if (self.leaf_pool is not None and len(items) >= 16
                and all(type(b) is chess.Board and not b.chess960 for b in boards)):
            task = self.leaf_pool.submit([self._position_key(b) for b in boards])
        else:
            task = None
        if self._native_encoder() and all(type(b) is chess.Board and not b.chess960 for b in boards):
            arr = self._encode_native([key for _, key in items])
        elif HAS_CYTHON_BATCH and cy_encode_board_batch is not None:
            arr = cy_encode_board_batch(boards)
        else:
            arr = np.stack([self.encode_fn(b) for b in boards], axis=0)

        self._predict(items, arr, lambda: task.collect(chess.Move) if task else self._legal_batch(boards))

    def _native_encoder(self):
        return (self.encode_fn is encode_board_array and encode_board_array is not None
                and self.rust_board and hasattr(self.rust, "encode_batch")
                and os.getenv("CHESS_ENCODE_FORCE_PYTHON", "0") != "1")

    def _encode_native(self, keys):
        encode = self.rust.encode_batch
        if self.incremental and hasattr(self.rust, "encode_delta"):
            encode = self.rust.encode_delta
        return np.frombuffer(encode(keys), dtype=np.float32).reshape(-1, 18, 8, 8)

    def _policy(self):
        if self._policy_index is None:
            entries = []
            for name, idx in self.move_to_idx.items():
                try:
                    move = chess.Move.from_uci(name)
                except ValueError:
                    continue
                if move and not move.drop and idx >= 0:
                    entries.append(((move.from_square, move.to_square, move.promotion), idx))
            if (hasattr(self.rust.Policy, 'rank') and type(self.extension) is PolicyExtension
                    and self.extension.mapping == self.move_to_idx):
                self._policy_index = self.rust.Policy(entries, self.extension.size)
            else:
                self._policy_index = self.rust.Policy(entries)
        return self._policy_index

    def _native_promotions(self):
        return (self.compact_policy and isinstance(self._cache, Predictions)
                and type(self.extension) is PolicyExtension
                and hasattr(getattr(self.rust, 'Policy', None), 'rank')
                and self._policy().trained == self.extension.size)

    def _evaluate_native(self, items):
        """Rust traversal already validated these positions and supplied raw keys."""
        keys = [key for _, key in items]
        compact = (self.compact_policy and isinstance(self._cache, Predictions)
                   and hasattr(self.rust, "Policy")
                   and (all(b is None for b, _ in items) or self._native_promotions()))
        if compact:
            self._policy()
        if (compact and self.double_buffer and len(keys) >= 64 and self.shared_queue is None
                and self.device.type in ("mps", "cuda") and self.model is not self.review_model):
            self._buffered_native(keys)
            return
        task = self.leaf_pool.submit(keys) if self.leaf_pool is not None and len(keys) >= 16 else None
        arr = self._encode_native(keys)
        self._predict(items, arr, lambda: task.collect(chess.Move) if task else self.rust.legal_batch(keys, chess.Move),
                      packed=(keys, task) if compact else None)

    def _store_packed(self, keys, task, logits, values):
        data = self._policy_buffer(logits, len(keys))
        self._policy_index.store(self._cache.table, keys, data, values, task)

    def _policy_buffer(self, logits, count):
        if logits.ndim != 2 or len(logits) != count:
            raise ValueError("Invalid MCTS policy shape")
        view = logits.detach().float().numpy()
        return (view if self.zero_copy and getattr(self.rust, "BUFFER", False)
                and view.flags.c_contiguous else view.tobytes())

    def _predict_planes(self, planes, count):
        # Only tensors cross the boundary. Rust retains keys and worker tasks.
        arr = np.frombuffer(planes, dtype=np.float32).reshape(count, 18, 8, 8)
        return self._predict(range(count), arr, None, direct=True)

    @torch.inference_mode()
    def _buffered_native(self, keys):
        # Two disjoint staging buffers. Keep inputs alive until the output copy fences
        # their device work. Preserve PUCT feedback at the original batch boundary.
        split = len(keys) // 2
        buffers = []
        start = time.monotonic()
        for part in (keys[:split], keys[split:]):
            cancel = getattr(self, 'cancel_event', None)
            if cancel is not None and cancel.is_set():
                raise TimeoutError
            task = self.leaf_pool.submit(part) if self.leaf_pool is not None else None
            array = self._encode_native(part)
            inp = torch.from_numpy(array).to(self.device, non_blocking=True)
            buffers.append((part, task, array, inp, self.model(inp)))
        for part, task, _, _, output in buffers:
            if isinstance(output, tuple):
                policy, value = output
                values = value.reshape(-1).cpu().tolist()
            else:
                policy, values = output, [0.] * len(part)
            self._store_packed(part, task, policy.cpu(), values)
        self.last_buffered += 1
        if self._tuner is not None:
            self._tuner.observe(len(keys), time.monotonic() - start)

    def _predict(self, items, arr, legal_batch, packed=None, *, direct=False):
        overlap = self.overlap_mps and self.device.type == "mps"
        queue = self.shared_queue
        shared = queue is not None and self.model is queue.model and self.model is not self.review_model
        timed = self._tuner is not None and not shared and len(items) >= 24
        if timed:
            start = time.monotonic()
        if not shared:
            inp = torch.from_numpy(arr).to(self.device, non_blocking=overlap or self.device.type == "cuda")

        with torch.inference_mode():
            if shared:
                output = queue.predict([k for _, k in items], arr, getattr(self, 'cancel_event', None))
            elif self.model is self.review_model:
                try:
                    output = self.model(inp)
                    if any(not torch.isfinite(head).all() for head in output):
                        raise ValueError('Nonfinite Core ML prediction')
                except Exception as exc:
                    raise ReviewInferenceError(str(exc)) from exc
            else:
                output = self.model(inp)
            # Generate moves while Metal runs, before either output forces a CPU sync.
            legal = legal_batch() if overlap and packed is None and not direct else None
            if isinstance(output, tuple):
                policy_logits, value_tensor = output
                values = value_tensor.squeeze(-1).cpu().tolist()
            else:
                policy_logits = output
                values = [0.0] * len(items)

        logits_cpu = policy_logits.cpu()
        if timed:
            self._tuner.observe(len(items), time.monotonic() - start)
        if direct:
            return self._policy_buffer(logits_cpu, len(items)), values
        if packed is not None:
            self._store_packed(*packed, logits_cpu, values)
            return
        rows = logits_cpu.float().numpy() if self.move_index is not None else None

        if not overlap:
            legal = legal_batch()
        for i, (board, key) in enumerate(items):
            val = float(values[i])
            legal_moves = legal[i] if legal is not None else None
            if legal_moves is None:
                if board is None:
                    raise RuntimeError("Rust move generation rejected a native MCTS position")
                legal_moves = list(board.legal_moves)
            if not legal_moves:
                self._store(key, ({}, val))
                continue

            row = rows[i] if rows is not None else logits_cpu[i]
            if self.extension is not None and board is not None:
                row = self.extension.extend(board, row)
            if rows is not None and kernels is not None:
                self._store(key, (self.move_index.probabilities(legal_moves, row), val))
                continue
            if rows is not None:
                legal_logits = torch.from_numpy(self.move_index.gather(legal_moves, row))
            else:
                row_logits = row
                indices = [self.move_to_idx.get(m.uci(), -1) for m in legal_moves]
                legal_logits = torch.tensor(
                    [row_logits[idx].item() if 0 <= idx < len(row_logits) else float("-inf") for idx in indices],
                    dtype=torch.float32,
                )
            if not torch.isfinite(legal_logits).any():
                probs = [1.0 / len(legal_moves)] * len(legal_moves)
            else:
                legal_logits[~torch.isfinite(legal_logits)] = -torch.inf
                probs = torch.softmax(legal_logits, dim=0).tolist()

            self._store(key, (dict(zip(legal_moves, probs)), val))

    def _expand_from_cached(self, node: _Node, move_probs: dict, add_noise: bool = False):
        if node.is_expanded:
            return
        if add_noise:
            move_probs = _add_dirichlet_noise(move_probs, rng=self.rng)
        if not isinstance(node, _PythonNode):
            return node.expand(move_probs)
        for move, prior in move_probs.items():
            node.children.append(_Node(parent=node, move=move, prior=prior))
        node.is_expanded = True

    def _store(self, key, result):
        if isinstance(self._cache, dict) and len(self._cache) >= self._cache_size:
            # Ștergem primele 25% intrări vechi în loc să golim tot cache-ul
            keys_to_drop = list(self._cache.keys())[: self._cache_size // 4]
            for k in keys_to_drop:
                del self._cache[k]
        self._cache[key] = result

    def _backpropagate(self, node: _Node, value: float):
        if not isinstance(node, _PythonNode):
            return node.backup(value)
        current = node
        sign = -1.0
        while current is not None:
            current.visit_count += 1
            current.total_value += sign * value
            current = current.parent
            sign = -sign

    def _acquire_root(self, board: chess.Board, add_noise: bool = False) -> _Node:
        if (self.rust_driver and self.rust_tree and hasattr(self.rust, 'acquire_root')
                and type(board) is chess.Board and not board.chess960):
            arena = self.arena and self.rust_rollouts and self.rust_board and self.rust_pipeline
            return self.rust.acquire_root(self, board, add_noise, arena, _add_dirichlet_noise)
        key = self._position_key(board)
        if self._expected is not None:
            expected = self._expected
            self._expected = None
            if (not add_noise and board.move_stack and
                    board.move_stack[:-1] == expected.move_stack and
                    board.peek() in expected.legal_moves):
                expected.push(board.peek())
                if expected.fen() == board.fen() and expected.root().fen() == board.root().fen():
                    self.advance(board.peek())
                    if self._root is not None:
                        self._root_key = key

        if self.reuse_tree and self._root is not None:
            if self._root_key == key:
                root = self._root
                if not root.is_expanded:
                    if key not in self._cache:
                        self._evaluate_batch([(board, key)])
                    probs, _ = self._cache[key]
                    self._expand_from_cached(root, probs, add_noise=add_noise)
                elif add_noise:
                    priors = {c.move: c.prior for c in root.children}
                    noisy = _add_dirichlet_noise(priors, rng=self.rng)
                    for c in root.children:
                        c.prior = noisy.get(c.move, c.prior)
                return root
            self.reset_tree()

        node_type = getattr(self.rust, "Node", _Node) if self.rust_tree else _Node
        if (self.arena and self.rust_tree and self.rust_rollouts and self.rust_board
                and self.rust_pipeline and hasattr(self.rust, "ArenaNode")
                and type(board) is chess.Board and not board.chess960):
            node_type = self.rust.ArenaNode
        root = node_type()
        cached = self._cache.get(key)
        if cached is None:
            self.cache_misses += 1
            self._evaluate_batch([(board, key)])
            cached = self._cache[key]
        else:
            self.cache_hits += 1

        probs, _ = cached
        self._expand_from_cached(root, probs, add_noise=add_noise)

        if self.reuse_tree:
            self._root = root
            self._root_key = key
        return root

    def _terminal(self, board, key):
        # Lichess and competitive play use the 50-move threshold. Self-play
        # without claims uses automatic FIDE draws. _terminal_value checks mate first.
        if self.draw_on_threefold and board.halfmove_clock >= 100 and type(board) is chess.Board:
            return True
        if (self.rust and type(board) is chess.Board and not board.chess960
                and board.halfmove_clock < 150):
            has_moves = self.rust.has_moves(key)
            if has_moves is not None:
                return (not has_moves or board.is_insufficient_material()
                        or board.is_repetition(3 if self.draw_on_threefold else 5))
        return board.is_game_over() or (self.draw_on_threefold and board.is_repetition(3))

    @staticmethod
    def _leaf_board(key, half, full, promoted):
        """Stackless inference/Syzygy view. Rust has already checked history."""
        board = chess.Board(None)
        (board.pawns, board.knights, board.bishops, board.rooks, board.queens,
         board.kings, white, black, board.turn, board.castling_rights, board.ep_square) = key
        board.occupied_co[True], board.occupied_co[False] = white, black
        board.occupied = white | black
        board.promoted = promoted
        board.halfmove_clock, board.fullmove_number = half, full
        return board

    def _supports_native_history(self, history):
        return (self.rust_board and getattr(self._evaluate_batch, '__func__', None) is MCTS._evaluate_batch
                and (self._native_encoder() or (HAS_CYTHON_BATCH and cy_encode_board_batch is not None))
                and history.is_valid() and 0 <= history.halfmove_clock < 150
                and 1 <= history.fullmove_number < 2**31)

    def _root_coreml(self, board):
        if (not self.direct_coreml or not self._native_encoder() or not board.is_valid()
                or getattr(self._evaluate_batch, '__func__', None) is not MCTS._evaluate_batch
                or (self.extension is not None and not self._native_promotions())):
            return None
        return self._direct_inputs()[1]

    def _direct_inputs(self):
        if not (self.direct_batches and self.compact_policy and isinstance(self._cache, Predictions)
                and self.shared_queue is None and not self.double_buffer
                and getattr(self._evaluate_native, '__func__', None) is MCTS._evaluate_native
                and getattr(self._predict, '__func__', None) is MCTS._predict):
            return None, None
        policy = self._policy()
        return policy, self._native_model(self.model) if self.model is not self.review_model else None

    def _native_model(self, model):
        if self.direct_coreml and hasattr(self.rust, 'CoreML') and str(self.device) == 'cpu':
            from models.accelerated import Runtime
            if (type(model) is Runtime and model.backend == 'coreml'
                    and isinstance(model.native, self.rust.CoreML)
                    and not model._forward_hooks and not model._forward_pre_hooks
                    and 'forward' not in vars(model)):
                return model.native
        return None

    def _review_net(self, board):
        if (not self.rust_driver or not self.direct_batches or not self.compact_policy
                or not hasattr(self.rust, 'ReviewNet') or not isinstance(self._cache, Predictions)
                or not self._native_encoder() or self.shared_queue is not None
                or getattr(self._evaluate_batch, '__func__', None) is not MCTS._evaluate_batch
                or getattr(self._predict, '__func__', None) is not MCTS._predict
                or (self.extension is not None and not self._native_promotions())
                or type(board) is not chess.Board or board.chess960 or not board.is_valid()):
            return None
        model = self._native_model(self.model)
        if model is not None:
            base = getattr(self, '_review_base', None)
            if base is not None and not isinstance(base, Predictions):
                return None
            return self.rust.ReviewNet(model, self._policy(), self._cache.table,
                                       base.table if isinstance(base, Predictions) else None)
        return None

    def _review_prediction(self, net, key, value_only):
        try:
            return net.prediction(key, chess.Move, value_only)
        except RuntimeError as exc:
            if self.model is self.review_model:
                raise ReviewInferenceError(str(exc)) from exc
            raise

    def _init_native_board(self, rollouts, history):
        # Custom evaluators can depend on the complete python-chess move stack.
        if not hasattr(rollouts, 'set_board') or not self._supports_native_history(history):
            return False
        cursor = history.copy()
        keys = [self._position_key(cursor)]
        while cursor.move_stack:
            cursor.pop()
            keys.append(self._position_key(cursor))
        return rollouts.set_board(keys[::-1], history.halfmove_clock, history.fullmove_number,
                                  history.promoted, self.draw_on_threefold)

    def _resolve_leaf(self, node, sim_board, table_results):
        """Back up exact or cached values immediately, otherwise request inference."""
        key = self._position_key(sim_board)
        if self._terminal(sim_board, key):
            self._backpropagate(node, _terminal_value(sim_board))
            return None

        return self._resolve_nonterminal(node, sim_board, table_results, key)

    def _resolve_nonterminal(self, node, sim_board, table_results, key):
        if self.draw_on_threefold and sim_board is not None and sim_board.occupied.bit_count() <= 7:
            # Keep clock-sensitive outcomes separate from neural predictions.
            tb_key = (key, sim_board.halfmove_clock)
            if tb_key not in table_results:
                table_results[tb_key] = table_value(sim_board)
            exact = table_results[tb_key]
            if exact is not None:
                self.last_table_hits += 1
                self._backpropagate(node, exact)
                return None

        cached = self._cache.get(key)
        if cached is not None:
            self.cache_hits += 1
            probs, val = cached
            self._expand_from_cached(node, probs)
            self._backpropagate(node, val)
            return None

        return key

    def _python_batch(self, root, history, current_batch, forced, coverage, table_results, cancel):
        completed = 0
        pending = []
        positions = {}
        seen = set()
        try:
            for slot in range(current_batch):
                node = root
                sim_board = history.copy()
                if root.is_expanded and root.children:
                    node = forced[slot] if slot < len(forced) else root.best_child(self.last_puct)
                    sim_board.push(node.move)
                    reply = coverage.select(node) if coverage else None
                    if reply is not None:
                        node = reply
                        sim_board.push(node.move)
                while node.is_expanded and (node.has_children if hasattr(node, "has_children") else node.children):
                    node = node.best_child(self.last_puct if node is root else self.c_puct)
                    sim_board.push(node.move)

                key = self._resolve_leaf(node, sim_board, table_results)
                if key is None:
                    completed += 1
                    continue

                # A second visit to the same unexpanded node adds no information.
                # Flush now, then descend through its children on the next pass.
                identity = node if hasattr(node, "arena_size") else id(node)
                if identity in seen:
                    break
                seen.add(identity)
                self.cache_misses += 1
                self._apply_virtual_loss(node)
                pending.append((node, key))
                positions.setdefault(key, sim_board)

            if positions:
                if cancel is not None and cancel.is_set():
                    raise TimeoutError
                self._evaluate_batch([(b, k) for k, b in positions.items()])
        finally:
            for node, _ in pending:
                self._revert_virtual_loss(node)
        for node, key in pending:
            probs, val = self._cache[key]
            self._expand_from_cached(node, probs)
            self._backpropagate(node, val)
            completed += 1
        return completed, bool(positions)

    def _run_simulations(self, root: _Node, board: chess.Board, simulations: int, deadline=None, *, competitive=False, on_batch=None):
        completed = 0
        self.last_coreml_overlaps = 0
        self.last_reused = root.visit_count
        self.last_puct = self.c_puct
        adaptive = competitive and deadline is not None
        self.last_exploration = {}
        cancel = getattr(self, "cancel_event", None)
        self.last_batch_sizes = {}
        self.last_buffered = 0
        tuner = getattr(self.rust, 'InferenceTuner', InferenceTuner) if self.rust_driver else InferenceTuner
        self._tuner = (tuner() if self.dynamic_batches and self.tune_batches and self.shared_queue is None
                       and torch.device(self.device).type in ("mps", "cuda") else None)
        self.last_q_batches = 0
        self.last_locked = False
        # Only reversible history can participate in a future repetition.
        history = board.copy(stack=board.halfmove_clock)
        self.last_native_runner = False
        compatible = ((self.extension is None or type(self.extension) is PolicyExtension)
                      and getattr(self._resolve_nonterminal, '__func__', None) is MCTS._resolve_nonterminal)
        if (self.rust_driver and self.rust_control and self.rust_pipeline and self.rust_rollouts
                and hasattr(self.rust, 'simulate') and type(board) is chess.Board and not board.chess960
                and isinstance(root, (self.rust.Node, self.rust.ArenaNode))
                and compatible and 0 <= simulations <= 2**31 - 1 and self._supports_native_history(history)):
            tables = native_tables(table_value) if self.draw_on_threefold and hasattr(self.rust, 'Syzygy') else None
            policy, coreml = self._direct_inputs()
            count = self.rust.simulate(self, root, history, simulations, competitive, deadline,
                                       time.monotonic, cancel, on_batch, tables, policy, coreml)
            if count is not None:
                return count
        table_results = {}
        factory = getattr(self.rust, "Rollouts", None)
        rollouts = (factory() if self.rust_rollouts and factory is not None
                    and type(board) is chess.Board and not board.chess960 else None)
        self.last_native_board = self._init_native_board(rollouts, history)
        self.last_native_pipeline = (self.last_native_board and self.rust_pipeline
                                     and hasattr(rollouts, 'enable_pipeline')
                                     and compatible)
        if self.last_native_pipeline:
            if self.draw_on_threefold and hasattr(rollouts, 'set_syzygy'):
                tb = native_tables(table_value)
                if tb is not None:
                    rollouts.set_syzygy(tb)
            origins = self.extension.origins if self.extension and not self._native_promotions() else 0
            rollouts.enable_pipeline(origins)
            if hasattr(rollouts, 'direct_batches'):
                policy, coreml = self._direct_inputs()
                if policy is not None:
                    rollouts.direct_batches(policy, self.incremental, self.leaf_pool)
                if coreml is not None and hasattr(rollouts, 'connect_coreml'):
                    rollouts.connect_coreml(coreml)
                    if hasattr(rollouts, 'coreml_chunk'):
                        rollouts.coreml_chunk(self.coreml_chunk)
            if self.compact_policy and self.extension and hasattr(rollouts, "promotion_extension"):
                rollouts.promotion_extension(self.extension.promotions_only)
            if self.tree_workers > 1 and (isinstance(root, self.rust.Node) or hasattr(root, "arena_size")):
                rollouts.parallel(self.tree_workers)
        if hasattr(root, "arena_size") and not self.last_native_pipeline:
            rollouts = None
        self.last_native_control = (self.rust_control and self.last_native_pipeline and hasattr(rollouts, 'run')
                                    and (isinstance(root, self.rust.Node) or hasattr(root, "arena_size"))
                                    and 0 <= simulations <= 2**31 - 1)
        if self.last_native_control:
            completed = rollouts.run(self, root, history, self._position_key(board), simulations,
                                     competitive, deadline, time.monotonic, cancel, on_batch)
            if hasattr(rollouts, 'coreml_overlaps'):
                self.last_coreml_overlaps = rollouts.coreml_overlaps()
            return completed
        plan = BatchPlan(self.batch_size) if self.dynamic_batches else None
        self.last_batch_sizes = plan.sizes if plan else {}
        batch_cost = 0.
        previous_leader = None
        recent_q = deque(maxlen=16)
        stable_batches = 0
        coverage = ReplyCoverage(simulations, board) if competitive and simulations >= 256 else None
        exploration = (RootExploration(root.children, simulations, board)
                       if competitive and len(root.children) >= 2 and simulations > 0 else None)
        run_batch = rollouts.batch if rollouts is not None else MCTS._python_batch
        while completed < simulations:
            if cancel is not None and cancel.is_set():
                raise TimeoutError
            current_batch = min(self.batch_size, simulations - completed)
            uncertain = False
            if deadline is not None:
                started = time.monotonic()
                left = deadline - started
                if left <= 0:
                    break
                if adaptive and not plan and batch_cost and left < batch_cost * 1.25:
                    if left < max(.005, batch_cost * .35):
                        break
                    current_batch = max(1, int(current_batch * left / (batch_cost * 1.25)))
            if adaptive and root.visit_count >= 64 and len(root.children) >= 2:
                if kernels is not None:
                    first, second, rival = root.leaders(self.q_search)
                else:
                    first, second = sorted(root.children, key=lambda n: n.visit_count, reverse=True)[:2]
                    rival = q_challenger(root, first) if self.q_search else None
                # Increase exploration only at a contested root. Keep model calibration below it.
                contested = second.visit_count >= .75 * first.visit_count
                stable_batches = stable_batches + 1 if first.move == previous_leader else 1
                previous_leader = first.move
                disagreement = rival is not None
                uncertain = contested or disagreement or stable_batches < 2
                self.last_q_batches += int(disagreement)
                self.last_puct = self.c_puct * (1.25 if disagreement else 1.15 if contested else 1.)
                if stable_batches == 1 or disagreement or contested:
                    recent_q.clear()
                recent_q.append(first.q_value)
                # Intensive moves keep at least 75% of the requested simulations.
                # Stop only if the vote is irreversible and Q has settled.
                ready = completed >= simulations * .5 and stable_batches >= 3
                if self.full_search:
                    ready = (completed >= max(1024, simulations * .75)
                             and len(recent_q) == recent_q.maxlen
                             and max(recent_q) - min(recent_q) < .015
                             and first.visit_count >= 4 * second.visit_count
                             and not board.is_check() and pressure(board, board.turn) < 3)
                if (ready and (not exploration or exploration.phase >= 1) and not contested and not disagreement
                        and first.visit_count - second.visit_count > simulations - completed):
                    self.last_locked = True
                    break

            if plan:
                seconds = deadline - time.monotonic() if deadline is not None else None
                if seconds is not None and seconds < .005:
                    break
                current_batch = plan.choose(root.visit_count, simulations - completed, uncertain, seconds)
                if not current_batch:
                    break
            if self._tuner is not None:
                current_batch = self._tuner.limit(current_batch)
            forced = exploration.batch(current_batch) if exploration else []
            if coverage:
                coverage.update(root.children, completed)
                coverage.supplement(forced, current_batch)
            visits, evaluated = run_batch(self, root, history, current_batch, forced, coverage,
                                          table_results, cancel)
            completed += visits
            if on_batch is not None:
                on_batch(root)
            if plan:
                elapsed = time.monotonic() - started if deadline is not None and evaluated else None
                plan.observe(current_batch, visits, elapsed)
            elif adaptive and evaluated:
                batch_cost = max(batch_cost * .8, time.monotonic() - started)
        if exploration:
            self.last_exploration = exploration.report()
        if coverage:
            self.last_exploration["replies"] = coverage.report(root.children)
        if hasattr(rollouts, 'coreml_overlaps'):
            self.last_coreml_overlaps = rollouts.coreml_overlaps()
        return completed

    def shortlist(self, board, simulations, count, deadline=None):
        """Rank the root without playing a move or committing to a subtree."""
        root = self._acquire_root(board, add_noise=False)
        self.last_simulations = self._run_simulations(root, board, simulations, deadline)
        if self.rust_driver and self.rust_tree and hasattr(self.rust, 'root_order'):
            return self.rust.root_order(root)[:count]
        ranked = sorted(root.children, key=lambda child: (child.visit_count, child.prior), reverse=True)
        return [child.move for child in ranked[:count]]

    def review_candidates(self, board, candidates, deadline):
        """Keep FP16 leaf predictions local to this review, never in the MPS tree."""
        if self.review_model is not None:
            worker = copy.copy(self)
            worker.device = torch.device('cpu')
            worker.model = self.review_model
            worker.shared_queue = None  # The shared queue belongs to the primary network.
            worker._cache = (self.new_cache() if isinstance(self._cache, Predictions)
                             and worker._native_model(worker.model) is not None else {})
            worker._review_base = self._cache
            self.last_review['backend'] = 'coreml'
            try:
                move = review(worker, board, candidates, deadline, self.last_review)
                self.last_native_review = worker.last_native_review
                self.last_review['new_evals'] = len(worker._cache)
                return move
            except ReviewInferenceError as exc:
                logging.warning("Core ML prediction failed, switching to PyTorch: %s", exc)
                self.review_model = None
                self.last_review = {}
                if time.monotonic() >= deadline:
                    return candidates[0]
        self.last_review['backend'] = str(self.device)
        return review(self, board, candidates, deadline, self.last_review)

    def search(
            self,
            board: chess.Board,
            simulations: int = 200,
            add_noise: bool = False,
            *, deadline: float | None = None, mate_depth=None,
    ) -> chess.Move | None:
        """
        Rulează Batched MCTS cu N simulări și returnează cea mai bună mutare.
        """
        depth = self.mate_depth if mate_depth is None else mate_depth
        self.last_native_runner = self.last_native_control = self.last_native_review = False
        self.last_native_pipeline = self.last_native_board = False
        self.last_native_driver = (self.rust_driver and self.rust_tree and self.rust_control
                                   and hasattr(self.rust, 'search_move') and type(board) is chess.Board
                                   and not board.chess960 and 0 <= simulations <= 2**31 - 1)
        if self.last_native_driver:
            return self.rust.search_move(self, board, sys.modules[__name__], simulations,
                                         add_noise, deadline, depth)
        self.last_table_hits = 0
        self.last_q_batches = 0
        self.last_locked = False
        self.last_exploration = {}
        self.last_reused = 0
        self.last_puct = self.c_puct
        self.last_review = {}
        self.last_mate = None
        self.last_mate_target = depth or 0
        self.last_mate_completed = 0
        proof = {}
        competitive = self.draw_on_threefold and not add_noise
        if competitive:
            exact, self.last_mate = root_solution(board, depth, deadline, getattr(self, 'cancel_event', None),
                                                  stats=proof)
            self.last_mate_target = proof.get('target', self.last_mate_target)
            self.last_mate_completed = proof.get('completed', 0)
            if exact is not None:
                self.last_table_hits = 1
                self.last_simulations = 0
                self.reset_tree()
                return exact
        if depth is not None:
            # Leave most of the clock budget for simulations.
            now = time.monotonic()
            share = .25
            if competitive and deadline is not None:
                depth, share = mate_plan(board, depth, deadline - now)
                self.last_mate_target = depth
            cutoff = None if deadline is None else now + (deadline - now) * share
            if self.full_search and cutoff is not None:
                cutoff = min(cutoff, now + 1.)
            cancel = getattr(self, "cancel_event", None)
            # Reserve part of the proof budget for long checking combinations.
            split = competitive and cutoff is not None and depth >= 9 and board.occupied.bit_count() <= 14
            exact_stop = now + (cutoff - now) * .75 if split else cutoff
            self.last_mate = forced_mate(board, depth, exact_stop, cancel=cancel, stats=proof)
            self.last_mate_completed = proof['completed']
            if split and not self.last_mate and self.last_mate_completed < depth - 1 and time.monotonic() < cutoff:
                self.last_mate = forcing_mate(board, depth if depth % 2 else depth - 1, cutoff, cancel)
            if cancel is not None and cancel.is_set():
                raise TimeoutError
            if self.last_mate:
                self.last_simulations = 0
                self.reset_tree()
                return self.last_mate[0]
        root = self._acquire_root(board, add_noise=add_noise)
        search_deadline = deadline
        review_stop = None
        if deadline is not None and self.draw_on_threefold:
            # Leave room for the last inference batch and repetition check.
            remaining = max(0, deadline - time.monotonic())
            review = not add_noise and remaining >= 1.5 and len(root.children) > 1
            search_deadline, review_stop = timing.mcts_limits(
                board, deadline, remaining, review, self.post_book, self.full_search)
        self.last_simulations = self._run_simulations(
            root, board, simulations, search_deadline, competitive=self.draw_on_threefold and not add_noise)
        # When even one batch would be too late, use the highest legal policy prior.
        if self.last_simulations == 0 and not self.last_reused and root.children:
            best = emergency_move(board, "no_simulations", deadline,
                                  policy={c.move: c.prior for c in root.children})
        else:
            best = root.best_move_by_visits()
            if self.last_exploration and root.children:
                # Quotas can produce tied visits when the clock interrupts a round.
                best = max(root.children, key=lambda c: (c.visit_count, c.q_value, c.prior)).move
        if best is None or not board.is_legal(best):
            policy, _ = self._cache.get(self._position_key(board), ({}, 0.))
            best = emergency_move(board, "no_mcts_choice", deadline,
                                  children=root.children, policy=policy)
            if best is None:
                return None

        if self.draw_on_threefold and not add_noise:
            vote = best
            prior = max(root.children, key=lambda c: c.prior).move if root.children else best

            def ranked_moves():
                ordered = sorted(root.children, key=lambda c: (c.visit_count, c.prior), reverse=True)
                return (child.move for child in ordered)
            # Reuse cached neural values in the root perspective. Missing
            # evaluations are neutral and cannot justify a replacement.
            def static_value(position):
                entry = self._cache.get(self._position_key(position))
                if entry is None:
                    return 0.
                return entry[1] if position.turn == board.turn else -entry[1]

            if review_stop and self.last_simulations >= 32 and time.monotonic() < review_stop:
                ranked = list(dict.fromkeys([best, *ranked_moves()]))
                candidates = ranked[:5]
                # Budget for complete comparisons, scaling down on slow hardware.
                review_seconds = review_stop - time.monotonic()
                if self.full_search and self.last_locked:
                    review_seconds = min(review_seconds, review_stop - search_deadline)
                self.last_review["review_cap"] = max(8, min(18, int(review_seconds * 14)))
                try:
                    candidates = tactical_pool(board.copy(stack=False), ranked,
                                               min(review_stop, time.monotonic() + .01), self.last_review,
                                               clock_ms=self.clock_ms, post_book=self.post_book)
                except TimeoutError:
                    pass
                if self.q_search and root.visit_count >= 64:
                    leader = max(root.children, key=lambda child: child.visit_count)
                    alternative = q_challenger(root, leader)
                    if alternative is not None:
                        self.last_review['q_candidate'] = alternative.move.uci()
                        if alternative.move not in candidates:
                            candidates.append(alternative.move)
                if prior not in candidates:
                    candidates.append(prior)
                self.last_review["worst"] = worst_replies(root.children, candidates)
                self.last_review["root"] = {
                    c.move.uci(): (c.visit_count, round(c.q_value, 3))
                    for c in root.children if c.move in candidates}
                if self.full_search and self.last_locked:
                    # Preserve the original review allowance even on early exit.
                    review_stop = min(review_stop, time.monotonic() + (review_stop - search_deadline))
                if vote != prior:
                    review_stop -= min(.055, max(0., review_stop - time.monotonic()) * .1)
                best = self.review_candidates(board, candidates, review_stop)
            reviewed = best
            # Material guards must not undo an exhaustively verified mating sacrifice.
            if self.last_review.get("reason") != "forced_mate":
                if static_value(board) >= .35:
                    best = verify_finish(board, best, ranked_moves, static_value, deadline, {},
                                         getattr(self, "cancel_event", None))
                finish = best
                best = tactical_choice(board, best, ranked_moves, deadline,
                                      rejected={c.move for c in root.children if c.visit_count and c.q_value < 0})

                tactical = best
                if deadline is not None and pressure(board, board.turn) >= 3:
                    best = guard_checking_line(board, best, ranked_moves, deadline,
                                               getattr(self, "cancel_event", None))

                best = resolve_conflict(self, board, root, vote, prior, reviewed, finish, tactical, best, deadline)
            if self.last_exploration:
                self.last_review["exploration"] = self.last_exploration
            if self.last_review:
                self.last_review["final"] = best.uci()
                if best != reviewed:
                    self.last_review["reason"] = "safety"
                else:
                    self.last_review.setdefault("reason", "visits")

        # Pregătește automat sub-arborele pentru mutarea jucată
        if self.reuse_tree and not self.retain_root:
            self.advance(best)
            if self.draw_on_threefold and not add_noise:
                self._expected = board.copy()
                self._expected.push(best)

        return best

    def get_policy_and_value(self, board: chess.Board, simulations: int = 200):
        """
        Rulează Batched MCTS (cu explorare) și returnează distribuția de vizite + valoare.
        """
        root = self._acquire_root(board, add_noise=True)
        self._run_simulations(root, board, simulations)

        if self.rust_driver and self.rust_tree and hasattr(self.rust, 'visit_policy'):
            return self.rust.visit_policy(root)
        move_visits = {child.move: child.visit_count for child in root.children}
        root_value = -root.q_value
        return move_visits, root_value
