"""Install only the three/four-man regular Syzygy files, verifying Git blob IDs."""
from config import paths as layout
import concurrent.futures
import hashlib
import json
from pathlib import Path
import urllib.request
import chess.syzygy


def install(item):
    path = layout.RESOURCES / 'syzygy' / item['name']
    if path.exists():
        data = path.read_bytes()
    else:
        with urllib.request.urlopen(item['download_url'], timeout=40) as response:
            data = response.read()
    assert_blob = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
    if assert_blob != item['sha']:
        raise ValueError(f'Checksum failed: {path}')
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        path.write_bytes(data)


if __name__ == '__main__':
    names = {name + ext for name in chess.syzygy.tablenames(piece_count=4)
             for ext in ('.rtbw', '.rtbz')}
    with urllib.request.urlopen('https://api.github.com/repos/niklasf/python-chess/contents/data/syzygy/regular',timeout=30) as resp:
        files = [x for x in json.load(resp) if x['name'] in names]
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        list(pool.map(install, files))
    print(len(files), 'verified tables, missing:', names - {x['name'] for x in files})
