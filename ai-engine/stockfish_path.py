"""Locate the teacher engine on Linux/Docker and macOS."""
import os
import shutil
from pathlib import Path


def stockfish_path():
    configured = os.environ.get('STOCKFISH_PATH')
    if configured:
        return configured
    return shutil.which('stockfish') or next((path for path in (
        '/usr/games/stockfish', '/opt/homebrew/bin/stockfish', '/usr/local/bin/stockfish'
    ) if Path(path).is_file()), '')
