import json
import unittest
from pathlib import Path
from unittest.mock import patch

from ainative import core
from ainative.core import LangError, Program


def graph(inputs, nodes, output):
    return {"version": 2, "inputs": inputs, "nodes": nodes, "output": output}


def node(node_id, op, args=None, **params):
    result = {"id": node_id, "op": op, "args": args or {}}
    if params:
        result["params"] = params
    return result


def read(name):
    return node(name, "input", name=name)


def map_graph(item_type, body):
    return graph({"items": {"list": item_type}}, [
        node("mapped", "map", {"items": "items"}, body=body), read("items"),
    ], "mapped")


def fold_graph(item_type, acc_type, body):
    return graph({"items": {"list": item_type}, "seed": acc_type}, [
        node("folded", "fold", {"items": "items", "initial": "seed"}, body=body),
        read("items"), read("seed"),
    ], "folded")


class RuntimeV2Tests(unittest.TestCase):
    def error(self, code, function, *args, **kwargs):
        with self.assertRaises(LangError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, caught.exception.as_dict())
        return caught.exception.details

    def test_map_of_fold_reads_structured_fields_in_order(self):
        row = {"record": {"digits": {"list": "int"}, "start": "int"}}
        append_digit = graph({"item": "int", "acc": "int"}, [
            node("next", "add", {"left": "tens", "right": "item"}),
            node("tens", "mul", {"left": "acc", "right": "ten"}),
            node("ten", "const", value=10), read("item"), read("acc"),
        ], "next")
        number = graph({"item": row}, [
            node("number", "fold", {"initial": "start", "items": "digits"}, body=append_digit),
            node("start", "get", {"record": "item"}, field="start"),
            node("digits", "get", {"record": "item"}, field="digits"), read("item"),
        ], "number")
        program = Program(map_graph(row, number))
        values = [
            {"digits": [3, 0, 4], "start": 1}, {"digits": [], "start": 7},
            {"digits": [3, 0, 4], "start": 1}, {"digits": [4, 0, 3], "start": 1},
        ]
        self.assertEqual(program.node_types["mapped"], {"list": "int"})
        self.assertEqual(program.run({"items": values}), [1304, 7, 1304, 1403])
        self.assertEqual(program.run({"items": []}), [])

    def test_fold_item_and_accumulator_can_have_different_types(self):
        event = {"record": {"enabled": "bool", "label": "str"}}
        latest = graph({"acc": "str", "item": event}, [
            node("result", "choose", {"condition": "enabled", "then": "label", "else": "acc"}),
            node("enabled", "get", {"record": "item"}, field="enabled"),
            node("label", "get", {"record": "item"}, field="label"), read("item"), read("acc"),
        ], "result")
        program = Program(fold_graph(event, "str", latest))
        entries = [{"enabled": True, "label": x} for x in ("second", "first")]
        entries.append({"enabled": False, "label": "skip"})
        self.assertEqual(program.run({"items": entries, "seed": "initial"}), "first")
        self.assertEqual(program.run({"items": [], "seed": "initial"}), "initial")

    def test_bodies_cannot_capture_parent_nodes_or_inputs(self):
        for bad_node, path in [
            (node("out", "add", {"left": "item", "right": "items"}), "args/right"),
            (node("out", "input", name="items"), "params/name"),
        ]:
            with self.subTest(path=path):
                body = graph({"item": "int"}, [bad_node, read("item")], "out")
                details = self.error("E_REF", Program, map_graph("int", body))
                self.assertEqual(details["path"], "/nodes/0/params/body/nodes/0/" + path)

    def test_body_signatures_require_exact_names_and_types(self):
        for op, declarations in (
            ("map", {}), ("map", {"item": "int", "extra": "str"}), ("map", {"item": "bool"}),
            ("fold", {"item": "int"}), ("fold", {"acc": "int", "item": "int", "outer": "int"}),
            ("fold", {"acc": "int", "item": "str"}), ("fold", {"acc": "bool", "item": "int"}),
        ):
            with self.subTest(op=op, declarations=declarations):
                body = graph(declarations, [node("n", "const", value=1)], "n")
                outer = map_graph("int", body) if op == "map" else fold_graph("int", "int", body)
                with self.assertRaises(LangError):
                    Program(outer)
        body = graph({"item": "str", "acc": "int"}, [read("item")], "item")
        self.error("E_TYPE", Program, fold_graph("str", "int", body))

    def test_get_checks_the_record_and_field(self):
        for record_type, field in (("int", "missing"), ({"record": {"name": "str"}}, "missing")):
            with self.subTest(record_type=record_type):
                source = graph({"row": record_type}, [
                    node("field", "get", {"record": "row"}, field=field), read("row"),
                ], "field")
                self.error("E_TYPE", Program, source)

    def test_v2_validates_every_input_value(self):
        row = {"record": {"flags": {"list": "bool"}}}
        body = graph({"item": row}, [node("flags", "get", {"record": "item"}, field="flags"),
                                     read("item")], "flags")
        program = Program(map_graph(row, body))
        self.assertEqual(program.run({"items": [{"flags": [False, True]}]}), [[False, True]])
        for inputs, path in (
            ({"items": [{"flags": []}, {"flags": [True, 1]}]}, "/items/1/flags/1"),
            ({"items": [{}]}, "/items/0"), ({"items": [], "extra": 0}, ""),
        ):
            with self.subTest(inputs=inputs):
                self.assertEqual(self.error("E_INPUT", program.run, inputs)["path"], path)

    def test_draft_reports_holes_by_scoped_id_even_when_ids_repeat(self):
        pending_type = {"record": {"done": "bool"}}
        reduce = graph({"acc": "int", "item": "int"}, [
            read("acc"), node("fix/x", "hole", type=pending_type, goal="Classify this item"),
        ], "acc")
        body = graph({"item": {"list": "int"}}, [
            node("sum~", "fold", {"items": "item", "initial": "zero"}, body=reduce),
            read("item"), node("zero", "const", value=0),
        ], "sum~")
        source = map_graph({"list": "int"}, body)
        source["nodes"].append(node("fix/x", "hole", type="str", goal="Choose a label"))
        expected = [
            {"path": ["mapped", "sum~", "fix/x"], "type": pending_type, "goal": "Classify this item"},
            {"path": ["fix/x"], "type": "str", "goal": "Choose a label"},
        ]
        self.assertCountEqual(Program(source, allow_holes=True).holes, expected)
        self.assertCountEqual(self.error("E_INCOMPLETE", Program, source)["holes"], expected)

    def test_single_dead_hole_blocks_empty_map_and_fold(self):
        for op in ("map", "fold"):
            declarations = {"item": "int"} if op == "map" else {"item": "int", "acc": "int"}
            body = graph(declarations, [
                read("item"), node("todo", "hole", type="int", goal="Compute the weight"),
            ], "item")
            source = map_graph("int", body) if op == "map" else fold_graph("int", "int", body)
            source["nodes"].append(node("ready", "const", value=9))
            source["output"] = "ready"
            draft = Program(source, allow_holes=True)
            for items in ([], [1, 2]):
                with self.subTest(op=op, items=items):
                    inputs = {"items": items} if op == "map" else {"items": items, "seed": 0}
                    self.error("E_INCOMPLETE", draft.run, inputs)

    def test_holes_are_typed_and_only_well_formed_holes_are_allowed(self):
        source = graph({}, [node("todo", "hole", type="str", goal="Find a label"),
                            node("plus", "add", {"left": "todo", "right": "todo"})], "plus")
        self.error("E_TYPE", Program, source, allow_holes=True)
        for params in ({"goal": "Fill in"}, {"type": "bool"}, {"type": "bool", "goal": ""},
                       {"type": "int", "goal": 0}, {"type": "float", "goal": "Measure"}):
            with self.subTest(params=params), self.assertRaises(LangError):
                Program(graph({}, [node("todo", "hole", **params)], "todo"), allow_holes=True)

    def test_one_run_shares_its_evaluation_budget_with_all_nested_calls(self):
        identity = graph({"item": "int"}, [read("item")], "item")
        list_type = {"list": "int"}
        row = graph({"item": list_type}, [node("row", "map", {"items": "item"}, body=identity),
                                         read("item")], "row")
        self.assertEqual(core.MAX_NODE_EVALUATIONS, 100_000)
        with patch.object(core, "MAX_NODE_EVALUATIONS", 9):
            program = Program(map_graph(list_type, row))
            # Two root nodes, two for each row and one for each integer.
            at_limit = {"items": [[1], [2, 3]]}
            self.assertEqual(program.run(at_limit), at_limit["items"])
            details = self.error("E_LIMIT", program.run, {"items": [[1], [2, 3, 4]]})
            self.assertEqual(details["resource"], "node_evaluations")
            self.assertEqual((details["limit"], details["actual"]), (9, 10))
            self.assertEqual(program.run(at_limit), at_limit["items"])

    def test_body_depth_limit_counts_nested_bodies_from_the_root(self):
        nested = graph({"item": "int"}, [read("item")], "item")
        value = 5
        for depth in range(1, 18):
            nested = graph({"item": {"list": nested["inputs"]["item"]}}, [
                node("mapped", "map", {"items": "item"}, body=nested), read("item"),
            ], "mapped")
            value = [value]
            if depth == 16:
                self.assertEqual(Program(nested).run({"item": value}), value)
        self.error("E_LIMIT", Program, nested)

    def test_inferred_map_type_obeys_the_declared_type_depth_limit(self):
        def map_returning(value_type):
            body = graph({"item": "int"}, [
                node("todo", "hole", type=value_type, goal="Build lists"),
            ], "todo")
            return Program(map_graph("int", body), allow_holes=True)

        spec = "int"
        for _ in range(63):
            spec = {"list": spec}
        self.assertEqual(map_returning(spec).node_types["mapped"], {"list": spec})
        self.error("E_LIMIT", map_returning, {"list": spec})

    def test_v1_programs_remain_compatible_and_reject_v2_operations(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "visits"
        visits = json.loads((example / "program.json").read_text(encoding="utf-8"))
        inputs = json.loads((example / "input.json").read_text(encoding="utf-8"))
        for version in (1, 2):
            with self.subTest(version=version):
                self.assertEqual(Program(dict(visits, version=version)).run(inputs), 2)
        identity = graph({"item": "int"}, [read("item")], "item")
        keep = graph({"item": "int", "acc": "str"}, [read("acc")], "acc")
        for source in (
            graph({"r": {"record": {"x": "int"}}}, [
                node("x", "get", {"record": "r"}, field="x"), read("r"),
            ], "x"),
            graph({}, [node("todo", "hole", type="int", goal="Choose a number")], "todo"),
            map_graph("int", identity), fold_graph("int", "str", keep),
        ):
            with self.subTest(op=source["nodes"][0]["op"]):
                self.error("E_OP", Program, dict(source, version=1))
        for version in (1, True, 2.0, "2"):
            with self.subTest(body_version=version):
                with self.assertRaises(LangError):
                    Program(map_graph("int", dict(identity, version=version)))


if __name__ == "__main__":
    unittest.main()
