"""Per-root alpha-beta. Evaluators return scores from the root player's perspective."""
import time
import math
import os
from collections import Counter
import chess
from search.tactical_kernels import ordered, reversible_keys, remaining
from search.native_search import rust
from search.endgames import native_tables


def native_enabled():
    return os.getenv("CHESS_RUST_ALPHA", "1") != "0" and hasattr(rust, "alpha_beta")


class _Cache(dict):
    """Portable entries and root diagnostics share invalidation with Rust."""

    def __init__(self, invalidate):
        super().__init__()
        self.invalidate = invalidate

    def clear(self):
        self.invalidate()
        super().clear()


class Search:
    def __init__(self, board, candidates, evaluate, deadline=None, mate=10.0):
        self.board = board
        self.native = native_enabled() and type(board) is chess.Board and not board.chess960
        self.last_native = False
        self.root = board.ply()
        self.candidates = candidates
        self.evaluate = evaluate
        self.deadline = deadline
        self.cancel_event = None
        self.mate = mate
        self.null_move = os.getenv("CHESS_NULL_MOVE", "1") != "0"
        self.pvs = os.getenv("CHESS_PVS", "1") != "0"
        self.lmr = os.getenv("CHESS_LMR", "1") != "0"
        self.extend_checks = os.getenv("CHESS_CHECK_EXTENSIONS", "1") != "0"
        self.tactical = os.getenv("CHESS_TACTICAL", "1") != "0"
        self.static = None
        self.table_probe = None
        self._native_table = rust.AlphaTable() if hasattr(rust, 'AlphaTable') else None
        self.table = _Cache(self._native_table.clear_values) if self._native_table else {}
        self.order_cache = _Cache(self._native_table.clear_orders) if self._native_table else {}
        self.killers = {}
        self.history = Counter()
        self.stats = Counter()
        self.root_scores = {}

    def key(self, ply):
        b = self.board
        # The root is fixed. Keep the reversible path because scores include repetition.
        reversible = min(ply, b.halfmove_clock)
        path = tuple(b.move_stack[-reversible:]) if reversible else ()
        return b._transposition_key(), b.ep_square, b.halfmove_clock, path, ply

    def store(self, key, entry):
        if len(self.table) >= 32768:
            self.table.clear()
        self.table[key] = entry

    def null_safe(self, depth, ply, bound):
        b = self.board
        if not self.null_move or not ply or depth < 4 or abs(bound) >= self.mate * .8:
            return False
        if b.is_check() or b.halfmove_clock + depth >= 95 or b.has_legal_en_passant():
            return False
        # Avoid pawn endings, sparse material and positions close to a claim.
        own = b.occupied_co[b.turn]
        pieces = own & ~(b.kings | b.pawns)
        return (b.occupied.bit_count() >= 12 and pieces.bit_count() >= 2
                and bool(pieces & (b.rooks | b.queens)) and not b.is_repetition(2))

    def _ordered_candidates(self, ply):
        return tuple(ordered(self.board, self.candidates(self.board, ply), self.deadline))

    def _cutoff(self, ply, move, killers, depth):
        self.killers[ply] = (move, *(m for m in killers if m != move))[:2]
        self.history[self.board.turn, move] += depth * depth

    def _rank(self, candidates, ply, preferred):
        b = self.board
        moves = list(candidates)
        killers = self.killers.get(ply, ())
        # Preserve SEE and neural order among equally ranked moves.
        def priority(m):
            if m == preferred:
                return 3, 0
            if m in killers:
                return 2, -killers.index(m)
            return 1, self.history[b.turn, m]
        if preferred or killers or self.history:
            moves.sort(key=priority, reverse=True)
        return moves, killers

    def run(self, depth, alpha=float('-inf'), beta=float('inf'), *,
            pv=True, probe=False, extended=False):
        self.last_native = False
        b = self.board
        ply = b.ply() - self.root
        if self.native and 0 <= depth <= 48 and ply >= 0 and 0 <= b.halfmove_clock <= 150:
            # A null move can repeat after two plies. Include the complete
            # reversible prefix even when starting on a child during review.
            self._syzygy = (native_tables(self.table_probe)
                             if self.table_probe is not None and b.occupied.bit_count() <= 8 + depth else None)
            keys = reversible_keys(b)
            result = rust.alpha_beta(self, keys, b.halfmove_clock, ply, depth, alpha, beta,
                                     (pv, probe, extended), chess.Move.null(), remaining(self.deadline))
            if result is not None:
                self.last_native = True
                return result
        return self._run_python(depth, alpha, beta, pv=pv, probe=probe, extended=extended)

    def _run_python(self, depth, alpha=float('-inf'), beta=float('inf'), *,
            pv=True, probe=False, extended=False):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise TimeoutError
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError
        self.stats['nodes'] += 1
        b = self.board
        ply = b.ply() - self.root
        maximizing = ply % 2 == 0
        if b.is_checkmate():
            return (self.mate + depth) * (-1 if maximizing else 1), None
        if b.is_insufficient_material() or b.is_fifty_moves() or b.is_repetition(3) or b.is_stalemate():
            return 0., None
        if ply and self.table_probe and b.occupied.bit_count() <= 7:
            exact = self.table_probe(b)
            if exact is not None:
                self.stats['table_hits'] += 1
                return exact * (2. if maximizing else -2.), None
        # Extend only forced checks at the horizon, once per real line.
        if (depth == 0 and not extended and not probe and self.extend_checks
                and b.is_check() and b.legal_moves.count() <= 2):
            depth = 1
            extended = True
            self.stats["check_extensions"] += 1
        key = self.key(ply)
        if probe or extended:
            key += (probe, extended)
        original = alpha, beta
        entry = self.table.get(key)
        if entry and entry[0] == depth:
            _, score, bound, move = entry
            self.stats['hits'] += 1
            if bound == 'exact':
                return score, move
            if bound == 'lower':
                alpha = max(alpha, score)
            else:
                beta = min(beta, score)
            if alpha >= beta:
                return score, move
        if not depth:
            score = self.evaluate(b)
            self.store(key, (0, score, 'exact', None))
            return score, None

        bound = beta if maximizing else alpha
        if not pv and not probe and self.null_safe(depth, ply, bound):
            estimate = self.static(b) if self.static else None
            if estimate is None or (estimate >= beta + .1 if maximizing else estimate <= alpha - .1):
                self.stats['null_probes'] += 1
                b.push(chess.Move.null())
                try:
                    score, _ = self._run_python(max(0, depth - 3 - depth // 6), alpha, beta,
                                        pv=False, probe=True, extended=extended)
                finally:
                    b.pop()
                passed = score >= beta if maximizing else score <= alpha
                if passed and abs(score) < self.mate * .8:
                    # Require a legal continuation to confirm the speculative bound.
                    verified, move = self._run_python(depth - 1, alpha, beta, pv=False,
                                              probe=True, extended=extended)
                    if move and (verified >= beta if maximizing else verified <= alpha):
                        self.stats['null_cutoffs'] += 1
                        self.store(key, (depth, bound, 'lower' if maximizing else 'upper', move))
                        return bound, move
                    self.stats['null_rejected'] += 1

        # Ordering and policy shortlist are independent of depth and window.
        order_key = key[:5]
        if order_key in self.order_cache:
            moves = self.order_cache[order_key]
            self.stats["order_hits"] += 1
        else:
            moves = self._ordered_candidates(ply)
            if len(self.order_cache) >= 8192:
                self.order_cache.clear()
            self.order_cache[order_key] = moves
        preferred = entry[3] if entry else None
        moves, killers = self._rank(moves, ply, preferred)
        best = None
        value = float('-inf') if maximizing else float('inf')
        for index, move in enumerate(moves):
            scout = self.pvs and pv and index > 0 and depth >= 4
            lo, hi = alpha, beta
            if scout:
                if maximizing:
                    hi = min(beta, math.nextafter(alpha, math.inf))
                else:
                    lo = max(alpha, math.nextafter(beta, -math.inf))
                self.stats["scouts"] += 1
            reduce = (self.lmr and not probe and ply and depth >= 3 and index >= 2
                      and not b.is_check() and move not in killers and move != preferred
                      and not b.is_capture(move) and not move.promotion and not b.is_castling(move)
                      and b.piece_type_at(move.from_square) != chess.PAWN
                      and not (self.tactical and b.kings & chess.BB_SQUARES[move.from_square]))
            b.push(move)
            try:
                reduce = reduce and not b.is_check()
                if reduce:
                    self.stats["reductions"] += 1
                    score, _ = self._run_python(depth-2, lo, hi, pv=False, probe=True, extended=extended)
                if not reduce or (score > alpha if maximizing else score < beta):
                    if reduce:
                        self.stats["lmr_research"] += 1
                    score, _ = self._run_python(depth-1, lo, hi, pv=pv and not scout,
                                        probe=probe, extended=extended)
                    if scout and alpha < score < beta:
                        self.stats["pvs_research"] += 1
                        score, _ = self._run_python(depth-1, alpha, beta, pv=True,
                                            probe=probe, extended=extended)
            finally:
                b.pop()
            if ply == 0:
                # Scout failures are upper bounds, sufficient to rule out distant rivals.
                self.root_scores[move] = score
            if best is None or (score > value if maximizing else score < value):
                value, best = score, move
            if maximizing:
                alpha = max(alpha, value)
            else:
                beta = min(beta, value)
            if beta <= alpha:
                self.stats['cutoffs'] += 1
                if not probe and not move.promotion and not b.is_capture(move):
                    self._cutoff(ply, move, killers, depth)
                break
        if best is None:
            return self.evaluate(b), None
        bound = 'upper' if value <= original[0] else 'lower' if value >= original[1] else 'exact'
        self.store(key, (depth, value, bound, best))
        return value, best

    def iteration(self, depth, previous):
        self.root_scores.clear()
        if previous is not None and depth >= 4 and abs(previous) <= 1:
            low, high = previous - .22, previous + .22
            score, move = self.run(depth, low, high)
            if low < score < high:
                return score, move
            self.stats['retries'] += 1
        return self.run(depth)
