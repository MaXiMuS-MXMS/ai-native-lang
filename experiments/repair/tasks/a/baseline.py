def solve(base: int, units: int, fee: int, floor: int) -> int:
    usage_charge = units * fee
    quoted_total = base + usage_charge
    below_floor = usage_charge < floor
    return floor if below_floor else quoted_total
