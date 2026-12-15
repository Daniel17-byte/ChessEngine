#!/usr/bin/env python3
"""
Duel direct (ex: 10 meciuri) între modelul tău (miguelV2_best.pth) și Leela Chess Zero (lc0)
sau orice alt motor UCI. Alternează automat Albul și Negrul.
"""
from config import paths as layout

import argparse
import math
import shutil
import time
from pathlib import Path

import chess
import chess.engine
from core.chess_ai import ChessAI
from models.chess_net import load_chessnet_auto
from search.mate_search import DEFAULT_DEPTH

def find_lc0_binary() -> str:
    for candidate in ("lc0", "/opt/homebrew/bin/lc0", "/usr/local/bin/lc0"):
        path = shutil.which(candidate) if "/" not in candidate else (candidate if Path(candidate).exists() else None)
        if path:
            return path
    raise FileNotFoundError("Nu am găsit 'lc0' în PATH. Instalează-l cu: brew install lc0")

def find_lc0_weights() -> str | None:
    search_dirs = [
        Path("/opt/homebrew/share/lc0"),
        Path("/usr/local/share/lc0"),
        Path.cwd(),
        Path.cwd() / "weights",
        ]
    for d in search_dirs:
        if d.is_dir():
            for pat in ("*.pb.gz", "*.pb", "*maia*.pb.gz"):
                files = sorted(d.glob(pat))
                if files:
                    return str(files[0])
    return None

def elo_diff(win_rate: float) -> str:
    if win_rate <= 0.001:
        return "<-600 Elo"
    if win_rate >= 0.999:
        return ">+600 Elo"
    diff = -400.0 * math.log10((1.0 / win_rate) - 1.0)
    return f"{'+' if diff >= 0 else ''}{diff:.0f} Elo"

def main():
    parser = argparse.ArgumentParser(description="Duel între modelul tău și Leela Chess Zero (lc0)")
    parser.add_argument("--model-path", type=str, default=str(layout.PRODUCTION / "miguelV2_best.pth"), help="Modelul tău .pth")
    parser.add_argument("--strategy", choices=["model", "mcts"], default="mcts", help="Strategia modelului tău")
    parser.add_argument("--simulations", type=int, default=400, help="Simulări MCTS pentru modelul tău")
    parser.add_argument("--depth", type=int, default=DEFAULT_DEPTH, help="Adâncime mate_search (default: 5)")
    parser.add_argument("--games", type=int, default=10, help="Număr total de meciuri (default: 10)")
    parser.add_argument("--max-moves", type=int, default=240, help="Limită semi-mutări per partidă")

    # Opțiuni pentru Leela (lc0)
    parser.add_argument("--lc0-bin", type=str, default=None, help="Calea către executabilul lc0")
    parser.add_argument("--lc0-weights", type=str, default=None, help="Calea către rețeaua .pb.gz (ex: Maia 1900 sau rețea Lc0)")
    parser.add_argument("--lc0-nodes", type=int, default=100, help="Număr de noduri per mutare pentru Lc0 (default: 100; pune 1 pentru Maia)")
    parser.add_argument("--lc0-time", type=float, default=None, help="Alternativ la --lc0-nodes: secunde per mutare pentru Lc0")
    args = parser.parse_args()

    lc0_bin = args.lc0_bin or find_lc0_binary()
    lc0_weights = args.lc0_weights or find_lc0_weights()

    bot = ChessAI(default_strategy=args.strategy, load_model_from_disk=False)
    bot.model = load_chessnet_auto(args.model_path, len(bot.idx_to_move), bot.device)
    bot.model.eval()
    bot.mcts.model = bot.model
    bot.mcts.c_puct = 0.75
    bot.mcts.draw_on_threefold = True
    bot.epsilon = 0.0

    print("=" * 74)
    print(f"⚔️  DUEL ({args.games} MECIURI): {args.model_path} vs Leela Chess Zero (lc0)")
    print("=" * 74)
    print(f"Modelul tău : {args.model_path} | {args.strategy}" + (f" ({args.simulations} sim)" if args.strategy == "mcts" else "") + f" | mate depth={args.depth}")
    print(f"Leela (lc0) : {lc0_bin} | weights: {lc0_weights or 'default'} | limit: {f'{args.lc0_time}s/mutare' if args.lc0_time else f'{args.lc0_nodes} noduri/mutare'}")
    print("=" * 74)

    wins = draws = losses = 0
    t_start = time.time()

    with chess.engine.SimpleEngine.popen_uci(lc0_bin, timeout=15) as lc0:
        if lc0_weights:
            try:
                lc0.configure({"WeightsFile": lc0_weights})
            except chess.engine.EngineError as e:
                print(f"⚠️ Atenție la WeightsFile: {e}")

        lc0_limit = chess.engine.Limit(time=args.lc0_time) if args.lc0_time else chess.engine.Limit(nodes=args.lc0_nodes)

        for g in range(1, args.games + 1):
            t_game = time.time()
            board = chess.Board()
            bot.mcts.reset_tree()
            bot.mcts.clear_cache()

            bot_is_white = (g % 2 == 1)
            bot.is_white = bot_is_white
            plies = 0

            while not board.is_game_over(claim_draw=True) and plies < args.max_moves:
                if (board.turn == chess.WHITE) == bot_is_white:
                    bot.is_white = board.turn
                    bot.board = board
                    if args.strategy == "mcts":
                        move = bot.mcts.search(board, simulations=args.simulations, add_noise=False, mate_depth=args.depth)
                    else:
                        move = bot.get_best_move_from_model(board, top_n=1, depth=args.depth)
                    if move is None or move not in board.legal_moves:
                        move = list(board.legal_moves)[0]
                else:
                    res = lc0.play(board, lc0_limit)
                    move = res.move

                board.push(move)
                plies += 1

            outcome = board.outcome(claim_draw=True)
            color_str = "Alb" if bot_is_white else "Negru"
            if outcome is None or outcome.winner is None:
                draws += 1
                res_str = "REMIZĂ (½-½)"
            elif (outcome.winner == chess.WHITE) == bot_is_white:
                wins += 1
                res_str = "VICTORIE (1-0)"
            else:
                losses += 1
                res_str = "ÎNFRÂNGERE (0-1)"

            pts = wins + 0.5 * draws
            print(
                f"Meci {g:>2}/{args.games} [{color_str:<5}]: {res_str:<16} ({plies:>3} semi-mutări, {time.time() - t_game:4.1f}s) | "
                f"Scor: {pts:.1f}/{g} ({wins}W/{draws}D/{losses}L)",
                flush=True,
            )

    total_pts = wins + 0.5 * draws
    wr = total_pts / max(args.games, 1)
    print("\n" + "=" * 74)
    print("🏆 REZULTAT FINAL DUEL vs LEELA (LC0)")
    print("=" * 74)
    print(f"{args.model_path}: {wins} Victorii | {draws} Remize | {losses} Înfrângeri")
    print(f"Scor total   : {total_pts:.1f} / {args.games} ({wr * 100:.1f}%)")
    print(f"Diferență Elo: {elo_diff(wr)} față de această configurație Leela")
    print(f"Timp total   : {time.time() - t_start:.1f}s")
    print("=" * 74)

if __name__ == "__main__":
    main()
