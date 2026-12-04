"""Finite typed input domains and budgeted orders for comparing graph programs."""

from __future__ import annotations

from bisect import bisect_left
from collections import deque
from collections.abc import Iterable, Iterator
from copy import deepcopy
from math import prod
from random import Random
from typing import Any

from .core import LangError, Program, _at, _check_value, _fields
from .editing import _json_key


def validate_search(strategy: str, seed: int, budget: int) -> None:
    if strategy not in ("directed", "uniform"):
        raise LangError("INVALID_WITNESS", "Expected directed or uniform.", path="/strategy")
    if type(seed) is not int:
        raise LangError("INVALID_WITNESS", "Expected an integer seed.", path="/seed")
    if type(budget) is not int or budget < 0:
        raise LangError("INVALID_WITNESS", "Expected a nonnegative integer budget.", path="/budget")


def _uniform_indices(size: int, count: int, seed: int) -> Iterator[int]:
    # Draw from the remaining prefix of a virtual Fisher-Yates array. Only
    # positions moved by previous draws need storage, even if size > sys.maxsize.
    rng = Random(seed)
    swaps = {}
    remaining = size
    for _ in range(count):
        position = rng.randrange(remaining)
        index = swaps.get(position, position)
        remaining -= 1
        last = swaps.pop(remaining, remaining)
        if position != remaining:
            swaps[position] = last
        yield index


def _distance(number: int, targets: list[int]) -> int:
    if not targets:
        return abs(number)
    right = bisect_left(targets, number)
    if right == 0:
        return targets[0] - number
    if right == len(targets):
        return number - targets[-1]
    return min(targets[right] - number, number - targets[right - 1])


def _richness(value: Any, targets: set[int]) -> tuple[int, int, int]:
    """Prefer collections with more structure, boundary values and varied data."""
    pending = [value]
    leaves = set()
    size = 0
    while pending:
        item = pending.pop()
        size += 1
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            pending.extend(item.values())
        else:
            leaves.add((type(item), item))
    hits = sum(kind is int and number in targets for kind, number in leaves)
    return size, hits, len(leaves)


def _axis_order(values: list[Any], hints: list[int], boundaries: set[int]) -> list[int]:
    indices = range(len(values))
    if len(values) == 1 or type(values[0]) is bool:
        return list(indices)
    if type(values[0]) is int:
        edges = {min(values), max(values), -1, 0, 1}

        def priority(index: int) -> tuple[int, int, int, int]:
            value = values[index]
            distance = _distance(value, hints)
            if hints and distance <= 1:
                return 0, distance, abs(value), value
            if value in edges:
                return 1, abs(value), 0, value
            return 2, distance, abs(value), value

        return sorted(indices, key=priority)

    if isinstance(values[0], str):
        ordered = sorted(indices, key=lambda i: len(values[i]), reverse=True)
    else:
        ordered = sorted(indices, key=lambda i: _richness(values[i], boundaries), reverse=True)
    # Alternate rich and simple values so empty or minimal inputs surface early.
    ends = deque(ordered)
    order = []
    while ends:
        order.append(ends.popleft())
        if ends:
            order.append(ends.pop())
    return order


class Domain:
    """A Cartesian product indexed by sorted input names, last input varying fastest."""

    def __init__(self, program: Program, spec: dict[str, Any]):
        _fields(spec, ("version", "inputs"), "", code="INVALID_DOMAIN")
        if type(spec["version"]) is not int or spec["version"] != 1:
            raise LangError("INVALID_DOMAIN", "Expected domain version 1.", path="/version")
        types = program.source["inputs"]
        _fields(spec["inputs"], types, "/inputs", code="INVALID_DOMAIN")
        self._axes: list[tuple[str, list[Any]]] = []
        for name in sorted(types):
            path = _at("/inputs", name)
            values = spec["inputs"][name]
            if not isinstance(values, list) or not values:
                raise LangError("INVALID_DOMAIN", "Expected a nonempty array of values.", path=path)
            seen = set()
            for index, value in enumerate(values):
                pointer = _at(path, index)
                try:
                    _check_value(value, types[name], pointer)
                except LangError as error:
                    raise LangError("INVALID_DOMAIN", "Invalid value for this input.",
                                    path=error.details["path"], cause=error.as_dict()) from error
                key = _json_key(value)
                if key in seen:
                    raise LangError("INVALID_DOMAIN", "Repeated value for this input.", path=pointer)
                seen.add(key)
            self._axes.append((name, deepcopy(values)))
        self.size = prod(len(values) for _, values in self._axes)

    def at(self, index: int) -> dict[str, Any]:
        """Return a detached, validated input assignment for a flat domain index."""
        if type(index) is not int or not 0 <= index < self.size:
            raise LangError("INVALID_DOMAIN", "Domain index out of range.", path="/index")
        items = []
        for name, values in reversed(self._axes):
            index, digit = divmod(index, len(values))
            items.append((name, deepcopy(values[digit])))
        return dict(reversed(items))

    def indices(self, strategy: str, seed: int, *, budget: int, hints: Iterable[int]) -> Iterator[int]:
        """Produce up to budget distinct indices; larger budgets extend the same prefix."""
        validate_search(strategy, seed, budget)
        count = min(self.size, budget)
        if count == 0:
            return iter(())
        if strategy == "uniform":
            return _uniform_indices(self.size, count, seed)
        return (index for _, index in zip(range(count), self._directed(hints)))

    def _directed(self, hints: Iterable[int]) -> Iterator[int]:
        try:
            numbers = tuple(hints)
        except TypeError as error:
            raise LangError("INVALID_WITNESS", "Expected integer search hints.", path="/hints") from error
        if any(type(number) is not int for number in numbers):
            raise LangError("INVALID_WITNESS", "Expected integer search hints.", path="/hints")
        targets = sorted(set(numbers))
        boundaries = {number + offset for number in targets for offset in (-1, 0, 1)}
        axes = []
        first = 0
        stride = 1
        for _, values in reversed(self._axes):
            if len(values) > 1:
                order = _axis_order(values, targets, boundaries)
                first += order[0] * stride
                axes.append((order, stride))
                stride *= len(values)
        yield first
        if not axes:
            return
        axes.reverse()

        def step(axis: int, rank: int) -> int:
            order, stride = axes[axis]
            return (order[rank] - order[rank - 1]) * stride

        # A rank vector is a unique nondecreasing sequence of axis increments.
        # Visit by total rank. Replacing the last increment with the next axis
        # visits a sibling at this depth. Appending an increment visits a child.
        # Each expansion enqueues at most two entries, independently of arity.
        pending = deque([(0, 1, first + step(0, 1))])
        while pending:
            axis, rank, index = pending.popleft()
            yield index
            following = axis + 1
            if following < len(axes):
                next_step = step(following, 1)
                pending.appendleft((following, 1, index - step(axis, rank) + next_step))
            if rank + 1 < len(axes[axis][0]):
                pending.append((axis, rank + 1, index + step(axis, rank + 1)))
            elif following < len(axes):
                pending.append((following, 1, index + next_step))
