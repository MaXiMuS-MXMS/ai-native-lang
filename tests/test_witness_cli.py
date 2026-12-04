import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ainative.protocol import agent_protocol
from ainative.schema import graph_schema


ROOT = Path(__file__).resolve().parents[1]


class WitnessCliTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.program = {
            "version": 2, "inputs": {"x": "int"}, "output": "product",
            "nodes": [
                {"id": "x", "op": "input", "args": {}, "params": {"name": "x"}},
                {"id": "factor", "op": "const", "args": {}, "params": {"value": 1}},
                {"id": "product", "op": "mul", "args": {"left": "x", "right": "factor"}},
            ],
        }
        self.contract = {"version": 1, "cases": [{"id": "zero", "inputs": {"x": 0}, "expected": 0}]}
        self.left = {"path": ["factor"], "section": "params", "field": "value", "before": 1, "after": 2}
        self.right = {"node": "factor", "section": "params", "field": "value", "before": 1, "after": 3}
        self.files = {}
        for name, value in (("PROGRAM", self.program), ("LEFT", self.left),
                            ("RIGHT", self.right), ("CONTRACT", self.contract)):
            path = Path(temporary.name, name + ".json")
            path.write_text(json.dumps(value), encoding="utf-8")
            self.files[name] = path
        self.protocol = agent_protocol()
        self.command = self.protocol["commands"]["witness"]

    def invoke(self, domain, budget, *options, code=0):
        operands = {**self.files, "DOMAIN": "-", "N": str(budget)}
        argv = [str(operands.get(arg, arg)) for arg in self.command["argv"]]
        run = subprocess.run(
            [sys.executable, "-B", *self.protocol["cli"][1:], *argv, *options],
            cwd=ROOT, input=json.dumps(domain).encode(), capture_output=True, timeout=15,
        )
        self.assertEqual(run.returncode, code, run.stdout or run.stderr)
        return json.loads(run.stdout)

    def test_advertised_command_and_python_api_replay_the_same_witness(self):
        from ainative import find_witness

        domain = {"version": 1, "inputs": {"x": [0, 7]}}
        result = self.invoke(domain, 2)
        expected = find_witness(self.program, self.left, self.right, self.contract, domain, budget=2)
        self.assertEqual(result, expected)
        self.assertEqual((result["status"], result["strategy"], result["seed"]), ("divergent", "directed", 0))
        self.assertEqual(result["witness"], {"inputs": {"x": 7}, "left": {"value": 14}, "right": {"value": 21}})
        self.assertEqual(result["domain_size"], 2)

    def test_agreement_and_incomplete_search_both_exit_successfully(self):
        domain = {"version": 1, "inputs": {"x": [0]}}
        seed = -(1 << 2000)
        result = self.invoke(domain, 3, "--strategy", "uniform", "--seed", str(seed))
        self.assertEqual(result, {
            "status": "agree_on_domain", "checked": 1, "domain_size": 1, "unresolved": 0,
            "strategy": "uniform", "seed": hex(seed), "budget": 3, "witness": None, "reasons": [],
        })
        partial = self.invoke(domain, 0)
        self.assertEqual(partial["status"], "inconclusive")
        self.assertEqual(partial["checked"], 0)
        self.assertEqual(partial["reasons"], ["budget_exhausted"])
        self.assertIsNone(partial["witness"])

    def test_semantic_errors_retain_diagnostic_exit_and_candidate(self):
        domain = {"version": 1, "inputs": {"x": [0]}}
        invalid = self.invoke(domain, -1, code=2)
        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error"]["code"], "INVALID_WITNESS")
        self.files["RIGHT"].write_text(json.dumps(dict(self.right, before=2)), encoding="utf-8")
        rejected = self.invoke(domain, 0, code=2)
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error"]["code"], "PATCH_CONFLICT")
        self.assertEqual(rejected["error"]["candidate"], "right")

    def test_advertised_schemas_validate_the_operands_and_report(self):
        try:
            from jsonschema import Draft202012Validator
            from referencing import Registry, Resource
        except ImportError:
            self.skipTest("Independent schema validation uses the optional jsonschema package.")

        formats = self.protocol["formats"]
        graph = Resource.from_contents(graph_schema(2))
        registry = Registry().with_resource(formats["$id"], Resource.from_contents(formats))
        for uri in self.protocol["schema_resources"]:
            registry = registry.with_resource(uri, graph)
        domain = {"version": 1, "inputs": {"x": [7]}}
        for name, message in (("left", self.left), ("right", self.right), ("domain", domain)):
            spec = {"$ref": formats["$id"] + "#/$defs/" + name}
            Draft202012Validator(spec, registry=registry).validate(message)
        root = Draft202012Validator(formats, registry=registry)
        root.validate({"version": 1, "inputs": {"rows": [[], [{"code": "A", "ok": True}]]}})
        for axis in ([], [1, 1], [None], [[{"n": 1, "b": False}], [{"b": False, "n": 1}]]):
            with self.subTest(axis=axis):
                self.assertFalse(root.is_valid({"version": 1, "inputs": {"x": axis}}))
        result = self.invoke(domain, 1)
        validator = Draft202012Validator(self.command["result_schema"], registry=registry)
        validator.validate(result)
        self.assertFalse(validator.is_valid(dict(result, witness=None)))
        self.assertFalse(validator.is_valid(dict(result, status="agree_on_domain")))
