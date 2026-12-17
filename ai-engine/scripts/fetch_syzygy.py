"""Run from ai-engine with python -m scripts.fetch_syzygy --pieces 5."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import tempfile
import urllib.request

import chess.syzygy
from config import paths as layout

BASE = 'https://tablebase.lichess.ovh/tables/standard/'


def digest(stream, out=None):
    checksum = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        checksum.update(chunk)
        if out is not None:
            out.write(chunk)
    return checksum.hexdigest()


def install(path, expected):
    if path.exists():
        with path.open('rb') as src:
            if digest(src) == expected:
                return
        print(f'Preserving alternate version of {path.name}', flush=True)
    group = '6' if len(path.stem) == 7 else '3-4-5'
    kind = 'wdl' if path.suffix == '.rtbw' else 'dtz'
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            with urllib.request.urlopen(f'{BASE}{group}-{kind}/{path.name}', timeout=90) as src:
                if digest(src, out) != expected:
                    raise ValueError(f'Checksum failed: {path}')
            out.close()
            if path.exists():
                backup = path.with_name(path.name + '.previous')
                backup.hardlink_to(path)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pieces', type=int, choices=(4, 5, 6), default=4)
    args = parser.parse_args()
    folder = Path(os.getenv('SYZYGY_PATH', layout.RESOURCES / 'syzygy'))
    folder.mkdir(parents=True, exist_ok=True)
    names = sorted({name + ext for name in chess.syzygy.tablenames(piece_count=args.pieces)
                    for ext in ('.rtbw', '.rtbz')})
    with urllib.request.urlopen(BASE + 'sha256', timeout=30) as resp:
        checks = {name: sha for sha, name in (line.decode().split() for line in resp)}
    jobs = [(folder / name, checks[name]) for name in names]
    with ThreadPoolExecutor(4) as pool:
        for i, _ in enumerate(pool.map(lambda job: install(*job), jobs), 1):
            if i % 25 == 0 or i == len(jobs):
                print(f'{i}/{len(jobs)} verified', flush=True)


if __name__ == '__main__':
    main()
