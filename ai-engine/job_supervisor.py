"""POSIX durable job supervision. Control via a per-run stop file, never a saved PID."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time


def atomic_json(path, value):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def lock_file(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open('a+')
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise RuntimeError('Another managed job is using the engine')
    return handle


def locked(path):
    if not Path(path).exists(): return False
    try:
        handle = lock_file(path)
    except RuntimeError:
        return True
    handle.close()
    return False


def status(directory):
    directory = Path(directory)
    try:
        record = json.loads((directory / 'process.json').read_text())
    except (OSError, ValueError):
        return None
    if record['state'] in ('starting', 'running') and not locked(directory / 'process.lock'):
        return {**record, 'state': 'interrupted', 'message': 'Supervisor stopped before recording an exit status'}
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--lock-fds', required=True)
    args = parser.parse_args()
    directory = args.directory
    spec = json.loads((directory / 'command.json').read_text())
    # Inherited lock descriptors remain open throughout the child lifetime.
    handles = [int(value) for value in args.lock_fds.split(',')]
    child = None
    cancelled = False
    try:
        with (directory / 'process.log').open('a') as log:
            if (directory / 'stop.request').exists():
                cancelled = True
                code = None
            else:
                child = subprocess.Popen(spec['command'], cwd=spec['cwd'], stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True, pass_fds=tuple(handles))
                atomic_json(directory / 'process.json', {'state': 'running', 'started_at': time.time()})
                while child.poll() is None:
                    if (directory / 'stop.request').exists():
                        cancelled = True
                        os.killpg(child.pid, signal.SIGTERM)
                        try: child.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            os.killpg(child.pid, signal.SIGKILL)
                            child.wait()
                        break
                    time.sleep(.1)
                code = child.wait()
        atomic_json(directory / 'process.json', {
            'state': 'stopped' if cancelled else 'completed' if code == 0 else 'failed',
            'returncode': code, 'finished_at': time.time()})
    except BaseException as exc:
        if child is not None and child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        atomic_json(directory / 'process.json', {'state': 'failed', 'returncode': -1, 'message': str(exc), 'finished_at': time.time()})
    finally:
        for fd in handles: os.close(fd)


if __name__ == '__main__': main()
