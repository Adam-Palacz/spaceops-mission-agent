"""Frozen synthetic stand-in split for the AV6 lab comparison.

The series is a slow sine with Gaussian noise. Validation and test each carry
four injected events: a spike, a level shift, a slow drift, and a noise burst.
One training, validation, and test point is missing. The seed and offsets are
fixed; ``split_digest`` lets a test detect any change. This is not mission
data and a score on it says nothing about OPSSAT-AD.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass

SPLIT_ID = "syn-frozen-v1"
SEED = 20261222
LENGTH = 400
_VALIDATION_EVENTS = (
    ("spike", 60, 1),
    ("level_shift", 120, 20),
    ("drift", 220, 30),
    ("noise_burst", 320, 15),
)
_TEST_EVENTS = (
    ("level_shift", 50, 20),
    ("noise_burst", 140, 15),
    ("spike", 250, 1),
    ("drift", 300, 30),
)


@dataclass(frozen=True)
class Segment:
    values: tuple[float | None, ...]
    labels: tuple[bool, ...]
    events: tuple[tuple[str, int, int], ...]


@dataclass(frozen=True)
class SyntheticSplit:
    train: Segment
    validation: Segment
    test: Segment


def _segment(
    rng: random.Random, events: tuple[tuple[str, int, int], ...], missing: int
) -> Segment:
    values: list[float | None] = []
    labels = [False] * LENGTH
    for index in range(LENGTH):
        value = 10.0 + 0.5 * math.sin(2.0 * math.pi * index / 50) + rng.gauss(0, 0.1)
        for kind, start, width in events:
            if not start <= index < start + width:
                continue
            labels[index] = True
            if kind == "spike":
                value += 2.0
            elif kind == "level_shift":
                value += 1.2
            elif kind == "drift":
                value += 1.6 * (index - start + 1) / width
            else:
                value += rng.gauss(0, 0.8)
        values.append(round(value, 6))
    values[missing] = None
    ranges = tuple((kind, start, start + width - 1) for kind, start, width in events)
    return Segment(tuple(values), tuple(labels), ranges)


def frozen_split() -> SyntheticSplit:
    rng = random.Random(SEED)
    return SyntheticSplit(
        train=_segment(rng, (), 17),
        validation=_segment(rng, _VALIDATION_EVENTS, 200),
        test=_segment(rng, _TEST_EVENTS, 200),
    )


def split_digest(split: SyntheticSplit) -> str:
    payload = [
        [segment.values, segment.labels, segment.events]
        for segment in (split.train, split.validation, split.test)
    ]
    return hashlib.sha256(json.dumps(payload).encode("utf-8")).hexdigest()
