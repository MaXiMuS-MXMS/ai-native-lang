import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ainative.protocol import agent_protocol
from ainative.schema import graph_schema


ROOT = Path(__file__).resolve().parents[1]


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.protocol = agent_protocol()

    def invoke(self, command, files=None, stdin=None, *, ids=(), code=0):
        argv = []
        for token in self.protocol["commands"][command]["argv"]:
            if token == "ID...":
                argv.extend(ids)
            else:
                argv.append((files or {}).get(token, token))
        result = subprocess.run(
            [sys.executable, "-B", *self.protocol["cli"][1:], *argv], cwd=ROOT, timeout=15,
            input=None if stdin is None else json.dumps(stdin).encode(), capture_output=True,
        )
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def test_published_example_runs_using_the_advertised_commands(self):
        self.assertEqual(self.invoke("protocol"), self.protocol)
        self.assertEqual(self.invoke("schema"), graph_schema(2))
        example = self.protocol["example"]
        with tempfile.TemporaryDirectory() as directory:
            signature = Path(directory, "signature.json")
            signature.write_text(json.dumps(example["signature"]), encoding="utf-8")
            start = self.invoke("start", {"SIGNATURE": signature, "CONTRACT": "-"}, example["contract"])
            self.assertEqual(start["revision"], 0)
            self.assertEqual(self.invoke("status", {"DRAFT": "-"}, start)["holes"][0]["path"], ["result"])
            original = Path(directory, "initial.json")
            original.write_text(json.dumps(start), encoding="utf-8")
            operands = {"DRAFT": original, "FILL": "-"}
            partial = self.invoke("fill", operands, example["fill"][0])
            path = example["fill"][1]["path"]
            context = self.invoke("context", {"DRAFT": "-"}, partial, ids=path)
            self.assertEqual(context["available_nodes"], {"value": "int"})
            detail = self.invoke("describe", {"DRAFT": "-"}, partial, ids=["value"])
            self.assertEqual(detail["operation"]["params"], {"name": "x"})
            self.assertEqual(self.invoke("finish", {"DRAFT": "-"}, partial, code=2)["error"]["code"],
                             "INCOMPLETE_DRAFT")

            completed = self.invoke("fill", operands, example["fill"])
            self.assertEqual(completed["revision"], len(example["fill"]))
            self.assertEqual(completed["signature"], example["signature"])
            done_file = Path(directory, "done.json")
            done_file.write_text(json.dumps(completed), encoding="utf-8")
            reopened = self.invoke("reopen", {"DRAFT": done_file, "REOPEN": "-"},
                                   {"base_revision": completed["revision"], "path": path, "goal": "Supply one."})
            self.assertEqual(reopened["revision"], completed["revision"] + 1)
            self.assertEqual(self.invoke("status", {"DRAFT": "-"}, reopened)["holes"][0]["path"], path)
            program = self.invoke("finish", {"DRAFT": "-"}, completed)
            self.assertTrue(self.invoke("check", {"PROGRAM": "-"}, program)["ok"])
            program_file = Path(directory, "program.json")
            program_file.write_text(json.dumps(program), encoding="utf-8")
            self.assertEqual(self.invoke("run", {"PROGRAM": program_file, "INPUT": "-"}, {"x": 40})["value"], 41)
            self.assertTrue(self.invoke("trace", {"PROGRAM": program_file, "INPUT": "-"}, {"x": 40}, ids=path)["ok"])
            self.assertTrue(self.invoke("verify", {"PROGRAM": program_file, "CONTRACT": "-"}, example["contract"])["ok"])
            detail = self.invoke("inspect", {"PROGRAM": program_file}, ids=path)
            self.assertEqual(detail["operation"]["params"]["value"], 1)
            contract_file = Path(directory, "increment-two.json")
            contract = {"version": 1, "cases": [{"id": "test", "inputs": {"x": 40}, "expected": 42}]}
            contract_file.write_text(json.dumps(contract), encoding="utf-8")
            change = {"path": path, "section": "params", "field": "value", "before": 1, "after": 2}
            edited = self.invoke("patch", {"PROGRAM": program_file, "CONTRACT": contract_file, "CHANGE": "-"}, change)
            self.assertEqual(self.invoke("verify", {"PROGRAM": "-", "CONTRACT": contract_file}, edited)["passed"], 1)

    def test_edit_schema_resources_follow_the_raw_graph_across_body_scopes(self):
        try:
            from jsonschema import Draft202012Validator
            from referencing import Registry, Resource
        except ImportError:
            self.skipTest("Independent schema validation uses the optional jsonschema package.")

        formats = self.protocol["formats"]
        Draft202012Validator.check_schema(formats)
        registry = Registry().with_resource(formats["$id"], Resource.from_contents(formats))
        for uri, argv in self.protocol["schema_resources"].items():
            self.assertEqual(argv, self.protocol["commands"]["schema"]["argv"])
            registry = registry.with_resource(uri, Resource.from_contents(self.invoke("schema")))
        validator = Draft202012Validator(formats, registry=registry)
        example = self.protocol["example"]
        for message in (example["signature"], example["contract"], example["fill"], *example["fill"]):
            validator.validate(message)
        fill_schema = {"$ref": formats["$id"] + "#/$defs/fill"}
        fill_validator = Draft202012Validator(fill_schema, registry=registry)
        fill_validator.validate(example["fill"])
        self.assertFalse(fill_validator.is_valid(example["signature"]))
        validator.validate({"base_revision": 2, "path": ["amount"], "goal": "Supply one."})
        change = {"section": "args", "field": "left", "before": "old", "after": "new"}
        validator.validate(dict(change, node="total"))
        validator.validate(dict(change, path=["rows", "total"]))
        self.assertFalse(validator.is_valid(dict(change, path=[])))
        self.assertFalse(validator.is_valid(dict(change, path=["total"], node="total")))
        self.assertFalse(validator.is_valid([]))
        self.assertFalse(validator.is_valid(dict(example["fill"][0], base_revision=-1)))

        program = json.loads((ROOT / "examples" / "signal" / "program.json").read_text(encoding="utf-8"))
        edit = {"base_revision": 0, "path": [program["output"]], "nodes": program["nodes"]}
        signature = {"inputs": program["inputs"], "output": "int", "goal": "Compute signal energy."}
        draft = {"draft_version": 1, "revision": 0, "program": program, "signature": signature,
                 "contract": {"version": 1, "cases": [{"id": "empty", "inputs": {"samples": []}, "expected": 0}]}}
        for message in (program, edit, draft):
            validator.validate(message)
        self.assertFalse(validator.is_valid({key: value for key, value in draft.items() if key != "signature"}))
        # A signature can appear at the protocol root but never as a map body.
        mapped = next(node for node in program["nodes"] if node["op"] == "map")
        mapped["params"]["body"] = {"inputs": {"item": "int"}, "output": "int", "goal": "A signature."}
        for message in (program, edit, draft):
            self.assertFalse(validator.is_valid(message))
