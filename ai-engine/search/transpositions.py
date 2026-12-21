"""Mapping adapter for the optional Rust neural transposition table."""
from collections.abc import MutableMapping

import chess


class Predictions(MutableMapping):
    def __init__(self, backend, capacity):
        self.table = backend(capacity)
        # Custom evaluation hooks sometimes use non-position keys.
        self.extra = {}

    def __len__(self):
        return len(self.table) + len(self.extra)

    def __iter__(self):
        yield from self.table.keys()
        yield from self.extra

    def get(self, key, default=None):
        if not isinstance(key, tuple) or len(key) != 11:
            return self.extra.get(key, default)
        result = self.table.get(key)
        if hasattr(result, "unpack"):
            return result.unpack(chess.Move)
        return default if result is None else result

    def __getitem__(self, key):
        result = self.get(key)
        if result is None:
            raise KeyError(key)
        return result

    def __setitem__(self, key, value):
        if isinstance(key, tuple) and len(key) == 11:
            self.table.put(key, value)
        else:
            self.extra[key] = value

    def __delitem__(self, key):
        if not isinstance(key, tuple) or len(key) != 11:
            del self.extra[key]
        elif not self.table.remove(key):
            raise KeyError(key)

    def clear(self):
        self.table.clear()
        self.extra.clear()

    def copy(self):
        return dict(self.items())
