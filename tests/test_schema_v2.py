import unittest

from ainative import core
from ainative.schema import graph_schema


def variants(schema):
    return {
        entry["properties"]["op"]["const"]: entry
        for entry in schema["$defs"]["node"]["oneOf"]
    }


class VersionTwoSchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = graph_schema(2)
        self.ops = variants(self.schema)

    def test_v1_is_the_default_and_its_operations_keep_their_shapes(self):
        legacy = graph_schema()
        self.assertEqual(legacy, graph_schema(1))
        existing = variants(legacy)
        self.assertEqual(self.ops.keys() - existing.keys(), {"hole", "get", "map", "fold"})
        for op, shape in existing.items():
            with self.subTest(op=op):
                self.assertEqual(self.ops[op], shape)
        self.assertEqual(self.schema["properties"]["version"], {"type": "integer", "const": 2})
        self.assertEqual(self.schema["required"], legacy["required"])
        self.assertIs(self.schema["additionalProperties"], False)

    def test_signatures_match_the_v2_interpreter(self):
        signatures = core._V2_SIGNATURES
        self.assertEqual(self.ops.keys(), signatures.keys())
        self.assertEqual(len(self.schema["$defs"]["node"]["oneOf"]), len(signatures))
        for op, (ports, params) in signatures.items():
            with self.subTest(op=op):
                variant = self.ops[op]
                self.assertEqual("params" in variant["required"], bool(params))
                self.assertIs(variant["additionalProperties"], False)
                for section, names in (("args", ports), ("params", params)):
                    shape = variant["properties"][section]
                    self.assertEqual(shape["required"], list(names))
                    self.assertEqual(set(shape["properties"]), set(names))
                    self.assertIs(shape["additionalProperties"], False)
                for ref in variant["properties"]["args"]["properties"].values():
                    self.assertEqual(ref, {"$ref": "#/$defs/name"})

    def test_hole_and_get_parameter_types(self):
        hole = self.ops["hole"]["properties"]["params"]["properties"]
        self.assertEqual(hole["type"], {"$ref": "#/$defs/valueType"})
        self.assertEqual(hole["goal"], {"$ref": "#/$defs/name"})
        fields = self.ops["get"]["properties"]["params"]["properties"]
        self.assertEqual(fields["field"], {"$ref": "#/$defs/name"})
        self.assertEqual(self.schema["$defs"]["name"], {"type": "string", "minLength": 1})

    def test_bodies_recur_to_the_full_v2_graph_with_exact_local_inputs(self):
        for op, names in (("map", {"item"}), ("fold", {"item", "acc"})):
            with self.subTest(op=op):
                body = self.ops[op]["properties"]["params"]["properties"]["body"]
                self.assertEqual(body["$ref"], "#")
                inputs = body["properties"]["inputs"]
                self.assertEqual(set(inputs["required"]), names)
                self.assertEqual(inputs["properties"],
                                 {name: {"$ref": "#/$defs/valueType"} for name in names})
                self.assertIs(inputs["additionalProperties"], False)

    def test_unknown_and_non_integer_versions_are_rejected(self):
        for version in (0, 3, True, 2.0, "2", None):
            with self.subTest(version=version), self.assertRaises(ValueError):
                graph_schema(version)
