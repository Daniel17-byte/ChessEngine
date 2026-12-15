"""Atomic, per-run metadata and bounded history for a single API worker."""
import csv
import json
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


class RunStore:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.Lock()

    def write(self, record):
        directory = self.root / record['id']
        directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=directory, suffix='.tmp')
        try:
            with os.fdopen(fd, 'w') as output:
                json.dump(record, output, allow_nan=False)
                output.flush()
                os.fsync(output.fileno())
            os.replace(name, directory / 'run.json')
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def create(self, strategy, config):
        record = {'id': uuid.uuid4().hex, 'strategy': strategy, 'config': config,
                  'status': 'running', 'started_at': now(), 'finished_at': None, 'metrics': {}}
        with self.lock:
            self.write(record)
        return record

    def read(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch(r'[0-9a-f]{32}', run_id):
            raise ValueError('Invalid run ID')
        return json.loads((self.root / run_id / 'run.json').read_text())

    def record_metrics(self, run_id, metrics, event):
        with self.lock:
            record = self.read(run_id)
            series = record.get('series', [])
            key = (event['phase'], event['epoch'], event.get('rows'))
            series = [point for point in series if (point['phase'], point['epoch'], point.get('rows')) != key]
            series.append(event)
            record.update(metrics=metrics, series=series[-2000:])
            self.write(record)

    def update(self, run_id, **changes):
        with self.lock:
            path = self.root / run_id / 'run.json'
            record = json.loads(path.read_text())
            record.update(changes)
            self.write(record)
        return record

    def recover_metrics(self, run_id, events):
        """Merge one log snapshot atomically; repeated polls do not rewrite it."""
        with self.lock:
            record = self.read(run_id)
            metrics = record.get('metrics', {}).copy()
            points = {(p['phase'], p['epoch'], p.get('rows')): p
                      for p in record.get('series', [])}
            for event in events:
                metrics.update(event)
                points[(event['phase'], event['epoch'], event.get('rows'))] = event
            series = list(points.values())[-2000:]
            if metrics != record.get('metrics', {}) or series != record.get('series', []):
                record.update(metrics=metrics, series=series)
                self.write(record)
            return metrics

    def history(self, limit=50):
        records = []
        for path in self.root.glob('*/run.json'):
            try:
                record = json.loads(path.read_text())
                record.pop("series", None)
                records.append(record)
            except (OSError, ValueError):
                continue  # One damaged entry must not hide all previous runs.
        return sorted(records, key=lambda item: item['started_at'], reverse=True)[:limit]


def datasets(root):
    result = []
    root = Path(root).resolve()
    folders = [root] + [root / "data" / name for name in ("raw", "processed", "labeled", "selfplay")]
    for path in sorted(file for folder in folders for file in folder.glob("*.csv")):
        if path.resolve() != path or not path.is_file():
            continue
        try:
            with path.open(newline='', encoding='utf-8') as source:
                columns = next(csv.reader(source), [])
            if {'FEN', 'Move'} <= set(columns):
                result.append({'name': path.relative_to(root).as_posix(), 'has_result': 'Result' in columns,
                               'has_game_id': 'GameId' in columns, 'has_prepared_split': 'Split' in columns,
                               'bytes': path.stat().st_size})
        except (OSError, UnicodeError, csv.Error):
            continue
    return result
