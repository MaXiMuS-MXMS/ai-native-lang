import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "visits"


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def write_json(self, filename, data):
        path = self.directory / filename
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def invoke(self, status, *args):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "ainative", *map(str, args)],
            cwd=ROOT, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        return result.stdout

    def test_duplicate_json_key_gives_structured_file_error(self):
        path = self.directory / "duplicate.json"
        path.write_text('{"version":1,"version":1}', encoding="utf-8")
        result = json.loads(self.invoke(2, "check", path))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "E_FILE")
        self.assertEqual(result["error"]["path"], str(path))

    def test_verify_failure_patch_stdout_and_stale_retry(self):
        source = self.write_json("constant.json", {
            "version": 1, "inputs": {}, "output": "answer",
            "nodes": [{"id": "answer", "op": "const", "args": {}, "params": {"value": 41}}],
        })
        contract = self.write_json("contract.json", {
            "version": 1, "cases": [{"id": "answer", "inputs": {}, "expected": 42}],
        })
        change = self.write_json("change.json", {
            "node": "answer", "section": "params", "field": "value", "before": 41, "after": 42,
        })
        observed = json.loads(self.invoke(1, "verify", source, contract))
        self.assertFalse(observed["ok"])
        self.assertEqual(observed["failures"][0]["actual"], 41)

        updated = self.directory / "updated.json"
        updated.write_bytes(self.invoke(0, "patch", source, change, contract))
        inputs = self.write_json("inputs.json", {})
        self.assertEqual(json.loads(self.invoke(0, "run", updated, inputs))["value"], 42)
        self.assertEqual(json.loads(self.invoke(0, "run", source, inputs))["value"], 41)
        conflict = json.loads(self.invoke(2, "patch", updated, change, contract))
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["error"]["code"], "PATCH_CONFLICT")

    def test_visits_examples_and_inspection(self):
        program = EXAMPLE / "program.json"
        count = json.loads(self.invoke(0, "run", program, EXAMPLE / "input.json"))
        self.assertEqual(count["value"], 2)
        suite = json.loads((EXAMPLE / "contract.json").read_text(encoding="utf-8"))
        cases = {case["id"]: case for case in suite["cases"]}
        for case_id, expected in (("duplicate_event_and_second_visit", 2),
                                  ("same_visit_id_on_different_orders", 3)):
            with self.subTest(case=case_id):
                inputs = self.write_json("case.json", cases[case_id]["inputs"])
                self.assertEqual(json.loads(self.invoke(0, "run", program, inputs))["value"], expected)
        details = json.loads(self.invoke(0, "inspect", program, "visits"))
        self.assertEqual(details["node"], "visits")
        self.assertEqual(details["operation"]["op"], "unique")


if __name__ == "__main__":
    unittest.main()
