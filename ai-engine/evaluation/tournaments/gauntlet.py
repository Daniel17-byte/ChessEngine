#!/usr/bin/env python3
"""
Turneu Gauntlet customizabil: orice bot din bot_roster.py (miguel_v2, ultron, norisor_v2 etc.)
sau orice fișier .pth (--model-path) joacă câte N meciuri împotriva tuturor adversarilor din roster.
"""

import argparse
from config import paths as layout
import json
import math
import time
from pathlib import Path

import chess
from config.bot_roster import (
    _PYTORCH_CACHE,
    _UCI_CACHE,
    BOT_ROSTER,
    get_bot_move,
    list_available_bots,
)


def elo_diff_str(win_rate: float) -> str:
    if win_rate <= 0.001:
        return "<-600"
    if win_rate >= 0.999:
        return ">+600"
    diff = -400.0 * math.log10((1.0 / win_rate) - 1.0)
    return f"{'+' if diff >= 0 else ''}{diff:.0f}"


def reset_pytorch_caches():
    for ai in _PYTORCH_CACHE.values():
        if hasattr(ai, "mcts") and ai.mcts is not None:
            ai.mcts.reset_tree()
            ai.mcts.clear_cache()


def play_single_game(hero_id: str, opp_id: str, hero_is_white: bool, max_moves: int) -> tuple[float, int, str]:
    board = chess.Board()
    reset_pytorch_caches()
    plies = 0

    while not board.is_game_over(claim_draw=True) and plies < max_moves:
        is_hero_turn = (board.turn == chess.WHITE) == hero_is_white
        active_id = hero_id if is_hero_turn else opp_id
        move = get_bot_move(active_id, board)
        if move is None or move not in board.legal_moves:
            legal = list(board.legal_moves)
            if not legal:
                break
            move = legal[0]
        board.push(move)
        plies += 1

    outcome = board.outcome(claim_draw=True)
    if outcome is None or outcome.winner is None:
        reason = outcome.termination.name if outcome else "MAX_MOVES"
        return 0.5, plies, reason
    hero_won = (outcome.winner == chess.WHITE) == hero_is_white
    return (1.0 if hero_won else 0.0), plies, outcome.termination.name


def main():
    parser = argparse.ArgumentParser(description="Turneu Gauntlet custom pentru orice model/bot.")
    parser.add_argument("--hero", type=str, default="miguel_v2", help="ID din bot_roster (ex: miguel_v2, ultron, norisor_v2)")
    parser.add_argument("--model-path", type=Path, default=None, help="Opțional: calea către un fișier .pth custom (suprascrie --hero)")
    parser.add_argument("--strategy", choices=["mcts", "model"], default=None, help="Suprascrie strategia eroului (mcts sau model)")
    parser.add_argument("--simulations", type=int, default=None, help="Suprascrie numărul de simulări MCTS ale eroului")
    parser.add_argument("--depth", type=int, default=None, help="Suprascrie adâncimea mate_search a eroului")
    parser.add_argument("--games", type=int, default=10, help="Meciuri per adversar (default: 10)")
    parser.add_argument("--max-moves", type=int, default=220, help="Limită semi-mutări per partidă")
    parser.add_argument("--only", nargs="*", default=None, help="Joacă DOAR contra acestor ID-uri (ex: patricia_aggressive rodent_tal)")
    parser.add_argument("--skip", nargs="*", default=[], help="ID-uri de adversari de sărit (ex: leela_boss)")
    parser.add_argument("--output", type=Path, default=None, help="Fișier raport JSON (implicit: gauntlet_<hero>_results.json)")
    args = parser.parse_args()

    hero_id = args.hero
    if args.model_path is not None:
        if not args.model_path.is_file():
            raise FileNotFoundError(f"Nu am găsit modelul: {args.model_path}")
        hero_id = f"custom_{args.model_path.stem}"
        BOT_ROSTER[hero_id] = {
            "name": f"Custom ({args.model_path.name})",
            "elo": 2400,
            "style": f"Model custom {args.model_path.name}",
            "type": "pytorch",
            "model_path": args.model_path.resolve(),
            "strategy": args.strategy or "mcts",
            "simulations": args.simulations if args.simulations is not None else 300,
            "depth": args.depth if args.depth is not None else 5,
            "c_puct": 0.75,
        }
    else:
        if hero_id not in BOT_ROSTER:
            raise KeyError(f"Bot necunoscut în BOT_ROSTER: {hero_id}. Disponibili: {list(BOT_ROSTER.keys())}")
        if args.strategy is not None:
            BOT_ROSTER[hero_id]["strategy"] = args.strategy
        if args.simulations is not None:
            BOT_ROSTER[hero_id]["simulations"] = args.simulations
        if args.depth is not None:
            BOT_ROSTER[hero_id]["depth"] = args.depth

    available = list_available_bots()
    only_set = set(args.only) if args.only else None
    skip_set = set(args.skip)

    opponents = [
        b for b in available
        if b["id"] != hero_id
           and not b["id"].startswith("custom_")
           and (only_set is None or b["id"] in only_set)
           and b["id"] not in skip_set
    ]

    hero_cfg = BOT_ROSTER[hero_id]
    hero_name = hero_cfg["name"]
    out_path = args.output or layout.OUTPUTS / "tournaments" / Path(f"gauntlet_{hero_id}_results.json")

    mode_str = (
        f"mcts ({hero_cfg['simulations']} sim, mate depth={hero_cfg.get('depth', 5)})"
        if hero_cfg.get("strategy") == "mcts"
        else f"model 0-ply (mate depth={hero_cfg.get('depth', 1)})"
    )

    print("=" * 86)
    print(f"🏆 TURNEU GAUNTLET: {hero_name} [{mode_str}]")
    print(f"Adversari: {len(opponents)} × {args.games} meciuri = {len(opponents) * args.games} partide total")
    print("=" * 86)

    summary = []
    t_all = time.time()

    try:
        for idx, opp in enumerate(opponents, start=1):
            opp_id = opp["id"]
            opp_name = opp["name"]
            opp_elo = opp["elo"]
            wins = draws = losses = 0
            t_match = time.time()

            print(f"\n[{idx}/{len(opponents)}] ⚔️  {hero_name} vs {opp_name} ({opp_elo} Elo)...", flush=True)

            for g in range(1, args.games + 1):
                hero_white = (g % 2 == 1)
                pts, plies, reason = play_single_game(hero_id, opp_id, hero_white, args.max_moves)
                if pts == 1.0:
                    wins += 1
                    tag = "W"
                elif pts == 0.5:
                    draws += 1
                    tag = "D"
                else:
                    losses += 1
                    tag = "L"

                color_lbl = "Alb" if hero_white else "Negru"
                cur_pts = wins + 0.5 * draws
                print(
                    f"   Meci {g:>2}/{args.games} [{color_lbl:<5}] -> {tag} ({plies:>3} plies, {reason}) | "
                    f"Scor: {cur_pts:.1f}/{g}",
                    flush=True,
                )

            total_pts = wins + 0.5 * draws
            wr = total_pts / args.games
            diff_str = elo_diff_str(wr)
            elapsed_m = time.time() - t_match

            print(
                f"   ✅ Final vs {opp_name}: {wins}W / {draws}D / {losses}L "
                f"({total_pts:.1f}/{args.games} = {wr*100:.0f}%, {diff_str} Elo) [{elapsed_m:.1f}s]",
                flush=True,
            )

            summary.append({
                "opponent_id": opp_id,
                "opponent_name": opp_name,
                "opponent_elo": opp_elo,
                "wins": wins,
                "draws": draws,
                "losses": losses,
                "points": total_pts,
                "games": args.games,
                "win_rate": round(wr, 4),
                "elo_diff": diff_str,
            })
    finally:
        for eng in _UCI_CACHE.values():
            try:
                eng.quit()
            except Exception:
                pass

    print("\n" + "=" * 86)
    print(f"📊 CLASAMENT FINAL GAUNTLET — {hero_name} (Timp total: {(time.time() - t_all)/60:.1f} min)")
    print("=" * 86)
    print(f"{'Adversar':<34} {'Elo':<6} {'W / D / L':<14} {'Scor':<10} {'Dif. Elo'}")
    print("-" * 86)
    for row in summary:
        wdl = f"{row['wins']}W / {row['draws']}D / {row['losses']}L"
        sc = f"{row['points']:.1f}/{row['games']}"
        print(f"{row['opponent_name']:<34} {row['opponent_elo']:<6} {wdl:<14} {sc:<10} {row['elo_diff']}")
    print("=" * 86)

    out_path.parent.mkdir(exist_ok=True, parents=True)
    out_path.write_text(
        json.dumps({"hero": hero_id, "mode": mode_str, "games_per_opponent": args.games, "results": summary}, indent=2) + "\n",
        encoding="utf-8",
        )


if __name__ == "__main__":
    main()
