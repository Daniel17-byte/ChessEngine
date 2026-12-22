"""One frozen network per queue. Only raw neural predictions cross tree boundaries."""
from collections import OrderedDict
from concurrent.futures import Future
from itertools import count
from queue import PriorityQueue, Empty
from threading import Lock, Thread
from time import monotonic

import numpy as np
import torch


class InferenceLane:
    """Per-search priority, sharing only raw network outputs with other games."""
    def __init__(self, queue, priority):
        self.queue, self.priority, self.model = queue, priority, queue.model

    def predict(self, keys, array, cancel=None):
        return self.queue.predict(keys, array, cancel, priority=self.priority)


class SharedInference:
    def __init__(self, model, device, *, capacity=256, wait_ms=.35, cache_size=2048):
        if capacity < 1 or wait_ms < 0 or cache_size < 0:
            raise ValueError('Invalid inference queue limits')
        self.model, self.device = model, device
        self.capacity, self.wait = capacity, wait_ms / 1000
        self.cache_size = cache_size
        self.cache = OrderedDict()
        self.multi_head = False
        self.queue = PriorityQueue(maxsize=32)
        self.sequence = count()
        self.lock = Lock()
        self.closed = False
        self.batches = self.rows = self.reused = 0
        self.worker = Thread(target=self._serve, name='mcts-inference', daemon=True)

    def __enter__(self):
        self.worker.start()
        return self

    def __exit__(self, *_):
        with self.lock:
            self.closed = True
            self.queue.put((float('inf'), next(self.sequence), None))
        self.worker.join()
        self.cache.clear()

    def lane(self, priority):
        return InferenceLane(self, priority)

    def predict(self, keys, array, cancel=None, *, priority=0):
        if not len(keys) or len(keys) != len(array):
            raise ValueError('Expected one key per input')
        future = Future()
        with self.lock:
            if self.closed or not self.worker.is_alive():
                raise RuntimeError('Inference queue inactive')
            # Bound priority inversion without starving slower correspondence games.
            rank = monotonic() - .010 * max(0, min(4, priority))
            self.queue.put((rank, next(self.sequence), (keys, array, cancel, future)))
        return future.result()

    def _serve(self):
        while True:
            rank, seq, job = self.queue.get()
            if job is None:
                return
            jobs = [(rank, seq, job)]
            count = len(job[0])
            until = monotonic() + self.wait
            closing = False
            while count < self.capacity:
                try:
                    rank, seq, job = self.queue.get(timeout=max(0., until - monotonic()))
                except Empty:
                    break
                if job is None:
                    closing = True
                    break
                jobs.append((rank, seq, job))
                count += len(job[0])
            try:
                jobs = [entry[2] for entry in sorted(jobs)]
                self._batch(jobs)
            except Exception as exc:
                for *_, future in jobs:
                    if not future.done():
                        future.set_exception(exc)
            if closing:
                return

    @torch.inference_mode()
    def _batch(self, jobs):
        pending, predictions, active = {}, {}, []
        for keys, array, cancel, future in jobs:
            if cancel is not None and cancel.is_set():
                future.set_exception(TimeoutError())
                continue
            for key, row in zip(keys, array):
                if key in self.cache:
                    predictions[key] = self.cache[key]
                    self.cache.move_to_end(key)
                    self.reused += 1
                elif key in pending:
                    self.reused += 1
                else:
                    pending[key] = row
            active.append((keys, cancel, future))

        missing = list(pending)
        for start in range(0, len(missing), self.capacity):
            keys = missing[start:start + self.capacity]
            inp = torch.from_numpy(np.stack([pending[k] for k in keys])).to(self.device)
            output = self.model(inp)
            self.multi_head = isinstance(output, tuple)
            heads = tuple(t.cpu() for t in (output if self.multi_head else (output,)))
            self.batches += 1
            self.rows += len(inp)
            for i, key in enumerate(keys):
                # Clone rows so a single popular opening cannot pin an entire batch.
                predictions[key] = tuple(head[i].clone() for head in heads)
                if self.cache_size:
                    self.cache[key] = predictions[key]
                    if len(self.cache) > self.cache_size:
                        self.cache.popitem(last=False)

        for keys, cancel, future in active:
            if cancel is not None and cancel.is_set():
                future.set_exception(TimeoutError())
                continue
            selected = tuple(torch.stack(rows) for rows in zip(*(predictions[k] for k in keys)))
            future.set_result(selected if self.multi_head else selected[0])
