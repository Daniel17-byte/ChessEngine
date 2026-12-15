from importlib.util import find_spec

from config import paths
from main import COMMANDS, arguments
from runtime.training_runs import datasets


def test_command_modules_exist():
    for value in COMMANDS.values():
        for module in value.values() if isinstance(value, dict) else [value]:
            assert find_spec(module) is not None, module


def test_model_alias_and_explicit_training_output(tmp_path, monkeypatch):
    (tmp_path / "example.pth").touch()
    monkeypatch.setattr(paths, "PRODUCTION", tmp_path)
    assert arguments(["--model", "example.pth"]) == ["--model-path", str(tmp_path / "example.pth")]
    assert arguments(["--model-path=example.pth"], training=True) == ["--model-path=example.pth"]


def test_data_inventory_skips_puzzles_and_symlinks(tmp_path):
    for folder in ("puzzles", "labeled"):
        path = tmp_path / "data" / folder / "test.csv"
        path.parent.mkdir(parents=True)
        path.write_text("FEN,Move,GameId\n")
    (path.parent / "link.csv").symlink_to(tmp_path / "data/puzzles/test.csv")
    assert [row["name"] for row in datasets(tmp_path)] == ["data/labeled/test.csv"]


def test_filter_rejects_input_as_output(tmp_path, monkeypatch):
    import pytest
    from datasets.filtering.filter_pgn_by_elo import main

    source = tmp_path / "games.pgn"
    source.write_text("1. e4 *")
    monkeypatch.setattr("sys.argv", ["filter-elo", "--input-pgn", str(source), "--output-pgn", str(source)])
    with pytest.raises(SystemExit):
        main()
    assert source.read_text() == "1. e4 *"
