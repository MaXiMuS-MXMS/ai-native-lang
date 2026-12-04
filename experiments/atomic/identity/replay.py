"""Replay Gemini's first submission and score every ordered pair of nine records."""

import json
import sys
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))

from ainative.core import LangError, Program
from ainative.editing import patch


def read(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def oracle_score(program):
    records = [{"legacy": legacy, "stable": stable}
               for legacy, stable in product((0, 7, 8), ("", "A", "B"))]
    passed = 0
    for a, b in product(records, repeat=2):
        expected = a["stable"] == b["stable"]
        passed += program.run({"a": a, "b": b}) is expected
    return {"passed": passed, "total": len(records) ** 2}


def main():
    source = read("program.json")
    contract = read("contract.json")
    batch = read("gemini.json")
    base = Program(source)
    singles = {}
    for edit in batch["edits"]:
        node, = edit["path"]
        try:
            patch(source, edit, contract)
        except LangError as error:
            singles[node] = {"code": error.code, "node": error.details.get("node")}
        else:
            singles[node] = None

    repaired = patch(source, batch, contract)
    reversed_batch = {**batch, "edits": list(reversed(batch["edits"]))}
    same_graph = patch(source, reversed_batch, contract) == repaired
    fixed = Program(repaired)
    case, = contract["cases"]
    public = {"before": base.run(case["inputs"]), "after": fixed.run(case["inputs"]),
              "expected": case["expected"]}
    original, joint = oracle_score(base), oracle_score(fixed)
    type_error = {"code": "E_TYPE", "node": "out"}
    ok = (public == {"before": True, "after": False, "expected": False}
          and singles == {"g17": type_error, "g42": type_error}
          and original == {"passed": 45, "total": 81} and joint == {"passed": 81, "total": 81}
          and same_graph)
    print(json.dumps({"ok": ok, "public_case": public, "single_edit_errors": singles,
                      "baseline_oracle": original, "joint_oracle": joint,
                      "reverse_order_same_graph": same_graph}, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
