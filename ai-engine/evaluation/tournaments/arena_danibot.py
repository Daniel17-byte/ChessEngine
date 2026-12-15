#!/usr/bin/env python3
"""Arena: Duel automat între două modele DaniBot / Norisor (suportă atât V1 cât și V2)."""
from config import paths as layout

import argparse
import math
import os
import random
import sys
import time
import chess
from core.chess_ai import ChessAI
from models.chess_net import load_chessnet_auto

def load_bot(model_path: str, strategy: str, c_puct: float | None = None) -> ChessAI:
    if not os.path.exists(model_path):
        print(f"❌ Modelul nu a fost găsit: {model_path}", file=sys.stderr)
        sys.exit(1)

    bot = ChessAI(is_white=True, default_strategy=strategy, load_model_from_disk=False)
    bot.epsilon = 0.0
    bot.model = load_chessnet_auto(model_path, bot.model.n_moves, bot.device)
    bot.model.eval()

    if hasattr(bot, "mcts") and bot.mcts is not None:
        bot.mcts.model = bot.model
        if c_puct is not None:
            bot.mcts.c_puct = c_puct
        else:
            # Modelele calibrate pe Stockfish / V2 folosesc c_puct=0.75
            name = os.path.basename(model_path).lower()
            bot.mcts.c_puct = 0.75 if ("sf" in name or "norisor" in name or "v2" in name) else 1.5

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

def elo_difference(win_rate: float) -> str:
    if win_rate <= 0.001:
        return "< -600 Elo"
    if win_rate >= 0.999:
        return "> +600 Elo"
    diff = -400.0 * math.log10((1.0 / win_rate) - 1.0)
    sign = "+" if diff >= 0 else ""
    return f"{sign}{diff:.0f} Elo"

def main():
    parser = argparse.ArgumentParser(description="Arena: Norisor / DaniBot (suportă V1 și V2)")
    parser.add_argument("--model-new", default=str(layout.PRODUCTION / "norisorV2_best.pth"), help="Calea către modelul nou")
    parser.add_argument("--model-old", default=str(layout.PRODUCTION / "norisor.pth"), help="Calea către modelul vechi")
    parser.add_argument("--games", type=int, default=100, help="Număr total de meciuri (default: 100)")
    parser.add_argument("--strategy", choices=["model", "mcts"], default="model", help="Strategia de joc")
    parser.add_argument("--simulations", type=int, default=150, help="Simulări MCTS (dacă strategy=mcts)")
    parser.add_argument("--c-puct-new", type=float, default=None, help="c_puct explicit pentru modelul nou")
    parser.add_argument("--c-puct-old", type=float, default=None, help="c_puct explicit pentru modelul vechi")
    parser.add_argument("--epsilon", type=float, default=0.01, help="Probabilitate mutare aleatorie (default: 0.10)")
    parser.add_argument("--max-moves", type=int, default=160, help="Limită semi-mutări per partidă (default: 160)")
    parser.add_argument("--progress-every", type=int, default=20, help="Afișează progresul la fiecare N meciuri")
    parser.add_argument("--seed", type=int, default=42, help="Seed RNG")
    args = parser.parse_args()

    rng = random.Random(args.seed)

    print("=" * 68)
    print(f"⚔️  ARENA ({args.games} MECIURI): {args.model_new} vs {args.model_old}")
    print("=" * 68)
    print(f"Model Nou : {args.model_new}")
    print(f"Model Vechi: {args.model_old}")
    print(f"Strategie : {args.strategy}" + (f" ({args.simulations} sim)" if args.strategy == "mcts" else ""))
    print(f"Epsilon   : {args.epsilon * 100:.0f}% | Max mutări: {args.max_moves} semi-mutări")
    print("=" * 68)

    bot_new = load_bot(args.model_new, args.strategy, args.c_puct_new)
    bot_old = load_bot(args.model_old, args.strategy, args.c_puct_old)

    wins_new = 0
    draws = 0
    losses_new = 0
    start_time = time.time()

    for game_idx in range(args.games):
        board = chess.Board()
        new_is_white = (game_idx % 2 == 0)
        bot_new.is_white = new_is_white
        bot_old.is_white = not new_is_white

        if hasattr(bot_new, "mcts") and bot_new.mcts:
            bot_new.mcts.reset_tree()
        if hasattr(bot_old, "mcts") and bot_old.mcts:
            bot_old.mcts.reset_tree()

        plies = 0
        while not board.is_game_over(claim_draw=True) and plies < args.max_moves:
            is_new_turn = (board.turn == chess.WHITE) == new_is_white
            active_bot = bot_new if is_new_turn else bot_old

            move = get_move(active_bot, board, args.strategy, args.simulations, args.epsilon, rng)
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
        elif (outcome.winner == chess.WHITE) == new_is_white:
            wins_new += 1
        else:
            losses_new += 1

        played = game_idx + 1
        if played % args.progress_every == 0 or played == args.games:
            score = wins_new + 0.5 * draws
            wr = score / played
            elapsed = time.time() - start_time
            print(
                f"[{played:>4}/{args.games}] "
                f"Nou: {wins_new}W / {draws}D / {losses_new}L  |  "
                f"Scor: {score:.1f}/{played} ({wr*100:.1f}%)  |  "
                f"Diff: {elo_difference(wr)}  |  {elapsed:.1f}s"
            )
            sys.stdout.flush()

    total_score = wins_new + 0.5 * draws
    final_wr = total_score / args.games

    print("\n" + "=" * 68)
    print(f"🏆 REZULTAT FINAL ({args.games} MECIURI)")
    print("=" * 68)
    print(f"{args.model_new}: {wins_new} Victorii | {draws} Remize | {losses_new} Înfrângeri")
    print(f"Scor total   : {total_score:.1f} / {args.games} ({final_wr*100:.1f}%)")
    print(f"Diferență Elo: {elo_difference(final_wr)} în favoarea {args.model_new}")
    print("=" * 68)

if __name__ == "__main__":
    main()
