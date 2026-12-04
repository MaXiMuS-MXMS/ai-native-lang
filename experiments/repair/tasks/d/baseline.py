from typing import TypedDict


class Movement(TypedDict):
    received: int
    shipped: int
    damaged: int


def solve(opening: int, rows: list[Movement]) -> int:
    balance = opening
    for row in rows:
        received = row["received"]
        shipped = row["shipped"]
        damaged = row["damaged"]
        net_deliveries = received - shipped
        change = net_deliveries - damaged
        balance = received + change
    return balance
