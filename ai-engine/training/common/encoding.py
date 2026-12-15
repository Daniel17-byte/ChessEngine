import os

import chess
import numpy as np
import torch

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
