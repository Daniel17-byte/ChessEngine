"""Benchmark real positions, including legal policy agreement and value drift."""
import argparse
import copy
import csv
import json
import itertools
import random
import statistics
import time

import chess
import torch
from config import paths
from core.chess_ai import _fast_encode, move_list
from models.accelerated import Runtime, Half, directory, signature, export
from models.chess_net import load_chessnet_auto
from models.inference import prepare_inference
from models.production_models import DEFAULT_MODEL, model_path


def build(name, model, path):
    if name in ('onnx','int8','coreml'):
        export(model, path, name)
        return Runtime(name, path, model.n_moves).eval(), 'cpu'
    device = 'mps' if name.startswith('mps') else 'cpu'
    net = copy.deepcopy(model).to(device)
    return (Half(net).eval() if name.endswith('fp16') else net), device


@torch.inference_mode()
def measure(net, device, inputs, legal, baseline, repeats):
    times = {}
    agreement = 1.
    error = 0.
    for size in (1,16,32,64,128):
        x = inputs[:size].to(device)
        def predict():
            p,v = net(x)
            return p.cpu(),v.cpu()
        p,v = predict()
        if not (torch.isfinite(p).all() and torch.isfinite(v).all()):
            raise ValueError('Nonfinite predictions')
        choice = p.masked_fill(~legal[:size], -torch.inf).argmax(1)
        agreement = min(agreement, (choice == baseline[0][:size]).float().mean().item())
        error = max(error, (v-baseline[1][:size]).abs().max().item())
        samples = []
        for _ in range(repeats):
            start = time.perf_counter()
            predict()
            samples.append(1000*(time.perf_counter()-start))
        times[size] = round(statistics.median(samples), 3)
    return dict(ms=times, agreement=agreement, max_value_error=error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--threads',type=int,default=8)
    parser.add_argument('--repeats',type=int,default=5)
    parser.add_argument('--model',default=DEFAULT_MODEL)
    args = parser.parse_args()
    torch.set_num_threads(args.threads)
    path = model_path(args.model)
    model = prepare_inference(load_chessnet_auto(path,len(move_list),'cpu'),'cpu')
    if args.repeats < 1:
        parser.error('Use at least one repeat')
    reference = paths.OUTPUTS/'benchmarks/miguel_agreement_games/stockfish.csv'
    if reference.is_file():
        with reference.open() as f:
            boards = [chess.Board(row['fen']) for row in itertools.islice(csv.DictReader(f),128)]
        if len(boards) != 128:
            raise ValueError('Incomplete position sample')
    else:
        rng = random.Random(190612)
        boards = []
        while len(boards) < 128:
            b = chess.Board()
            for _ in range(rng.randint(24,56)):
                if b.is_game_over():
                    break
                b.push(rng.choice(list(b.legal_moves)))
            if not b.is_game_over():
                boards.append(b)
    inputs = torch.stack([torch.from_numpy(_fast_encode(b)) for b in boards])
    legal = torch.zeros((len(boards),len(move_list)),dtype=torch.bool)
    indices = {u:i for i,u in enumerate(move_list)}
    for i,b in enumerate(boards):
        for move in b.legal_moves:
            legal[i,indices[move.uci()]]=True
    with torch.inference_mode():
        p,v = model(inputs)
        baseline = (p.masked_fill(~legal,-torch.inf).argmax(1),v)
    results = {}
    names = ['torch','fp16','onnx','int8','coreml']
    if torch.backends.mps.is_available():
        names.extend(['mps','mps-fp16'])
    for name in names:
        try:
            net,device = build(name,model,path)
            results[name] = measure(net,device,inputs,legal,baseline,args.repeats)
        except Exception as exc:
            results[name] = {'error':str(exc)[:400]}
        print(name,results[name],flush=True)
    ref = results['torch']['ms']
    winner = 'torch'
    for name,row in results.items():
        if ('error' not in row and row['agreement']==1. and row['max_value_error']<=.001
                and row['ms'][1]<=ref[1]*1.15 and row['ms'][32]<ref[32]*.95
                and row['ms'][32]<results[winner]['ms'][32]):
            winner = name
    folder = directory(path)
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'benchmark.json').write_text(json.dumps(dict(signature=signature(),recommended=winner,
        results=results),indent=2))
    print(folder,winner)


if __name__ == '__main__':
    main()
