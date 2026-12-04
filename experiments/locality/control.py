"""Replay one reader's decisions against both renderers with identical node exposure."""

from experiments.locality.reader import Session


def matched_reads(task, events):
    pair = {language: Session(task, language + "-local") for language in ("graph", "python")}
    prefix = 0
    latest = {language: session.metrics() for language, session in pair.items()}
    for event in events:
        for session in pair.values():
            session.step(event["request"])
        graph, python = pair["graph"], pair["python"]
        if (graph.last_ids != python.last_ids or graph.opened != python.opened or graph.visible != python.visible
                or graph.rows != python.rows or graph.denials != python.denials):
            break
        prefix += 1
        latest = {language: session.metrics() for language, session in pair.items()}
    return {
        "matched_requests": prefix, "all_matched": prefix == len(events),
        "distinct_definitions": latest["graph"]["opened"],
        "delivered_rows": latest["graph"]["rows"],
        "response_bytes": {language: metrics["bytes"] for language, metrics in latest.items()},
    }
