import json
import unittest
from pathlib import Path

from ainative.core import Program
from ainative.editing import inspect_node


class InspectTests(unittest.TestCase):
    def test_typed_ports_and_scalar_key_fields(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "visits" / "program.json"
        graph = json.loads(path.read_text(encoding="utf-8"))
        row_list = graph["inputs"]["events"]
        fields = row_list["list"]["record"]
        fields["tags"] = {"list": "str"}
        fields["metadata"] = {"record": {"label": "str"}}
        fields["attempt"] = "int"
        program = Program(graph)

        unique = inspect_node(program, "visits")
        filtering = inspect_node(program, "failed_events")
        self.assertEqual(unique["ports"], {"rows": {"source": "failed_events", "type": row_list}})
        self.assertEqual(filtering["ports"], {
            "rows": {"source": "events", "type": row_list},
            "value": {"source": "failed_flag", "type": "bool"},
        })
        for view in (unique, filtering):
            self.assertEqual(view["key_fields"], ["attempt", "failed", "order", "visit"])

        self.assertEqual(inspect_node(program, "events")["ports"], {})
        self.assertNotIn("key_fields", inspect_node(program, "total"))
        unique["ports"]["rows"]["type"]["list"]["record"].clear()
        self.assertEqual(program.node_types["failed_events"], row_list)
