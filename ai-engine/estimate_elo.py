"""
Danibot ELO Estimator

Calculates an approximate ELO rating for the Danibot model by playing
matches against Stockfish at various known skill levels.
"""

import sys
import os
import json
import argparse
import chess
import chess.engine
import math
from ChessAI import ChessAI

# Stockfish Skill Level → approximate ELO
SKILL_TO_ELO = {
    0: 800,
    1: 900,
    2: 1000,
    3: 1050,
    4: 1100,
    5: 1200,
    6: 1300,
    7: 1400,
    8: 1500,
    9: 1600,
    10: 1700,
    11: 1800,
    12: 1900,
    13: 2000,
    14: 2100,
    15: 2200,
    16: 2400,
    17: 2600,
    18: 2800,
    19: 3000,
    20: 3200,
}

ENGINE_PATH = "/opt/homebrew/bin/stockfish"


def choose_danibot_move(danibot, board: chess.Board, strategy: str, simulations: int = 50):
    if strategy == "mcts" and hasattr(danibot, "mcts") and danibot.mcts is not None:
        return danibot.mcts.search(board, simulations=simulations, add_noise=False)
    return danibot.get_best_move_from_model(board)


def play_match(
        danibot,
        engine,
        skill_level,
        num_games,
        max_moves,
        strategy="model",
        simulations=50,
        verbose=False,
):
    """
    Play num_games between Danibot and Stockfish at a given skill level.
    Danibot alternates white/black each game.
    Returns (wins, draws, losses) from Danibot's perspective.
    """
    try:
        engine.configure({"Skill Level": skill_level})
    except Exception:
        pass  # Some builds don't support Skill Level

    wins = 0
    draws = 0
    losses = 0

    for g in range(num_games):
        board = chess.Board()
        danibot_is_white = (g % 2 == 0)
        danibot.is_white = danibot_is_white
        move_count = 0

        while not board.is_game_over() and move_count < max_moves:
            move_count += 1

            if (board.turn == chess.WHITE) == danibot_is_white:
                move = choose_danibot_move(danibot, board, strategy, simulations=simulations)
                if move is None or move not in board.legal_moves:
                    move = list(board.legal_moves)[0] if board.legal_moves else None
            else:
                result = engine.play(board, chess.engine.Limit(time=0.01))
                move = result.move

            if move is None:
                break
            board.push(move)

        result = board.result()
        if result == "1-0":
            if danibot_is_white:
                wins += 1
            else:
                losses += 1
        elif result == "0-1":
            if danibot_is_white:
                losses += 1
            else:
                wins += 1
        else:
            draws += 1

        if verbose:
            outcome = (
                "WIN"
                if ((result == "1-0" and danibot_is_white) or (result == "0-1" and not danibot_is_white))
                else "LOSS"
                if ((result == "0-1" and danibot_is_white) or (result == "1-0" and not danibot_is_white))
                else "DRAW"
            )
            color = "White" if danibot_is_white else "Black"
            print(f"  Game {g+1}: Danibot ({color}) vs Stockfish L{skill_level} → {outcome} ({move_count} moves)")
            sys.stdout.flush()

    return wins, draws, losses


def compute_win_rate(wins, draws, losses):
    total = wins + draws + losses
    if total == 0:
        return 0.5
    return (wins + 0.5 * draws) / total


def estimate_elo_from_results(results: dict[int, tuple[int, int, int]]) -> int:
    """
    Estimează ratingul ELO prin Maximum Likelihood (curba logistică standard FIDE/Elo),
    folosind simultan toate meciurile jucate împotriva tuturor nivelelor Stockfish.
    """
    if not results:
        return 800

    best_elo = 800
    best_log_likelihood = float("-inf")

    # Căutăm ratingul ELO (între 400 și 3500) care maximizează probabilitatea rezultatelor observate
    for candidate_elo in range(400, 3501, 5):
        log_likelihood = 0.0
        for level, (wins, draws, losses) in results.items():
            opp_elo = SKILL_TO_ELO.get(level)
            if opp_elo is None:
                continue

            # Scorul așteptat conform formulei standard Elo
            expected = 1.0 / (1.0 + 10.0 ** ((opp_elo - candidate_elo) / 400.0))
            expected = min(max(expected, 1e-6), 1.0 - 1e-6)

            # Puncte obținute vs. partide jucate (1 punct = victorie, 0.5 = remiză)
            games = wins + draws + losses
            points = wins + 0.5 * draws

            log_likelihood += points * math.log(expected) + (games - points) * math.log(1.0 - expected)

        if log_likelihood > best_log_likelihood:
            best_log_likelihood = log_likelihood
            best_elo = candidate_elo

    return best_elo



def main():
    parser = argparse.ArgumentParser(description="Estimate Danibot ELO rating")
    parser.add_argument("--games", type=int, default=10, help="Games per skill level")
    parser.add_argument("--max-moves", type=int, default=200, help="Max moves per game")
    parser.add_argument("--min-level", type=int, default=0, help="Minimum Stockfish skill level to test")
    parser.add_argument("--max-level", type=int, default=15, help="Maximum Stockfish skill level to test")
    parser.add_argument("--model-path", type=str, default="danibot2500.pth", help="Path to model weights (.pth)")
    parser.add_argument(
        "--strategy",
        choices=["model", "mcts"],
        default="model",
        help="Evaluation strategy: model (raw policy top-1) or mcts (tree search)",
    )
    parser.add_argument("--verbose", action="store_true", help="Print individual game results")
    parser.add_argument("--simulations", type=int, default=50, help="MCTS simulations per move (default: 50)")
    parser.add_argument("--c-puct", type=float, default=1.5, help="MCTS exploration constant (default: 1.5; try 0.75 for SF models)")
    args = parser.parse_args()

    print("=" * 60)
    print("🧠 DANIBOT ELO ESTIMATOR")
    print("=" * 60)
    print(f"Model: {args.model_path}")
    print(f"Strategy: {args.strategy}" + (f" (sim={args.simulations}, c_puct={args.c_puct})" if args.strategy == "mcts" else ""))
    print(f"Games per level: {args.games}")
    print(f"Max moves/game: {args.max_moves}")
    print(f"Skill levels: {args.min_level} → {args.max_level}")
    print()
    sys.stdout.flush()

    import torch

    if not os.path.exists(args.model_path):
        print(f"❌ Model not found: {args.model_path}")
        sys.exit(1)

    danibot = ChessAI(is_white=True, default_strategy=args.strategy, load_model_from_disk=False)
    danibot.epsilon = 0.0
    danibot.model.load_state_dict(torch.load(args.model_path, map_location=danibot.device))
    danibot.model.eval()

    if hasattr(danibot, "mcts") and danibot.mcts is not None:
        danibot.mcts.c_puct = args.c_puct

    print(f"✅ Loaded weights from {args.model_path} on {danibot.device}\n")
    sys.stdout.flush()

    if not os.path.exists(ENGINE_PATH):
        print(f"❌ Stockfish not found at {ENGINE_PATH}")
        sys.exit(1)

    engine = chess.engine.SimpleEngine.popen_uci(ENGINE_PATH)

    results = {}

    for level in range(args.min_level, args.max_level + 1):
        elo = SKILL_TO_ELO.get(level, "?")
        print(f"── Stockfish Level {level} (ELO ~{elo}) ──")
        sys.stdout.flush()

        wins, draws, losses = play_match(
            danibot,
            engine,
            level,
            num_games=args.games,
            max_moves=args.max_moves,
            strategy=args.strategy,
            simulations=args.simulations,
            verbose=args.verbose,
        )

        wr = compute_win_rate(wins, draws, losses)
        results[level] = (wins, draws, losses)

        print(f"   Results: {wins}W / {draws}D / {losses}L  (Win rate: {wr*100:.1f}%)")
        print()
        sys.stdout.flush()

        if wins == 0 and draws == 0 and losses >= args.games:
            print(f"   ⏹ Stopping early at level {level} — reached 0W/0D/{args.games}L")
            break

    engine.quit()

    if hasattr(danibot, "engine") and danibot.engine:
        danibot.engine.quit()

    estimated_elo = estimate_elo_from_results(results)

    print("=" * 60)
    print("📊 RESULTS SUMMARY")
    print("=" * 60)
    print(f"{'Level':>6} {'ELO':>6} {'W':>4} {'D':>4} {'L':>4} {'WinRate':>8}")
    print("-" * 40)

    for level, (w, d, l) in sorted(results.items()):
        elo = SKILL_TO_ELO.get(level, "?")
        wr = compute_win_rate(w, d, l)
        bar = "█" * int(wr * 20) + "░" * (20 - int(wr * 20))
        print(f"  L{level:>3}  {elo:>5}  {w:>3}  {d:>3}  {l:>3}  {wr*100:>6.1f}%  {bar}")

    print()
    print(f"🧠 Estimated Danibot ELO ({args.model_path} | {args.strategy}): {estimated_elo}")
    print("=" * 60)

    output = {
        "model_path": args.model_path,
        "strategy": args.strategy,
        "simulations": args.simulations if args.strategy == "mcts" else None,
        "c_puct": args.c_puct if args.strategy == "mcts" else None,
        "estimated_elo": estimated_elo,
        "games_per_level": args.games,
        "max_moves": args.max_moves,
        "results": {
            str(level): {"wins": w, "draws": d, "losses": l, "win_rate": round(compute_win_rate(w, d, l), 3)}
            for level, (w, d, l) in results.items()
        },
    }

    with open("elo_estimate.json", "w") as f:
        json.dump(output, f, indent=2)
    print(f"💾 Results saved to elo_estimate.json")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
