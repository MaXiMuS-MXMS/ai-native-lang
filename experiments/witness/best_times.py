"""Reproduce the two contract-compatible repairs to the best-times fold."""

import argparse
import json
import sys
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ainative.core import Program
from ainative.editing import patch, verify
from ainative.witness import find_witness


def build():
    example = ROOT / "examples" / "best-times"
    original = json.loads((example / "program.json").read_text(encoding="utf-8"))
    contract = json.loads((example / "contract.json").read_text(encoding="utf-8"))
    path = ["result", "best_time", "next_best"]
    broken = Program(original)
    target = broken.bodies["result"].bodies["best_time"].nodes["next_best"]
    if target["args"]["else"] != "best":
        raise ValueError("The reference fold changed.")
    target["args"]["else"] = "time"
    edit = {"path": path, "section": "args", "field": "else", "before": "time"}

    # One athlete, zero to two runs, every time/finish combination.
    runs = [{"time": time, "finished": finished}
            for time, finished in product((1, 2), (False, True))]
    athletes = [[list(history)] for length in range(3)
                for history in product(runs, repeat=length)]
    return {
        "base": broken.source, "left": {**edit, "after": "best"},
        "right": {**edit, "after": "zero"}, "contract": contract,
        "domain": {"version": 1, "inputs": {"athletes": athletes}},
    }


def best_times(inputs):
    """Score only finished runs with positive times, independently of the IR."""
    return [min((r["time"] for r in runs if r["finished"] and r["time"] > 0),
                default=0) for runs in inputs["athletes"]]


def demonstrate(data):
    result = find_witness(**data, budget=21)
    if result["status"] != "divergent":
        raise AssertionError(result)
    case = result["witness"]
    expected = best_times(case["inputs"])
    contract = data["contract"]
    extended = {**contract, "cases": [*contract["cases"], {
        "id": "keep_best_after_unfinished_run",
        "inputs": case["inputs"], "expected": expected,
    }]}
    reports = {}
    for side in ("left", "right"):
        candidate = Program(patch(data["base"], data[side], contract))
        observed = candidate.run(case["inputs"])
        if case[side] != {"value": observed}:
            raise AssertionError("Witness replay mismatch for " + side)
        reports[side] = verify(candidate, extended)
    if not reports["left"]["ok"] or reports["right"]["passed"] != 4:
        raise AssertionError(reports)
    return {"search": result, "independent_expected": expected,
            "with_witness_case": reports}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path,
                        help="also create a new directory with the five CLI input files")
    args = parser.parse_args()
    data = build()
    report = demonstrate(data)
    if args.export:
        args.export.mkdir(parents=True, exist_ok=False)
        for name, value in data.items():
            (args.export / (name + ".json")).write_text(
                json.dumps(value, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
