import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path

from ainative.core import LangError, Program
from ainative.editing import dependency_slice
from ainative.slice_format import compact_slice, expand_slice


ROOT = Path(__file__).resolve().parents[1]


def graph(name):
    return json.loads((ROOT / "examples" / name / "program.json").read_text(encoding="utf-8"))


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class SliceFormatTests(unittest.TestCase):
    def round_trip(self, view):
        original = wire(view)
        compact = compact_slice(view)
        restored = expand_slice(json.loads(wire(compact)))
        self.assertEqual(wire(restored), original)
        self.assertEqual(wire(compact_slice(restored)), wire(compact))
        self.assertEqual(wire(view), original)
        return compact

    def test_v1_noncommutative_ports_and_opaque_ids(self):
        left, right = 'имя /~ "左"', "--right"
        program = Program({"version": 1, "inputs": {}, "output": "args", "nodes": [
            {"id": "args", "op": "choose", "args": {"else": "repeat", "then": "then", "condition": "else"}},
            {"id": "then", "op": "sub", "args": {"right": right, "left": left}},
            {"id": "repeat", "op": "mul", "args": {"right": right, "left": right}},
            {"id": "else", "op": "const", "args": {}, "params": {"value": False}},
            {"id": left, "op": "const", "args": {}, "params": {"value": 8}},
            {"id": right, "op": "const", "args": {}, "params": {"value": 0}},
        ]})
        view = dependency_slice(program, "args", depth=16)
        compact = self.round_trip(view)
        self.assertEqual(compact["format"], "named-slice-v1")
        self.assertEqual(compact["scope"], [])
        self.assertEqual(compact["frontier"], [])
        rows = {row["id"]: row for row in compact["nodes"]}
        self.assertEqual(list(rows["args"]["args"].items()),
                         [("condition", "else"), ("then", "then"), ("else", "repeat")])
        self.assertEqual(rows["then"]["args"], {"left": left, "right": right})
        self.assertEqual(rows["repeat"]["args"], {"left": right, "right": right})
        self.assertEqual(rows["else"]["params"], {"value": False})
        self.assertEqual(rows[right]["params"], {"value": 0})
        self.assertEqual(rows[right]["args"], {})
        self.assertNotIn("params", rows["then"])

        # Sorting JSON object keys in transit must preserve the operation's port order and meaning.
        sorted_json = json.dumps(compact, sort_keys=True)
        self.assertEqual(wire(expand_slice(json.loads(sorted_json))), wire(view))

    def test_frontier_types_with_both_bounds_and_a_shared_source(self):
        program = Program(graph("signal"))
        path = ["squares", "square"]
        limited = self.round_trip(dependency_slice(program, path, depth=2, limit=3))
        self.assertEqual(limited["frontier"], [
            {"id": "reference", "reason": "limit", "type": "int"},
            {"id": "sample", "reason": "depth", "type": {"record": {"measured": "int", "reference": "int"}}},
        ])
        shared = self.round_trip(dependency_slice(program, path, depth=0))
        self.assertEqual(shared["frontier"], [{"id": "difference", "reason": "depth", "type": "int"}])
        self.assertEqual(shared["nodes"][0]["args"], {"left": "difference", "right": "difference"})

    def test_nested_bodies_keep_literal_paths_structured_types_and_reused_ids(self):
        source = graph("best-times")
        owner_id = "-/~ тело.λ"
        mapped = next(row for row in source["nodes"] if row["id"] == "result")
        mapped["id"] = source["output"] = owner_id
        outer = mapped["params"]["body"]
        folded = next(row for row in outer["nodes"] if row["id"] == "best_time")
        folded["id"] = outer["output"] = owner_id
        program = Program(source)

        top = self.round_trip(dependency_slice(program, [owner_id], depth=0))
        self.assertEqual(top["nodes"][0]["body"]["output_path"], [owner_id, owner_id])
        inner = self.round_trip(dependency_slice(program, top["nodes"][0]["body"]["output_path"], depth=0))
        self.assertEqual(inner["scope"], [owner_id])
        self.assertEqual(inner["nodes"][0]["body"], {
            "inputs": {"item": {"record": {"time": "int", "finished": "bool"}}, "acc": "int"},
            "output_type": "int", "output_path": [owner_id, owner_id, "next_best"],
        })
        self.assertEqual(inner["frontier"][0]["type"], {"list": {"record": {"time": "int", "finished": "bool"}}})
        leaf = self.round_trip(dependency_slice(program, inner["nodes"][0]["body"]["output_path"], depth=16, limit=64))
        self.assertEqual(leaf["scope"], [owner_id, owner_id])
        self.assertEqual(leaf["frontier"], [])

    def test_output_values_are_detached(self):
        expanded = dependency_slice(Program(graph("visits")), "visits", depth=0)
        compact = compact_slice(expanded)
        restored = expand_slice(compact)
        restored["nodes"][0]["ports"]["rows"]["type"]["list"]["record"].clear()
        restored["nodes"][0]["type"]["list"]["record"].clear()
        self.assertEqual(expand_slice(compact), expanded)
        compact["frontier"][0]["type"]["list"]["record"].clear()
        compact["nodes"][0]["params"]["keys"].clear()
        self.assertTrue(expanded["nodes"][0]["ports"]["rows"]["type"]["list"]["record"])
        self.assertTrue(expanded["nodes"][0]["params"]["keys"])

    def test_cli_writes_minified_compact_json_and_original_pretty_default(self):
        name = "--цель /~"
        source = {"version": 1, "inputs": {}, "output": name, "nodes": [
            {"id": name, "op": "const", "args": {}, "params": {"value": 'é, "雪"'}},
        ]}
        view = dependency_slice(Program(source), name)

        def cli(*args):
            result = subprocess.run([sys.executable, "-B", "-m", "ainative", *args], cwd=ROOT, timeout=15,
                                    input=wire(source).encode("utf-8"), capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            return result.stdout.decode("ascii").splitlines()

        self.assertEqual(cli("slice", "-", "--", name), json.dumps(view, indent=2).splitlines())
        self.assertEqual(cli("slice", "-", "--compact", "--", name),
                         [json.dumps(compact_slice(view), separators=(",", ":"))])
        protocol = json.loads("\n".join(cli("protocol")))
        self.assertEqual(protocol["commands"]["slice"]["options"]["--compact"], {"type": "flag", "default": False})

    def test_rejects_malformed_documents_and_points_to_the_field(self):
        base = compact_slice(dependency_slice(Program(graph("signal")), ["squares", "square"], depth=2, limit=3))
        cases = [
            (("format",), "named-slice-v0", "/format"),
            (("scope",), ["squares", ""], "/scope/1"),
            (("nodes",), [], "/nodes"),
            (("nodes", 0, "args"), ["difference", "difference"], "/nodes/0/args"),
            (("nodes", 0, "args"), {"left": "difference"}, "/nodes/0/args"),
            (("nodes", 0, "args", "left"), "missing", "/nodes/0/args/left"),
            (("nodes", 1, "id"), "square", "/nodes/1/id"),
            (("nodes", 2, "params"), {"field": float("inf")}, "/nodes/2/params"),
            (("frontier", 0, "id"), "difference", "/frontier/0/id"),
            (("frontier", 0, "type"), None, "/frontier/0/type"),
            (("frontier", 0), {"id": "reference", "reason": "limit"}, "/frontier/0"),
            (("frontier", 0, "reason"), "timeout", "/frontier/0/reason"),
        ]
        for location, value, expected_path in cases:
            with self.subTest(location=location, value=value):
                compact = deepcopy(base)
                target = compact
                for part in location[:-1]:
                    target = target[part]
                target[location[-1]] = value
                with self.assertRaises(LangError) as caught:
                    expand_slice(compact)
                self.assertEqual(caught.exception.details["path"], expected_path)

        base["nodes"].append({"id": "extra", "type": "int", "op": "const", "args": {}, "params": {"value": 0}})
        with self.assertRaises(LangError) as caught:
            expand_slice(base)
        self.assertEqual(caught.exception.details["path"], "/nodes/3/id")

    def test_rejects_body_path_outside_its_lexical_scope(self):
        compact = compact_slice(dependency_slice(Program(graph("best-times")), ["result", "best_time"]))
        compact["nodes"][0]["body"]["output_path"] = ["best_time", "next_best"]
        with self.assertRaises(LangError) as caught:
            expand_slice(compact)
        self.assertEqual(caught.exception.details["path"], "/nodes/0/body/output_path")


if __name__ == "__main__":
    unittest.main()
