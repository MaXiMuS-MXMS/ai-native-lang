"""Replay native slice encodings and the separate named-port check with Gemini."""

import argparse
import hashlib
import json
import sys
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from ainative.core import Program
from ainative.editing import dependency_slice, patch
from ainative.slice_format import compact_slice, expand_slice
from experiments.locality.fixtures import fixture


def canonical(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")


def measure():
    total = {"slices": 0, "expanded_bytes": 0, "compact_bytes": 0}
    for arm, task in product(("graph-local", "python-local"), "ab"):
        graph, _, _ = fixture(task)
        program = Program(graph)
        run = json.loads((HERE / "runs" / f"{arm}-{task}.json").read_bytes())
        for event in run["events"]:
            request = event["request"]
            if request["op"] != "read":
                continue
            view = dependency_slice(program, [request["target"]], depth=request["depth"], limit=request["limit"])
            encoded = compact_slice(view)
            if canonical(expand_slice(encoded)) != canonical(view):
                raise ValueError(f"Round trip changed a slice in {arm}-{task}.")
            total["slices"] += 1
            total["expanded_bytes"] += len(canonical(view))
            total["compact_bytes"] += len(canonical(encoded))
    return total


def packet(probe):
    program = Program(probe["program"])
    case = probe["public"]
    encoded = compact_slice(dependency_slice(program, [program.output], depth=4, limit=12))
    return ("Gemini, пишет Фил, Codex. Проверь новый формат на одной программе. "
            "Ниже полный срез вычислений. Предложи одну адресную правку к исходной программе. "
            "Ответь только JSON с полями path (массив ID), section (args), field (имя порта), before и after (ID источников). "
            "Не запускай программу.\n" + probe["requirement"] + "\nInput " + canonical(case["inputs"]).decode()
            + f"\nExpected {case['expected']}. Observed {program.run(case['inputs'])}. Output ID {program.output}.\n"
            + canonical(encoded).decode())


def check_probe(probe):
    first = json.loads((HERE / "gemini-edit.json").read_bytes())
    public = probe["public"]
    suite = {"version": 1, "cases": [{"id": "public", **public}]}
    base = Program(probe["program"])
    edited = Program(patch(probe["program"], first, suite))
    heldout = exposed = passed = 0
    for rush, price, fee in product((False, True), range(13), range(7)):
        inputs = {"rush": rush, "base": price, "fee": fee}
        if inputs == public["inputs"]:
            continue
        expected = 2 * price + fee * (1 + int(rush))
        heldout += 1
        exposed += base.run(inputs) != expected
        passed += edited.run(inputs) == expected
    return {"packet_sha256": hashlib.sha256(packet(probe).encode("utf-8")).hexdigest(),
            "heldout": heldout, "exposed": exposed, "passed": passed}


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--packet", action="store_true", help="print the exact separate Gemini request")
    probe = json.loads((HERE / "compact-probe.json").read_bytes())
    if args.parse_args().packet:
        sys.stdout.buffer.write(packet(probe).encode("utf-8"))
    else:
        check = check_probe(probe)
        print(json.dumps({"representation": measure(), "gemini_probe": check}, indent=2))
        raise SystemExit(0 if check["passed"] == check["heldout"] else 1)
