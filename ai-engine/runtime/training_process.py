"""Single-process training lifecycle shared by the admin runners."""
import subprocess
import threading
import sys
import time
from pathlib import Path
from runtime.job_supervisor import atomic_json, lock_file, status


class TrainingProcess:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop_requested = threading.Event()
        self.process = None
        self.directory = None
        self.resource_lock = None

    def prepare(self, directory=None, resource_lock=None):
        self.stop_requested.clear()
        self.directory = Path(directory) if directory else None
        self.resource_lock = resource_lock

    def launch(self, *args, **kwargs):
        with self.lock:
            if self.stop_requested.is_set():
                raise RuntimeError("Training stopped before process startup")
            self.process = (DurableProcess(args[0], self.directory, self.resource_lock, kwargs.get("cwd"))
                            if self.directory else subprocess.Popen(*args, **kwargs))
            return self.process

    def stop(self):
        self.stop_requested.set()
        with self.lock:
            process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
            # Do not depend on another stdout line to finish stopping.
            threading.Thread(target=self._reap, args=(process,), daemon=True).start()

    @staticmethod
    def _reap(process):
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def check_exit(self, process):
        if not self.stop_requested.is_set() and process.returncode != 0:
            raise RuntimeError(f"Training process exited with code {process.returncode}")

    def finish(self):
        with self.lock:
            process = self.process
            self.process = None
        if process is not None and process.poll() is None:
            process.terminate()
            self._reap(process)


class DurableProcess:
    def __init__(self, command, directory, resource_lock, cwd):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        shared = lock_file(resource_lock)
        local = None
        try:
            local = lock_file(self.directory / 'process.lock')
            (self.directory / 'stop.request').unlink(missing_ok=True)
            log = self.directory / 'process.log'
            self.offset = log.stat().st_size if log.exists() else 0
            atomic_json(self.directory / 'command.json', {'command': [str(arg) for arg in command], 'cwd': str(Path(cwd or Path.cwd()).resolve())})
            atomic_json(self.directory / 'process.json', {'state': 'starting'})
            self.supervisor = subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name('job_supervisor.py')), '--directory', str(self.directory),
                 '--lock-fds', f'{shared.fileno()},{local.fileno()}'],
                pass_fds=(shared.fileno(), local.fileno()), start_new_session=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            shared.close()
            if local: local.close()
        self.stdout = self.lines()

    @property
    def returncode(self):
        record = status(self.directory)
        if not record or record['state'] in ('starting', 'running'): return None
        return record.get('returncode') if record.get('returncode') is not None else -1

    def poll(self): return self.returncode

    def wait(self, timeout=None):
        started = time.monotonic()
        while self.poll() is None:
            if timeout is not None and time.monotonic() - started >= timeout:
                raise subprocess.TimeoutExpired('managed job', timeout)
            time.sleep(.05)
        remaining = None if timeout is None else max(0, timeout - (time.monotonic() - started))
        self.supervisor.wait(timeout=remaining)
        return self.returncode

    def terminate(self): (self.directory / 'stop.request').touch()
    def kill(self): self.terminate()  # Supervisor owns escalation and the process group.

    def lines(self):
        path = self.directory / 'process.log'
        while not path.exists() and self.poll() is None: time.sleep(.05)
        if not path.exists(): return
        # A regular file can reach EOF halfway through a write (including a UTF-8
        # character). Only expose complete lines to the metrics parser.
        with path.open('rb') as source:
            source.seek(self.offset)
            pending = b''
            while True:
                line = source.readline()
                if line:
                    pending += line
                    if pending.endswith(b'\n'):
                        yield pending.decode('utf-8', errors='replace')
                        pending = b''
                elif self.poll() is not None:
                    pending += source.read()
                    for final_line in pending.splitlines(keepends=True):
                        yield final_line.decode('utf-8', errors='replace')
                    return
                else: time.sleep(.05)
