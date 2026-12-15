#!/usr/bin/env python3
"""
Turneu Round-Robin (toate contra toate) între modelele DaniBot / Norisor / Miguel.
Suportă automat atât arhitectura V1 (4 blocuri) cât și V2 (8 blocuri + SE).
"""
from config import paths as layout

import argparse
import itertools
from pathlib import Path
import math
import os
import random
import sys
import time
import chess
from core.chess_ai import ChessAI
from models.chess_net import load_chessnet_auto

DEFAULT_CANDIDATES = [
    "danibot.pth",
    "danibot2500_best.pth",
    "norisor.pth",
    "norisorV2_best.pth",
    "miguel_best.pth",
    "miguelV2_best.pth",
]


def load_bot(model_path: str, strategy: str, c_puct_override: float | None = None) -> ChessAI:
    if not os.path.exists(model_path):
        print(f"❌ Modelul nu a fost găsit: {model_path}", file=sys.stderr)
        sys.exit(1)

    bot = ChessAI(is_white=True, default_strategy=strategy, load_model_from_disk=False)
    bot.epsilon = 0.0
    bot.model = load_chessnet_auto(model_path, bot.model.n_moves, bot.device)
    bot.model.eval()

    if hasattr(bot, "mcts") and bot.mcts is not None:
        bot.mcts.model = bot.model
        if c_puct_override is not None:
            bot.mcts.c_puct = c_puct_override
        else:
            name = os.path.basename(model_path).lower()
            bot.mcts.c_puct = 0.75 if any(k in name for k in ("sf", "norisor", "miguel", "v2")) else 1.5

    return bot


def get_move(
        bot: ChessAI,
        board: chess.Board,
        strategy: str,
        simulations: int,
        epsilon: float,
        rng: random.Random,
) -> chess.Move | None:
    legal = list(board.legal_moves)
    if not legal:
        return None

    if epsilon > 0.0 and rng.random() < epsilon:
        return rng.choice(legal)

    if strategy == "mcts" and hasattr(bot, "mcts") and bot.mcts is not None:
        return bot.mcts.search(board, simulations=simulations, add_noise=False)
    return bot.get_best_move_from_model(board)


def elo_diff_str(win_rate: float) -> str:
    if win_rate <= 0.001:
        return "<-600"
    if win_rate >= 0.999:
        return ">+600"
    diff = -400.0 * math.log10((1.0 / win_rate) - 1.0)
    sign = "+" if diff >= 0 else ""
    return f"{sign}{diff:.0f}"


def compute_tournament_elo(models: list[str], pair_scores: dict[tuple[str, str], tuple[float, int]], anchor_elo: float = 1200.0) -> dict[str, float]:
    """Calculează ratingul Elo iterativ (Bradley-Terry / MLE) din toate meciurile turneului."""
    elos = {m: anchor_elo for m in models}
    for _ in range(300):
        new_elos = {}
        for m in models:
            actual_pts = 0.0
            expected_pts = 0.0
            for opp in models:
                if m == opp:
                    continue
                pts, total = pair_scores[(m, opp)]
                if total == 0:
                    continue
                actual_pts += pts
                exp = 1.0 / (1.0 + 10.0 ** ((elos[opp] - elos[m]) / 400.0))
                expected_pts += total * exp
            if expected_pts > 0:
                new_elos[m] = elos[m] + 24.0 * (actual_pts - expected_pts) / max(len(models) - 1, 1)
            else:
                new_elos[m] = elos[m]
        elos = new_elos

    # Ancorăm cel mai slab model la anchor_elo (sau primul model din listă la 1200)
    offset = anchor_elo - elos[models[0]]
    return {m: elos[m] + offset for m in models}


def play_series(
        bot_a: ChessAI,
        bot_b: ChessAI,
        games: int,
        strategy: str,
        simulations: int,
        epsilon: float,
        max_moves: int,
        rng: random.Random,
) -> tuple[int, int, int]:
    wins_a = draws = losses_a = 0

    for g in range(games):
        board = chess.Board()
        a_is_white = (g % 2 == 0)
        bot_a.is_white = a_is_white
        bot_b.is_white = not a_is_white

        if hasattr(bot_a, "mcts") and bot_a.mcts:
            bot_a.mcts.reset_tree()
        if hasattr(bot_b, "mcts") and bot_b.mcts:
            bot_b.mcts.reset_tree()

        plies = 0
        while not board.is_game_over(claim_draw=True) and plies < max_moves:
            is_a_turn = (board.turn == chess.WHITE) == a_is_white
            active_bot = bot_a if is_a_turn else bot_b

            move = get_move(active_bot, board, strategy, simulations, epsilon, rng)
            if move is None or move not in board.legal_moves:
                legal = list(board.legal_moves)
                move = legal[0] if legal else None
            if move is None:
                break

            board.push(move)
            plies += 1

        outcome = board.outcome(claim_draw=True)
        if outcome is None or outcome.winner is None:
            draws += 1
        elif (outcome.winner == chess.WHITE) == a_is_white:
            wins_a += 1
        else:
            losses_a += 1

    return wins_a, draws, losses_a


def main():
    parser = argparse.ArgumentParser(description="Arena Multi-Bot: Turneu Round-Robin între toate modelele")
    parser.add_argument(
        "--models",
        nargs="+",
        default=None,
        help="Lista de modele .pth (dacă lipsește, ia automat modelele găsite din folder)",
    )
    parser.add_argument("--games-per-pair", type=int, default=60, help="Meciuri per pereche (default: 60)")
    parser.add_argument("--strategy", choices=["model", "mcts"], default="model", help="Strategie: model sau mcts")
    parser.add_argument("--simulations", type=int, default=150, help="Simulări MCTS (dacă strategy=mcts)")
    parser.add_argument("--c-puct", type=float, default=None, help="Override global pentru c_puct")
    parser.add_argument("--epsilon", type=float, default=0.05, help="Probabilitate mutare aleatorie (default: 0.05)")
    parser.add_argument("--max-moves", type=int, default=180, help="Limită semi-mutări per partidă")
    parser.add_argument("--seed", type=int, default=42, help="Seed RNG")
    args = parser.parse_args()

    if args.models:
        models = [str(layout.resolve_weights(m)) for m in args.models]
    else:
        models = [str(path) for path in map(layout.resolve_weights, DEFAULT_CANDIDATES) if path.is_file()]
        if len(models) < 2:
            models = sorted(str(f) for f in layout.PRODUCTION.glob("*.pth"))

    if len(models) < 2:
        print("❌ Ai nevoie de cel puțin 2 modele .pth pentru turneu.", file=sys.stderr)
        sys.exit(1)

    rng = random.Random(args.seed)
    pairs = list(itertools.combinations(models, 2))
    total_games = len(pairs) * args.games_per_pair

    print("=" * 78)
    print(f"🏆 ARENA MULTI-BOT — TURNEU ROUND-ROBIN ({len(models)} MODELE | {len(pairs)} DUELURI)")
    print("=" * 78)
    print(f"Modele        : {', '.join(models)}")
    print(f"Meciuri/duel  : {args.games_per_pair} (Total turneu: {total_games} partide)")
    print(f"Strategie     : {args.strategy}" + (f" ({args.simulations} sim)" if args.strategy == "mcts" else ""))
    print(f"Epsilon       : {args.epsilon * 100:.0f}% | Max semi-mutări: {args.max_moves}")
    print("=" * 78)

    bots = {m: load_bot(m, args.strategy, args.c_puct) for m in models}

    # Statistici per model și matrice per pereche
    stats = {m: {"w": 0, "d": 0, "l": 0, "pts": 0.0, "games": 0} for m in models}
    pair_scores: dict[tuple[str, str], tuple[float, int]] = {(a, b): (0.0, 0) for a in models for b in models}
    pair_wdl: dict[tuple[str, str], str] = {}

    t0 = time.time()
    for idx, (m_a, m_b) in enumerate(pairs, start=1):
        t_pair = time.time()
        w_a, d, l_a = play_series(
            bots[m_a], bots[m_b],
            games=args.games_per_pair,
            strategy=args.strategy,
            simulations=args.simulations,
            epsilon=args.epsilon,
            max_moves=args.max_moves,
            rng=rng,
        )

        pts_a = w_a + 0.5 * d
        pts_b = l_a + 0.5 * d
        wr_a = pts_a / args.games_per_pair

        stats[m_a]["w"] += w_a
        stats[m_a]["d"] += d
        stats[m_a]["l"] += l_a
        stats[m_a]["pts"] += pts_a
        stats[m_a]["games"] += args.games_per_pair

        stats[m_b]["w"] += l_a
        stats[m_b]["d"] += d
        stats[m_b]["l"] += w_a
        stats[m_b]["pts"] += pts_b
        stats[m_b]["games"] += args.games_per_pair

        pair_scores[(m_a, m_b)] = (pts_a, args.games_per_pair)
        pair_scores[(m_b, m_a)] = (pts_b, args.games_per_pair)
        pair_wdl[(m_a, m_b)] = f"{pts_a:.1f}-{pts_b:.1f}"
        pair_wdl[(m_b, m_a)] = f"{pts_b:.1f}-{pts_a:.1f}"

        print(
            f"[{idx:>2}/{len(pairs)}] {m_a:<20} vs {m_b:<20} -> "
            f"{w_a}W/{d}D/{l_a}L ({wr_a*100:5.1f}% | {elo_diff_str(wr_a)} Elo) [{time.time() - t_pair:.1f}s]",
            flush=True,
        )

    elos = compute_tournament_elo(models, pair_scores, anchor_elo=1200.0)
    ranking = sorted(models, key=lambda m: (stats[m]["pts"], elos[m]), reverse=True)

    print("\n" + "=" * 78)
    print("📊 CLASAMENT FINAL TURNEU")
    print("=" * 78)
    print(f"{'Loc':<4} {'Model':<22} {'Puncte':<12} {'WinRate':<9} {'W / D / L':<15} {'Elo Relativ'}")
    print("-" * 78)
    for rank, m in enumerate(ranking, start=1):
        s = stats[m]
        wr = (s["pts"] / max(s["games"], 1)) * 100.0
        wdl = f"{s['w']}W/{s['d']}D/{s['l']}L"
        print(f"#{rank:<3} {m:<22} {s['pts']:>5.1f}/{s['games']:<5} {wr:>6.1f}%   {wdl:<15} {elos[m]:>6.0f} Elo")

    print("\n" + "=" * 78)
    print("📋 MATRICE REZULTATE DIRECTE (Rând vs Coloană)")
    print("=" * 78)
    short_names = [Path(m).stem[:12] for m in ranking]
    header = f"{'Model':<14} | " + " | ".join(f"{sn:^12}" for sn in short_names)
    print(header)
    print("-" * len(header))
    for m_row in ranking:
        row_label = Path(m_row).stem[:13]
        cells = []
        for m_col in ranking:
            if m_row == m_col:
                cells.append(f"{'---':^12}")
            else:
                cells.append(f"{pair_wdl[(m_row, m_col)]:^12}")
        print(f"{row_label:<14} | " + " | ".join(cells))

    print("=" * 78)
    print(f"⏱️ Timp total turneu: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
