def sum_group(group: list[int]) -> int:
    zero = 0
    subtotal = zero
    for value in group:
        positive = zero < value
        with_value = subtotal + value
        subtotal = with_value if positive else zero
    return subtotal


def solve(groups: list[list[int]], offset: int) -> int:
    total = offset
    for group in groups:
        total += sum_group(group)
    return total
