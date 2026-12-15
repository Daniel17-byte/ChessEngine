"""Filesystem locations shared by the API, engine and command line tools."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RESOURCES = ROOT / "resources"
MAPPING = RESOURCES / "move_mapping.json"
MODELS = ROOT / "models"
PRODUCTION = MODELS / "production"
CHECKPOINTS = MODELS / "checkpoints"
ENGINES = ROOT / "engines"
SECRETS = ROOT / "secrets"
OUTPUTS = Path(os.getenv("CHESS_OUTPUT_ROOT", ROOT / "outputs"))
PUZZLE_CSV = Path(os.getenv("CHESS_PUZZLES_DIR", DATA / "puzzles")) / "lichess_db_puzzle.csv"


def resolve_weights(name):
    """Accept an explicit path or a model filename from the local inventory."""
    path = Path(name)
    if path.name == str(name) and not path.exists():
        for directory in (PRODUCTION, MODELS / "experimental"):
            if (directory / path).is_file():
                return directory / path
    return path
