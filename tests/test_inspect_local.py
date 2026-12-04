import json
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path

from ainative.core import Program
from ainative.drafts import describe
from ainative.editing import inspect_node


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "best-times" / "program.json"


def body_of(graph, owner):
    return next(raw["params"]["body"] for raw in graph["nodes"] if raw["id"] == owner)


class InspectLocalTests(unittest.TestCase):
    def setUp(self):
        self.source = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def test_serialized_local_view_is_independent_of_body_size(self):
        baseline = Program(self.source)
        inner = body_of(body_of(self.source, "result"), "best_time")
        inner["nodes"].extend({"id": f"private-{i}", "op": "const", "args": {}, "params": {"value": i}}
                              for i in range(512))
        program = Program(self.source)
        full = inspect_node(program, "result")
        self.assertIn('"private-511"', json.dumps(full["operation"]))
        self.assertNotIn("body", full)

        class GuardedNodes(list):
            def __deepcopy__(self, memo):
                raise AssertionError("local inspection tried to copy nested node definitions")

        checked_inner = body_of(body_of(program.source, "result"), "best_time")
        checked_inner["nodes"] = GuardedNodes(checked_inner["nodes"])
        for target in ("result", ["result", "best_time"]):
            with self.subTest(target=target):
                view = inspect_node(program, target, local=True)
                self.assertEqual(view["operation"]["params"], {})
                encoded = json.dumps(view)
                self.assertNotIn('"nodes"', encoded)
                self.assertEqual(encoded, json.dumps(inspect_node(baseline, target, local=True)))

    def read_cli(self, path):
        run = subprocess.run([sys.executable, "-B", "-m", "ainative", "inspect", str(EXAMPLE), *path, "--local"],
                             cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 0, run.stderr or run.stdout)
        return json.loads(run.stdout)

    def test_cli_follows_output_paths_from_map_through_fold_to_typed_leaf(self):
        outer = self.read_cli([self.source["output"]])
        rows = self.source["inputs"]["athletes"]["list"]
        self.assertEqual(outer["body"], {"inputs": {"item": rows}, "output_type": "int",
                                         "output_path": ["result", "best_time"]})
        fold = self.read_cli(outer["body"]["output_path"])
        self.assertEqual(fold["body"], {"inputs": {"item": rows["list"], "acc": "int"}, "output_type": "int",
                                        "output_path": ["result", "best_time", "next_best"]})
        leaf = self.read_cli(fold["body"]["output_path"])
        self.assertEqual(leaf, inspect_node(Program(self.source), ["result", "best_time", "next_best"]))
        self.assertEqual(leaf["ports"]["condition"], {"source": "finished", "type": "bool"})

    def test_local_summary_types_and_paths_are_detached(self):
        # Returning the item reader makes the body's input and output share the same type.
        body_of(self.source, "result")["output"] = "runs"
        program = Program(self.source)
        path = ["result"]
        view = inspect_node(program, path, local=True)
        expected = deepcopy(view)
        view["body"]["inputs"]["item"]["list"]["record"].clear()
        rows = self.source["inputs"]["athletes"]["list"]
        self.assertEqual(view["body"]["output_type"], rows)
        view["body"]["output_type"]["list"]["record"].clear()
        self.assertEqual(view["type"], {"list": rows})
        view["operation"]["args"].clear()
        view["body"]["output_path"].clear()
        self.assertEqual(view["path"], path)
        view["path"].clear()
        self.assertEqual(path, ["result"])
        self.assertEqual(inspect_node(program, path, local=True), expected)

    def test_default_inspect_and_draft_describe_keep_the_full_body(self):
        program = Program(self.source)
        full = inspect_node(program, "result")
        self.assertEqual(full["operation"]["params"]["body"], body_of(self.source, "result"))
        draft = {"draft_version": 1, "revision": 0, "program": self.source,
                 "signature": {"inputs": self.source["inputs"], "output": {"list": "int"}, "goal": "Find best times."},
                 "contract": {"version": 1, "cases": [{"id": "empty", "inputs": {"athletes": []}, "expected": []}]}}
        self.assertEqual(describe(draft, ["result"]), {"revision": 0, "path": ["result"], **full})
