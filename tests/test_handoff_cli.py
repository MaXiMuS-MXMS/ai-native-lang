import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENERGY = ROOT / "experiments" / "handoff" / "energy"


class HandoffCliTest(unittest.TestCase):
    def command(self, *args, data=None, code=0):
        run = subprocess.run(
            [sys.executable, "-B", "-m", "ainative", *map(str, args)], cwd=ROOT,
            input=json.dumps(data).encode() if data is not None else None,
            capture_output=True, timeout=15,
        )
        self.assertEqual(run.returncode, code, run.stdout or run.stderr)
        return json.loads(run.stdout)

    def test_independent_processes_continue_a_serialized_draft(self):
        blank = self.command("start", ENERGY / "signature.json", ENERGY / "contract.json")
        checkpoint = self.command("fill", "-", ENERGY / "author-edit.json", data=blank)
        view = self.command("context", "-", "result", "next_energy", data=checkpoint)
        self.assertEqual(view["available_nodes"], {"item":"int", "acc":"int"})
        self.assertEqual(view["global_goal"], blank["signature"]["goal"])
        inspected = self.command("describe", "-", "result", "item", data=checkpoint)
        self.assertEqual(inspected["operation"]["op"], "input")
        unfinished = self.command("finish", "-", data=checkpoint, code=2)
        self.assertEqual(unfinished["error"]["code"], "INCOMPLETE_DRAFT")
        final = self.command("fill", "-", ENERGY / "gemini-retry.json", data=checkpoint)
        program = self.command("finish", "-", data=final)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            path.write_text(json.dumps(program), encoding="utf-8")
            run = self.command("run", path, "-", data={"readings":[2**2048, -2]})
        self.assertEqual(run["value"], 4)

    def test_failed_edit_batch_preserves_the_original_checkpoint(self):
        draft = self.command("start", ENERGY / "signature.json", ENERGY / "contract.json")
        edit = json.loads((ENERGY / "author-edit.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.json"
            original = json.dumps(draft).encode()
            path.write_bytes(original)
            report = self.command("fill", path, "-", data=[edit, edit], code=2)
            self.assertEqual(path.read_bytes(), original)
        self.assertEqual(report["error"]["code"], "REVISION_CONFLICT")
        self.assertEqual(report["error"]["edit_index"], 1)
