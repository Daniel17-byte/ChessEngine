"""Estimate the selected chess model’s strength against Stockfish UCI Elo targets."""
from config import paths as layout

import sys
import json
import argparse
import chess
import chess.engine
import math
from core.chess_ai import ChessAI
from search.repetition import played_result

from pathlib import Path
from models.chess_net import load_chessnet_auto
from models.production_models import DEFAULT_MODEL, MODELS
from integrations.stockfish.stockfish_path import stockfish_path
from integrations.stockfish.stockfish_strength import configure_elo, elo_bounds


def model_label(model_path):
    path = Path(model_path)
    return MODELS[path.name][0] if path.name in MODELS else path.stem


def choose_model_move(bot, board: chess.Board, strategy: str, simulations: int = 50, top_n: int = 1, depth: int = 1):
    if strategy == "mcts" and hasattr(bot, "mcts") and bot.mcts is not None:
        return bot.mcts.search(board, simulations=simulations, add_noise=False)
    return bot.get_best_move_from_model(board, top_n=top_n, depth=depth)


def play_match(
        bot,
        engine,
        opponent_elo,
        num_games,
        max_moves,
        strategy="model",
        simulations=50,
        top_n=1,
        depth=1,
        verbose=False,
        move_time=0.1,
        stockfish_threads=1,
):
    """
    Play num_games between the selected model and Stockfish at a given UCI Elo target.
    The model alternates white/black each game.
    Returns (wins, draws, losses, unfinished) from the model's perspective.
    """
    model_id = getattr(bot, "model_id", None)
    label = model_label(model_id) if isinstance(model_id, (str, Path)) else "Model"
    configure_elo(engine, opponent_elo, stockfish_threads)
    unfinished = 0
    wins = 0
    draws = 0
    losses = 0

    for g in range(num_games):
        board = chess.Board()
        bot.mcts.reset_tree()
        bot.mcts.clear_cache()
        bot_is_white = (g % 2 == 0)
        bot.is_white = bot_is_white
        move_count = 0

        while played_result(board) == '*' and move_count < max_moves:
            move_count += 1

            if (board.turn == chess.WHITE) == bot_is_white:
                move = choose_model_move(bot, board, strategy, simulations=simulations, top_n=top_n, depth=depth)
                if move is None or move not in board.legal_moves:
                    move = list(board.legal_moves)[0] if board.legal_moves else None
            else:
                result = engine.play(board, chess.engine.Limit(time=move_time))
                move = result.move

            if move is None:
                break
            board.push(move)

        result = played_result(board)
        if verbose:
            color = "White" if bot_is_white else "Black"
            matchup = f"  Game {g+1}: {label} ({color}) vs Stockfish UCI Elo {opponent_elo}"
        if result == "*":
            unfinished += 1
            if verbose: print(f"{matchup} → unfinished at {move_count} plies; excluded", flush=True)
            continue
        if result == "1-0":
            if bot_is_white:
                wins += 1
            else:
                losses += 1
        elif result == "0-1":
            if bot_is_white:
                losses += 1
            else:
                wins += 1
        else:
            draws += 1

        if verbose:
            outcome = (
                "WIN"
                if ((result == "1-0" and bot_is_white) or (result == "0-1" and not bot_is_white))
                else "LOSS"
                if ((result == "0-1" and bot_is_white) or (result == "1-0" and not bot_is_white))
                else "DRAW"
            )
            print(f"{matchup} → {outcome} ({move_count} plies)")
            sys.stdout.flush()

    return wins, draws, losses, unfinished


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
    if not results or not sum(sum(scores) for scores in results.values()):
        return None

    best_elo = 800
    best_log_likelihood = float("-inf")

    # Căutăm ratingul ELO (între 400 și 3500) care maximizează probabilitatea rezultatelor observate
    for candidate_elo in range(400, 3501, 5):
        log_likelihood = 0.0
        for level, (wins, draws, losses) in results.items():
            opp_elo = level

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
    parser = argparse.ArgumentParser(description="Estimate strength relative to Stockfish UCI Elo targets")
    parser.add_argument('--games', type=int, default=10, help='Games per Elo target')
    parser.add_argument('--threads', type=int, default=8, help='PyTorch CPU threads (default: 8)')
    parser.add_argument('--stockfish-threads', type=int, default=1, help='Stockfish threads (default: 1, same as live UI)')
    parser.add_argument('--move-time', type=float, default=.1, help='Stockfish seconds per move (default: .1, same as live UI)')
    parser.add_argument('--max-moves', type=int, default=400, help='Maximum plies; unfinished games are excluded')
    parser.add_argument('--min-elo', type=int, default=None, help='Default: engine minimum')
    parser.add_argument('--max-elo', type=int, default=None, help='Default: min(2600, engine maximum)')
    parser.add_argument('--elo-step', type=int, default=200)
    parser.add_argument('--model-path', default=str(layout.PRODUCTION / DEFAULT_MODEL))
    parser.add_argument('--strategy', choices=['model','mcts'], default='model')
    parser.add_argument('--simulations', type=int, default=200, help='MCTS simulations (same default as UI)')
    parser.add_argument('--c-puct', type=float, default=None, help='Default: production model calibration')
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--output', type=Path, default=layout.OUTPUTS / 'elo/elo_estimate.json')
    parser.add_argument('--top-n', type=int, default=1, help='Top N candidate moves per ply for --strategy model (default: 1)')
    parser.add_argument('--depth', type=int, default=1, help='Search depth in plies for --strategy model (default: 1)')
    args = parser.parse_args()
    if min(args.games,args.threads,args.stockfish_threads,args.max_moves,args.elo_step,args.simulations)<1:
        parser.error('Counts, threads and Elo step must be positive')
    if not math.isfinite(args.move_time) or args.move_time<=0:
        parser.error('--move-time must be positive and finite')
    args.model_path = str(layout.resolve_weights(args.model_path))
    model_id = Path(args.model_path).name
    label = model_label(model_id)
    if args.c_puct is None:
        args.c_puct = MODELS.get(model_id, ('','',.75))[2]
    if not math.isfinite(args.c_puct) or args.c_puct<=0:
        parser.error('--c-puct must be positive and finite')
    if not Path(args.model_path).is_file():
        parser.error('Model file not found: '+args.model_path)

    import torch
    torch.set_num_threads(args.threads)
    torch.set_num_interop_threads(1)
    results = {}; unfinished = {}
    with chess.engine.SimpleEngine.popen_uci(stockfish_path(), timeout=10) as engine:
        low, high = elo_bounds(engine)
        minimum = low if args.min_elo is None else args.min_elo
        maximum = min(high,2600) if args.max_elo is None else args.max_elo
        if not low<=minimum<=maximum<=high:
            parser.error(f'This engine supports UCI Elo {low}–{high}; select a range inside it')
        targets = sorted({*range(minimum,maximum+1,args.elo_step),maximum})
        engine_name = engine.id.get('name','Stockfish')
        print(f'{engine_name}: UCI Elo {low}–{high}; targets: {targets}', flush=True)
        print(f'Model: {label} ({args.model_path}) | {args.strategy} | CPU threads: {args.threads}', flush=True)
        print(f'Stockfish: {args.stockfish_threads} thread(s), {args.move_time}s/move', flush=True)
        print('Estimate relative to UCI Elo targets at these settings; not a FIDE/Chess.com rating.', flush=True)
        bot = ChessAI(default_strategy=args.strategy, load_model_from_disk=False)
        bot.model = load_chessnet_auto(args.model_path, len(bot.idx_to_move), bot.device)
        bot.model_id = model_id
        bot.model.eval()
        bot.mcts.model = bot.model
        bot.mcts.c_puct = args.c_puct
        bot.epsilon = 0.0
        for target in targets:
            print(f'── {label} vs Stockfish UCI Elo {target} ──', flush=True)
            w,d,l,u = play_match(bot,engine,target,args.games,args.max_moves,
                                 strategy=args.strategy, simulations=args.simulations,
                                 top_n=args.top_n, depth=args.depth, verbose=args.verbose,
                                 move_time=args.move_time,stockfish_threads=args.stockfish_threads)
            results[target]=(w,d,l);unfinished[target]=u
            print(f'{w}W / {d}D / {l}L | {u} unfinished (excluded)', flush=True)

    estimate = estimate_elo_from_results(results)
    output = dict(schema_version=2, rating_scale='Stockfish UCI_Elo targets', engine=engine_name,
                  model_name=label, model_path=args.model_path, strategy=args.strategy, threads=args.threads,
                  stockfish_threads=args.stockfish_threads,move_time=args.move_time,
                  simulations=args.simulations if args.strategy=='mcts' else None,
                  c_puct=args.c_puct if args.strategy=='mcts' else None,
                  estimated_elo=estimate,games_per_level=args.games,max_moves=args.max_moves,
                  results={str(elo):dict(wins=w,draws=d,losses=l,unfinished=unfinished[elo],
                           score_rate=compute_win_rate(w,d,l) if w+d+l else None)
                           for elo,(w,d,l) in results.items()})
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(output,indent=2)+'\n')
    print(f'Estimated strength for {label}: {estimate if estimate is not None else "insufficient completed games"}')
    print(f'Results saved to {args.output}')


if __name__ == '__main__':
    main()
