"""Replay the recorded reader submissions from the two author checkpoints."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from copy import deepcopy
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from ainative import drafts
from ainative.core import LangError, Program
from ainative.editing import verify

RETRY = "gemini-retry"
TASK_ARMS = {
    "energy": ("whole", "single", "fragment", "gemini", RETRY),
    "radix": ("whole", "single", "fragment"),
}
ALPHABET = (-3, -1, 0, 1, 3)
SHORT_LENGTHS = range(5)
MIXED = (7, -4, 0, -4, 11, -2, 0, 3, -9)
LONG_SEQUENCES = (
    MIXED,
    tuple(reversed(MIXED)),
    (-5, -2, -11, -2, -5, -4, -1, -8),
    (0, 0, 5, 0, 2, 15, 1, 0, 8, 0),
    tuple((index * 17 + 5) % 29 - 14 for index in range(47)),
)
Case = tuple[tuple[int, ...], int]

# These post-trial inputs are valid 4096-bit integers. None means that the
# mathematical output exceeds the language's documented integer magnitude.
INTEGER_MAGNITUDE_BITS = 4096
ENERGY_BOUNDARIES = (
    ("large_positive_then_negative", (2 ** 2048, -2), 4),
    ("negative_then_max_width_positive", (-2, 2 ** 4095), 4),
    ("max_width_positive_only", (2 ** 4095,), 0),
    ("representable_negative_square", (-(2 ** 2047),), 2 ** 4094),
    ("unrepresentable_negative_square", (-(2 ** 2048),), None),
)


def oracle(task: str, values: tuple[int, ...]) -> int:
    if task == "energy":
        return sum(value ** 2 for value in values if value < 0)
    if task == "radix":
        # Positional weights are independent of the graph's Horner recurrence.
        return sum(value * 3 ** place for place, value in enumerate(reversed(values)))
    raise ValueError(f"Unknown task {task!r}.")


def heldout_cases(task: str, contract: dict, input_name: str) -> list[Case]:
    open_inputs = set()
    for case in contract["cases"]:
        values = tuple(case["inputs"][input_name])
        if type(case["expected"]) is not int or case["expected"] != oracle(task, values):
            raise ValueError(f"Open case {case['id']!r} disagrees with the {task} oracle.")
        open_inputs.add(values)
    sequences = [values for length in SHORT_LENGTHS for values in product(ALPHABET, repeat=length)]
    sequences.extend(LONG_SEQUENCES)
    if len(set(sequences)) != len(sequences) or open_inputs.intersection(sequences):
        raise ValueError("Held-out inputs must be unique and disjoint from the open cases.")
    return [(values, oracle(task, values)) for values in sequences]


def compact_size(payload: object) -> int:
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return len(encoded.encode("utf-8"))


def nodes_including_bodies(nodes: list) -> Iterator[dict]:
    for node in nodes:
        yield node
        if node["op"] in ("map", "fold"):
            yield from nodes_including_bodies(node["params"]["body"]["nodes"])


def apply_edits(checkpoint: dict, edits: list, arm: str) -> dict:
    draft = deepcopy(checkpoint)
    for index, edit in enumerate(edits, 1):
        try:
            draft = drafts.fill(draft, edit)
        except LangError as error:
            raise LangError(error.code, error.message, **{**error.details, "write": index}) from error
        if arm == "single":
            concrete = sum(node["op"] != "hole" for node in nodes_including_bodies(edit["nodes"]))
            if concrete != 1:
                raise ValueError(f"Single-operation fill {index} must implement its target "
                                 "with exactly one operation plus any typed holes.")
    return drafts.finish(draft)


def checked_program(source: dict, signature: dict) -> Program:
    program = Program(source)
    if program.source["version"] != 2 or program.source["inputs"] != signature["inputs"]:
        raise ValueError("The submitted graph must use version 2 and the original input signature.")
    if program.node_types[program.output] != signature["output"]:
        raise ValueError("The submitted graph has the wrong output type.")
    return program


def open_score(verified: dict) -> dict:
    result = {"total": verified["total"], "passed": verified["passed"]}
    if verified["failures"]:
        result["first_failure"] = verified["failures"][0]
    return result


def score_heldout(program: Program, input_name: str, cases: list[Case]) -> dict:
    result = {"total": len(cases), "passed": 0}
    for values, expected in cases:
        inputs = {input_name: list(values)}
        try:
            actual = program.run(inputs)
        except LangError as error:
            mismatch = {"error": error.as_dict()}
        else:
            if type(actual) is int and actual == expected:
                result["passed"] += 1
                continue
            mismatch = {"actual": actual}
        if "first_failure" not in result:
            result["first_failure"] = {"inputs": inputs, "expected": expected, **mismatch}
    return result


def short_value(value: object) -> int | str:
    """Keep powers of two legible and avoid embedding huge integers in diagnostics."""
    if type(value) is not int:
        return type(value).__name__
    if value.bit_length() <= 53:
        return value
    magnitude = abs(value)
    if magnitude & (magnitude - 1) == 0:
        sign = "-" if value < 0 else ""
        return f"{sign}2^{magnitude.bit_length() - 1}"
    sign = "negative" if value < 0 else "positive"
    return f"{sign} {magnitude.bit_length()}-bit integer"


def boundary_observation(program: Program, name: str, values: tuple[int, ...],
                         expected: int | None) -> dict:
    try:
        actual = program.run({name: list(values)})
    except LangError as error:
        resource = error.details.get("resource")
        integer_limit = (error.code == "E_LIMIT" and resource == "integer_bits"
                         and error.details.get("limit") == INTEGER_MAGNITUDE_BITS)
        if integer_limit:
            outcome = "required_integer_limit" if expected is None else "premature_integer_limit"
        else:
            outcome = "unexpected_runtime_error"
        return {"outcome": outcome, "error": error.code, "resource": resource,
                "node": error.details.get("node")}
    if expected is None:
        outcome = "missing_integer_limit"
    elif type(actual) is int and actual == expected:
        outcome = "correct_value"
    else:
        outcome = "wrong_value"
    return {"outcome": outcome, "value": short_value(actual)}


def score_boundaries(program: Program, input_name: str) -> dict:
    observations = {
        label: boundary_observation(program, input_name, values, expected)
        for label, values, expected in ENERGY_BOUNDARIES
    }
    outcomes = [observation["outcome"] for observation in observations.values()]
    return {
        "total": len(outcomes),
        "passed": sum(outcome in ("correct_value", "required_integer_limit") for outcome in outcomes),
        "unexpected_runtime_errors": outcomes.count("unexpected_runtime_error"),
        "cases": observations,
    }


def replay_arm(path: Path, arm: str, checkpoint: dict, signature: dict, contract: dict,
               input_name: str, heldout: list[Case], *, energy_audit: bool = False) -> dict:
    result = {
        "ok": False,
        "open": {"total": len(contract["cases"]), "passed": None},
        "heldout": {"total": len(heldout), "passed": None},
    }
    try:
        raw = path.read_bytes()
        result["file_bytes"] = len(raw)
        submission = json.loads(raw.decode("utf-8"))
        if arm == "whole":
            writes = [submission]
        elif isinstance(submission, list) and submission:
            writes = submission
        else:
            raise ValueError("A fill submission must be a nonempty array of edits.")
        result["write_operations"] = len(writes)
        result["payload_bytes"] = sum(compact_size(write) for write in writes)
        source = submission if arm == "whole" else apply_edits(checkpoint, writes, arm)
        program = checked_program(source, signature)
        visible = verify(program, contract)
        result["open"] = open_score(visible)
        result["heldout"] = score_heldout(program, input_name, heldout)
        result["ok"] = visible["ok"] and result["heldout"]["passed"] == len(heldout)
        if energy_audit:
            result["boundary"] = score_boundaries(program, input_name)
    except LangError as error:
        result["error"] = error.as_dict()
        if error.code == "CONTRACT_FAILED":
            result["open"] = open_score(error.details["report"])
    except (OSError, ValueError) as error:
        result["error"] = str(error)
    return result


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def replay_task(task: str, arms: list[str]) -> dict:
    directory = HERE / task
    signature = read_json(directory / "signature.json")
    contract = read_json(directory / "contract.json")
    start = drafts.start(signature, contract)
    checkpoint = drafts.fill(start, read_json(directory / "author-edit.json"))
    input_name, = signature["inputs"]
    heldout = heldout_cases(task, contract, input_name)
    return {arm: replay_arm(directory / f"{arm}.json", arm, checkpoint, signature,
                            contract, input_name, heldout, energy_audit=task == "energy")
            for arm in arms}


def extract_energy_audit(energy: dict) -> dict:
    """Move observations and the subsequent retry out of the original trial scores."""
    retry = energy.pop(RETRY, None)
    original = {arm: row.pop("boundary", None) for arm, row in energy.items()}
    audit = {
        "ok": all(score is not None and score["unexpected_runtime_errors"] == 0
                  for score in original.values()),
        "integer_magnitude_limit_bits": INTEGER_MAGNITUDE_BITS,
        "cases": {
            label: {
                "input": [short_value(item) for item in values],
                "expected": ({"error": "E_LIMIT", "resource": "integer_bits"} if expected is None
                             else {"value": short_value(expected)}),
            } for label, values, expected in ENERGY_BOUNDARIES
        },
        "original": original,
    }
    if retry is not None:
        score = retry.get("boundary")
        retry["ok"] = retry["ok"] and score is not None and score["passed"] == score["total"]
        audit["gemini_after_feedback"] = retry
        audit["ok"] = audit["ok"] and retry["ok"]
    return audit


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=tuple(TASK_ARMS), help="replay only this task")
    parser.add_argument("--arm", choices=TASK_ARMS["energy"],
                        help="replay only this submission (gemini-retry selects the post-feedback edit)")
    args = parser.parse_args()
    if args.task and args.arm and args.arm not in TASK_ARMS[args.task]:
        parser.error(f"There is no {args.arm} submission for {args.task}.")
    results = {}
    for task, available in TASK_ARMS.items():
        if args.task and args.task != task:
            continue
        arms = [arm for arm in available if args.arm is None or arm == args.arm]
        if arms:
            try:
                results[task] = replay_task(task, arms)
            except (OSError, ValueError) as error:
                detail = error.as_dict() if isinstance(error, LangError) else str(error)
                results[task] = {arm: {"ok": False, "error": detail} for arm in arms}
    audit = extract_energy_audit(results["energy"]) if "energy" in results else None
    if results.get("energy") == {}:
        del results["energy"]
    ok = all(row["ok"] for arms in results.values() for row in arms.values())
    if audit is not None:
        ok = ok and audit["ok"]
    report = {
        "ok": ok,
        "measurements": {
            "write_operations": "Number of reader graph submissions or individual fill edits.",
            "payload_bytes": "Sum of UTF-8 bytes of each reader write encoded as compact JSON, "
                             "with literal Unicode, no array wrapper for a sequence, and no newline.",
            "file_bytes": "Size of the recorded submission file, including its formatting.",
        },
        "heldout_design": {
            "alphabet": ALPHABET, "short_lengths": list(SHORT_LENGTHS),
            "exhaustive_per_task": sum(len(ALPHABET) ** n for n in SHORT_LENGTHS),
            "long_per_task": len(LONG_SEQUENCES),
        },
        "tasks": results,
    }
    if audit is not None:
        report["post_trial_energy"] = audit
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
