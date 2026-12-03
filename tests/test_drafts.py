import json
import unittest
from copy import deepcopy
from pathlib import Path

from ainative.core import LangError, Program
from ainative.drafts import context, describe, fill, finish, reopen, start, status


def node(node_id, operation, args=None, **params):
    raw = {"id": node_id, "op": operation, "args": args or {}}
    if params:
        raw["params"] = params
    return raw


def hole(name, spec, goal):
    return node(name, "hole", type=spec, goal=goal)


def edit(revision, path, *nodes):
    return {"base_revision": revision, "path": path, "nodes": list(nodes)}


def suite(*cases):
    return {"version": 1, "cases": [
        {"id": str(i), "inputs": inputs, "expected": expected}
        for i, (inputs, expected) in enumerate(cases)
    ]}


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.signature = {"inputs": {"x": "int"}, "output": "int", "goal": "Add one to x"}
        self.contract = suite(({"x": -2}, -1), ({"x": 4}, 5))

    def partial(self):
        draft = start(self.signature, self.contract)
        change = edit(0, ["result"],
                      node("result", "add", {"left": "x", "right": "offset"}),
                      node("x", "input", name="x"), hole("offset", "int", "The increment"))
        return fill(draft, change)

    def rejected(self, code, function, *args):
        with self.assertRaises(LangError) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code)
        return caught.exception.as_dict()

    def test_start_creates_one_typed_hole_and_keeps_caller_values_isolated(self):
        signature = {"inputs": {"x": {"list": "int"}}, "output": {"list": "int"}, "goal": "Copy input"}
        contract = suite(({"x": [1]}, [1]))
        draft = start(signature, contract)
        signature["inputs"]["x"]["list"] = "str"
        signature["output"]["list"] = "str"
        contract["cases"][0]["expected"].append(12)
        self.assertEqual(set(draft), {"draft_version", "revision", "signature", "program", "contract"})
        self.assertEqual((draft["draft_version"], draft["revision"], draft["program"]["version"]), (1, 0, 2))
        self.assertEqual(draft["signature"]["output"], {"list": "int"})
        self.assertEqual(draft["contract"]["cases"][0]["expected"], [1])
        report = status(draft)
        self.assertEqual(report["holes"], [{"path": ["result"], "type": {"list": "int"}, "goal": "Copy input"}])
        self.assertFalse(report["complete"])
        self.assertEqual(report["inputs"], {"x": {"list": "int"}})
        self.assertEqual(report["contract_cases"], ["0"])
        self.assertEqual(report["output_type"], {"list": "int"})
        self.assertEqual(report["global_goal"], "Copy input")
        report["holes"][0]["type"]["list"] = "str"
        self.assertEqual(status(draft)["holes"][0]["type"], {"list": "int"})
        error = self.rejected("INCOMPLETE_DRAFT", finish, draft)
        self.assertEqual(error["holes"], status(draft)["holes"])

    def test_invalid_signature_contract_values_and_conflicts_are_caught_at_start(self):
        for signature in (dict(self.signature, goal=""), dict(self.signature, extra=42)):
            self.rejected("INVALID_SIGNATURE", start, signature, self.contract)
        error = self.rejected("E_TYPE", start, dict(self.signature, output={"list": "float"}), self.contract)
        self.assertEqual(error["path"], "/output/list")
        invalid = [
            (suite(({"x": True}, 1)), "/cases/0/inputs/x"),
            (suite(({"x": 1}, True)), "/cases/0/expected"),
        ]
        for contract, path in invalid:
            with self.subTest(path=path):
                error = self.rejected("CONTRACT_CASE_ERROR", start, self.signature, contract)
                self.assertEqual((error["case"], error["path"], error["cause"]["code"]), ("0", path, "E_INPUT"))
        self.rejected("INVALID_CONTRACT", start, self.signature, suite())
        self.rejected("CONTRACT_CONFLICT", start, self.signature, suite(({"x": 1}, 2), ({"x": 1}, 3)))

    def test_partial_fill_then_final_contract_verification(self):
        draft = self.partial()
        original = deepcopy(draft)
        self.assertEqual(status(draft)["holes"], [
            {"path": ["offset"], "type": "int", "goal": "The increment"},
        ])
        self.assertEqual(context(draft, ["offset"]), {
            "revision": 1, "path": ["offset"], "type": "int", "goal": "The increment",
            "global_goal": self.signature["goal"], "blocked_nodes": ["offset", "result"],
            "inputs": {"x": "int"}, "consumers": ["result"], "available_nodes": {"x": "int"},
        })
        error = self.rejected("REVISION_CONFLICT", fill, draft, edit(0, ["offset"], node("offset", "const", value=1)))
        self.assertEqual((error["expected"], error["actual"]), (0, 1))
        error = self.rejected("CONTRACT_FAILED", fill, draft, edit(1, ["offset"], node("offset", "const", value=0)))
        self.assertEqual((error["report"]["passed"], error["report"]["total"]), (0, 2))
        self.assertEqual(error["report"]["failures"][0]["actual"], -2)
        self.assertEqual(draft, original)
        change = edit(1, ["offset"], node("offset", "const", value=1))
        done = fill(draft, change)
        change["nodes"][0]["params"]["value"] = 99
        self.assertEqual(draft, original)
        self.assertEqual(done["revision"], 2)
        self.assertEqual(done["signature"], self.signature)
        self.assertTrue(status(done)["complete"])
        self.assertEqual(status(done)["holes"], [])
        output = finish(done)
        self.assertEqual(Program(output).run({"x": 8}), 9)
        self.assertEqual(set(output), {"version", "inputs", "nodes", "output"})
        self.rejected("UNKNOWN_HOLE", fill, done, edit(2, ["offset"], node("offset", "const", value=0)))
        done["contract"]["cases"][0]["expected"] = 14
        self.rejected("CONTRACT_FAILED", finish, done)
        self.rejected("CONTRACT_FAILED", status, done)

    def test_only_the_selected_hole_and_fresh_contributing_helpers_can_change(self):
        draft = self.partial()
        original = deepcopy(draft)
        cases = [
            ("no root", [node("other", "const", value=1)]),
            ("same root twice", [node("offset", "const", value=1), node("offset", "const", value=2)]),
            ("duplicate helper", [node("offset", "add", {"left": "h", "right": "h"}),
                                  node("h", "const", value=1), node("h", "const", value=2)]),
            ("unrelated existing ID", [node("offset", "const", value=1), node("x", "const", value=7)]),
            ("disconnected helper", [node("offset", "const", value=1), hole("unused", "int", "Idle")]),
            ("disconnected reader", [node("offset", "const", value=1), node("unused", "input", name="x")]),
            ("unchanged obligation", [hole("offset", "int", "Different wording")]),
        ]
        for label, fragment in cases:
            with self.subTest(case=label):
                self.rejected("INVALID_FILL", fill, draft, edit(1, ["offset"], *fragment))
                self.assertEqual(draft, original)
        self.rejected("E_CYCLE", fill, draft, edit(1, ["offset"],
                      node("offset", "sub", {"left": "result", "right": "x"})))
        self.assertEqual(draft, original)

    def test_output_type_cannot_change_and_external_ids_are_checked(self):
        initial = start(self.signature, self.contract)
        error = self.rejected("FILL_TYPE_MISMATCH", fill, initial,
                              edit(0, ["result"], node("result", "const", value=False)))
        self.assertEqual((error["hole_path"], error["expected"], error["actual"]), (["result"], "int", "bool"))
        self.rejected("E_REF", fill, initial, edit(0, ["result"],
                      node("result", "add", {"left": "absent", "right": "absent"})))

    def test_fragment_can_reuse_a_visible_existing_node(self):
        draft = self.partial()
        change = edit(1, ["offset"],
                      node("one", "const", value=1), node("zero", "sub", {"left": "x", "right": "x"}),
                      node("offset", "add", {"left": "one", "right": "zero"}))
        done = fill(draft, change)
        self.assertEqual(Program(finish(done)).run({"x": 10}), 11)

    def test_context_blocks_transitive_consumers_and_describe_exposes_the_definition(self):
        initial = start(self.signature, self.contract)
        stage = node("stage", "add", {"left": "unknown", "right": "unknown"})
        draft = fill(initial, edit(0, ["result"],
                     stage, node("result", "add", {"left": "x", "right": "stage"}),
                     node("x", "input", name="x"), hole("unknown", "int", "Half the increment")))
        details = context(draft, ["unknown"])
        self.assertEqual(details["available_nodes"], {"x": "int"})
        self.assertEqual(details["blocked_nodes"], ["result", "stage", "unknown"])
        self.assertEqual(details["consumers"], ["stage"])
        operation = describe(draft, ["stage"])
        self.assertEqual((operation["revision"], operation["path"], operation["operation"]), (1, ["stage"], stage))
        self.assertEqual(operation["ports"]["left"], {"source": "unknown", "type": "int"})
        self.assertEqual(operation["consumers"], ["result"])
        self.rejected("UNKNOWN_NODE", describe, draft, ["stage", "unknown"])

    def test_nested_handoff_uses_lexical_inputs_and_stable_id_paths(self):
        spec = {"list": "int"}
        initial = start({"inputs": {"xs": spec}, "output": spec, "goal": "Increment every element"},
                        suite(({"xs": [1, 4]}, [2, 5]), ({"xs": []}, [])))
        body = {"version": 2, "inputs": {"item": "int"},
                "nodes": [hole("value/~", "int", "Increment item")], "output": "value/~"}
        outer = edit(0, ["result"], node("xs", "input", name="xs"),
                     node("result", "map", {"items": "xs"}, body=body))
        draft = fill(initial, outer)
        path = ["result", "value/~"]
        details = context(draft, path)
        self.assertEqual((details["path"], details["inputs"], details["available_nodes"]),
                         (path, {"item": "int"}, {}))
        self.assertEqual(status(draft)["holes"], [{"path": path, "type": "int", "goal": "Increment item"}])
        original = deepcopy(draft)
        self.rejected("UNKNOWN_HOLE", fill, draft, edit(1, ["value/~"], node("value/~", "const", value=1)))
        self.rejected("E_REF", fill, draft, edit(1, path, node("value/~", "input", name="xs")))
        self.rejected("E_REF", fill, draft, edit(1, path, node("value/~", "add", {"left": "xs", "right": "xs"})))
        self.assertEqual(draft, original)
        done = fill(draft, edit(1, path,
                    node("value/~", "add", {"left": "item", "right": "xs"}),
                    node("item", "input", name="item"), node("xs", "const", value=1)))
        self.assertEqual(draft, original)
        self.assertEqual(Program(finish(done)).run({"xs": [7, 0]}), [8, 1])
        operation = describe(done, path)
        self.assertEqual((operation["path"], operation["type"], operation["revision"]), (path, "int", 2))
        self.assertEqual(operation["ports"]["left"], {"source": "item", "type": "int"})
        # A local helper may reuse a name in an outer lexical scope.
        self.assertEqual(done["program"]["nodes"][0], original["program"]["nodes"][0])

    def test_a_new_body_cannot_hide_a_disconnected_obligation(self):
        spec = {"list": "int"}
        draft = start({"inputs": {"xs": spec}, "output": spec, "goal": "Copy the list"},
                      suite(({"xs": [7]}, [7])))
        body = {"version": 2, "inputs": {"item": "int"}, "output": "echo",
                "nodes": [node("echo", "input", name="item"), hole("unused", "str", "Unused")]}
        error = self.rejected("INVALID_FILL", fill, draft, edit(0, ["result"],
                             node("result", "map", {"items": "xs"}, body=body), node("xs", "input", name="xs")))
        self.assertEqual((error["scope"], error["nodes"]), (["result"], ["unused"]))

    def test_recorded_author_can_stage_fold_inputs_for_the_reader_fragment(self):
        root = Path(__file__).resolve().parents[1] / "experiments" / "handoff"
        for task, inputs, expected in (("energy", {"readings": [-6, 0, 9]}, 36),
                                       ("radix", {"coefficients": [5, -3, 1]}, 37)):
            with self.subTest(task=task):
                def load(name):
                    return json.loads((root / task / (name + ".json")).read_text(encoding="utf-8"))

                signature = load("signature")
                draft = start(signature, load("contract"))
                author = load("author-edit")
                checkpoint = fill(draft, author)
                path = status(checkpoint)["holes"][0]["path"]
                self.assertEqual(context(checkpoint, path)["available_nodes"], {"acc": "int", "item": "int"})
                reader = describe(checkpoint, path[:-1] + ["item"])
                self.assertEqual(reader["operation"], node("item", "input", name="item"))
                done = checkpoint
                for step in load("fragment"):
                    done = fill(done, step)
                self.assertEqual(done["signature"], signature)
                self.assertEqual(Program(finish(done)).run(inputs), expected)

                fold = next(raw for raw in author["nodes"] if raw["op"] == "fold")
                fold["params"]["body"]["nodes"].append(node("unused", "const", value=9))
                error = self.rejected("INVALID_FILL", fill, draft, author)
                self.assertEqual((error["scope"], error["nodes"]), (["result"], ["unused"]))

    def test_reopen_escapes_a_failed_decomposition_without_mutating_the_old_revision(self):
        initial = start(self.signature, self.contract)
        trapped = fill(initial, edit(0, ["result"],
                       node("zero", "const", value=0), hole("factor", "int", "Choose the factor"),
                       node("result", "mul", {"left": "zero", "right": "factor"})))
        original = deepcopy(trapped)
        self.rejected("CONTRACT_FAILED", fill, trapped, edit(1, ["factor"], node("factor", "input", name="x")))
        request = {"base_revision": 1, "path": ["result"], "goal": "Compute the incremented input"}
        self.rejected("REVISION_CONFLICT", reopen, trapped, dict(request, base_revision=0))
        self.rejected("INVALID_REOPEN", reopen, trapped, dict(request, base_revision=True))
        self.rejected("INVALID_REOPEN", reopen, trapped, dict(request, path=["factor"]))
        self.rejected("INVALID_REOPEN", reopen, trapped, dict(request, goal=""))
        self.rejected("UNKNOWN_NODE", reopen, trapped, dict(request, path=["missing"]))
        opened = reopen(trapped, request)
        self.assertEqual(trapped, original)
        self.assertEqual(opened["revision"], 2)
        self.assertEqual(opened["program"]["nodes"], [hole("result", "int", request["goal"])])
        self.assertEqual((opened["signature"], opened["contract"]), (self.signature, self.contract))
        self.rejected("REVISION_CONFLICT", reopen, opened, request)
        repaired = fill(opened, edit(2, ["result"],
                        node("result", "add", {"left": "x", "right": "one"}),
                        node("x", "input", name="x"), node("one", "const", value=1)))
        self.assertEqual(Program(finish(repaired)).run({"x": 13}), 14)
        self.assertEqual(status(trapped)["holes"][0]["path"], ["factor"])

    def test_reopen_keeps_shared_dependencies_and_removes_exclusive_transitive_dependencies(self):
        draft = start(dict(self.signature, goal="Four times x plus five"), suite(({"x": 3}, 17)))
        completed = fill(draft, edit(0, ["result"],
                         node("part", "add", {"left": "shared", "right": "private_square"}),
                         node("private_square", "mul", {"left": "private", "right": "private"}),
                         node("private", "const", value=2), node("x", "input", name="x"),
                         node("shared", "add", {"left": "x", "right": "x"}),
                         node("bias", "const", value=1),
                         node("sibling", "add", {"left": "shared", "right": "bias"}),
                         node("result", "add", {"left": "part", "right": "sibling"})))
        goal = "Double x and add four"
        opened = reopen(completed, {"base_revision": 1, "path": ["part"], "goal": goal})
        expected = [hole("part", "int", goal) if raw["id"] == "part" else raw
                    for raw in completed["program"]["nodes"] if raw["id"] not in {"private_square", "private"}]
        self.assertEqual(opened["program"]["nodes"], expected)
        self.assertEqual(describe(opened, ["sibling"])["ports"]["left"], {"source": "shared", "type": "int"})
        repaired = fill(opened, edit(2, ["part"], node("private", "const", value=4),
                        node("part", "add", {"left": "shared", "right": "private"})))
        self.assertEqual(Program(finish(repaired)).run({"x": 2}), 13)

    def test_reopen_pins_the_scope_output_even_if_it_was_a_dependency(self):
        draft = self.partial()
        completed = fill(draft, edit(1, ["offset"], node("offset", "const", value=1)))
        # A saved graph may have independently checked nodes outside its output closure.
        completed["program"]["nodes"].extend([
            node("unused", "const", value=21), node("private", "const", value=7),
            node("probe", "add", {"left": "result", "right": "private"}),
        ])
        self.assertTrue(status(completed)["complete"])
        opened = reopen(completed, {"base_revision": 2, "path": ["probe"], "goal": "Rework the probe"})
        self.assertEqual([raw["id"] for raw in opened["program"]["nodes"]],
                         ["result", "x", "offset", "unused", "probe"])
        self.assertEqual(describe(opened, ["result"])["ports"]["left"]["source"], "x")

    def test_reopen_only_prunes_in_the_selected_scope_and_drops_an_opened_map_body(self):
        output = {"list": "int"}
        draft = start({"inputs": {"xs": output}, "output": output, "goal": "Increment each item"},
                      suite(({"xs": [2]}, [3])))
        body = {"version": 2, "inputs": {"item": "int"}, "output": "next", "nodes": [
            node("source", "input", name="item"), node("one", "const", value=1),
            node("next", "add", {"left": "source", "right": "one"}),
        ]}
        completed = fill(draft, edit(0, ["result"], node("source", "input", name="xs"),
                         node("result", "map", {"items": "source"}, body=body)))
        request = {"base_revision": 1, "path": ["result", "next"], "goal": "New item calculation"}
        opened = reopen(completed, request)
        self.assertEqual(describe(opened, ["source"])["operation"], node("source", "input", name="xs"))
        self.assertEqual(opened["program"]["nodes"][1]["params"]["body"]["nodes"],
                         [hole("next", "int", request["goal"])])
        self.assertEqual(completed["program"]["nodes"][1]["params"]["body"], body)
        root = reopen(opened, {"base_revision": 2, "path": ["result"], "goal": "Rebuild list mapping"})
        self.assertEqual(root["program"]["nodes"], [hole("result", output, "Rebuild list mapping")])
        self.assertEqual([h["path"] for h in status(root)["holes"]], [["result"]])

    def test_envelope_revision_path_and_fragment_shapes(self):
        draft = start(self.signature, self.contract)
        change = edit(0, ["result"], node("result", "input", name="x"))
        for field, value in (("draft_version", True), ("revision", False), ("revision", -1),
                             ("program", []), ("program", dict(draft["program"], version=1))):
            with self.subTest(field=field, value=value):
                self.rejected("INVALID_DRAFT", status, dict(draft, **{field: value}))
        for field, value in (("inputs", {"x": "str"}), ("output", "bool")):
            with self.subTest(field=field):
                changed = dict(self.signature, **{field: value})
                error = self.rejected("INVALID_DRAFT", status, dict(draft, signature=changed))
                self.assertEqual(error["path"], "/signature/" + field)
        for field, value, code in (("base_revision", False, "INVALID_FILL"),
                                   ("base_revision", -1, "INVALID_FILL"),
                                   ("path", "result", "UNKNOWN_HOLE"), ("path", [], "UNKNOWN_HOLE"),
                                   ("path", ["missing", "result"], "UNKNOWN_HOLE"),
                                   ("nodes", [], "INVALID_FILL"), ("nodes", [1], "INVALID_FILL")):
            with self.subTest(field=field, value=value):
                self.rejected(code, fill, draft, dict(change, **{field: value}))
