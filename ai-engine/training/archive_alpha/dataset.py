"""Versioned PGN -> CSV cache, preserving ArchiveAlpha game/chunk ordering."""
import csv
import hashlib
import json
import os
from pathlib import Path
import tempfile
import chess
import chess.pgn
import numpy as np
import torch


def prepare_csv(pgn, destination, move2idx, min_elo, seed, val_fraction, legal_mask):
    from training.archive_alpha.trainer import eligible_headers, game_is_validation
    source, target = Path(pgn).resolve(), Path(destination).resolve()
    if source == target:
        raise ValueError('Prepared CSV must be separate from the source PGN')
    stat = source.stat()
    identity = dict(version=1, source=str(source), size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                    mapping=hashlib.sha256(json.dumps(move2idx,sort_keys=True).encode()).hexdigest(),
                    min_elo=min_elo, seed=seed, val_fraction=val_fraction, legal_mask=legal_mask)
    manifest = target.with_suffix(target.suffix + '.meta.json')
    if target.exists() and manifest.exists():
        saved = json.loads(manifest.read_text())
        if saved.get('identity') == identity and saved.get('csv_size') == target.stat().st_size and saved.get('csv_mtime_ns') == target.stat().st_mtime_ns:
            print(f'Prepared CSV reused: {target} ({saved["positions"]} positions)',flush=True)
            return target, saved
    target.parent.mkdir(parents=True,exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=target.parent,prefix=target.name+'.')
    counts={'train':[], 'val':[]}; positions=0
    try:
        with os.fdopen(fd,'w',newline='') as output, source.open(encoding='utf-8',errors='replace') as stream:
            writer=csv.writer(output)
            writer.writerow(['GameId','FEN','Move','Result','Split','LegalIndices'])
            game_id=-1
            while True:
                offset=stream.tell(); headers=chess.pgn.read_headers(stream)
                if headers is None: break
                game_id+=1
                if not eligible_headers(headers,min_elo): continue
                stream.seek(offset); game=chess.pgn.read_game(stream)
                if game is None or game.errors: continue
                split='val' if game_is_validation(game_id,seed,val_fraction) else 'train'
                board=game.board(); n=0
                for move in game.mainline_moves():
                    if move.uci() in move2idx:
                        legal=' '.join(str(move2idx[m.uci()]) for m in board.legal_moves if m.uci() in move2idx) if legal_mask else ''
                        writer.writerow([game_id,board.fen(en_passant='fen'),move.uci(),headers['Result'],split,legal]);n+=1
                    board.push(move)
                if not n: writer.writerow([game_id,'','',headers['Result'],split,''])
                counts[split].append(n);positions+=n
                if sum(map(len,counts.values())) % 1000 == 0:
                    print(f'Preparing CSV: {sum(map(len,counts.values()))} games / {positions} positions',flush=True)
            output.flush();os.fsync(output.fileno())
        if source.stat().st_mtime_ns != stat.st_mtime_ns or source.stat().st_size != stat.st_size:
            raise ValueError('PGN changed during preparation; retry with a stable source')
        os.replace(temporary,target)
        saved=dict(identity=identity, positions=positions, game_positions=counts,
                   csv_size=target.stat().st_size,csv_mtime_ns=target.stat().st_mtime_ns)
        fd, meta_temp=tempfile.mkstemp(dir=target.parent,prefix=manifest.name+'.')
        try:
            with os.fdopen(fd,'w') as stream: json.dump(saved,stream);stream.flush();os.fsync(stream.fileno())
            os.replace(meta_temp,manifest)
        finally:
            if os.path.exists(meta_temp): os.unlink(meta_temp)
        return target,saved
    finally:
        if os.path.exists(temporary):os.unlink(temporary)


def steps_per_epoch(metadata, chunk_size, batch_size):
    counts=metadata['game_positions']['train']
    return sum((sum(counts[i:i+chunk_size])+batch_size-1)//batch_size for i in range(0,len(counts),chunk_size))


def csv_chunks(path, chunk_size, move2idx, split, legal_mask, n_moves, skip_chunks=0, executor=None, workers=1):
    from training.common.encoding import encode_board_array
    from training.archive_alpha.trainer import _result_to_value
    rows=[]; games=0; last_game=None; skipped_games=skip_chunks*chunk_size
    def tensors():
        if not rows:return None,None,None,None,games
        if executor is None:
            x,y,v,m = encode_rows((rows,move2idx,legal_mask,n_moves))
        else:
            size=max(1,(len(rows)+workers-1)//workers)
            parts=list(executor.map(encode_rows, [(rows[i:i+size],move2idx,legal_mask,n_moves) for i in range(0,len(rows),size)]))
            x,y,v=(np.concatenate([part[j] for part in parts]) for j in range(3))
            m=np.concatenate([part[3] for part in parts]) if legal_mask else None
        return torch.from_numpy(x),torch.from_numpy(y),torch.from_numpy(v),torch.from_numpy(m) if m is not None else None,games
    with Path(path).open(newline='') as stream:
        for row in csv.DictReader(stream):
            if row['Split']!=split:continue
            if row['GameId']!=last_game:
                if games==chunk_size:
                    yield tensors(); rows=[]; games=0
                last_game=row['GameId']
                if skipped_games:
                    skipped_games-=1
                    skipping=True
                else:
                    skipping=False; games+=1
            if not skipping and row['FEN']:rows.append(row)
        if games:yield tensors()


def encode_rows(job):
    from training.common.encoding import encode_board_array
    from training.archive_alpha.trainer import _result_to_value
    rows,move2idx,legal_mask,n_moves=job
    x=np.empty((len(rows),18,8,8),dtype=np.uint8)
    y=np.empty(len(rows),dtype=np.int64);v=np.empty(len(rows),dtype=np.float32)
    masks=np.zeros((len(rows),n_moves),dtype=bool) if legal_mask else None
    for i,row in enumerate(rows):
        board=chess.Board(row['FEN']);x[i]=encode_board_array(board)
        y[i]=move2idx[row['Move']];v[i]=_result_to_value(row['Result'],board.turn)
        if masks is not None:
            indices=[int(value) for value in row['LegalIndices'].split()]
            if y[i] not in indices or any(j<0 or j>=n_moves for j in indices):
                raise ValueError('Invalid legal mask in prepared CSV; rebuild cache')
            masks[i,indices]=True
    return x,y,v,masks


def init_data_worker():
    torch.set_num_threads(1)
