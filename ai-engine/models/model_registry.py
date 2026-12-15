"""Immutable model snapshots with an atomically replaced active/previous pointer."""
from config import paths as layout
import hashlib
import json
import os
import shutil
import tempfile
import threading
from pathlib import Path
from datetime import datetime, timezone

import torch
from models.chess_net import ChessNet


def digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def validate_weights(path, mapping):
    moves = json.loads(Path(mapping).read_text())
    try:
        weights = torch.load(path, map_location='cpu', weights_only=True)
    except Exception as exc:
        raise ValueError('Could not read model weights') from exc
    if not isinstance(weights, dict) or not weights:
        raise ValueError('Expected a non-empty model state dictionary')
    if any(not isinstance(value, torch.Tensor) or not torch.isfinite(value).all() for value in weights.values()):
        raise ValueError('Model contains invalid or non-finite tensors')
    with torch.random.fork_rng(devices=[]):
        model = ChessNet(len(moves)).eval()
        model.load_state_dict(weights, strict=True)
        with torch.no_grad():
            policy, value = model(torch.zeros(1, 18, 8, 8))
        if not torch.isfinite(policy).all() or not torch.isfinite(value).all():
            raise ValueError('Model inference produced non-finite output')


class ModelRegistry:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.directory = (layout.OUTPUTS if self.root == layout.ROOT else self.root) / 'model_registry'
        self.manifest = self.directory / 'active.json'
        self.mapping = layout.MAPPING if self.root == layout.ROOT else self.root / 'move_mapping.json'
        self.fallback = (layout.PRODUCTION if self.root == layout.ROOT else self.root) / 'danibot.pth'
        self.lock = threading.Lock()

    def state(self):
        if not self.manifest.exists():
            return {'active': None, 'previous': None, 'fallback': 'danibot.pth'}
        return json.loads(self.manifest.read_text())

    def snapshot_path(self, entry):
        sha = entry.get('sha256', '')
        if len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
            raise ValueError('Invalid model snapshot identifier')
        path = self.directory / (sha + '.pth')
        if entry['mapping_sha256'] != digest(self.mapping):
            raise ValueError('Move mapping has changed since the model was registered')
        if not path.is_file() or digest(path) != sha:
            raise ValueError('Model snapshot is missing or damaged')
        return path

    def active_path(self):
        state = self.state()
        return self.snapshot_path(state['active']) if state['active'] else self.fallback

    def snapshot(self, source, run_id, variant):
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=self.directory, suffix='.pth')
        os.close(fd)
        try:
            shutil.copyfile(source, temporary)
            validate_weights(temporary, self.mapping)
            sha = digest(temporary)
            target = self.directory / (sha + '.pth')
            with open(temporary, 'rb') as file:
                os.fsync(file.fileno())
            os.replace(temporary, target)
            return {'sha256': sha, 'mapping_sha256': digest(self.mapping), 'run_id': run_id,
                    'variant': variant, 'registered_at': datetime.now(timezone.utc).isoformat()}
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def write(self, state):
        fd, temporary = tempfile.mkstemp(dir=self.directory, suffix='.json')
        try:
            with os.fdopen(fd, 'w') as output:
                json.dump(state, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.manifest)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def verify_training_mapping(self, checkpoint):
        try:
            state = torch.load(checkpoint, map_location='cpu', weights_only=True)
            if state.get('contract', {}).get('mapping_sha256') != digest(self.mapping):
                raise ValueError('Candidate was trained with a different or unrecorded move mapping')
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError('Cannot verify the candidate training checkpoint') from exc

    def promote(self, source, run_id, variant):
        with self.lock:
            state = self.state()
            candidate = self.snapshot(source, run_id, variant)
            previous = state['active']
            if previous:
                self.snapshot_path(previous)
            elif (self.fallback).exists():
                previous = self.snapshot(self.fallback, None, 'legacy')
            if previous and previous['sha256'] == candidate['sha256']:
                raise ValueError('These weights are already active')
            state = {'active': candidate, 'previous': previous, 'fallback': None}
            self.write(state)
            return state

    def rollback(self):
        with self.lock:
            state = self.state()
            previous = state['previous']
            if previous is None:
                raise ValueError('No previous model is available')
            self.snapshot_path(previous)
            validate_weights(self.snapshot_path(previous), self.mapping)
            updated = {'active': previous, 'previous': state['active'], 'fallback': None}
            self.write(updated)
            return updated
