#!/usr/bin/env python3
"""
Turneu Gauntlet customizabil: orice bot din bot_roster.py (miguel_v2, ultron, norisor_v2 etc.)
sau orice fișier .pth (--model-path) joacă câte N meciuri împotriva tuturor adversarilor din roster.
"""

import argparse
import sys
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import torch
from core.glicko import INITIAL, update
from config import paths as layout
import json
import math
import time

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


OPENINGS = ("e4 e5 Nf3 Nc6", "e4 c5 Nf3 d6", "d4 d5 c4 e6",
            "d4 Nf6 c4 g6", "c4 e5 Nc3 Nf6")


def play_single_game(hero_id, opp_id, hero_is_white, max_moves, opening):
    board = chess.Board()
    reset_pytorch_caches()
    game = object()
    for san in opening.split():
        board.push_san(san)
    plies = board.ply()

    while not board.is_game_over(claim_draw=True) and plies < max_moves:
        is_hero_turn = (board.turn == chess.WHITE) == hero_is_white
        active_id = hero_id if is_hero_turn else opp_id
        move = get_bot_move(active_id, board, game=game)
        if move is None or move not in board.legal_moves:
            raise RuntimeError(f"{active_id}: mutare invalidă {move} la {board.fen()}")
        board.push(move)
        plies += 1

    outcome = board.outcome(claim_draw=True)
    score = .5 if not outcome or outcome.winner is None else float(outcome.winner == hero_is_white)
    return dict(score=score, plies=plies, opening=opening, white=hero_is_white,
                reason=outcome.termination.name if outcome else "MAX_MOVES",
                moves=[m.uci() for m in board.move_stack])


def summarize(opponents, games):
    rows = []
    rating = INITIAL
    # One period per round, with the same fixed local references in each.
    for number in sorted({g["round"] for g in games}):
        rating = update(rating, [(g["elo"], 100., g["score"]) for g in games if g["round"] == number])
    for opp in opponents:
        scores = [g["score"] for g in games if g["opponent"] == opp["id"]]
        if scores:
            rate = sum(scores) / len(scores)
            rows.append(dict(opponent_id=opp["id"], opponent_name=opp["name"], opponent_elo=opp["elo"],
                             wins=scores.count(1), draws=scores.count(.5), losses=scores.count(0),
                             points=sum(scores), games=len(scores), win_rate=round(rate, 4),
                             elo_diff=elo_diff_str(rate)))
    return rows, dict(rating=rating[0], rd=rating[1], volatility=rating[2], opponent_rd=100.)


def save(path, report):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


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
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if min(args.games, args.threads, args.batch_size) < 1 or args.max_moves <= 4 or any(
            x is not None and x < 1 for x in (args.simulations, args.depth)):
        parser.error("Parametri invalizi. Sunt necesare cel puțin 5 semimutări.")
    torch.set_num_threads(args.threads)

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
    if hero_id not in {b["id"] for b in available} or not opponents:
        parser.error("Erou indisponibil sau lista adversarilor este goală.")
    if hero_cfg["type"] == "pytorch":
        hero_cfg["batch_size"] = args.batch_size
    mode = hero_cfg.get("strategy", hero_cfg["type"])
    path = args.output or layout.OUTPUTS / "tournaments" / f"gauntlet_{hero_id}_{mode}_glicko.json"
    total = len(opponents) * args.games
    settings = json.loads(json.dumps(dict(hero=hero_id, games=args.games, max_moves=args.max_moves,
        threads=args.threads, openings=OPENINGS, hero_config=hero_cfg,
        opponents={b["id"]: BOT_ROSTER[b["id"]] for b in opponents}), default=str))
    report = dict(hero=hero_id, mode=mode, games_per_opponent=args.games, settings=settings, games=[])
    if path.exists():
        report = json.loads(path.read_text(encoding="utf-8"))
        if report.get("settings") != settings:
            parser.error("Raport incompatibil. Alege alt fișier cu --output.")
    games = report["games"]
    print(f"{hero_id} ({mode}) | {len(opponents)} × {args.games} | {len(games)}/{total} | {path}", flush=True)
    if args.dry_run:
        return
    path.parent.mkdir(exist_ok=True, parents=True)
    started = time.monotonic()
    try:
        for i in range(len(games), total):
            round_idx, j = divmod(i, len(opponents))
            opp = opponents[j]
            white = (round_idx + j) % 2 == 0
            opening = OPENINGS[(round_idx // 2) % len(OPENINGS)]
            print(f"[{i+1}/{total}] {opp['id']} | {'alb' if white else 'negru'} | {opening}", flush=True)
            result = play_single_game(hero_id, opp["id"], white, args.max_moves, opening)
            games.append(dict(result, opponent=opp["id"], elo=opp["elo"], round=round_idx+1))
            report["results"], report["glicko2"] = summarize(opponents, games)
            report["complete"] = len(games) == total
            save(path, report)
            r = report["glicko2"]
            print(f"Scor {result['score']} ({result['reason']}) | Glicko-2 {r['rating']:.0f} RD {r['rd']:.0f}", flush=True)
    finally:
        for eng in _UCI_CACHE.values():
            eng.quit()
        _UCI_CACHE.clear()
    for row in report["results"]:
        print(f"{row['opponent_name']:<36} {row['wins']}W {row['draws']}D {row['losses']}L")
    r = report["glicko2"]
    print(f"Glicko-2 local {r['rating']:.0f} RD {r['rd']:.0f} | sesiune {(time.monotonic()-started)/60:.1f} min")


if __name__ == "__main__":
    main()
