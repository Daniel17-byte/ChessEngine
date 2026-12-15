#!/usr/bin/env python3
"""
Rulează în paralel estimate_elo pentru toate modelele din folder
și afișează un clasament comparativ final.
"""
from config import paths as layout

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_MODELS = [
    "danibot.pth",
    "norisor.pth",
    "norisorV2_best.pth",
    "miguel_best.pth",
    "miguelV2_best.pth",
]


def _run_single_model(task: dict) -> dict:
    model_path = task["model_path"]
    out_json = layout.OUTPUTS / "elo" / Path(f"elo_tmp_{Path(model_path).stem}_{task['strategy']}.json")
    out_json.parent.mkdir(exist_ok=True, parents=True)
    if out_json.exists():
        out_json.unlink()

    cmd = [
        sys.executable,
        "-m", "evaluation.elo.estimate_elo",
        "--model-path", model_path,
        "--strategy", task["strategy"],
        "--simulations", str(task["simulations"]),
        "--games", str(task["games"]),
        "--threads", str(task["threads_per_model"]),
        "--stockfish-threads", "1",
        "--move-time", str(task["move_time"]),
        "--max-moves", str(task["max_moves"]),
        "--elo-step", str(task["elo_step"]),
        "--output", str(out_json),
    ]
    if task["min_elo"] is not None:
        cmd.extend(["--min-elo", str(task["min_elo"])])
    if task["max_elo"] is not None:
        cmd.extend(["--max-elo", str(task["max_elo"])])

    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True)
    duration = time.time() - t0

    if proc.returncode != 0 or not out_json.exists():
        return {
            "model": model_path,
            "ok": False,
            "error": proc.stderr.strip() or proc.stdout.strip(),
            "duration_s": round(duration, 1),
        }

    data = json.loads(out_json.read_text(encoding="utf-8"))
    out_json.unlink(missing_ok=True)
    data["ok"] = True
    data["duration_s"] = round(duration, 1)
    return data


def main():
    parser = argparse.ArgumentParser(description="Evaluează în paralel ratingul ELO pentru toate modelele")
    parser.add_argument(
        "--models",
        nargs="+",
        default=None,
        help="Lista de modele .pth (implicit detectează modelele principale din folder)",
    )
    parser.add_argument("--strategy", choices=["model", "mcts"], default="model", help="Strategie: model sau mcts")
    parser.add_argument("--simulations", type=int, default=200, help="Simulări MCTS (când strategy=mcts)")
    parser.add_argument("--games", type=int, default=10, help="Partide per nivel Stockfish UCI Elo")
    parser.add_argument("--min-elo", type=int, default=None, help="Elo minim Stockfish (ex: 1320)")
    parser.add_argument("--max-elo", type=int, default=2600, help="Elo maxim Stockfish (default: 2600)")
    parser.add_argument("--elo-step", type=int, default=200, help="Pasul dintre nivele Elo (default: 200)")
    parser.add_argument("--move-time", type=float, default=0.1, help="Timp Stockfish per mutare (default: 0.1s)")
    parser.add_argument("--max-moves", type=int, default=300, help="Limită semi-mutări per partidă")
    parser.add_argument("--parallel", type=int, default=None, help="Câte modele rulează simultan (implicit toate)")
    parser.add_argument("--threads-per-model", type=int, default=2, help="Thread-uri PyTorch per proces (default: 2)")
    parser.add_argument("--output", type=Path, default=layout.OUTPUTS / "elo/elo_all_models.json", help="Fișier JSON final")
    args = parser.parse_args()

    if args.models:
        models = [str(layout.resolve_weights(m)) for m in args.models]
    else:
        models = [str(path) for path in map(layout.resolve_weights, DEFAULT_MODELS) if path.is_file()]
        if not models:
            models = sorted(str(f) for f in layout.PRODUCTION.glob("*.pth"))

    missing = [m for m in models if not os.path.exists(m)]
    if missing:
        print(f"❌ Modele lipsă: {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)

    max_workers = min(args.parallel or len(models), len(models))

    print("=" * 78)
    print(f"🚀 EVALUARE PARALELĂ ELO — {len(models)} MODELE SIMULTAN (workers={max_workers})")
    print("=" * 78)
    print(f"Modele    : {', '.join(models)}")
    print(f"Strategie : {args.strategy}" + (f" ({args.simulations} sim)" if args.strategy == "mcts" else ""))
    print(f"Interval  : {args.min_elo or 'min'} → {args.max_elo} Elo (pas {args.elo_step}) | {args.games} partide/nivel")
    print("=" * 78)

    tasks = [
        {
            "model_path": m,
            "strategy": args.strategy,
            "simulations": args.simulations,
            "games": args.games,
            "min_elo": args.min_elo,
            "max_elo": args.max_elo,
            "elo_step": args.elo_step,
            "move_time": args.move_time,
            "max_moves": args.max_moves,
            "threads_per_model": args.threads_per_model,
        }
        for m in models
    ]

    t_start = time.time()
    completed = []

    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as pool:
        future_to_model = {pool.submit(_run_single_model, t): t["model_path"] for t in tasks}
        for fut in concurrent.futures.as_completed(future_to_model):
            res = fut.result()
            completed.append(res)
            if res["ok"]:
                print(
                    f"✅ Gata: {res['model_path']:<22} -> ELO estimat: {res['estimated_elo']} ({res['duration_s']}s)",
                    flush=True,
                )
            else:
                print(f"❌ Eroare la {res['model']}: {res['error']}", flush=True)

    valid = [r for r in completed if r.get("ok") and r.get("estimated_elo") is not None]
    valid.sort(key=lambda r: r["estimated_elo"], reverse=True)

    print("\n" + "=" * 78)
    print(f"🏆 CLASAMENT FINAL ELO ({args.strategy.upper()})")
    print("=" * 78)
    print(f"{'Loc':<5} {'Model':<24} {'ELO Estimat':<14} {'Timp':<10} {'Scoruri pe nivele'}")
    print("-" * 78)
    for rank, r in enumerate(valid, start=1):
        breakdown = " | ".join(
            f"{elo}:{info['wins']}W/{info['draws']}D/{info['losses']}L"
            for elo, info in r["results"].items()
        )
        print(f"#{rank:<4} {r['model_path']:<24} {r['estimated_elo']:<14} {r['duration_s']:<9}s {breakdown}")

    print("=" * 78)
    print(f"⏱️ Timp total (paralel): {time.time() - t_start:.1f}s")

    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(valid, indent=2) + "\n", encoding="utf-8")
    print(f"💾 Rezultate salvate în {args.output}")


if __name__ == "__main__":
    main()
