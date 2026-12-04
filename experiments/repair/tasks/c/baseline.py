from typing import TypedDict


class Row(TypedDict):
    amount: int
    fee: int
    credit: int


def net_amount(row: Row) -> int:
    amount = row["amount"]
    fee = row["fee"]
    credit = row["credit"]
    after_fee = amount - fee
    return after_fee + amount


def solve(rows: list[Row]) -> list[int]:
    return [net_amount(row) for row in rows]
