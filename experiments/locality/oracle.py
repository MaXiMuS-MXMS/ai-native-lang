"""Independent expected results and deterministic held-out inputs for the locality tasks."""

from collections.abc import Iterator
from itertools import chain, product


Case = tuple[dict[str, int], int]
Triple = tuple[int, int, int]
SIGNED = (-5, -1, 0, 4)
OFFSETS = (-1, 0, 1)


def _route_total(k: int, weight: int, distance: int, reserve: int) -> int:
    span = distance + k
    metered = (weight + distance) * k + span
    insured = (reserve - distance) * k + reserve + weight
    return max(metered, insured) - (weight - k) * span


def _route_edges(k: int) -> Iterator[Triple]:
    # These three factors can independently be negative, zero, or positive.
    for weight_offset, span, reserve_gap in product(OFFSETS, repeat=3):
        distance = span - k
        yield k + weight_offset, distance, distance + reserve_gap

    # At d = -2w-1, r = -3w-1, metered and insured agree for every k.
    # Changing (d, r) by (step, 2*step) makes their difference exactly -step.
    for weight, step in product((-6, 0, k, k + 3), OFFSETS):
        yield weight, -2 * weight - 1 + step, -3 * weight - 1 + 2 * step


def _channel_total(k: int, signal: int, reference: int, drift: int) -> int:
    width = drift + k
    projection = (signal - reference) * k
    sample = projection + (reference + drift) * width
    correction = -width if projection < signal + drift - k else k * width
    return sample + correction


def _channel_edges(k: int) -> Iterator[Triple]:
    # Exercise width, reference + drift, and signal - reference around zero.
    for width, bias_factor, signal_gap in product(OFFSETS, repeat=3):
        drift = width - k
        reference = bias_factor - drift
        yield reference + signal_gap, reference, drift

    pairs = ((-6, -6), (-3, 4), (0, 0), (2, -5), (7, 7), (k, k - 1))
    for signal, reference in pairs:
        equal_drift = (signal - reference) * k - signal + k
        for step in OFFSETS:
            yield signal, reference, equal_drift + step


_TASKS = {
    "a": (
        ("route", "weight", "distance", "reserve"), (8, 15, 7, 12),
        _route_edges, _route_total,
    ),
    "b": (
        ("channel", "signal", "reference", "drift"), (3, 10, 9, 2),
        _channel_edges, _channel_total,
    ),
}


def cases(task: str, selector: int | None = None) -> Iterator[Case]:
    """Yield (inputs, expected integer) for all 12 selectors or one chosen selector."""
    task = task.lower()
    if task not in _TASKS:
        raise ValueError(f"Unknown locality task {task!r}")
    if selector is not None and (type(selector) is not int or selector not in range(12)):
        raise ValueError(f"Selector must be in 0..11, got {selector!r}")
    fields, public, edges, evaluate = _TASKS[task]
    branches = range(12) if selector is None else (selector,)
    for branch in branches:
        k = branch + 1
        # A shared grid lets the same scalar inputs be checked across selectors.
        points = chain(product(SIGNED, repeat=3), edges(k))
        for coordinates in dict.fromkeys(points):
            point = (branch, *coordinates)
            if point != public:
                yield dict(zip(fields, point, strict=True)), evaluate(k, *coordinates)
