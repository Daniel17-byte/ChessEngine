# cython: language_level=3
"""Native search kernels for standard chess."""
from libc.math cimport sqrt, exp, isfinite, INFINITY, ceil
from libc.stdint cimport uint64_t
import chess
import numpy as np


cdef class Node:
    cdef public Node parent
    cdef public object move
    cdef public list children
    cdef public long visit_count, virtual_loss
    cdef public double total_value, prior
    cdef public bint is_expanded

    def __init__(self, Node parent=None, move=None, double prior=0.0):
        self.parent = parent
        self.move = move
        self.children = []
        self.prior = prior

    @property
    def q_value(self):
        cdef long n = self.visit_count + self.virtual_loss
        return (self.total_value - self.virtual_loss) / n if n else 0.0

    cdef inline double score(self, double c, double scale) noexcept:
        cdef long n = self.visit_count + self.virtual_loss
        cdef double q = (self.total_value - self.virtual_loss) / n if n else 0.
        return q + c * self.prior * scale / (1 + n)

    def ucb_score(self, double c_puct=1.5):
        if self.parent is None:
            return 0.
        return self.score(c_puct, sqrt(max(1, self.parent.visit_count + self.parent.virtual_loss)))

    cpdef Node best_child(self, double c_puct=1.5):
        cdef double scale = sqrt(max(1, self.visit_count + self.virtual_loss))
        cdef double value, best_value = 0.
        cdef Node child, best = None
        for child in self.children:
            value = child.score(c_puct, scale)
            if best is None or value > best_value:
                best = child
                best_value = value
        if best is None:
            raise ValueError("No children")
        return best

    def leaders(self, bint check_q=True):
        """Stable visit ranking and independently supported Q alternative."""
        cdef Node child, first=None, second=None, rival=None
        cdef long minimum = max(8, <long>ceil(self.visit_count * .025))
        cdef double threshold, q, highest
        for child in self.children:
            if first is None or child.visit_count > first.visit_count:
                second = first
                first = child
            elif second is None or child.visit_count > second.visit_count:
                second = child
        if check_q and first is not None:
            threshold = first.q_value + .01
            highest = threshold
            for child in self.children:
                if child is first or child.visit_count < minimum:
                    continue
                q = child.q_value
                if q > highest:
                    highest = q
                    rival = child
        return first, second, rival

    def best_move_by_visits(self):
        cdef Node child, best = None
        for child in self.children:
            if best is None or child.visit_count > best.visit_count:
                best = child
        return None if best is None else best.move

    def expand(self, dict priors):
        for move, prior in priors.items():
            self.children.append(Node(self, move, prior))
        self.is_expanded = True

    def adjust_loss(self, int delta):
        cdef Node node = self
        while node is not None:
            node.virtual_loss = max(0, node.virtual_loss + delta)
            node = node.parent

    def backup(self, double value):
        cdef Node node = self
        while node is not None:
            node.visit_count += 1
            node.total_value -= value
            value = -value
            node = node.parent


cdef class MoveIndex:
    """Map (promotion, origin, destination) to policy index without UCI strings."""
    cdef int table[7][64][64]

    def __init__(self, mapping):
        cdef int p, i, j
        for p in range(7):
            for i in range(64):
                for j in range(64):
                    self.table[p][i][j] = -1
        for uci, idx in mapping.items():
            try:
                move = chess.Move.from_uci(uci)
            except ValueError:
                continue
            if move and not move.drop:
                self.table[move.promotion or 0][move.from_square][move.to_square] = idx

    cdef inline int lookup(self, move) except -2:
        cdef unsigned int p = move.promotion or 0
        cdef unsigned int i = move.from_square, j = move.to_square
        if i >= 64 or j >= 64 or p >= 7 or move.drop:
            return -1
        return self.table[p][i][j]

    def indices(self, moves, int size):
        cdef int idx
        result = []
        for move in moves:
            idx = self.lookup(move)
            if 0 <= idx < size:
                result.append((move, idx))
        return result

    def gather(self, moves, const float[:] row):
        cdef int idx
        cdef Py_ssize_t i
        data = np.full(len(moves), -np.inf, dtype=np.float32)
        cdef float[:] out = data
        for i in range(len(moves)):
            idx = self.lookup(moves[i])
            if 0 <= idx < row.shape[0]:
                out[i] = row[idx]
        return data

    def probabilities(self, list moves, const float[:] row):
        """Legal softmax without per-position tensors or small Torch launches."""
        cdef Py_ssize_t n = len(moves), i
        cdef int idx
        cdef double values[256]
        cdef double peak = -INFINITY, total = 0., v
        if n == 0:
            return {}
        if n > 256:
            raise ValueError("Too many legal moves for standard chess")
        for i in range(n):
            idx = self.lookup(moves[i])
            v = row[idx] if 0 <= idx < row.shape[0] else -INFINITY
            values[i] = v if isfinite(v) else -INFINITY
            peak = max(peak, values[i])
        if not isfinite(peak):
            return dict.fromkeys(moves, 1. / n)
        for i in range(n):
            values[i] = exp(values[i] - peak)
            total += values[i]
        return {moves[i]: <float>(values[i] / total) for i in range(n)}

    def mask(self, boards, int size):
        data = np.zeros((len(boards), size), dtype=np.uint8)
        cdef unsigned char[:, ::1] out = data
        cdef Py_ssize_t i
        cdef int idx
        for i in range(len(boards)):
            for move in boards[i].legal_moves:
                idx = self.lookup(move)
                if 0 <= idx < size:
                    out[i, idx] = 1
        return data.view(np.bool_)


def mate_in_one(board, int king):
    """Filter impossible checks before push. Never skip special or discovered checks."""
    cdef uint64_t rook = chess.BB_RANK_ATTACKS[king][0] | chess.BB_FILE_ATTACKS[king][0]
    cdef uint64_t bishop = chess.BB_DIAG_ATTACKS[king][0]
    cdef uint64_t knight = chess.BB_KNIGHT_ATTACKS[king]
    cdef uint64_t pawn = chess.BB_PAWN_ATTACKS[not board.turn][king]
    cdef uint64_t pawns = board.pawns, knights = board.knights
    cdef uint64_t diagonal = board.bishops | board.queens
    cdef uint64_t straight = board.rooks | board.queens
    cdef uint64_t kings = board.kings
    # A discovered check requires an aligned friendly slider behind the blocker.
    cdef uint64_t us = board.occupied_co[board.turn]
    cdef uint64_t rays = 0
    cdef uint64_t occupied = board.occupied
    cdef uint64_t sliders = ((straight & rook) | (diagonal & bishop)) & us
    cdef uint64_t blockers
    cdef int square
    for square in chess.scan_forward(sliders):
        blockers = occupied & <uint64_t>chess.between(king, square)
        if blockers and not (blockers & (blockers - 1)):
            rays |= blockers & us
    # A normal king move cannot give direct check. Castling can.
    if board.castling_rights & us:
        rays |= kings
    cdef uint64_t src, dst
    cdef int origin, target
    cdef bint mate
    cdef uint64_t sources = us & (rays | pawns | knights | straight | diagonal)
    if not sources:
        return None
    for move in board.generate_legal_moves(sources):
        origin = move.from_square
        target = move.to_square
        src = (<uint64_t>1) << origin
        dst = (<uint64_t>1) << target
        if not (src & rays or move.promotion or target == board.ep_square
                or (src & pawns and dst & pawn) or (src & knights and dst & knight)
                or (src & diagonal and dst & bishop) or (src & straight and dst & rook)):
            continue
        board.push(move)
        mate = board.is_checkmate()
        board.pop()
        if mate:
            return move
    return None

cdef inline uint64_t pawn_mask(uint64_t pawns, bint white) noexcept:
    cdef uint64_t left = pawns & <uint64_t>0xfefefefefefefefe
    cdef uint64_t right = pawns & <uint64_t>0x7f7f7f7f7f7f7f7f
    if white:
        return (left << 7) | (right << 9)
    return (left >> 9) | (right >> 7)


def pawn_targets(board):
    cdef bint side = board.turn
    cdef uint64_t enemies = board.occupied_co[not side]
    cdef uint64_t own = board.occupied_co[side]
    cdef uint64_t pawns = board.pawns, kings = board.kings
    return own & ~(pawns | kings) & pawn_mask(enemies & pawns, not side)


def push_squares(board):
    cdef bint side = board.turn
    cdef uint64_t enemies = board.occupied_co[not side]
    cdef uint64_t pawns = board.pawns, kings = board.kings, occupied = board.occupied
    return pawn_mask(enemies & ~(pawns | kings), not side) & ~occupied


def king_pressure(board, bint color):
    king = board.king(color)
    if king is None:
        return 0
    cdef uint64_t ring = chess.BB_KING_ATTACKS[king] | chess.BB_SQUARES[king]
    cdef uint64_t attackers = 0, mask, pawns = board.pawns, kings = board.kings
    cdef int hits = 0, square
    while ring:
        square = (ring & -ring).bit_length() - 1
        mask = board.attackers_mask(not color, square)
        hits += mask != 0
        attackers |= mask
        ring &= ring - 1
    attackers &= ~(pawns | kings)
    while attackers:
        hits += 1
        attackers &= attackers - 1
    return hits
