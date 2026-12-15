import json
from pathlib import Path
import subprocess
import sys
import time

import pytest
from runtime.job_supervisor import status, locked, atomic_json
from runtime.training_process import DurableProcess


def wait_status(directory, states, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = status(directory)
        if value and value['state'] in states:
            return value
        time.sleep(.05)
    raise AssertionError(f'Job did not reach {states}: {status(directory)}')


def launch_detached(directory, lock, child_code):
    code = f'''from pathlib import Path
from runtime.training_process import DurableProcess
import sys
DurableProcess([sys.executable, '-u', '-c', {child_code!r}], Path({str(directory)!r}), Path({str(lock)!r}), None)
'''
    subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1], check=True, timeout=5)


def test_job_survives_parent_exit_and_records_result(tmp_path):
    directory, lock = tmp_path / 'run', tmp_path / 'shared.lock'
    launch_detached(directory, lock, "import time; time.sleep(.4); print('finished after API exit')")
    result = wait_status(directory, {'completed'})
    assert result['returncode'] == 0
    assert 'finished after API exit' in (directory / 'process.log').read_text()
    assert not locked(lock)


def test_recovered_job_stop_and_exclusive_lock(tmp_path):
    directory, lock = tmp_path / 'run', tmp_path / 'shared.lock'
    launch_detached(directory, lock, 'import time; time.sleep(30)')
    try:
        wait_status(directory, {'running'})
        assert locked(lock)
        with pytest.raises(RuntimeError, match='Another managed job'):
            DurableProcess([sys.executable, '-c', 'pass'], tmp_path / 'other', lock, None)
    finally:
        (directory / 'stop.request').touch()
    assert wait_status(directory, {'stopped'})['returncode'] != 0
    assert not locked(lock)


def test_supervisor_crash_receipt_is_interrupted(tmp_path):
    atomic_json(tmp_path / 'process.json', {'state': 'running'})
    assert status(tmp_path)['state'] == 'interrupted'


def test_durable_stdout_and_failure(tmp_path):
    job = DurableProcess([sys.executable, '-u', '-c', "print('diagnostic'); raise SystemExit(7)"], tmp_path / 'run', tmp_path / 'engine.lock', None)
    assert ''.join(job.stdout) == 'diagnostic\n'
    assert job.wait(timeout=5) == 7


def test_stdout_preserves_fragmented_metrics_unicode_and_final_line(tmp_path):
    directory = tmp_path / 'run'
    directory.mkdir()
    # Resuming must skip old bytes, even when their character count differs.
    (directory / 'process.log').write_text('old diagnostic: șah\n', encoding='utf-8')
    code = """import os, time
os.write(1, b'{"training_metrics": ')
time.sleep(.3)
os.write(1, b'{"epoch": 1}}\\n')
os.write(1, b'\\xc8')
time.sleep(.3)
os.write(1, b'\\x99ah\\nlast diagnostic')
"""
    job = DurableProcess([sys.executable, '-u', '-c', code], directory, tmp_path / 'engine.lock', None)
    try:
        lines = list(job.stdout)
        assert lines == ['{"training_metrics": {"epoch": 1}}\n', 'șah\n', 'last diagnostic']
        assert json.loads(lines[0])['training_metrics']['epoch'] == 1
        assert job.wait(timeout=5) == 0
    finally:
        if job.poll() is None:
            job.terminate()
            job.wait(timeout=10)
