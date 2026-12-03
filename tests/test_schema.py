import json
import unittest
from pathlib import Path

from ainative.core import Program, _SIGNATURES
from ainative.schema import graph_schema


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "visits"


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = graph_schema()
        self.variants = {
            entry["properties"]["op"]["const"]: entry
            for entry in self.schema["$defs"]["node"]["oneOf"]
        }

    def test_signatures_match_every_runtime_operation(self):
        self.assertEqual(set(self.variants), set(_SIGNATURES))
        self.assertEqual(len(self.schema["$defs"]["node"]["oneOf"]), len(_SIGNATURES))
        for op, (ports, params) in _SIGNATURES.items():
            with self.subTest(op=op):
                variant = self.variants[op]
                self.assertIs(variant["additionalProperties"], False)
                required = {"id", "op", "args"}
                if params:
                    required.add("params")
                self.assertEqual(set(variant["required"]), required)
                for section, names in (("args", ports), ("params", params)):
                    shape = variant["properties"][section]
                    self.assertIs(shape["additionalProperties"], False)
                    self.assertEqual(shape["required"], list(names))
                    self.assertEqual(set(shape["properties"]), set(names))
                for ref in variant["properties"]["args"]["properties"].values():
                    self.assertEqual(ref, {"$ref": "#/$defs/name"})

    def test_recursive_types_names_and_distinct_keys(self):
        defs = self.schema["$defs"]
        self.assertEqual(defs["name"]["minLength"], 1)
        self.assertEqual(defs["keyFields"]["minItems"], 1)
        self.assertIs(defs["keyFields"]["uniqueItems"], True)
        self.assertEqual(defs["keyFields"]["items"], {"$ref": "#/$defs/name"})
        scalar, sequence, record = defs["valueType"]["oneOf"]
        self.assertEqual(set(scalar["enum"]), {"str", "int", "bool"})
        self.assertEqual(sequence["properties"]["list"], {"$ref": "#/$defs/valueType"})
        self.assertEqual(record["properties"]["record"], {"$ref": "#/$defs/typeMap"})
        self.assertEqual(defs["typeMap"]["additionalProperties"], {"$ref": "#/$defs/valueType"})

    def test_visits_example_matches_generated_shapes(self):
        graph = json.loads((EXAMPLE / "program.json").read_text(encoding="utf-8"))
        inputs = json.loads((EXAMPLE / "input.json").read_text(encoding="utf-8"))
        self.assertEqual(set(graph), set(self.schema["required"]))
        self.assertEqual(graph["version"], self.schema["properties"]["version"]["const"])
        for node in graph["nodes"]:
            with self.subTest(node=node["id"]):
                shape = self.variants[node["op"]]
                self.assertTrue(set(shape["required"]) <= set(node) <= set(shape["properties"]))
                for section in ("args", "params"):
                    self.assertEqual(set(node.get(section, {})),
                                     set(shape["properties"][section]["required"]))
        self.assertEqual(Program(graph).run(inputs), 2)
