"""Read Prometheus text format (the replies of /metrics) into numbers. Standard library only."""
from __future__ import annotations

import math
import re

_LINE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)(?:\s+\d+)?$')
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


def parse(text: str) -> list:
    """The samples of a reply as [(name, labels dict, value)]. Comment lines and bad lines are skipped.

    A value that is NaN or infinite is skipped too: no dashboard figure comes from it."""
    samples = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = _LINE.match(line)
        if not match:
            continue
        name, labels, raw = match.groups()
        try:
            value = float(raw)
        except ValueError:
            continue
        if not math.isfinite(value):
            continue
        samples.append((name, dict(_LABEL.findall(labels or '')), value))
    return samples


def gauge(samples: list, name: str, **labels):
    """The value of the first sample called `name` whose labels include `labels`, or None."""
    for sample_name, sample_labels, value in samples:
        if sample_name == name and all(sample_labels.get(k) == v for k, v in labels.items()):
            return value
    return None


def total(samples: list, name: str):
    """The sum of every sample called `name` (all label sets), or None when there is none."""
    values = [value for sample_name, _, value in samples if sample_name == name]
    return sum(values) if values else None
