from typing import TypedDict


class Reading(TypedDict):
    value: int
    low: int
    high: int


def solve(readings: list[Reading]) -> int:
    count = 0
    for reading in readings:
        value = reading["value"]
        low = reading["low"]
        high = reading["high"]
        below = value < low
        above = high < low
        outside = below or above
        count += int(outside)
    return count
