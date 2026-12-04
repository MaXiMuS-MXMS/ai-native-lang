"""Deterministic, synthetic input/output pairs for the six repair tasks."""

from collections.abc import Iterable, Iterator
from itertools import product
from random import Random
from typing import TypeVar


Case = tuple[dict[str, object], int | list[int]]
Triple = tuple[int, int, int]
T = TypeVar("T")
SMALL = (-1, 0, 1)


def _short_sequences(alphabet: tuple[T, ...]) -> Iterator[tuple[T, ...]]:
    for length in range(3):
        yield from product(alphabet, repeat=length)


def _records(fields: tuple[str, str, str], entries: Iterable[Triple]) -> list[dict[str, int]]:
    return [dict(zip(fields, row, strict=True)) for row in entries]


def _quotes() -> Iterator[Case]:
    points = list(product(SMALL, repeat=4))
    for base, units, fee in ((-14, 5, 3), (12, -4, 4), (14, 0, -13), (0, -6, -2), (0, 8, -3)):
        subtotal = base + units * fee
        points.extend((base, units, fee, subtotal + gap) for gap in SMALL)
    rng = Random(35171)
    points.extend(tuple(rng.randint(-12, 12) for _ in range(4)) for _ in range(18))
    for base, units, fee, floor in points:
        inputs = {"base": base, "units": units, "fee": fee, "floor": floor}
        yield inputs, max(floor, base + units * fee)


def _capacity() -> Iterator[Case]:
    points = list(product(SMALL, repeat=4))
    boundaries = ((8, 3, 17), (8, -3, -9), (-4, 7, 11), (0, 5, -12), (9, 0, 14))
    for booked, buffer, fallback in boundaries:
        points.extend((booked, booked + buffer + gap, buffer, fallback) for gap in SMALL)
    rng = Random(44257)
    points.extend(tuple(rng.randint(-12, 12) for _ in range(4)) for _ in range(18))
    for booked, capacity, buffer, fallback in points:
        inputs = {"booked": booked, "capacity": capacity, "buffer": buffer, "fallback": fallback}
        available = capacity - booked - buffer
        yield inputs, fallback if available < 0 else available


def _ledger_sequences(seed: int) -> Iterator[tuple[Triple, ...]]:
    yield from _short_sequences(tuple(product((0, 1), repeat=3)))
    yield ((-5, -2, 4),)
    yield ((7, 0, 0), (0, 7, 0), (0, 0, 7))
    yield ((9, 5, 3), (-4, 6, 2), (9, 5, 3))
    yield ((-8, -7, -6), (0, 0, 0), (8, 7, 6))
    rng = Random(seed)
    for length in (3, 4, 5, 6) * 4:
        yield tuple(
            (rng.randint(-12, 12), rng.randint(-12, 12), rng.randint(-12, 12))
            for _ in range(length)
        )


def _credits() -> Iterator[Case]:
    for entries in _ledger_sequences(55291):
        inputs = {"rows": _records(("amount", "fee", "credit"), entries)}
        yield inputs, [amount - fee + credit for amount, fee, credit in entries]


def _stock() -> Iterator[Case]:
    for opening in (-9, 13):
        yield {"opening": opening, "rows": []}, opening
    for entries in _ledger_sequences(66403):
        delta = sum(received - shipped - damaged for received, shipped, damaged in entries)
        for opening in SMALL:
            rows = _records(("received", "shipped", "damaged"), entries)
            yield {"opening": opening, "rows": rows}, opening + delta


def _positive_totals() -> Iterator[Case]:
    tiny_groups = ((), (-1,), (0,), (1,))
    points = [(groups, offset) for groups in _short_sequences(tiny_groups) for offset in SMALL]
    points.extend([
        (((), (), ()), -6),
        (((-3, 0, -5), (), (-1, -6)), 11),
        (((-3, 0, 3), (3,), (), (3, -8)), -9),
        (((), (5, -7, 2), (), (1, 4), ()), 8),
        (((4, 4, 4, 4),), -3),
    ])
    rng = Random(77513)
    for length in (2, 3, 4) * 6:
        groups = tuple(
            tuple(rng.randint(-12, 12) for _ in range(rng.randint(0, 4)))
            for _ in range(length)
        )
        points.append((groups, rng.randint(-12, 12)))
    for groups, offset in points:
        inputs = {"groups": [list(group) for group in groups], "offset": offset}
        yield inputs, offset + sum(value for group in groups for value in group if value > 0)


def _reading_sequences() -> Iterator[tuple[Triple, ...]]:
    tiny = tuple(
        (value, low, high) for value, low, high in product((0, 1), repeat=3) if low <= high
    )
    yield from _short_sequences(tiny)
    for low, high in ((-8, -2), (-3, 4), (-4, -4), (5, 5), (2, 9)):
        values = (low - 1, low, (low + high) // 2, high, high + 1)
        for value in dict.fromkeys(values):
            yield ((value, low, high),)
        yield tuple((value, low, high) for value in values)
    rng = Random(88609)
    for length in (3, 4, 5, 6) * 4:
        readings = []
        for _ in range(length):
            low, high = sorted((rng.randint(-12, 12), rng.randint(-12, 12)))
            candidates = (low - 1, low, (low + high) // 2, high, high + 1, rng.randint(-15, 15))
            value = rng.choice(candidates)
            readings.append((value, low, high))
        yield tuple(readings)


def _excursions() -> Iterator[Case]:
    for entries in _reading_sequences():
        inputs = {"readings": _records(("value", "low", "high"), entries)}
        yield inputs, sum(value < low or value > high for value, low, high in entries)


def cases(task: str) -> Iterator[Case]:
    """Return a fresh iterator of (inputs, expected output) for the given task ID."""
    generators = {
        "a": _quotes,
        "b": _capacity,
        "c": _credits,
        "d": _stock,
        "e": _positive_totals,
        "f": _excursions,
    }
    if task not in generators:
        raise ValueError(f"Unknown repair task {task!r}")
    return generators[task]()
