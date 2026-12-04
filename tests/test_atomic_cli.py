import json
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from ainative import drafts, find_witness, patch
from ainative.core import LangError
from ainative.protocol import agent_protocol
from ainative.schema import graph_schema


ROOT = Path(__file__).resolve().parents[1]


class AtomicInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.protocol = agent_protocol()
        example = self.protocol["example"]
        self.contract = example["contract"]
        draft = drafts.start(example["signature"], self.contract)
        for edit in example["fill"]:
            draft = drafts.fill(draft, edit)
        self.program = drafts.finish(draft)
        self.batch = example["change"]
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.files = {"PROGRAM": self.write("program", self.program),
                      "CONTRACT": self.write("contract", self.contract)}

    def write(self, name, value):
        path = self.directory / (name + ".json")
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def invoke(self, command, *, data=None, code=0, **operands):
        files = {**self.files, **operands}
        argv = [str(files.get(arg, arg)) for arg in self.protocol["commands"][command]["argv"]]
        run = subprocess.run(
            [sys.executable, "-B", *self.protocol["cli"][1:], *argv], cwd=ROOT, timeout=15,
            input=None if data is None else json.dumps(data).encode(), capture_output=True,
        )
        self.assertEqual(run.returncode, code, run.stdout or run.stderr)
        return json.loads(run.stdout)

    def test_published_swap_requires_both_edits_and_emits_the_raw_graph(self):
        self.assertEqual(self.invoke("protocol"), self.protocol)
        for edit in self.batch["edits"]:
            diagnostic = self.invoke("patch", CHANGE="-", data=edit, code=2)["error"]
            self.assertEqual(diagnostic["code"], "CONTRACT_FAILED")
            self.assertNotIn("edit_index", diagnostic)
        expected = deepcopy(self.program)
        result = next(node for node in expected["nodes"] if node["id"] == "result")
        result["args"] = {"left": "amount", "right": "value"}
        self.assertEqual(self.invoke("patch", CHANGE="-", data=self.batch), expected)
        self.assertEqual(patch(self.program, self.batch, self.contract), expected)
        self.assertEqual(json.loads(self.files["PROGRAM"].read_bytes()), self.program)

    def test_indexed_stale_diagnostic_and_contract_failure_across_interfaces(self):
        first, second = self.batch["edits"]
        stale = {"version": 1, "edits": [first, dict(second, before="outdated")]}
        with self.assertRaises(LangError) as caught:
            patch(self.program, stale, self.contract)
        result = self.invoke("patch", CHANGE="-", data=stale, code=2)
        self.assertEqual(result, {"ok": False, "error": caught.exception.as_dict()})
        error = result["error"]
        self.assertEqual((error["code"], error["edit_index"]), ("PATCH_CONFLICT", 1))
        self.assertEqual((error["expected"], error["actual"]), ("outdated", second["before"]))
        failed = self.invoke("patch", CHANGE="-", data={"version": 1, "edits": [first]}, code=2)
        self.assertEqual(failed["error"]["code"], "CONTRACT_FAILED")
        self.assertFalse(failed["error"]["report"]["ok"])
        self.assertNotIn("edit_index", failed["error"])
        self.assertEqual(json.loads(self.files["PROGRAM"].read_bytes()), self.program)

    def test_cli_rejects_nested_batches_and_noninteger_version_tokens(self):
        nested = {"version": 1, "edits": [self.batch["edits"][0], self.batch]}
        error = self.invoke("patch", CHANGE="-", data=nested, code=2)["error"]
        self.assertEqual((error["code"], error["edit_index"]), ("INVALID_PATCH", 1))
        invalid_version = dict(self.batch, version=1.0)
        error = self.invoke("patch", CHANGE="-", data=invalid_version, code=2)["error"]
        self.assertEqual((error["code"], error["path"]), ("INVALID_PATCH", "/version"))

    def test_witness_accepts_mixed_and_batched_candidates_and_indexes_a_bad_member(self):
        single = self.batch["edits"][0]
        singleton = {"version": 1, "edits": [single]}
        weak = {"version": 1, "cases": [{"id": "unit", "inputs": {"x": 1}, "expected": 2}]}
        self.assertEqual(patch(self.program, single, weak), patch(self.program, singleton, weak))
        domain = {"version": 1, "inputs": {"x": [5]}}
        operands = {"RIGHT": "-", "CONTRACT": self.write("weak", weak),
                    "DOMAIN": self.write("domain", domain), "N": 1}
        for left, right, values in ((self.batch, single, (6, 2)), (single, self.batch, (2, 6)),
                                    (self.batch, singleton, (6, 2))):
            with self.subTest(left=left, right=right):
                result = self.invoke("witness", LEFT=self.write("left", left), data=right, **operands)
                self.assertEqual(result, find_witness(self.program, left, right, weak, domain, budget=1))
                self.assertEqual(result["status"], "divergent")
                self.assertEqual(result["witness"], {"inputs": {"x": 5}, "left": {"value": values[0]},
                                                     "right": {"value": values[1]}})
        stale = {"version": 1, "edits": [single, dict(self.batch["edits"][1], before="outdated")]}
        error = self.invoke("witness", LEFT=self.write("left", single), data=stale, code=2, **operands)["error"]
        self.assertEqual((error["code"], error["candidate"], error["edit_index"]), ("PATCH_CONFLICT", "right", 1))

    def test_change_and_witness_schemas_accept_only_single_edits_or_flat_nonempty_batches(self):
        try:
            from jsonschema import Draft202012Validator
            from referencing import Registry, Resource
        except ImportError:
            self.skipTest("Independent schema validation uses the optional jsonschema package.")

        formats = self.protocol["formats"]
        Draft202012Validator.check_schema(formats)
        registry = Registry().with_resource(formats["$id"], Resource.from_contents(formats))
        for uri in self.protocol["schema_resources"]:
            registry = registry.with_resource(uri, Resource.from_contents(graph_schema(2)))
        invalid = (self.batch["edits"], {"version": 1, "edits": []}, dict(self.batch, version=True),
                   dict(self.batch, version=2), dict(self.batch, extra=True), {"edits": self.batch["edits"]},
                   {"version": 1, "edits": [self.batch]}, {"version": 1, "edits": [{"node": "result"}]})
        for name in ("change", "left", "right"):
            spec = {"$ref": formats["$id"] + "#/$defs/" + name}
            validator = Draft202012Validator(spec, registry=registry)
            for value in (self.batch, *self.batch["edits"]):
                validator.validate(value)
            for value in invalid:
                with self.subTest(name=name, value=value):
                    self.assertFalse(validator.is_valid(value))
