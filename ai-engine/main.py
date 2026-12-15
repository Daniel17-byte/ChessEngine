"""Entrypoint for engine tools. Each command runs as a Python module."""
import os
import sys

from config import paths

COMMANDS = {
    "serve": "serve",
    "lichess": "integrations.lichess.lichess_bot",
    "uci": "integrations.uci.miguel_uci",
    "dataset": {
        "filter-elo": "datasets.filtering.filter_pgn_by_elo",
        "filter-bullet": "datasets.filtering.filter_pgn",
        "pgn-to-csv": "datasets.preparation.pgn_to_fen_move_csv",
        "dedupe": "datasets.preparation.dedupe_fen_move_csv",
        "merge": "datasets.preparation.merge_and_shuffle_csv",
        "prepare": "datasets.preparation.prepare_dataset",
        "puzzles": "datasets.preparation.prepare_puzzle_training",
        "selfplay": "datasets.generation.generate_selfplay_fens",
        "lc0": "datasets.generation.generate_lc0_data",
        "label-stockfish": "datasets.labeling.label_csv_stockfish",
        "label-selfplay": "datasets.labeling.label_selfplay_stockfish",
        "precompute": "datasets.labeling.precompute_stockfish",
        "audit": "datasets.validation.audit_dataset",
    },
    "train": {
        "archive-alpha": "training.archive_alpha.trainer",
        "mirror-match": "training.mirror_match.trainer",
        "csv": "training.supervised.train_csv",
        "leela": "training.supervised.train_leela",
        "stockfish": "training.supervised.stockfish_trainer",
    },
    "evaluate": {
        "elo": "evaluation.elo.estimate_elo",
        "elo-all": "evaluation.elo.estimate_elo_all",
        "cutechess": "evaluation.elo.cutechess_elo",
        "gauntlet": "evaluation.tournaments.gauntlet",
        "arena": "evaluation.tournaments.arena_multibot",
        "duel": "evaluation.tournaments.arena_danibot",
        "leela": "evaluation.tournaments.duel_leela",
        "compare": "evaluation.tournaments.compare_models",
        "puzzles": "evaluation.puzzles.solve_puzzles",
    },
    "benchmark": {
        "search": "evaluation.benchmarks.benchmark_search",
        "speed": "evaluation.benchmarks.benchmark_speed",
        "eval": "evaluation.benchmarks.benchmark_eval",
        "game": "evaluation.benchmarks.benchmark_game_1000",
        "defense": "evaluation.benchmarks.benchmark_defense",
        "encode": "evaluation.benchmarks.benchmark_archivealpha_encode",
        "training": "evaluation.benchmarks.benchmark_archivealpha_training",
    },
}


def arguments(args, training=False):
    """Expand model aliases for readers. Keep training output paths explicit."""
    result = []
    options = {"--model-path", "--model-old", "--model-new", "--champion-path"}
    for arg in args:
        key, sep, value = arg.partition("=")
        if key == "--model":
            key = "--model-path"
        if not training and sep and key in options and value:
            value = str(paths.resolve_weights(value))
        if not training and result and result[-1] in options and not arg.startswith("-"):
            result.append(str(paths.resolve_weights(arg)))
        else:
            result.append(key + sep + value)
    return result


def main():
    args = sys.argv[1:]
    command = COMMANDS
    prefix = []
    while isinstance(command, dict):
        if not args or args[0] in ("-h", "--help"):
            print("Usage: python main.py", *prefix, "<command> [options]")
            for name, target in command.items():
                print(" ", name, " ".join(target) if isinstance(target, dict) else "")
            return
        name = args.pop(0)
        if name not in command:
            raise SystemExit(f"Unknown command {name!r}. Choose from {', '.join(command)}")
        prefix.append(name)
        command = command[name]
    os.chdir(paths.ROOT)
    os.execv(sys.executable, [sys.executable, "-m", command, *arguments(args, prefix[0] == "train")])


if __name__ == "__main__":
    main()
