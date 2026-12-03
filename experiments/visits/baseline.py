from typing import TypedDict


class Event(TypedDict):
    order: str
    visit: str
    failed: bool


def count_visits(events: list[Event]) -> int:
    return len({(event["order"], event["visit"]) for event in events if event["failed"]})
