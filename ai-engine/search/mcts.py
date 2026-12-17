"""
============================================================================
  DaniBot Batched MCTS — Monte Carlo Tree Search (Apple Silicon MPS Optimized)
============================================================================
"""

import math
import time
import random
import numpy as np
import torch
import chess
import logging
from search.mate_search import forced_mate
from search.repetition import tactical_choice
from search.endgames import root_solution
from search.native_search import search as native

try:
    from training.common.encoding import HAS_CYTHON_BATCH, cy_encode_board_batch
except ImportError:
    HAS_CYTHON_BATCH = False
    cy_encode_board_batch = None


def _add_dirichlet_noise(priors: dict, alpha=0.3, epsilon=0.25):
    """Adaugă noise Dirichlet la root node (AlphaZero-style)."""
    if not priors:
        return priors
    moves = list(priors.keys())
    noise = np.random.dirichlet([alpha] * len(moves))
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
        self.model = model
        self.device = device
        self.move_to_idx = move_to_idx
        self.move_index = native.MoveIndex(move_to_idx) if native else None
        self.idx_to_move = idx_to_move
        self.encode_fn = encode_fn
        self.c_puct = c_puct
        self.batch_size = batch_size
        self.mate_depth = mate_depth
        self.last_simulations = 0
        self.draw_on_threefold = False

        self._cache = {}
        self._cache_size = cache_size
        self.cache_hits = 0
        self.cache_misses = 0

        self.reuse_tree = reuse_tree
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

    def clear_cache(self):
        self._cache.clear()
        self.cache_hits = 0
        self.cache_misses = 0

    def reset_tree(self):
        self._root = None
        self._root_key = None
        self._expected = None

    def advance(self, move):
        if not self.reuse_tree or self._root is None:
            return
        for child in self._root.children:
            if child.move == move:
                child.parent = None
                self._root = child
                self._root_key = None
                return
        self.reset_tree()

    def _apply_virtual_loss(self, node: _Node):
        if native:
            return node.adjust_loss(1)
        curr = node
        while curr is not None:
            curr.virtual_loss += 1
            curr = curr.parent

    def _revert_virtual_loss(self, node: _Node):
        if native:
            return node.adjust_loss(-1)
        curr = node
        while curr is not None:
            curr.virtual_loss = max(0, curr.virtual_loss - 1)
            curr = curr.parent

    def _evaluate_batch(self, items: list[tuple[chess.Board, tuple]]):
        """
        Evaluează o listă de poziții necunoscute într-un singur forward pass pe GPU/CPU.
        items: listă de (board, position_key)
        """
        if not items:
            return

        boards = [b for b, _ in items]
        if HAS_CYTHON_BATCH and cy_encode_board_batch is not None:
            arr = cy_encode_board_batch(boards)
        else:
            arr = np.stack([self.encode_fn(b) for b in boards], axis=0)

        inp = torch.from_numpy(arr).to(self.device, non_blocking=(self.device.type == "cuda"))

        with torch.inference_mode():
            output = self.model(inp)
            if isinstance(output, tuple):
                policy_logits, value_tensor = output
                values = value_tensor.squeeze(-1).cpu().tolist()
            else:
                policy_logits = output
                values = [0.0] * len(boards)

        logits_cpu = policy_logits.cpu()
        n_classes = logits_cpu.shape[1]
        rows = logits_cpu.float().numpy() if self.move_index is not None else None

        for i, (board, key) in enumerate(items):
            val = float(values[i])
            legal_moves = list(board.legal_moves)
            if not legal_moves:
                self._store(key, ({}, val))
                continue

            if rows is not None:
                legal_logits = torch.from_numpy(self.move_index.gather(legal_moves, rows[i]))
            else:
                row_logits = logits_cpu[i]
                indices = [self.move_to_idx.get(m.uci(), -1) for m in legal_moves]
                legal_logits = torch.tensor(
                    [row_logits[idx].item() if 0 <= idx < n_classes else float("-inf") for idx in indices],
                    dtype=torch.float32,
                )
            if not torch.isfinite(legal_logits).any():
                probs = [1.0 / len(legal_moves)] * len(legal_moves)
            else:
                probs = torch.softmax(legal_logits, dim=0).tolist()

            self._store(key, (dict(zip(legal_moves, probs)), val))

    def _expand_from_cached(self, node: _Node, move_probs: dict, add_noise: bool = False):
        if node.is_expanded:
            return
        if add_noise:
            move_probs = _add_dirichlet_noise(move_probs)
        if native:
            return node.expand(move_probs)
        for move, prior in move_probs.items():
            node.children.append(_Node(parent=node, move=move, prior=prior))
        node.is_expanded = True

    def _store(self, key, result):
        if len(self._cache) >= self._cache_size:
            # Ștergem primele 25% intrări vechi în loc să golim tot cache-ul
            keys_to_drop = list(self._cache.keys())[: self._cache_size // 4]
            for k in keys_to_drop:
                del self._cache[k]
        self._cache[key] = result

    def _backpropagate(self, node: _Node, value: float):
        if native:
            return node.backup(value)
        current = node
        sign = -1.0
        while current is not None:
            current.visit_count += 1
            current.total_value += sign * value
            current = current.parent
            sign = -sign

    def _acquire_root(self, board: chess.Board, add_noise: bool = False) -> _Node:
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
                    self._evaluate_batch([(board, key)])
                    probs, _ = self._cache[key]
                    self._expand_from_cached(root, probs, add_noise=add_noise)
                elif add_noise:
                    priors = {c.move: c.prior for c in root.children}
                    noisy = _add_dirichlet_noise(priors)
                    for c in root.children:
                        c.prior = noisy.get(c.move, c.prior)
                return root
            self.reset_tree()

        root = _Node()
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

    def _run_simulations(self, root: _Node, board: chess.Board, simulations: int, deadline=None):
        completed = 0
        while completed < simulations:
            if getattr(self, "cancel_event", None) is not None and self.cancel_event.is_set():
                raise TimeoutError
            if deadline is not None and time.monotonic() >= deadline:
                break
            current_batch = min(self.batch_size, simulations - completed)
            pending_leaves = []       # (node, key)
            to_evaluate_map = {}      # key -> sim_board (evită duplicate în același batch)

            for _ in range(current_batch):
                node = root
                sim_board = board.copy()

                # 1. SELECT cu UCB
                while node.is_expanded and node.children:
                    node = node.best_child(self.c_puct)
                    sim_board.push(node.move)

                # 2. Verificăm dacă e poziție terminală
                if sim_board.is_game_over() or (self.draw_on_threefold and sim_board.is_repetition(3)):
                    val = _terminal_value(sim_board)
                    self._backpropagate(node, val)
                    completed += 1
                    continue

                key = self._position_key(sim_board)
                cached = self._cache.get(key)
                if cached is not None:
                    self.cache_hits += 1
                    probs, val = cached
                    self._expand_from_cached(node, probs, add_noise=False)
                    self._backpropagate(node, val)
                    completed += 1
                    continue

                # Nod necunoscut: aplicăm Virtual Loss și îl adăugăm în lotul de evaluare
                self.cache_misses += 1
                self._apply_virtual_loss(node)
                pending_leaves.append((node, key))
                if key not in to_evaluate_map:
                    to_evaluate_map[key] = sim_board

            # Evaluăm toate frunzele noi dintr-un singur apel GPU/CPU
            if to_evaluate_map:
                self._evaluate_batch([(b, k) for k, b in to_evaluate_map.items()])

            # Expandăm și facem backpropagate pentru frunzele din batch
            for node, key in pending_leaves:
                self._revert_virtual_loss(node)
                probs, val = self._cache[key]
                self._expand_from_cached(node, probs, add_noise=False)
                self._backpropagate(node, val)
                completed += 1

        return completed

    def shortlist(self, board, simulations, count, deadline=None):
        """Rank the root without playing a move or committing to a subtree."""
        root = self._acquire_root(board, add_noise=False)
        self.last_simulations = self._run_simulations(root, board, simulations, deadline)
        ranked = sorted(root.children, key=lambda child: (child.visit_count, child.prior), reverse=True)
        return [child.move for child in ranked[:count]]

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
        self.last_mate = None
        if self.draw_on_threefold and not add_noise:
            exact, self.last_mate = root_solution(board, depth, deadline, getattr(self, 'cancel_event', None))
            if exact is not None:
                self.last_simulations = 0
                self.reset_tree()
                return exact
        if depth is not None:
            # Leave most of the clock budget for simulations.
            now = time.monotonic()
            cutoff = None if deadline is None else now + (deadline - now) * 0.25
            cancel = getattr(self, "cancel_event", None)
            self.last_mate = forced_mate(board, depth, cutoff, **({"cancel": cancel} if cancel else {}))
            if cancel is not None and cancel.is_set():
                raise TimeoutError
            if self.last_mate:
                self.last_simulations = 0
                self.reset_tree()
                return self.last_mate[0]
        root = self._acquire_root(board, add_noise=add_noise)
        search_deadline = deadline
        if deadline is not None and self.draw_on_threefold:
            # Leave room for the last inference batch and repetition check.
            search_deadline -= min(.1, max(0, deadline - time.monotonic()) * .1)
        self.last_simulations = self._run_simulations(root, board, simulations, search_deadline)
        # When even one batch would be too late, use the highest legal policy prior.
        if self.last_simulations == 0 and root.children:
            logging.getLogger(__name__).info("Policy fallback: no completed MCTS simulation")
            best = max(root.children, key=lambda child: child.prior).move
        else:
            best = root.best_move_by_visits()
        if best is None:
            legal = list(board.legal_moves)
            if not legal:
                return None
            best = random.choice(legal)

        if self.draw_on_threefold and not add_noise:
            def ranked_moves():
                ordered = sorted(root.children, key=lambda c: (c.visit_count, c.prior), reverse=True)
                return (child.move for child in ordered)
            best = tactical_choice(board, best, ranked_moves, deadline,
                                  rejected={c.move for c in root.children if c.visit_count and c.q_value < 0})

        # Pregătește automat sub-arborele pentru mutarea jucată
        if self.reuse_tree:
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

        move_visits = {child.move: child.visit_count for child in root.children}
        root_value = -root.q_value
        return move_visits, root_value
