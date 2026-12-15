"""Run the supported threaded HTTP/WebSocket server on macOS/Linux."""
import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bind', default='127.0.0.1:5050', help='Listen address; use 0.0.0.0:5050 inside Docker')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    os.chdir(root)
    os.execv(sys.executable, [sys.executable, '-m', 'gunicorn', '--config', str(root / 'config/gunicorn.conf.py'),
                             '--bind', args.bind, 'api.app:app'])


if __name__ == '__main__':
    main()
