import json
import subprocess
import sys
import unittest
from pathlib import Path

from ainative.core import LangError, Program
from ainative.editing import dependency_slice, inspect_node


ROOT = Path(__file__).resolve().parents[1]


def example(name):
    return json.loads((ROOT / "examples" / name / "program.json").read_text(encoding="utf-8"))


def node(node_id, op, args=None, **params):
    result = {"id": node_id, "op": op, "args": args or {}}
    if params:
        result["params"] = params
    return result


def diamond():
    return {"version": 1, "inputs": {"x": "int"}, "output": "out", "nodes": [
        node("out", "add", {"right": "rhs", "left": "lhs"}),
        node("rhs", "mul", {"right": "shared", "left": "shared"}),
        node("lhs", "sub", {"right": "one", "left": "shared"}),
        node("one", "const", value=1),
        node("shared", "add", {"right": "one", "left": "value"}),
        node("value", "input", name="x"),
        node("unrelated", "const", value=999),
    ]}


def ids(view):
    return [row["id"] for row in view["nodes"]]


class DependencySliceTests(unittest.TestCase):
    def test_depth_counts_edges_and_ports_preserve_shared_sources(self):
        program = Program(diamond())
        expected = [
            (0, ["out"], ["lhs", "rhs"]),
            (1, ["out", "lhs", "rhs"], ["shared", "one"]),
            (2, ["out", "lhs", "rhs", "shared", "one"], ["value"]),
            (3, ["out", "lhs", "rhs", "shared", "one", "value"], []),
        ]
        for depth, included, frontier in expected:
            with self.subTest(depth=depth):
                view = dependency_slice(program, ["out"], depth=depth)
                self.assertEqual(view["scope"], [])
                self.assertEqual(ids(view), included)
                self.assertEqual(view["frontier"], [{"id": name, "reason": "depth"} for name in frontier])
        rhs = dependency_slice(program, "rhs", depth=0, limit=1)
        edge = {"source": "shared", "type": "int"}
        self.assertEqual(rhs["nodes"], [{"id": "rhs", "op": "mul", "type": "int", "params": {},
                                         "ports": {"left": edge, "right": edge}}])
        self.assertEqual(rhs["frontier"], [{"id": "shared", "reason": "depth"}])
        self.assertEqual(dependency_slice(program, ["one"], depth=0, limit=1)["frontier"], [])

    def test_limit_can_split_a_level_and_both_limits_appear_in_the_frontier(self):
        view = dependency_slice(Program(diamond()), ["out"], depth=1, limit=2)
        self.assertEqual(ids(view), ["out", "lhs"])
        self.assertEqual(view["frontier"], [
            {"id": "rhs", "reason": "limit"}, {"id": "shared", "reason": "depth"},
            {"id": "one", "reason": "depth"},
        ])

    def test_defaults_and_largest_allowed_budget(self):
        tree = {"version": 2, "inputs": {}, "output": "0", "nodes": [
            node(str(i), "add", {"left": str(2 * i + 1), "right": str(2 * i + 2)})
            if i < 63 else node(str(i), "const", value=i) for i in range(127)
        ]}
        program = Program(tree)
        self.assertEqual(ids(dependency_slice(program, "0")), [str(i) for i in range(7)])
        self.assertEqual(ids(dependency_slice(program, "0", depth=16)), [str(i) for i in range(12)])
        view = dependency_slice(program, "0", depth=16, limit=64)
        self.assertEqual(ids(view), [str(i) for i in range(64)])
        self.assertEqual(view["frontier"], [{"id": str(i), "reason": "limit"} for i in range(64, 127)])

    def test_order_and_empty_params_survive_reordering_of_json_definitions(self):
        source = diamond()
        original = json.dumps(dependency_slice(Program(source), ["out"], depth=16, limit=4))
        source["nodes"].reverse()
        for operation in source["nodes"]:
            operation["args"] = dict(reversed(list(operation["args"].items())))
            operation.setdefault("params", {})
        self.assertEqual(json.dumps(dependency_slice(Program(source), ["out"], depth=16, limit=4)), original)

    def test_nested_bodies_are_navigable_and_keep_lexical_ids_local(self):
        source = example("best-times")
        # A different zero at each scope makes accidental cross-scope lookups visible.
        mapped = next(row["params"]["body"] for row in source["nodes"] if row["id"] == "result")
        folded = next(row["params"]["body"] for row in mapped["nodes"] if row["id"] == "best_time")
        zero = next(row for row in folded["nodes"] if row["id"] == "zero")
        zero["params"]["value"] = 42
        program = Program(source)

        class NoBodyCopy(list):
            def __deepcopy__(self, memo):
                raise AssertionError("slice tried to copy nested node definitions")

        outer = program.bodies["result"]
        inner = outer.bodies["best_time"]
        for scope in (outer, inner):
            scope.source["nodes"] = NoBodyCopy(scope.source["nodes"])
        first = dependency_slice(program, ["result"])
        self.assertEqual(ids(first), ["result", "athletes"])
        row = first["nodes"][0]
        self.assertEqual(row["params"], {})
        self.assertEqual(row["body"], {"inputs": outer.source["inputs"], "output_type": "int",
                                        "output_path": ["result", "best_time"]})
        second = dependency_slice(program, row["body"]["output_path"])
        self.assertEqual(second["scope"], ["result"])
        self.assertEqual(ids(second), ["best_time", "runs", "zero"])
        self.assertEqual(second["nodes"][2]["params"], {"value": 0})
        self.assertEqual(second["nodes"][0]["body"], {
            "inputs": inner.source["inputs"], "output_type": "int",
            "output_path": ["result", "best_time", "next_best"],
        })
        third = dependency_slice(program, second["nodes"][0]["body"]["output_path"], depth=16, limit=64)
        self.assertEqual(third["scope"], ["result", "best_time"])
        self.assertEqual(next(row["params"] for row in third["nodes"] if row["id"] == "zero"), {"value": 42})
        self.assertEqual(third["frontier"], [])

    def test_detached_views_and_legacy_inspection(self):
        program = Program(example("visits"))
        target = ["visits"]
        original = dependency_slice(program, target)
        result = dependency_slice(program, target)
        result["nodes"][0]["params"]["keys"].clear()
        result["nodes"][0]["ports"]["rows"]["type"]["list"]["record"].clear()
        self.assertEqual(result["nodes"][0]["type"], original["nodes"][0]["type"])
        self.assertEqual(dependency_slice(program, target), original)
        self.assertEqual(inspect_node(program, "visits")["operation"]["args"], {"rows": "failed_events"})
        self.assertNotIn("params", inspect_node(program, "total")["operation"])

    def test_bounds_and_paths_report_diagnostics(self):
        program = Program(diamond())
        for field, bounds, values in [
            ("depth", (0, 16), (-1, 17, False, 2.0, "2", None)),
            ("limit", (1, 64), (0, 65, True, 12.0, "12", None)),
        ]:
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(LangError) as caught:
                    dependency_slice(program, ["out"], **{field: value})
                self.assertEqual(caught.exception.code, "INVALID_SLICE")
                self.assertEqual(caught.exception.details,
                                 {"path": "/" + field, "minimum": bounds[0], "maximum": bounds[1]})
        for path, code in [([], "INVALID_SLICE"), ([""], "INVALID_SLICE"), (["missing"], "UNKNOWN_NODE"),
                           (["out", "value"], "UNKNOWN_NODE")]:
            with self.subTest(path=path), self.assertRaises(LangError) as caught:
                dependency_slice(program, path)
            self.assertEqual(caught.exception.code, code)

    def test_cli_protocol_returns_invocable_command_and_limits(self):
        def cli(*args, code=0):
            result = subprocess.run([sys.executable, "-B", "-m", "ainative", *args], cwd=ROOT,
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, code, result.stderr or result.stdout)
            return json.loads(result.stdout)

        command = cli("protocol")["commands"]["slice"]
        self.assertEqual(command["argv"], ["slice", "PROGRAM", "ID..."])
        self.assertEqual(command["options"]["--depth"],
                         {"type": "integer", "minimum": 0, "maximum": 16, "default": 2})
        self.assertEqual(command["options"]["--limit"],
                         {"type": "integer", "minimum": 1, "maximum": 64, "default": 12})
        graph = ROOT / "examples" / "signal" / "program.json"
        path = ["squares", "square"]
        args = [command["argv"][0], str(graph), *path]
        program = Program(example("signal"))
        self.assertEqual(cli(*args), dependency_slice(program, path))
        self.assertEqual(cli(*args, "--depth", "2", "--limit", "3"),
                         dependency_slice(program, path, depth=2, limit=3))
        self.assertEqual(cli(*args, "--limit", "0", code=2)["error"]["code"], "INVALID_SLICE")
        self.assertEqual(cli("slice", str(graph), *path, "missing", code=2)["error"]["code"], "UNKNOWN_NODE")


if __name__ == "__main__":
    unittest.main()
