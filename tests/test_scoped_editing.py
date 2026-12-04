import json
import subprocess
import sys
import tempfile
import unittest
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path

from ainative.core import LangError, Program
from ainative.editing import inspect_node, patch


ROOT = Path(__file__).resolve().parents[1]


def graph(inputs, nodes, output):
    return {"version": 2, "inputs": inputs, "nodes": nodes, "output": output}


def node(node_id, op, args=None, **params):
    raw = {"id": node_id, "op": op, "args": args or {}}
    if params:
        raw["params"] = params
    return raw


def row_sums():
    inner = graph({"acc": "int", "item": "int"}, [
        node("next", "add", {"left": "acc", "right": "step/~"}),
        node("acc", "input", name="acc"), node("item", "input", name="item"),
        node("step/~", "const", value=1),
    ], "next")
    row = graph({"item": {"list": "int"}}, [
        node("sum~", "fold", {"items": "items", "initial": "step/~"}, body=inner),
        node("step/~", "const", value=0), node("items", "input", name="item"),
    ], "sum~")
    # A Python author can reuse one body object at two distinct graph locations.
    return graph({"rows": {"list": {"list": "int"}}}, [
        node("per/row", "map", {"items": "rows"}, body=row),
        node("sibling", "map", {"items": "rows"}, body=row),
        node("step/~", "const", value=40), node("rows", "input", name="rows"),
    ], "per/row")


def contract(expected):
    return {"version": 1, "cases": [
        {"id": "empty", "inputs": {"rows": []}, "expected": []},
        {"id": "rows", "inputs": {"rows": [[2, 5], [], [4]]}, "expected": expected},
    ]}


class ScopedEditingTests(unittest.TestCase):
    def setUp(self):
        self.source = row_sums()
        self.original = deepcopy(self.source)
        self.rewire = {"path": ["per/row", "sum~", "next"], "section": "args",
                       "field": "right", "before": "step/~", "after": "item"}
        self.increment = {"path": ["per/row", "sum~", "step/~"], "section": "params",
                          "field": "value", "before": 1, "after": 2}

    def tearDown(self):
        self.assertEqual(self.source, self.original)

    def reject(self, code, function, *args):
        with self.assertRaises(LangError) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code, caught.exception.as_dict())
        return caught.exception.details

    def test_inspection_reports_typed_neighbors_from_the_selected_scope(self):
        program = Program(self.source)
        path = self.rewire["path"]
        details = inspect_node(program, path)
        self.assertEqual(details, {
            "path": path, "node": "next", "operation": node("next", "add", {"left": "acc", "right": "step/~"}),
            "type": "int", "ports": {"left": {"source": "acc", "type": "int"},
                                     "right": {"source": "step/~", "type": "int"}},
            "dependencies": ["acc", "step/~"], "consumers": [],
        })
        for location, value, consumers in [
            (["step/~"], 40, []), (["per/row", "step/~"], 0, ["sum~"]),
            (self.increment["path"], 1, ["next"]),
        ]:
            with self.subTest(path=location):
                result = inspect_node(program, location)
                self.assertEqual(result["operation"]["params"]["value"], value)
                self.assertEqual(result["consumers"], consumers)
        details["path"].clear()
        details["operation"]["args"].clear()
        self.assertEqual(inspect_node(program, path)["operation"]["args"], {"left": "acc", "right": "step/~"})

    def test_rewire_preserves_order_and_changes_only_the_selected_occurrence(self):
        updated = patch(self.source, self.rewire, contract([7, 0, 4]))
        # A JSON round trip represents each occurrence of the shared body separately.
        expected = json.loads(json.dumps(self.source))
        row = expected["nodes"][0]["params"]["body"]
        row["nodes"][0]["params"]["body"]["nodes"][0]["args"]["right"] = "item"
        self.assertEqual(updated, expected)
        stale = self.reject("PATCH_CONFLICT", patch, updated, self.rewire, contract([7, 0, 4]))
        self.assertEqual(stale["node_path"], self.rewire["path"])
        self.assertEqual((stale["expected"], stale["actual"]), ("step/~", "item"))

    def test_param_edit_and_type_sensitive_compare_and_swap(self):
        updated = patch(self.source, self.increment, contract([4, 0, 2]))
        self.assertEqual(inspect_node(Program(updated), self.increment["path"])["operation"]["params"],
                         {"value": 2})
        for before in (True, 1.0):
            with self.subTest(before=before):
                error = self.reject("PATCH_CONFLICT", patch, self.source,
                                    dict(self.increment, before=before), contract([4, 0, 2]))
                self.assertEqual(error["node_path"], self.increment["path"])
                self.assertIs(type(error["expected"]), type(before))
                self.assertIs(type(error["actual"]), int)

    def test_body_guard_compares_json_containers_and_preserves_scalar_types(self):
        class NodeList(list):
            pass

        row = self.source["nodes"][0]["params"]["body"]
        body = row["nodes"][0]["params"]["body"]
        observed = json.loads(json.dumps(body, sort_keys=True), object_pairs_hook=OrderedDict)
        observed["nodes"] = NodeList(observed["nodes"])
        change = {"path": ["per/row", "sum~"], "section": "params", "field": "body",
                  "before": observed, "after": body}
        cases = contract([2, 0, 1])
        self.assertEqual(patch(self.source, change, cases), self.source)

        for value in (True, 1.0):
            with self.subTest(value=value):
                observed["nodes"][-1]["params"]["value"] = value
                self.reject("PATCH_CONFLICT", patch, self.source, change, cases)

    def test_invalid_selectors_and_fields(self):
        rest = {k: v for k, v in self.rewire.items() if k != "path"}
        for change, code, pointer in [
            (rest, "INVALID_PATCH", ""), (dict(self.rewire, node="next"), "INVALID_PATCH", ""),
            (dict(rest, node=["next"]), "INVALID_PATCH", "/node"),
            (dict(rest, path="per/row"), "INVALID_PATCH", "/path"),
            (dict(rest, path=[]), "INVALID_PATCH", "/path"),
            (dict(rest, path=["per/row", ""]), "INVALID_PATCH", "/path"),
            (dict(rest, path=["per/row", True]), "INVALID_PATCH", "/path"),
            (dict(self.rewire, section="nodes"), "INVALID_PATCH", "/section"),
        ]:
            with self.subTest(change=change):
                error = self.reject(code, patch, self.source, change, contract([]))
                self.assertEqual(error["path"], pointer)
        for path in (["per/row", "rows"], ["per/row", "items", "step/~"], ["absent", "step/~"]):
            with self.subTest(path=path):
                fail = self.reject("UNKNOWN_NODE", patch, self.source, dict(rest, path=path), contract([]))
                self.assertEqual(fail["node_path"], path)
                fail = self.reject("UNKNOWN_NODE", inspect_node, Program(self.source), path)
                self.assertEqual(fail["node_path"], path)
        fail = self.reject("INVALID_PATCH", patch, self.source, dict(self.rewire, field="ghost"), contract([]))
        self.assertEqual((fail["node_path"], fail["field"]), (self.rewire["path"], "ghost"))

    def test_invalid_candidates_locate_the_checked_node_and_the_edit(self):
        prefix = "/nodes/0/params/body/nodes/0/params/body/nodes/0/args"
        for change, code, pointer in [
            (dict(self.rewire, after="rows"), "E_REF", prefix + "/right"),
            (dict(self.rewire, after="next"), "E_CYCLE", prefix),
            (dict(self.increment, after=False), "E_TYPE", prefix + "/right"),
        ]:
            with self.subTest(code=code):
                error = self.reject(code, patch, self.source, change, contract([]))
                self.assertEqual((error["node"], error["path"], error["edit_path"]),
                                 ("next", pointer, change["path"]))

    def test_contract_rejection_reports_the_root_output_and_the_nested_edit(self):
        error = self.reject("CONTRACT_FAILED", patch, self.source, self.increment, contract([7, 0, 4]))
        self.assertEqual(error["edit_path"], self.increment["path"])
        self.assertEqual(error["report"], {
            "ok": False, "passed": 1, "total": 2,
            "failures": [{"case": "rows", "node": "per/row", "inputs": {"rows": [[2, 5], [], [4]]},
                          "expected": [7, 0, 4], "actual": [4, 0, 2]}],
        })

    def test_legacy_and_single_component_path_work_in_both_versions(self):
        change = {"section": "params", "field": "value", "before": 1, "after": 2}
        cases = {"version": 1, "cases": [{"id": "two", "inputs": {}, "expected": 2}]}
        for version in (1, 2):
            with self.subTest(version=version):
                source = dict(graph({}, [node("root/answer", "const", value=1)], "root/answer"), version=version)
                program = Program(source)
                top = inspect_node(program, "root/answer")
                self.assertEqual(set(top), {"node", "operation", "type", "ports", "dependencies", "consumers"})
                self.assertEqual(inspect_node(program, ["root/answer"]), {"path": ["root/answer"], **top})
                legacy = patch(source, dict(change, node="root/answer"), cases)
                self.assertEqual(patch(source, dict(change, path=["root/answer"]), cases), legacy)
                self.assertEqual(Program(legacy).run({}), 2)

    def command(self, *args, data):
        run = subprocess.run([sys.executable, "-B", "-m", "ainative", *map(str, args)], cwd=ROOT,
                             input=json.dumps(data).encode(), capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stderr or run.stdout)
        return json.loads(run.stdout)

    def test_cli_inspects_literal_id_arguments_and_applies_a_scoped_patch(self):
        program = Program(self.source)
        for path in (["step/~"], self.rewire["path"]):
            with self.subTest(path=path):
                view = self.command("inspect", "-", *path, data=self.source)
                self.assertEqual(view, inspect_node(program, path[0] if len(path) == 1 else path))
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "program.json"
            cases = Path(tmp) / "contract.json"
            source.write_text(json.dumps(self.source), encoding="utf-8")
            cases.write_text(json.dumps(contract([7, 0, 4])), encoding="utf-8")
            updated = self.command("patch", source, "-", cases, data=self.rewire)
            self.assertEqual(json.loads(source.read_text(encoding="utf-8")), self.source)
        self.assertEqual(Program(updated).run({"rows": [[2, 5], [-2]]}), [7, -2])
