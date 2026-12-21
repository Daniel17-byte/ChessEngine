"""Local Miguel V2 blitz, paired colors, Lichess search and clock budgets."""
import argparse
import time
from pathlib import Path

import chess
import chess.pgn
import torch

from config import paths
from core.chess_ai import ChessAI
from integrations.lichess.lichess_bot import choose_move, clock_limits, isolated_bot
from search.repetition import played_result, prevent_stalemate

MODEL = 'miguelV2_best.pth'
LINES = ('e4 e5 Nf3 Nc6', 'e4 c5 Nf3 d6', 'd4 d5 c4 e6', 'd4 Nf6 c4 g6', 'c4 e5 Nc3 Nf6')


def play(source, white, opening, number, simulations):
    black = 'model' if white == 'mcts' else 'mcts'
    players = {True: white, False: black}
    bots = {c: isolated_bot(source) for c in players}
    clocks = {True: 180., False: 180.}
    extra = {True: 0, False: 0}
    game = chess.pgn.Game()
    game.headers.update(Event='Miguel V2 strategy duel', Round=str(number), TimeControl='180+2',
                        White=f'Miguel V2 {white}', Black=f'Miguel V2 {black}',
                        Simulations=str(simulations), Date=time.strftime('%Y.%m.%d'))
    board = game.board()
    node = game
    for san in opening.split():
        board.push_san(san)
        node = node.add_variation(board.peek())
    while (result := played_result(board)) == '*':
        c = board.turn
        strategy = players[c]
        bot = bots[c]
        start = time.monotonic()
        state = dict(wtime=round(clocks[True]*1000), btime=round(clocks[False]*1000), winc=2000, binc=2000)
        soft, budget, depth, cap = clock_limits(state, c, 5, simulations, strategy, extra[c], board=board)
        extra[c] = depth - 5
        move = choose_move(bot, board, strategy, cap, deadline=start+budget, depth=depth,
                           extend=depth > 5, soft_deadline=None if soft is None else start+soft)
        if move not in board.legal_moves:
            raise ValueError(f'{strategy} returned {move} at {board.fen()}')
        safe = prevent_stalemate(board, move)
        if safe != move:
            bot.mcts.reset_tree()
        elapsed = time.monotonic() - start
        clocks[c] -= elapsed
        if clocks[c] <= 0:
            result = '1/2-1/2' if board.has_insufficient_material(not c) else ('0-1' if c else '1-0')
            game.headers['Termination'] = 'time forfeit'
            break
        clocks[c] += 2
        detail = f'sims={bot.mcts.last_simulations}' if strategy == 'mcts' else f'depth={bot.last_depth}'
        print(number, board.ply()+1, strategy, board.san(safe), detail, f'{elapsed:.2f}s left={clocks[c]:.2f}', flush=True)
        board.push(safe)
        node = node.add_variation(safe)
        node.comments = [f'{detail} elapsed={elapsed:.3f}']
        node.set_clock(clocks[c])
    game.headers['Result'] = result
    if 'Termination' not in game.headers:
        outcome = board.outcome()
        game.headers['Termination'] = outcome.termination.name if outcome else 'draw by repetition or fifty moves'
    return game


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pairs', type=int, choices=range(1, len(LINES)+1), default=1)
    parser.add_argument('--simulations', type=int, default=12000)
    parser.add_argument('--output', type=Path, default=paths.OUTPUTS/'tournaments'/'miguel_3plus2.pgn')
    args = parser.parse_args()
    if args.simulations < 1:
        parser.error('Positive simulations required')
    args.output.parent.mkdir(exist_ok=True, parents=True)
    torch.set_num_threads(8)
    source = ChessAI(default_strategy='mcts', model_id=MODEL, shared_inference=True)
    source.mcts.batch_size = 32
    source.opening_config = ('off', 8)
    points = 0.
    with args.output.open('x', encoding='utf8') as out:
        for i in range(2*args.pairs):
            white = 'model' if i % 2 == 0 else 'mcts'
            game = play(source, white, LINES[i//2], i+1, args.simulations)
            print(game, file=out, end='\n\n', flush=True)
            result = game.headers['Result']
            points += .5 if result == '1/2-1/2' else float((white == 'mcts') == (result == '1-0'))
            print(result, game.headers['Termination'], 'MCTS', points, 'model', i+1-points, flush=True)


if __name__ == '__main__':
    main()
