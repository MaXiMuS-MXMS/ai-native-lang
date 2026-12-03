import unittest
from copy import deepcopy

from ainative.core import LangError, Program
from ainative.editing import inspect_node, patch, verify


def node(node_id, operation, args=None, **params):
    result = {"id": node_id, "op": operation, "args": args or {}}
    if params:
        result["params"] = params
    return result


def magnitude_graph():
    return {
        "version": 1,
        "inputs": {"x": "int"},
        "nodes": [
            node("magnitude", "choose", {"condition": "negative", "then": "inverse", "else": "x"}),
            node("inverse", "sub", {"left": "zero", "right": "x"}),
            node("negative", "lt", {"left": "x", "right": "zero"}),
            node("zero", "const", value=0),
            node("x", "input", name="x"),
        ],
        "output": "magnitude",
    }


def contracts(*cases):
    return {
        "version": 1,
        "cases": [
            {"id": case_id, "inputs": {"x": x}, "expected": expected}
            for case_id, x, expected in cases
        ],
    }


def identity_graph(input_type):
    return {
        "version": 1, "inputs": {"x": input_type},
        "nodes": [node("x", "input", name="x")], "output": "x",
    }


class LanguageTests(unittest.TestCase):
    def assert_limit(self, function, *args):
        with self.assertRaises(LangError) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, "E_LIMIT")

    def test_out_of_order_scalar_graph(self):
        program = Program(magnitude_graph())
        for value in (-7, 0, 12):
            with self.subTest(value=value):
                self.assertEqual(program.run({"x": value}), abs(value))

    def test_integer_arithmetic_and_equality(self):
        graph = {
            "version": 1,
            "inputs": {"x": "int"},
            "nodes": [
                node("equal", "eq", {"left": "square", "right": "shifted"}),
                node("square", "mul", {"left": "x", "right": "x"}),
                node("shifted", "add", {"left": "x", "right": "two"}),
                node("x", "input", name="x"),
                node("two", "const", value=2),
            ],
            "output": "equal",
        }
        program = Program(graph)
        for value, expected in ((-1, True), (0, False), (2, True)):
            with self.subTest(value=value):
                self.assertIs(program.run({"x": value}), expected)

    def test_cycles_and_duplicate_ids(self):
        for output in ("x", "inverse"):
            with self.subTest(output=output):
                graph = magnitude_graph()
                graph["nodes"][1]["args"]["left"] = "magnitude"
                graph["output"] = output
                with self.assertRaises(LangError):
                    Program(graph)
        graph = magnitude_graph()
        graph["nodes"].append(node("zero", "const", value=1))
        with self.assertRaises(LangError):
            Program(graph)

    def test_invalid_operation_signatures_and_references(self):
        for invalid in (
            node("bad", "add", {"left": "x"}),
            node("bad", "add", {"left": "x", "right": "x", "extra": "x"}),
            node("bad", "mul", {"left": "x", "right": "missing"}),
            node("bad", "sub", {"left": "x", "right": "negative"}),
            node("bad", "choose", {"condition": "negative", "then": "negative", "else": "x"}),
            node("bad", "input", name="missing"),
        ):
            with self.subTest(invalid=invalid):
                graph = magnitude_graph()
                graph["nodes"].append(invalid)
                graph["output"] = "bad"
                with self.assertRaises(LangError):
                    Program(graph)
        graph = magnitude_graph()
        graph["output"] = "missing"
        with self.assertRaises(LangError):
            Program(graph)

    def test_runtime_checks_input_types(self):
        program = Program(magnitude_graph())
        for inputs in ({}, {"x": True}, {"x": "12"}):
            with self.subTest(inputs=inputs), self.assertRaises(LangError):
                program.run(inputs)

    def test_integer_limit(self):
        largest = (1 << 4096) - 1
        graph = identity_graph("int")
        identity = Program(graph)
        for sign in (-1, 1):
            with self.subTest(sign=sign):
                self.assertEqual(identity.run({"x": sign * largest}), sign * largest)
                self.assert_limit(identity.run, {"x": sign * (largest + 1)})

        graph["nodes"].extend([
            node("one", "const", value=1),
            node("plus", "add", {"left": "x", "right": "one"}),
            node("back", "sub", {"left": "plus", "right": "one"}),
        ])
        graph["output"] = "back"
        self.assert_limit(Program(graph).run, {"x": largest})
        graph["nodes"].append(node("oversize", "const", value=largest + 1))
        self.assert_limit(Program, graph)

    def test_declared_type_depth_limit(self):
        spec, value = "int", 7
        for level in range(64):
            if level % 2:
                spec, value = {"list": spec}, [value]
            else:
                spec, value = {"record": {"child": spec}}, {"child": value}
        self.assertEqual(Program(identity_graph(spec)).run({"x": value}), value)
        self.assert_limit(Program, identity_graph({"list": spec}))

    def test_filter_and_stable_composite_deduplication(self):
        row_type = {"record": {"tag": "str", "zone": "int", "active": "bool", "label": "str"}}
        graph = {
            "version": 1,
            "inputs": {"entries": {"list": row_type}},
            "nodes": [
                node("size", "count", {"rows": "first"}),
                node("first", "unique", {"rows": "active"}, keys=["tag", "zone"]),
                node("active", "filter_eq", {"rows": "all", "value": "yes"}, field="active"),
                node("all", "input", name="entries"),
                node("yes", "const", value=True),
            ],
            "output": "first",
        }
        entries = [
            {"tag": "B", "zone": 2, "active": False, "label": "skip"},
            {"tag": "A", "zone": 1, "active": True, "label": "first"},
            {"tag": "B", "zone": 2, "active": True, "label": "second"},
            {"tag": "A", "zone": 1, "active": True, "label": "repeat"},
            {"tag": "A", "zone": 2, "active": True, "label": "third"},
        ]
        program = Program(graph)
        self.assertEqual(program.run({"entries": entries}), [entries[i] for i in (1, 2, 4)])
        self.assertEqual(program.run({"entries": []}), [])
        with self.assertRaises(LangError):
            program.run({"entries": [dict(entries[0], zone=False)]})
        graph["output"] = "size"
        self.assertEqual(Program(graph).run({"entries": entries}), 3)

    def test_contract_counterexample(self):
        program = Program(magnitude_graph())
        report = verify(program, contracts(("positive", 4, 4), ("negative", -3, -3)))
        self.assertFalse(report["ok"])
        self.assertEqual((report["passed"], report["total"]), (1, 2))
        self.assertEqual(len(report["failures"]), 1)
        failure = report["failures"][0]
        self.assertEqual(failure["inputs"], {"x": -3})
        self.assertEqual((failure["expected"], failure["actual"]), (-3, 3))

    def test_patch_checks_precondition_and_contracts_without_mutating_source(self):
        source = magnitude_graph()
        original = deepcopy(source)
        change = {"node": "zero", "section": "params", "field": "value", "before": 0, "after": 1}
        guards = contracts(("positive", 4, 4))
        updated = patch(source, change, guards)
        self.assertEqual(Program(updated).run({"x": -3}), 4)
        self.assertTrue(verify(Program(updated), guards)["ok"])
        self.assertEqual(source, original)
        for bad_change, required_cases in (
            (dict(change, before=2), guards),
            (dict(change, before=False), guards),
            (change, contracts(("negative", -3, 3))),
            (dict(change, section="args", field="ghost"), guards),
        ):
            with self.subTest(change=bad_change, cases=required_cases), self.assertRaises(LangError):
                patch(source, bad_change, required_cases)
            self.assertEqual(source, original)

    def test_patch_can_rewire_an_argument(self):
        source = magnitude_graph()
        change = {"node": "inverse", "section": "args", "field": "left", "before": "zero", "after": "x"}
        updated = patch(source, change, contracts(("positive", 5, 5)))
        self.assertEqual(Program(updated).run({"x": -9}), 0)
        self.assertEqual(Program(source).run({"x": -9}), 9)

    def test_inspection_tracks_direct_edges(self):
        program = Program(magnitude_graph())
        details = inspect_node(program, "negative")
        self.assertEqual(details["type"], "bool")
        self.assertEqual(details["node"], "negative")
        self.assertCountEqual(details["dependencies"], ["x", "zero"])
        self.assertCountEqual(details["consumers"], ["magnitude"])
        self.assertFalse(inspect_node(program, "x")["dependencies"])
        self.assertFalse(inspect_node(program, "magnitude")["consumers"])


if __name__ == "__main__":
    unittest.main()
