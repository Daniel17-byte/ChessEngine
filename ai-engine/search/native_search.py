"""Optional kernels. Set CHESS_NATIVE_SEARCH=0 before startup for reference Python."""
import os

search = None
if os.getenv("CHESS_NATIVE_SEARCH", "1") != "0":
    try:
        from fastgame import search
    except ImportError:
        pass

# Older in-place builds can still accelerate the original kernels.
adaptive = search if hasattr(search, "king_pressure") else None
