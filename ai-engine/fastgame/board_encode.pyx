# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
"""
High-speed board encoding: 18-plane float32 tensor from python-chess Board.
Piece planes use the board bitboards directly.
"""
import chess
import numpy as np
cimport numpy as cnp
from libc.string cimport memset

cnp.import_array()

# ── C-level bitboard → plane fill ────────────────────────────────────────────

cdef extern from *:
    """
    static inline int bit_index(unsigned long long bb) {
    #if defined(__GNUC__) || defined(__clang__)
        return __builtin_ctzll(bb);
    #else
        int i = 0;
        while (!(bb & 1)) { ++i; bb >>= 1; }
        return i;
    #endif
    }
    """
    int bit_index(unsigned long long bb) noexcept nogil


cdef inline void _pieces(board, float *data) except *:
    cdef unsigned long long white = board.occupied_co[1]
    cdef unsigned long long black = board.occupied_co[0]
    cdef unsigned long long masks[6]
    cdef unsigned long long bb
    cdef int plane
    masks[0] = board.pawns
    masks[1] = board.knights
    masks[2] = board.bishops
    masks[3] = board.rooks
    masks[4] = board.queens
    masks[5] = board.kings
    for plane in range(12):
        bb = masks[plane % 6] & (white if plane < 6 else black)
        while bb:
            data[plane * 64 + bit_index(bb)] = 1.0
            bb &= bb - 1


cdef inline void _fill_plane_one(float *plane) noexcept nogil:
    """Fill entire 64-float plane with 1.0."""
    cdef int i
    for i in range(64):
        plane[i] = 1.0


# ── Public API ────────────────────────────────────────────────────────────────

def encode_board_array(board):
    """Return an [18, 8, 8] float32 numpy array for the given python-chess Board.

    ~3-5x faster than the pure-Python version because all
    inner loops are compiled to C.
    """
    cdef cnp.ndarray[float, ndim=1] flat = np.zeros(18 * 64, dtype=np.float32)
    cdef float *data = <float *>flat.data

    _pieces(board, data)

    # ── Metadata planes ──────────────────────────────────────────────────
    if board.turn == chess.WHITE:
        with nogil:
            _fill_plane_one(data + 12 * 64)

    if board.has_kingside_castling_rights(chess.WHITE):
        with nogil:
            _fill_plane_one(data + 13 * 64)
    if board.has_queenside_castling_rights(chess.WHITE):
        with nogil:
            _fill_plane_one(data + 14 * 64)
    if board.has_kingside_castling_rights(chess.BLACK):
        with nogil:
            _fill_plane_one(data + 15 * 64)
    if board.has_queenside_castling_rights(chess.BLACK):
        with nogil:
            _fill_plane_one(data + 16 * 64)

    cdef int ep_sq
    if board.ep_square is not None:
        ep_sq = board.ep_square
        data[17 * 64 + ep_sq] = 1.0

    return flat.reshape((18, 8, 8))


def encode_board_batch(boards):
    """Encode a list of boards into a single [N, 18, 8, 8] float32 numpy array.

    More efficient than calling encode_board_array() in a loop because we
    allocate one contiguous buffer.
    """
    cdef int n = len(boards)
    if n == 0:
        return np.zeros((0, 18, 8, 8), dtype=np.float32)
    cdef cnp.ndarray[float, ndim=1] flat = np.zeros(n * 18 * 64, dtype=np.float32)
    cdef float *data = <float *>flat.data
    cdef int i, ep_sq
    cdef float *board_data

    for i in range(n):
        board = boards[i]
        board_data = data + i * 18 * 64

        _pieces(board, board_data)

        if board.turn == chess.WHITE:
            with nogil:
                _fill_plane_one(board_data + 12 * 64)

        if board.has_kingside_castling_rights(chess.WHITE):
            with nogil:
                _fill_plane_one(board_data + 13 * 64)
        if board.has_queenside_castling_rights(chess.WHITE):
            with nogil:
                _fill_plane_one(board_data + 14 * 64)
        if board.has_kingside_castling_rights(chess.BLACK):
            with nogil:
                _fill_plane_one(board_data + 15 * 64)
        if board.has_queenside_castling_rights(chess.BLACK):
            with nogil:
                _fill_plane_one(board_data + 16 * 64)

        if board.ep_square is not None:
            ep_sq = board.ep_square
            board_data[17 * 64 + ep_sq] = 1.0

    return flat.reshape((n, 18, 8, 8))
