"""Replay atomic field edits against simultaneous raw-JSON writes and a parcel-price oracle."""

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from itertools import combinations, permutations, product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ainative import find_witness
from ainative.core import LangError, Program
from ainative.editing import patch, verify


def json_text(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def equal(actual, expected, label):
    # JSON serialization distinguishes true, 1 and 1.0, including in compound values.
    if json_text(actual) != json_text(expected):
        raise ValueError(f"{label}: expected {expected!r}, got {actual!r}")


def packet(edits):
    return {"version": 1, "edits": list(edits)}


def raw_writes(source, edits):
    """Reference for disjoint, well-addressed fields. Stage every write before applying any."""
    # A JSON document can contain the same body in two places, including when a Python
    # caller built it from one shared object. The two occurrences have distinct addresses.
    candidate = json.loads(json.dumps(source))
    writes = []
    for edit in edits:
        path = edit["path"] if "path" in edit else [edit["node"]]
        scope = candidate
        for index, name in enumerate(path):
            node = next(node for node in scope["nodes"] if node["id"] == name)
            if index < len(path) - 1:
                scope = node["params"]["body"]
        fields = node[edit["section"]]
        field = edit["field"]
        equal(fields[field], edit["before"], f"reference guard at {path}, {field}")
        writes.append((fields, field, deepcopy(edit["after"])))
    for fields, field, value in writes:
        fields[field] = value
    return candidate


def graph_outcome(candidate, contract):
    try:
        program = Program(candidate)
        report = verify(program, contract)
    except LangError as error:
        return {"error": {"code": error.code, **error.details}}
    if not report["ok"]:
        return {"error": {"code": "CONTRACT_FAILED", "report": report}}
    return {"graph": program.source}


def patch_outcome(source, change, contract):
    original = json_text([source, change, contract])
    try:
        result = {"graph": patch(source, change, contract)}
    except LangError as error:
        result = {"error": {"code": error.code, **error.details}}
    if json_text([source, change, contract]) != original:
        raise ValueError(f"patch modified its arguments for {change!r}")
    return result


def node(node_id, op, args=None, **params):
    result = {"id": node_id, "op": op, "args": args or {}}
    if params:
        result["params"] = params
    return result


def graph(inputs, nodes, output, version=2):
    return {"version": version, "inputs": inputs, "nodes": nodes, "output": output}


def edit(selector, section, field, before, after):
    address = {"node": selector} if isinstance(selector, str) else {"path": selector}
    return {**address, "section": section, "field": field, "before": before, "after": after}


def nested_fixture():
    cell = graph({"item": "int"}, [
        node("item", "input", name="item"), node("offset", "const", value=1),
        node("shift", "sub", {"left": "item", "right": "offset"}),
    ], "shift")
    row = graph({"item": {"list": "int"}}, [
        node("row", "input", name="item"), node("per~cell", "map", {"items": "row"}, body=cell),
    ], "per~cell")
    rows = {"list": {"list": "int"}}
    source = graph({"a": rows, "b": rows, "first": "bool"}, [
        node("a", "input", name="a"), node("b", "input", name="b"),
        node("first", "input", name="first"), node("main/row", "map", {"items": "a"}, body=row),
        node("other", "map", {"items": "b"}, body=row),
        node("result", "choose", {"condition": "first", "then": "main/row", "else": "other"}),
    ], "result")
    main = ["main/row", "per~cell"]
    fields = [
        edit("main/row", "args", "items", "a", "b"),
        edit([*main, "shift"], "args", "left", "item", "offset"),
        edit([*main, "shift"], "args", "right", "offset", "item"),
        edit([*main, "offset"], "params", "value", 1, 3),
        edit(["other", "per~cell", "offset"], "params", "value", 1, 4),
    ]
    return source, fields, row


def nested_contract(program):
    cases = []
    for first in (True, False):
        inputs = {"a": [[-1, 2], []], "b": [[3], [0, 5]], "first": first}
        cases.append({"id": "main" if first else "other", "inputs": inputs,
                      "expected": program.run(inputs)})
    return {"version": 1, "cases": cases}


def ordered_subsets(source, fields):
    orders = Counter()
    subsets = 0
    for size in range(1, len(fields) + 1):
        for subset in combinations(fields, size):
            subsets += 1
            staged = raw_writes(source, subset)
            good = nested_contract(Program(staged))
            bad = deepcopy(good)
            bad["cases"][0]["expected"] = [[-999]]
            rejected = graph_outcome(staged, bad)
            equal(rejected["error"]["code"], "CONTRACT_FAILED", "reference contract")
            for ordered in permutations(subset):
                change = packet(ordered)
                equal(patch_outcome(source, change, good), {"graph": staged}, f"accept {ordered}")
                equal(patch_outcome(source, change, bad), rejected, f"reject {ordered}")
                orders[str(size)] += 1
    return {"distinct_fields": len(fields), "nonempty_subsets": subsets,
            "orders_by_edit_count": dict(orders), "accepted_orders": orders.total(),
            "contract_rejected_orders": orders.total()}


def diagnostic_controls(source, fields, row):
    cases = nested_contract(Program(source))
    root, left, _, offset, sibling = fields
    counts = Counter()
    stale = dict(offset, before=True)
    for ordered in permutations([root, stale]):
        error = patch_outcome(source, packet(ordered), cases)["error"]
        expected = {"code": "PATCH_CONFLICT", "edit_index": ordered.index(stale),
                    "expected": True, "actual": 1, "node_path": offset["path"]}
        equal({key: error.get(key) for key in expected}, expected, "stale integer guard")
        counts["stale_orders"] += 1

    alias = edit([root["node"]], "args", "items", "a", "b")
    body = edit("main/row", "params", "body", row, dict(row, output="row"))
    for pair in ((root, alias), (body, left)):
        for ordered in permutations(pair):
            error = patch_outcome(source, packet(ordered), cases)["error"]
            keys = ("code", "edit_index", "conflicting_index")
            equal([error.get(k) for k in keys], ["PATCH_OVERLAP", 1, 0], "overlapping fields")
            counts["overlap_orders"] += 1

    staged = raw_writes(source, [body, sibling])
    passing = nested_contract(Program(staged))
    for ordered in permutations([body, sibling]):
        equal(patch_outcome(source, packet(ordered), passing), {"graph": staged},
              "replace body and edit sibling")
        counts["body_and_sibling_orders"] += 1

    for invalid, code in ((dict(left, after="shift"), "E_CYCLE"),
                          (dict(left, after="missing"), "E_REF"),
                          (dict(offset, after=True), "E_TYPE")):
        expected = graph_outcome(raw_writes(source, [root, invalid]), cases)
        equal(expected["error"]["code"], code, "reference graph rejection")
        for ordered in permutations([root, invalid]):
            equal(patch_outcome(source, packet(ordered), cases), expected, f"combined {code}")
            counts[code] += 1
    return dict(counts)


def type_change():
    source = graph({}, [node("x", "const", value=2), node("y", "const", value=2),
                        node("same", "eq", {"left": "x", "right": "y"})], "same", version=1)
    cases = {"version": 1, "cases": [{"id": "equal", "inputs": {}, "expected": True}]}
    fields = [edit(name, "params", "value", 2, "two") for name in ("x", "y")]
    failures = []
    for field in fields:
        expected = graph_outcome(raw_writes(source, [field]), cases)
        equal(expected["error"]["code"], "E_TYPE", "one changed operand type")
        equal(patch_outcome(source, packet([field]), cases), expected, "single operand type")
        failures.append(expected["error"]["code"])
    accepted = 0
    expected = {"graph": raw_writes(source, fields)}
    for ordered in permutations(fields):
        equal(patch_outcome(source, packet(ordered), cases), expected, "both operand types")
        accepted += 1
    return {"singleton_codes": failures, "accepted_pair_orders": accepted}


def parcel_price(base, fee, rush):
    first = base + fee
    second = base + fee if rush else base
    return first + second


def single_rewires(source, contract):
    ids = [node["id"] for node in source["nodes"]]
    counts = Counter()
    ports = 0
    for node in source["nodes"]:
        for port, original in node["args"].items():
            ports += 1
            for other in ids:
                if other == original:
                    continue
                field = edit(node["id"], "args", port, original, other)
                candidate = graph_outcome(raw_writes(source, [field]), contract)
                equal(patch_outcome(source, field, contract), candidate, f"single rewire {field}")
                code = candidate["error"]["code"] if "error" in candidate else "accepted"
                counts[code] += 1
    equal(counts.total(), ports * (len(ids) - 1), "number of nonidentity rewires")
    equal(counts["accepted"], 0, "single rewire repairs")
    return {"root_node_ids": len(ids), "original_arg_fields": ports, "attempted": counts.total(),
            "well_typed": counts["CONTRACT_FAILED"] + counts["accepted"],
            "passing_contract": counts["accepted"], "by_outcome": dict(counts)}


def weaker_contract_witness(source, contract, repair):
    public = {"base": 9, "fee": 4, "rush": True}
    case = next(case for case in contract["cases"] if case["inputs"] == public)
    weak = {"version": 1, "cases": [case]}
    alternative = deepcopy(repair)
    first_price = next(field for field in alternative["edits"] if field["path"] == ["p_73"])
    first_price["after"] = "p_17"
    domain = {"version": 1, "inputs": {"base": [9], "fee": [4], "rush": [True, False]}}
    report = find_witness(source, repair, alternative, weak, domain, budget=2)
    equal(report["status"], "divergent", "parcel witness status")
    inputs = dict(public, rush=False)
    expected = {"inputs": inputs, "left": {"value": parcel_price(**inputs)},
                "right": {"value": 2 * inputs["base"]}}
    equal(report["witness"], expected, "parcel witness against independent prices")
    for side, change in (("left", repair), ("right", alternative)):
        program = Program(patch(source, change, weak))
        equal({"value": program.run(inputs)}, expected[side], f"replayed {side} witness result")
    return {"shared_contract_case": case["id"], "domain": domain["inputs"], "search": report}


def parcels():
    folder = ROOT / "examples" / "parcel-pricing"
    source, contract, repair = [
        json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("program", "contract", "repair")
    ]
    for case in contract["cases"]:
        equal(case["expected"], parcel_price(**case["inputs"]), f"parcel contract {case['id']}")
    fields = repair["edits"]
    equal(len(fields), 2, "number of parcel repair fields")
    variants = [("original", [])]
    for field in fields:
        variants.append((f"{field['path'][-1]}.{field['field']}", [field]))
    variants.append(("atomic", fields))
    programs = {}
    for label, edits in variants:
        staged = raw_writes(source, edits)
        programs[label] = Program(staged)
        if not edits:
            continue
        expected = graph_outcome(staged, contract)
        if len(edits) == 1:
            equal(expected["error"]["code"], "CONTRACT_FAILED", f"isolated {label}")
            error = {**expected["error"], "edit_path": edits[0]["path"]}
            equal(patch_outcome(source, edits[0], contract), {"error": error}, f"legacy {label}")
        else:
            equal(expected, {"graph": staged}, "complete parcel repair")
            applied = patch_outcome(source, repair, contract)
            equal(applied, expected, "shipped repair packet")
            programs[label] = Program(applied["graph"])
        for ordered in permutations(edits):
            equal(patch_outcome(source, packet(ordered), contract), expected, f"parcel {label}")

    contract_passes = {label: verify(program, contract)["passed"] for label, program in programs.items()}
    matches = Counter()
    domain_size = 0
    for base, fee, rush in product(range(6), range(6), (False, True)):
        inputs = {"base": base, "fee": fee, "rush": rush}
        price = parcel_price(**inputs)
        for label, program in programs.items():
            actual = program.run(inputs)
            matches[label] += type(actual) is int and actual == price
        domain_size += 1
    equal(matches["atomic"], domain_size, "repaired output vs. parcel oracle")
    return {"contract_cases": len(contract["cases"]), "contract_passes": contract_passes,
            "price_oracle": {"base_inclusive": [0, 5], "fee_inclusive": [0, 5],
                             "rush": [False, True], "inputs": domain_size, "matches": dict(matches)},
            "single_root_operand_rewires": single_rewires(source, contract),
            "weaker_contract_witness": weaker_contract_witness(source, contract, repair)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", type=Path, help="compare against a recorded JSON report")
    parser.add_argument("--output", type=Path, help="write the JSON report here (default: stdout)")
    args = parser.parse_args(argv)
    try:
        source, fields, row = nested_fixture()
        report = {"version": 1, "ordered_subsets": ordered_subsets(source, fields),
                  "diagnostic_controls": diagnostic_controls(source, fields, row),
                  "coupled_operand_types": type_change(), "parcel_pricing": parcels()}
        if args.check is not None:
            equal(report, json.loads(args.check.read_text(encoding="utf-8-sig")), str(args.check))
        output = json.dumps(report, indent=2, sort_keys=True) + "\n"
        if args.output is None:
            sys.stdout.write(output)
        else:
            args.output.write_text(output, encoding="utf-8", newline="\n")
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
