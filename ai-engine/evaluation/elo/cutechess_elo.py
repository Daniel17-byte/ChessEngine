"""Run paired policy-only matches against explicit Stockfish UCI Elo targets."""
from config import paths as layout
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import chess
import chess.engine
import chess.pgn
from integrations.stockfish.stockfish_path import stockfish_path
from integrations.stockfish.stockfish_strength import elo_bounds

ROOT=layout.ROOT


def summarize(path):
    wins=draws=losses=excluded=0
    with Path(path).open() as stream:
        while (game:=chess.pgn.read_game(stream)) is not None:
            # Never turn a move cap, crash or timeout into playing-strength evidence.
            if game.errors or not game.end().board().is_game_over(claim_draw=True):
                excluded+=1;continue
            result=game.headers.get('Result')
            white=game.headers.get('White')=='Miguel-policy'
            if result=='1/2-1/2':draws+=1
            elif result in ('1-0','0-1'):
                if (result=='1-0')==white:wins+=1
                else:losses+=1
            else:excluded+=1
    return dict(wins=wins,draws=draws,losses=losses,excluded=excluded)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cutechess',type=Path,default=layout.ENGINES/'cutechess/cutechess-cli')
    p.add_argument('--model-path',type=Path,default=layout.PRODUCTION/'miguelV2_best.pth')
    p.add_argument('--elos',nargs='+',type=int,default=[1600,1800,2000,2200])
    p.add_argument('--games',type=int,default=50,help='Even number of games per target')
    p.add_argument('--concurrency',type=int,default=4,help='Concurrent games, each with one CPU thread per engine')
    p.add_argument('--tc',default='120+1',help='Time control for both engines (default: 120+1)')
    p.add_argument('--max-moves',type=int,default=200,help='Full-move cap; capped games excluded from estimate')
    p.add_argument('--output-dir',type=Path)
    p.add_argument('--openings',type=Path,default=layout.RESOURCES/'openings/cutechess_openings.pgn')
    p.add_argument('--dry-run',action='store_true')
    args=p.parse_args()
    if args.games<2 or args.games%2 or args.concurrency<1 or args.max_moves<1:
        p.error('games must be positive and even; concurrency and max-moves must be positive')
    executable=args.cutechess.resolve()
    if not executable.is_file():
        found=shutil.which('cutechess-cli')
        if not found:p.error('cutechess-cli not found; pass --cutechess /path/to/cutechess-cli')
        executable=Path(found)
    if not args.model_path.is_file() or not args.openings.is_file():p.error('Missing model or opening suite')
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        low,high=elo_bounds(engine);engine_id=engine.id
    if any(not low<=elo<=high for elo in args.elos):p.error(f'Stockfish supports UCI Elo {low}–{high}')
    out=args.output_dir or layout.OUTPUTS/'tournaments/cutechess'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    if not args.dry_run:out.mkdir(parents=True,exist_ok=False)
    env={**os.environ,'CHESS_INFERENCE_DEVICE':'cpu'}
    results={}
    for elo in args.elos:
        pgn=out/f'stockfish-{elo}.pgn'
        command=[str(executable),'-engine','name=Miguel-policy',f'cmd={sys.executable}',f'dir={ROOT}',
                 'arg=-m','arg=integrations.uci.miguel_uci','arg=--model-path',f'arg={args.model_path.resolve()}',
                 'arg=--threads','arg=1','proto=uci','restart=off',
                 '-engine',f'name=Stockfish-{elo}',f'cmd={stockfish_path()}','proto=uci',
                 'option.UCI_LimitStrength=true',f'option.UCI_Elo={elo}','option.Threads=1',
                 '-each',f'tc={args.tc}','timemargin=1000',
                 '-games','2','-rounds',str(args.games//2),'-repeat',
                 '-openings',f'file={args.openings.resolve()}','format=pgn','order=random',
                 '-srand','1234','-concurrency',str(args.concurrency),'-maxmoves',str(args.max_moves),
                 '-pgnout',str(pgn),'-ratinginterval','10']
        print(f'Stockfish UCI Elo {elo} | {args.games} games | policy only depth=1',flush=True)
        if args.dry_run:
            import shlex
            print(shlex.join(command));continue
        (out/f'command-{elo}.json').write_text(json.dumps(command,indent=2))
        with (out/f'stockfish-{elo}.log').open('w') as log:
            process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,env=env)
            try:
                for line in process.stdout:
                    print(line,end='',flush=True);log.write(line);log.flush()
                if process.wait():raise RuntimeError('Cute Chess failed; inspect log')
            except BaseException:
                process.terminate()
                try:process.wait(timeout=10)
                except subprocess.TimeoutExpired:process.kill();process.wait()
                raise
        results[elo]=summarize(pgn)
        from evaluation.elo.estimate_elo import estimate_elo_from_results
        estimate=estimate_elo_from_results({target:(v['wins'],v['draws'],v['losses']) for target,v in results.items()})
        summary=dict(model=str(args.model_path.resolve()),depth=1,strategy='policy',stockfish=engine_id,
                     tc=args.tc,concurrency=args.concurrency,results=results,estimated_elo=estimate,
                     scale='Relative to Stockfish UCI Elo targets; not a Lichess/FIDE rating')
        (out/'summary.json').write_text(json.dumps(summary,indent=2))
    if not args.dry_run:print(f'Results: {out}')


if __name__=='__main__':main()
