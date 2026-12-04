def solve(booked: int, capacity: int, buffer: int, fallback: int) -> int:
    free_slots = capacity - booked
    remaining = free_slots - booked
    over_capacity = free_slots < buffer
    return fallback if over_capacity else remaining
