"""Replay the same one-field defect and the recorded repairs in both languages."""

from __future__ import annotations

import argparse
import ast
import inspect
import json
import sys
from itertools import product
from pathlib import Path
from typing import Callable, Iterable, Iterator

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from ainative.core import LangError, Program
from ainative.editing import patch
from experiments.visits.baseline import Event, count_visits

EXAMPLE = ROOT / "examples" / "visits"
ORDERS = ("A", "B")
VISITS = ("1", "2")
STAGES = ("original", "corrupted", "repaired")
Runner = Callable[[list[Event]], int]
Case = tuple[list[Event], int]


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def corrupt_graph(source: dict) -> dict:
    program = Program(source)  # Program owns a copy.
    node = program.nodes.get("visits", {})
    if node.get("op") != "unique" or node["params"]["keys"] != ["order", "visit"]:
        raise ValueError("The original graph must deduplicate visits by order and visit.")
    node["params"]["keys"] = ["order"]
    return program.source


def safe_field(node: ast.expr) -> ast.Subscript:
    if not (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name) and node.value.id == "event"
        and isinstance(node.slice, ast.Constant)
        and node.slice.value in ("order", "visit", "failed")
    ):
        raise ValueError("A Python key must use direct event field lookups.")
    # Build fresh syntax from a known field name. No submitted AST enters the compiler.
    return ast.Subscript(value=ast.Name(id="event", ctx=ast.Load()),
                         slice=ast.Constant(node.slice.value), ctx=ast.Load())


def safe_key(text: str) -> ast.expr:
    node = ast.parse(text.strip(), mode="eval").body
    if isinstance(node, ast.Tuple):
        if not node.elts:
            raise ValueError("A tuple key must contain at least one event field.")
        return ast.Tuple(elts=[safe_field(field) for field in node.elts], ctx=ast.Load())
    return safe_field(node)


def python_variants(repair: str) -> dict[str, Runner]:
    """Corrupt one expression of the baseline, then replace it with the recorded repair."""
    module = ast.parse(inspect.getsource(count_visits))
    comprehensions = [node for node in ast.walk(module) if isinstance(node, ast.SetComp)]
    original_key = safe_key('(event["order"], event["visit"])')
    if len(comprehensions) != 1 or ast.dump(comprehensions[0].elt) != ast.dump(original_key):
        raise ValueError("The baseline must contain its original composite set key.")
    target = comprehensions[0]

    def replace_element(key: str) -> Runner:
        target.elt = ast.copy_location(safe_key(key), target.elt)
        scope = {"__builtins__": {}, "len": len, "list": list, "Event": Event, "int": int}
        code = compile(ast.fix_missing_locations(module), "<local count_visits>", "exec")
        exec(code, scope)
        return scope["count_visits"]

    corrupted = replace_element('event["order"]')
    repaired = replace_element(repair)
    return {"original": count_visits, "corrupted": corrupted, "repaired": repaired}


def exhaustive_cases() -> Iterator[Case]:
    alphabet = list(product(ORDERS, VISITS, (False, True)))
    for length in range(4):
        for sequence in product(alphabet, repeat=length):
            events = [Event(order=o, visit=v, failed=f) for o, v, f in sequence]
            # Scan for each possible pair independently of either deduplication algorithm.
            expected = sum(
                any(e["failed"] and e["order"] == order and e["visit"] == visit for e in events)
                for order, visit in product(ORDERS, VISITS)
            )
            yield events, expected


def graph_runner(source: dict) -> Runner:
    program = Program(source)
    return lambda events: program.run({"events": events})


def score(runners: dict[str, dict[str, Runner]], cases: Iterable[Case]) -> dict:
    successes = {arm: {stage: 0 for stage in STAGES} for arm in runners}
    total = exposes_defect = unexpected = 0
    for events, expected in cases:
        if type(expected) is not int:
            raise ValueError("Each expected visit count must be an integer.")
        total += 1
        order_only = len({event["order"] for event in events if event["failed"]})
        exposes_defect += order_only != expected
        for arm, variants in runners.items():
            for stage, run in variants.items():
                actual = run(events)
                successes[arm][stage] += type(actual) is int and actual == expected
                target = order_only if stage == "corrupted" else expected
                unexpected += type(actual) is not int or actual != target
    return {"total": total, "exposes_defect": exposes_defect,
            "successes": successes, "unexpected_outcomes": unexpected}


def replay(original: dict, corrupted: dict) -> dict:
    contract = read_json(EXAMPLE / "contract.json")
    repaired = patch(corrupted, read_json(HERE / "graph-repair.json"), contract)
    runners = {
        "graph": {
            "original": graph_runner(original),
            "corrupted": graph_runner(corrupted),
            "repaired": graph_runner(repaired),
        },
        "python": python_variants((HERE / "python-repair.txt").read_text(encoding="utf-8")),
    }
    visible = score(runners, ((c["inputs"]["events"], c["expected"]) for c in contract["cases"]))
    exhaustive = score(runners, exhaustive_cases())
    reproduced = (
        visible["exposes_defect"] > 0 and visible["unexpected_outcomes"] == 0
        and exhaustive["total"] == 585 and exhaustive["exposes_defect"] == 88
        and exhaustive["unexpected_outcomes"] == 0
    )
    return {"visible": visible, "exhaustive": exhaustive, "reproduced": reproduced}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-broken", type=Path, metavar="PATH",
                        help="write the corrupted graph to a new file and exit")
    args = parser.parse_args()
    try:
        original = read_json(EXAMPLE / "program.json")
        corrupted = corrupt_graph(original)
        if args.export_broken is not None:
            document = json.dumps(corrupted, indent=2, ensure_ascii=False) + "\n"
            with args.export_broken.open("x", encoding="utf-8") as output:
                output.write(document)
            print(json.dumps({"exported": str(args.export_broken)}))
            return 0
        report = replay(original, corrupted)
    except (OSError, ValueError, SyntaxError) as error:
        detail = error.as_dict() if isinstance(error, LangError) else str(error)
        report = {"reproduced": False, "error": detail}
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if report["reproduced"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
