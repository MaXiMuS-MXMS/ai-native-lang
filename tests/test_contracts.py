import unittest
from unittest.mock import patch

from ainative.core import LangError, Program
from ainative.editing import verify


def suite(*entries):
    return {
        "version": 1,
        "cases": [
            {"id": case_id, "inputs": inputs, "expected": expected}
            for case_id, inputs, expected in entries
        ],
    }


class ContractConflictTests(unittest.TestCase):
    def setUp(self):
        self.program = Program({
            "version": 1,
            "inputs": {"tenant": "str", "row": {"record": {"name": "str", "flags": {"list": "bool"}}}},
            "nodes": [{"id": "row", "op": "input", "args": {}, "params": {"name": "row"}}],
            "output": "row",
        })
        self.inputs = {"tenant": "A", "row": {"name": "active", "flags": [True, False]}}
        self.reordered = {"row": {"flags": [True, False], "name": "active"}, "tenant": "A"}

    def test_conflict_prevents_all_execution_and_identifies_both_expectations(self):
        current = self.inputs["row"]
        other = dict(current, name="removed")
        contract = suite(
            ("unrelated", dict(self.inputs, tenant="B"), current),
            ("original", self.inputs, current),
            ("second", self.reordered, other),
        )
        with patch.object(self.program, "run") as run:
            with self.assertRaises(LangError) as caught:
                verify(self.program, contract)
            run.assert_not_called()
        diagnostic = caught.exception.as_dict()
        self.assertEqual(diagnostic["code"], "CONTRACT_CONFLICT")
        self.assertEqual(diagnostic["path"], "/cases/2/expected")
        self.assertEqual(diagnostic["inputs"], self.inputs)
        self.assertEqual(diagnostic["cases"], [
            {"id": "original", "expected": current},
            {"id": "second", "expected": other},
        ])

    def test_equivalent_inputs_and_expected_objects_are_allowed(self):
        contract = suite(
            ("original", self.inputs, self.inputs["row"]),
            ("same", self.inputs, self.inputs["row"]),
            ("reordered", self.reordered, self.reordered["row"]),
        )
        self.assertEqual(verify(self.program, contract), {
            "ok": True, "passed": 3, "total": 3, "failures": [],
        })

    def test_changed_list_order_has_an_independent_expectation(self):
        changed = dict(self.inputs, row=dict(self.inputs["row"], flags=[False, True]))
        contract = suite(
            ("original", self.inputs, self.inputs["row"]),
            ("changed", changed, changed["row"]),
        )
        self.assertEqual(verify(self.program, contract)["passed"], 2)

    def test_boolean_and_integer_expectations_conflict(self):
        contract = suite(("boolean", self.inputs, [True]), ("integer", self.reordered, [1]))
        with self.assertRaises(LangError) as caught:
            verify(self.program, contract)
        self.assertEqual(caught.exception.code, "CONTRACT_CONFLICT")
        first, second = caught.exception.details["cases"]
        self.assertIs(type(first["expected"][0]), bool)
        self.assertIs(type(second["expected"][0]), int)

    def test_invalid_inputs_keep_the_case_type_diagnostic(self):
        invalid = dict(self.inputs, row=dict(self.inputs["row"], flags=[1, False]))
        contract = suite(
            ("invalid", invalid, False),
            ("repeated-invalid", invalid, True),
            ("valid", self.inputs, self.inputs["row"]),
        )
        with self.assertRaises(LangError) as caught:
            verify(self.program, contract)
        self.assertEqual(caught.exception.code, "CONTRACT_CASE_ERROR")
        self.assertEqual(caught.exception.details["case"], "invalid")
        self.assertEqual(caught.exception.details["cause"]["code"], "E_INPUT")
