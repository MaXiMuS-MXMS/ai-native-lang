import unittest
from copy import deepcopy
from itertools import permutations

from ainative.core import LangError, Program
from ainative.editing import patch


def node(node_id, op, args=None, **params):
    row = {"id": node_id, "op": op, "args": args or {}}
    if params:
        row["params"] = params
    return row


def graph(output, *nodes, inputs=None):
    return {"version": 2, "inputs": inputs or {}, "nodes": list(nodes), "output": output}


def contract(expected, **inputs):
    return {"version": 1, "cases": [{"id": "result", "inputs": inputs, "expected": expected}]}


def edit(section, field, before, after, **selector):
    return {**selector, "section": section, "field": field, "before": before, "after": after}


def batch(*edits):
    return {"version": 1, "edits": list(edits)}


def constant_body(value):
    return graph("k/~", node("k/~", "const", value=value), inputs={"item": "int"})


class AtomicPatchTests(unittest.TestCase):
    def apply(self, source, change, cases):
        original = deepcopy((source, change, cases))
        try:
            return patch(source, change, cases)
        finally:
            self.assertEqual((source, change, cases), original)

    def reject(self, code, source, change, cases):
        with self.assertRaises(LangError) as caught:
            self.apply(source, change, cases)
        self.assertEqual(caught.exception.code, code, caught.exception.as_dict())
        return caught.exception.details

    def test_both_operands_can_change_type_together(self):
        def comparison(left, right):
            return graph("same", node("same", "eq", {"left": "x", "right": "y"}),
                         node("x", "const", value=left), node("y", "const", value=right))

        source = comparison(1, 2)
        edits = [edit("params", "value", 1, "ok", node="x"),
                 edit("params", "value", 2, "ok", path=["y"])]
        for change in edits:
            self.reject("E_TYPE", source, change, contract(True))
        for order in permutations(edits):
            with self.subTest(order=order):
                updated = self.apply(source, batch(*order), contract(True))
                self.assertEqual(updated, comparison("ok", "ok"))

    def test_reversing_a_dependency_checks_only_the_final_graph_and_contract(self):
        def chain(a_left, b_left):
            return graph("a", node("a", "add", {"left": a_left, "right": "one"}),
                         node("b", "add", {"left": b_left, "right": "one"}),
                         node("one", "const", value=1))

        source = chain("one", "a")
        reverse = edit("args", "left", "one", "b", node="a")
        detach = edit("args", "left", "a", "one", node="b")
        self.reject("E_CYCLE", source, reverse, contract(3))
        self.reject("CONTRACT_FAILED", source, detach, contract(3))
        for order in permutations((reverse, detach)):
            self.assertEqual(self.apply(source, batch(*order), contract(3)), chain("b", "one"))
        error = self.reject("CONTRACT_FAILED", source, batch(reverse, detach), contract(9))
        self.assertEqual(error["report"]["failures"], [
            {"case": "result", "node": "a", "inputs": {}, "expected": 9, "actual": 3},
        ])

    def test_distinct_ports_on_one_node_can_change_together(self):
        def difference(left, right, spare=7):
            return graph("delta", node("delta", "sub", {"left": left, "right": right}),
                         node("one", "const", value=1), node("two", "const", value=2),
                         node("spare", "const", value=spare))

        source = difference("one", "two")
        left = edit("args", "left", "one", "two", node="delta")
        right = edit("args", "right", "two", "one", path=["delta"])
        for order in permutations((left, right)):
            updated = self.apply(source, batch(*order), contract(1))
            self.assertEqual(updated, difference("two", "one"))
            stale = self.reject("PATCH_CONFLICT", updated, batch(*order), contract(1))
            self.assertEqual((stale["edit_index"], stale["expected"], stale["actual"]),
                             (0, order[0]["before"], order[0]["after"]))
        concurrent = self.apply(source, edit("params", "value", 7, 9, node="spare"), contract(-1))
        self.assertEqual(self.apply(concurrent, batch(left, right), contract(1)),
                         difference("two", "one", spare=9))

    def test_nodes_sharing_an_args_dictionary_are_independent_targets(self):
        shared = {"left": "one", "right": "two"}
        source = graph("out", node("out", "sub", shared), node("sibling", "sub", shared),
                       node("one", "const", value=1), node("two", "const", value=2))
        update = edit("args", "left", "one", "two", node="out")
        result = self.apply(source, batch(update), contract(0))
        self.assertEqual(result["nodes"][0]["args"], {"left": "two", "right": "two"})
        self.assertEqual(result["nodes"][1]["args"], {"left": "one", "right": "two"})

    def test_separate_scopes_and_literal_ids_survive_every_order(self):
        def maps(left, right, root_value):
            return graph("first", node("first", "map", {"items": "xs"}, body=left),
                         node("second", "map", {"items": "xs"}, body=right),
                         node("first/k/~", "const", value=root_value), node("xs", "input", name="xs"),
                         inputs={"xs": {"list": "int"}})

        shared = constant_body(1)
        source = maps(shared, shared, 1)
        expected = maps(constant_body(2), constant_body(3), 4)
        changes = [edit("params", "value", 1, 2, path=["first", "k/~"]),
                   edit("params", "value", 1, 3, path=["second", "k/~"]),
                   edit("params", "value", 1, 4, node="first/k/~")]
        self.assertEqual(self.apply(source, batch(changes[0]), contract([2], xs=[9])),
                         maps(constant_body(2), constant_body(1), 1))
        for order in permutations(changes):
            with self.subTest(order=order):
                self.assertEqual(self.apply(source, batch(*order), contract([2], xs=[9])), expected)

    def test_owner_port_is_disjoint_from_a_body_edit(self):
        def mapped(items, body):
            return graph("m", node("m", "map", {"items": items}, body=body),
                         node("short", "input", name="short"), node("long", "input", name="long"),
                         inputs={"short": {"list": "int"}, "long": {"list": "int"}})

        body = constant_body(1)
        source = mapped("short", body)
        expected = mapped("long", constant_body(2))
        port = edit("args", "items", "short", "long", node="m")
        cases = contract([2, 2], short=[4], long=[6, 8])
        for target in [edit("params", "value", 1, 2, path=["m", "k/~"]),
                       edit("params", "body", body, constant_body(2), path=["m"])]:
            for order in permutations((port, target)):
                self.assertEqual(self.apply(source, batch(*order), cases), expected)

    def test_duplicate_root_aliases_report_indices_of_the_actual_pair(self):
        source = graph("out", node("out", "const", value=1), node("unused", "const", value=0))
        unrelated = edit("params", "value", 0, 3, node="unused")
        root = edit("params", "value", 1, 2, node="out")
        alias = edit("params", "value", 1, 4, path=["out"])
        for first, last in permutations((root, alias)):
            error = self.reject("PATCH_OVERLAP", source, batch(unrelated, first, last), contract(4))
            self.assertEqual((error["edit_index"], error["conflicting_index"]), (2, 1))

    def test_body_replacement_overlaps_a_deep_descendant_in_either_order(self):
        def inner(value):
            return graph("each", node("each", "map", {"items": "row"}, body=constant_body(value)),
                         node("row", "input", name="item"), inputs={"item": {"list": "int"}})

        body = inner(1)
        source = graph("outer", node("outer", "map", {"items": "rows"}, body=body),
                       node("rows", "input", name="rows"), inputs={"rows": {"list": {"list": "int"}}})
        replace_body = edit("params", "body", body, inner(5), node="outer")
        replace_leaf = edit("params", "value", 1, 3, path=["outer", "each", "k/~"])
        for order in permutations((replace_body, replace_leaf)):
            error = self.reject("PATCH_OVERLAP", source, batch(*order), contract([[5]], rows=[[0]]))
            self.assertEqual((error["edit_index"], error["conflicting_index"]), (1, 0))

    def test_invalid_entries_and_stale_guards_identify_the_failing_edit(self):
        source = graph("x", node("x", "const", value=0), node("y", "const", value=1))
        first = edit("params", "value", 0, 2, node="x")
        second = edit("params", "value", 1, 3, path=["y"])
        for invalid, code in [(None, "INVALID_PATCH"), (batch(second), "INVALID_PATCH"),
                              (dict(second, field="absent"), "INVALID_PATCH"),
                              (dict(second, path=["unknown", "y"]), "UNKNOWN_NODE"),
                              (dict(second, before=True), "PATCH_CONFLICT")]:
            with self.subTest(entry=invalid):
                error = self.reject(code, source, batch(first, invalid), contract(2))
                self.assertEqual(error["edit_index"], 1)
                if code == "PATCH_CONFLICT":
                    self.assertIs(error["expected"], True)
                    self.assertIs(type(error["actual"]), int)
                    self.assertEqual(error["actual"], 1)

    def test_final_type_error_keeps_the_affected_nodes_diagnostic(self):
        source = graph("sum", node("sum", "add", {"left": "x", "right": "y"}),
                       node("x", "const", value=1), node("y", "const", value=2))
        final = deepcopy(source)
        final["nodes"][1]["params"]["value"] = "bad"
        final["nodes"][2]["params"]["value"] = 3
        with self.assertRaises(LangError) as direct:
            Program(final)
        bad = edit("params", "value", 1, "bad", path=["x"])
        other = edit("params", "value", 2, 3, path=["y"])
        error = self.reject("E_TYPE", source, batch(bad, other), contract(0))
        for key in ("node", "path", "expected", "actual"):
            self.assertEqual(error[key], direct.exception.details[key])

    def test_singleton_matches_legacy_and_the_envelope_is_strict(self):
        source = graph("x", node("x", "const", value=1))
        change = edit("params", "value", 1, 2, node="x")
        for version in (1, 2):
            base = dict(source, version=version)
            self.assertEqual(self.apply(base, batch(change), contract(2)),
                             self.apply(base, change, contract(2)))
        malformed = [[], {"edits": [change]}, {"version": 1}, batch(), {"version": 1, "edits": change},
                     dict(batch(change), extra=True), {**change, **batch(change)}]
        malformed.extend(dict(batch(change), version=v) for v in (True, 1.0, "1", 2))
        for invalid in malformed:
            with self.subTest(envelope=invalid):
                self.reject("INVALID_PATCH", source, invalid, contract(2))
