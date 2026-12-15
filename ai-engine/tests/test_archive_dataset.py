import json
from pathlib import Path
import chess
import chess.pgn
import numpy as np
import torch
from training.archive_alpha.dataset import prepare_csv,csv_chunks,steps_per_epoch
from training.archive_alpha.trainer import read_game_chunks


def fixture(tmp_path):
    pgn=tmp_path/'games.pgn';mapping={};games=[]
    for i in range(12):
        game=chess.pgn.Game();game.headers.update(Result='1-0',WhiteElo='2400',BlackElo='2400')
        node=game
        for uci in ('e2e4','e7e5','g1f3','b8c6'):
            mapping.setdefault(uci,len(mapping));node=node.add_variation(chess.Move.from_uci(uci))
        games.append(str(game))
    pgn.write_text('\n\n'.join(games));return pgn,mapping


def test_cache_matches_pgn_tensors_and_resume(tmp_path):
    pgn,mapping=fixture(tmp_path)
    csv,meta=prepare_csv(pgn,tmp_path/'cache.csv',mapping,2350,1234,.2,True)
    for split in ('train','val'):
        direct=list(read_game_chunks(pgn,2,mapping,split=split,val_fraction=.2,seed=1234,legal_mask=True,n_moves=4,min_elo=2350))
        cached=list(csv_chunks(csv,2,mapping,split,True,4))
        assert len(direct)==len(cached)
        for a,b in zip(direct,cached):
            assert a[-1]==b[-1]
            for x,y in zip(a[:-1],b[:-1]):assert torch.equal(x,y)
        resumed=list(csv_chunks(csv,2,mapping,split,True,4,skip_chunks=1))
        for a,b in zip(cached[1:],resumed): assert torch.equal(a[0],b[0])
    assert steps_per_epoch(meta,2,3)==sum((len(x[0])+2)//3 for x in csv_chunks(csv,2,mapping,'train',True,4))
    modified=csv.stat().st_mtime_ns
    prepare_csv(pgn,csv,mapping,2350,1234,.2,True)
    assert csv.stat().st_mtime_ns==modified


def test_filter_change_rebuilds_cache(tmp_path):
    pgn,mapping=fixture(tmp_path)
    csv,meta=prepare_csv(pgn,tmp_path/'cache.csv',mapping,2350,1234,0,False)
    assert meta['positions']==48
    _,meta=prepare_csv(pgn,csv,mapping,2500,1234,0,False)
    assert meta['positions']==0


def test_pgn_checkpoint_resumes_identically_with_csv(tmp_path,monkeypatch):
    import sys
    import training.archive_alpha.trainer as aa
    pgn,mapping=fixture(tmp_path)
    monkeypatch.chdir(tmp_path)
    from config import paths
    monkeypatch.setattr(paths, "MAPPING", tmp_path / "move_mapping.json")
    (tmp_path/'move_mapping.json').write_text(json.dumps(list(mapping)))
    class Tiny(torch.nn.Module):
        def __init__(self,n):
            super().__init__();self.p=torch.nn.Parameter(torch.randn(n));self.v=torch.nn.Parameter(torch.tensor(.2))
        def forward(self,x): return self.p.expand(len(x),-1),self.v.expand(len(x),1)
    monkeypatch.setattr(aa,'ChessNet',Tiny)
    base=['ArchiveAlpha.py','--pgn',str(pgn),'--epochs','1','--chunk-size','2','--batch-size','3',
          '--device','cpu','--threads','1','--val-games','0','--prefetch','0','--checkpoint-every-chunks','1','--no-promotion-match']
    def run(name,extra):
        monkeypatch.setattr(sys,'argv',base+['--model-path',name+'.pth','--checkpoint-path',name+'.pt']+extra)
        aa.main()
    run('full',['--no-prepared-csv','--no-resume'])
    save=aa.save_resume_state
    def interrupted(*args,**kwargs):
        save(*args,**kwargs)
        raise InterruptedError('Simulated stop after committed chunk')
    monkeypatch.setattr(aa,'save_resume_state',interrupted)
    import pytest
    with pytest.raises(InterruptedError):run('resumed',['--no-prepared-csv','--no-resume'])
    monkeypatch.setattr(aa,'save_resume_state',save)
    run('resumed',['--resume'])
    a=torch.load('full.pth',weights_only=True);b=torch.load('resumed.pth',weights_only=True)
    for key in a:assert torch.equal(a[key],b[key])
