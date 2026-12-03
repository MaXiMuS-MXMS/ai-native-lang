import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from ainative.core import LangError, Program


def graph(inputs, nodes, output, version=2):
    return {"version": version, "inputs": inputs, "nodes": nodes, "output": output}


def node(node_id, op, args=None, **params):
    return {"id": node_id, "op": op, "args": args or {}, "params": params}


def read(name):
    return node(name, "input", name=name)


def row_reductions():
    body = graph({"acc": "int", "item": "int"}, [
        node("next", "sub", {"left": "acc", "right": "item"}), read("acc"), read("item"),
    ], "next")
    row = graph({"item": {"list": "int"}}, [
        node("reduce", "fold", {"items": "item", "initial": "next"}, body=body),
        node("next", "const", value=10), read("item"),
    ], "reduce")
    return graph({"rows": {"list": {"list": "int"}}}, [
        node("per/row", "map", {"items": "rows"}, body=row),
        node("next", "const", value=40), read("rows"),
    ], "per/row")


class TraceTests(unittest.TestCase):
    def test_scoped_fold_samples_record_the_actual_operands_and_iteration_indexes(self):
        source = row_reductions()
        original = deepcopy(source)
        program = Program(source)
        inputs = {"rows": [[1, 2], [], [4, -1]]}
        report = program.trace(inputs, ["per/row", "reduce", "next"], limit=3)
        self.assertEqual(report, {
            "ok": True, "observed_count": 4,
            "samples": [
                {"occurrence": 1, "iterations": [0, 0], "args": {"left": 10, "right": 1}, "result": 9},
                {"occurrence": 2, "iterations": [0, 1], "args": {"left": 9, "right": 2}, "result": 7},
                {"occurrence": 3, "iterations": [2, 0], "args": {"left": 10, "right": 4}, "result": 6},
            ],
            "output": {"kind": "list", "length": 3, "items": [7, 10, 7]},
        })
        self.assertEqual(program.run(inputs), [7, 10, 7])
        self.assertEqual(program.trace(inputs, ["next"])["samples"], [
            {"occurrence": 1, "iterations": [], "args": {}, "result": 40},
        ])
        self.assertEqual([s["iterations"] for s in program.trace(inputs, ["per/row", "next"])["samples"]],
                         [[0], [1], [2]])
        self.assertEqual(source, original)
        self.assertEqual(inputs, {"rows": [[1, 2], [], [4, -1]]})

    def test_empty_collection_and_eager_v1_nodes(self):
        reports = Program(row_reductions()).trace({"rows": []}, ["per/row", "reduce", "next"])
        self.assertEqual(reports, {
            "ok": True, "observed_count": 0, "samples": [],
            "output": {"kind": "list", "length": 0, "items": []},
        })
        old = Program(graph({}, [
            node("unused", "const", value=False), node("done", "const", value=42),
        ], "done", version=1))
        self.assertIs(old.trace({}, ["unused"])["samples"][0]["result"], False)
        self.assertEqual(old.trace({}, ["unused"])["output"], 42)

    def test_runtime_failure_returns_prior_samples_and_same_evaluation_error(self):
        body = graph({"item": "int"}, [
            node("double", "add", {"left": "item", "right": "item"}), read("item"),
        ], "double")
        program = Program(graph({"items": {"list": "int"}}, [
            node("out", "map", {"items": "items"}, body=body), read("items"),
        ], "out"))
        inputs = {"items": [3, 1 << 4095]}
        trace = program.trace(inputs, ["out", "double"], limit=1)
        with self.assertRaises(LangError) as failure:
            program.run(inputs)
        self.assertEqual(trace, {
            "ok": False, "error": failure.exception.as_dict(), "observed_count": 1,
            "samples": [{"occurrence": 1, "iterations": [0], "args": {"left": 3, "right": 3},
                         "result": 6}],
            "interrupted": {"occurrence": 2, "iterations": [1], "args": {
                "left": {"kind": "int", "bits": 4096, "sign": 1},
                "right": {"kind": "int", "bits": 4096, "sign": 1},
            }},
        })
        previous = program.trace(inputs, ["out", "item"], limit=1)
        self.assertEqual(previous["observed_count"], 2)
        self.assertNotIn("interrupted", previous)
        first = program.trace({"items": [1 << 4095]}, ["out", "double"])
        self.assertEqual((first["observed_count"], first["samples"]), (0, []))
        self.assertEqual(first["interrupted"]["occurrence"], 1)
        self.assertEqual(first["interrupted"]["iterations"], [0])
        enclosing = program.trace(inputs, ["out"])
        self.assertEqual(enclosing["observed_count"], 0)
        self.assertEqual(enclosing["interrupted"]["iterations"], [])
        self.assertEqual(enclosing["interrupted"]["args"]["items"]["length"], 2)
        with patch("ainative.core.MAX_NODE_EVALUATIONS", 4):
            limited = program.trace({"items": [1, 2]}, ["out", "double"])
            self.assertEqual(limited["error"]["resource"], "node_evaluations")
            self.assertEqual(limited["observed_count"], 1)
            self.assertEqual(limited["samples"][0]["result"], 2)
            self.assertTrue(program.trace({"items": [1]}, ["out", "double"])["ok"])

    def test_wide_and_deep_previews_are_bounded_and_do_not_copy_the_output(self):
        class NoDeepcopy(list):
            def __deepcopy__(self, memo):
                raise AssertionError("A trace must not copy an entire input or output collection")

        key = "x" * 10_000
        long_text = "z" * 50_000
        spec = {"record": {key: {"list": {"list": "str"}}, "amount": "int", "label": "str", "extra": "int"}}
        program = Program(graph({"r": spec}, [read("r")], "r"))
        record = {key: NoDeepcopy([[long_text]] * 200), "amount": -(1 << 500), "label": long_text, "extra": 7}
        report = program.trace({"r": record}, ["r"])
        fields = report["samples"][0]["result"]["fields"]
        self.assertEqual(fields, [
            {"name": {"kind": "str", "length": len(key), "prefix": key[:80]},
             "value": {"kind": "list", "length": 200, "items": [{"kind": "list", "length": 1}] * 3}},
            {"name": "amount", "value": {"kind": "int", "bits": 501, "sign": -1}},
            {"name": "label", "value": {"kind": "str", "length": len(long_text), "prefix": long_text[:80]}},
        ])
        self.assertEqual(report["output"], report["samples"][0]["result"])
        self.assertEqual(report["output"]["length"], 4)
        self.assertLess(len(json.dumps(report)), 2000)
        fields.clear()
        self.assertEqual(len(record), 4)
        self.assertEqual(len(program.trace({"r": record}, ["r"])["output"]["fields"]), 3)

    def test_input_errors_have_no_samples_and_bound_large_diagnostics(self):
        program = Program(graph({"x": "int"}, [read("x")], "x"))
        keys = [str(i) + "k" * 4096 for i in range(500)]
        error = program.trace(dict.fromkeys(keys, 3), ["x"])
        self.assertFalse(error["ok"])
        self.assertEqual(error["observed_count"], 0)
        self.assertEqual(error["samples"], [])
        self.assertEqual(error["error"]["code"], "E_INPUT")
        self.assertEqual(error["error"]["extra"]["length"], len(keys))
        self.assertLess(len(json.dumps(error)), 1200)

    def test_invalid_requests_and_incomplete_drafts_raise(self):
        program = Program(row_reductions())
        for path, limit, code in [
            ([], 4, "INVALID_TRACE"), ([""], 4, "INVALID_TRACE"), ("next", 4, "INVALID_TRACE"),
            (["per/row", False], 1, "INVALID_TRACE"), (["absent"], 1, "UNKNOWN_NODE"),
            (["next", "x"], 1, "UNKNOWN_NODE"), (["next"], 0, "INVALID_TRACE"),
            (["next"], 17, "INVALID_TRACE"), (["next"], True, "INVALID_TRACE"),
        ]:
            with self.subTest(path=path, limit=limit), self.assertRaises(LangError) as caught:
                program.trace({"rows": []}, path, limit=limit)
            self.assertEqual(caught.exception.code, code)
        draft = Program(graph({}, [node("h", "hole", type="int", goal="Choose an integer")], "h"),
                        allow_holes=True)
        with self.assertRaises(LangError) as caught:
            draft.trace({}, ["h"])
        self.assertEqual(caught.exception.code, "E_INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
