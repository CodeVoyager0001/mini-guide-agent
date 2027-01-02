"""Turn-local sliding window of tool requests and observed progress."""

from collections import deque
import json


def canonical(value):
    if isinstance(value, dict):
        return {k: canonical(v) for k, v in sorted(value.items()) if v is not None}
    if isinstance(value, list):
        return [canonical(v) for v in value]
    if isinstance(value, str):
        return " ".join(value.split())
    if type(value) is float and value.is_integer():
        return int(value)
    return value


class LoopDetector:
    def __init__(self, window=8, repeats=2, stalls=3):
        if (
            not 2 <= window <= 64
            or not 2 <= repeats <= window
            or not 2 <= stalls <= window
        ):
            raise ValueError("invalid_window")
        self.calls = deque(maxlen=window)
        self.observations = deque(maxlen=window)
        self.repeats = repeats
        self.stalls = stalls

    def request(self, name, args):
        normalized = canonical(args)
        for k in ("keywords", "negative"):
            if isinstance(normalized.get(k), list):
                normalized[k] = sorted(set(normalized[k]))
        key = (name, json.dumps(normalized, ensure_ascii=False, sort_keys=True))
        self.calls.append(key)
        sequence = list(self.calls)
        for period in range(1, len(sequence) // self.repeats + 1):
            if sequence[-period * self.repeats :] == sequence[-period:] * self.repeats:
                return "repeat" if period == 1 else f"cycle_{period}"
        return ""

    def observe(self, name, rows, error=""):
        identities = frozenset(
            str(r.get("chunk_id") or r.get("product_id")) for r in rows
        )
        self.observations.append((name, identities, error))
        recent = list(self.observations)[-self.stalls :]
        if len(recent) == self.stalls:
            if all(r[2] for r in recent):
                return "consecutive_errors"
            if not any(r[2] for r in recent) and len(set(recent)) == 1:
                return "no_progress"
        return ""
