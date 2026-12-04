import json
import unittest
from copy import deepcopy
from itertools import product

from ainative.core import LangError, MAX_INT_BITS, Program
from ainative.editing import patch
from ainative.witness import find_witness
from ainative.witness_domain import Domain


def graph(inputs, nodes, output, version=1):
    return {"version": version, "inputs": inputs, "nodes": nodes, "output": output}


def node(node_id, op, args=None, **params):
    result = {"id": node_id, "op": op, "args": args or {}}
    if params:
        result["params"] = params
    return result


def read(name):
    return node(name, "input", name=name)


def change(after):
    return {"node": "k", "section": "params", "field": "value", "before": 0, "after": after}


def contract(inputs, expected):
    return {"version": 1, "cases": [{"id": "anchor", "inputs": inputs, "expected": expected}]}


def domain(**axes):
    return {"version": 1, "inputs": axes}


def binary_graph(operation, **extra_inputs):
    return graph({"x": "int", **extra_inputs}, [
        read("x"), node("k", "const", value=0),
        node("result", operation, {"left": "x", "right": "k"}),
    ], "result")


class WitnessTests(unittest.TestCase):
    def assert_replays(self, witness, source, left, right, cases):
        for side, edit in (("left", left), ("right", right)):
            candidate = Program(patch(source, edit, cases))
            try:
                replay = {"value": candidate.run(witness["inputs"])}
            except LangError as error:
                replay = {"error": error.as_dict()}
            # JSON encoding distinguishes nested integers and booleans in assertions.
            self.assertEqual(json.dumps(witness[side], sort_keys=True), json.dumps(replay, sort_keys=True))

    def test_patches_share_the_original_base_and_only_candidates_must_pass(self):
        source = binary_graph("lt")
        # All three thresholds agree on many inputs. Only the two candidates pass x=0.
        cases = contract({"x": 0}, True)
        left, right, inputs = change(1), change(2), domain(x=[1])
        args = (source, left, right, cases, inputs)
        original = deepcopy(args)
        self.assertIs(Program(source).run({"x": 0}), False)
        result = find_witness(*args, budget=3)
        self.assertEqual(args, original)
        self.assertEqual((result["status"], result["checked"], result["domain_size"],
                          result["unresolved"]), ("divergent", 1, 1, 0))
        self.assertEqual(result["witness"], {
            "inputs": {"x": 1}, "left": {"value": False}, "right": {"value": True},
        })
        self.assert_replays(result["witness"], source, left, right, cases)

    def test_rejected_candidate_preserves_side_and_original_diagnostic(self):
        source = binary_graph("lt")
        cases = contract({"x": 1}, False)
        good = change(1)
        for bad, code in [(change(2), "CONTRACT_FAILED"),
                          (dict(change(2), before=1), "PATCH_CONFLICT")]:
            for left, right, side in [(bad, good, "left"), (good, bad, "right")]:
                with self.subTest(side=side, code=code), self.assertRaises(LangError) as caught:
                    find_witness(source, left, right, cases, domain(x=[0]), budget=0)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(caught.exception.details["candidate"], side)
                if code == "CONTRACT_FAILED":
                    failure, = caught.exception.details["report"]["failures"]
                    self.assertEqual(failure["case"], "anchor")

    def test_nested_edits_compare_returned_json_types_and_report_detached_values(self):
        body = graph({"item": "int"}, [node("k/~", "const", value=0)], "k/~", 2)
        source = graph({"xs": {"list": "int"}}, [
            read("xs"), node("mapped", "map", {"items": "xs"}, body=body),
        ], "mapped", 2)
        left = {"path": ["mapped", "k/~"], "section": "params", "field": "value",
                "before": 0, "after": 1}
        right = dict(left, after=True)
        args = (source, left, right, contract({"xs": []}, []), domain(xs=[[7]]))
        original = deepcopy(args)
        result = find_witness(*args, budget=1)
        self.assertEqual(result["status"], "divergent")
        witness = result["witness"]
        self.assertEqual(witness["inputs"], {"xs": [7]})
        self.assertIs(type(witness["left"]["value"][0]), int)
        self.assertEqual(witness["left"]["value"], [1])
        self.assertIs(witness["right"]["value"][0], True)
        self.assert_replays(witness, source, left, right, args[3])
        witness["inputs"]["xs"].append(42)
        witness["left"]["value"].clear()
        self.assertEqual(args, original)

    def test_runtime_limit_against_value_is_replayable_in_both_orientations(self):
        source = binary_graph("mul")
        large = 1 << (MAX_INT_BITS - 1)
        assignment = {"x": large}
        cases = contract({"x": 0}, 0)
        with self.assertRaises(LangError) as caught:
            Program(patch(source, change(2), cases)).run(assignment)
        error = caught.exception.as_dict()
        self.assertEqual((error["code"], error["resource"]), ("E_LIMIT", "integer_bits"))
        for left, right, error_side, value_side in [(1, 2, "right", "left"), (2, 1, "left", "right")]:
            with self.subTest(error_side=error_side):
                result = find_witness(source, change(left), change(right), cases, domain(x=[large]), budget=1)
                self.assertEqual((result["status"], result["unresolved"]), ("divergent", 0))
                self.assertEqual(result["witness"], {
                    "inputs": assignment, error_side: {"error": error}, value_side: {"value": large},
                })
                self.assert_replays(result["witness"], source, change(left), change(right), cases)

    def test_two_runtime_limits_leave_full_coverage_inconclusive(self):
        large = 1 << (MAX_INT_BITS - 1)
        # Multiplication by 2 and 4 exceeds the limit by different numbers of bits.
        for right_factor in (2, 4):
            with self.subTest(right_factor=right_factor):
                result = find_witness(binary_graph("mul"), change(2), change(right_factor),
                                      contract({"x": 0}, 0), domain(x=[0, large, -large]), budget=9)
                self.assertEqual((result["status"], result["checked"], result["domain_size"],
                                  result["unresolved"]), ("inconclusive", 3, 3, 2))
                self.assertIsNone(result["witness"])
                self.assertIn("runtime_limit", result["reasons"])

    def test_search_continues_after_an_unresolved_pair(self):
        source, left, right = binary_graph("mul"), change(2), change(4)
        cases = contract({"x": 0}, 0)
        inputs = domain(x=[1 << (MAX_INT_BITS - 1), 1])
        unresolved_counts = set()
        for seed in range(8):
            result = find_witness(source, left, right, cases, inputs, budget=2, strategy="uniform", seed=seed)
            self.assertEqual(result["status"], "divergent")
            self.assertEqual(result["witness"]["inputs"], {"x": 1})
            self.assertEqual(result["checked"], result["unresolved"] + 1)
            self.assert_replays(result["witness"], source, left, right, cases)
            unresolved_counts.add(result["unresolved"])
        self.assertIn(1, unresolved_counts)

    def test_full_domain_agreement_and_budget_exhaustion(self):
        args = (binary_graph("mul", tag="str"), change(1), change(2),
                contract({"x": 0, "tag": ""}, 0), domain(x=[0], tag=["m", "n", "o"]))
        for strategy in ("directed", "uniform"):
            for budget in (0, 1, 2, 3, 10):
                with self.subTest(strategy=strategy, budget=budget):
                    result = find_witness(*args, budget=budget, strategy=strategy)
                    status = "inconclusive" if budget < 3 else "agree_on_domain"
                    self.assertEqual((result["status"], result["checked"], result["domain_size"],
                                      result["unresolved"]), (status, min(3, budget), 3, 0))
                    self.assertIsNone(result["witness"])
                    self.assertEqual("budget_exhausted" in result["reasons"], budget < 3)

    def test_uniform_visits_every_pair_once_and_is_stable_across_key_order(self):
        axes = {"a": [0, 2], "b": [0, 1, 2]}
        points = list(product(axes["a"], axes["b"]))
        cases = contract({"a": 9, "b": 9}, 0)

        def rank_at_target(a, b, ordered_axes, seed):
            # Only (a, b) differs. The reported count exposes its position in the permutation.
            source = graph({"a": "int", "b": "int"}, [
                read("a"), read("b"), node("ten", "const", value=10),
                node("tens", "mul", {"left": "a", "right": "ten"}),
                node("code", "add", {"left": "tens", "right": "b"}),
                node("target", "const", value=10 * a + b),
                node("hit", "eq", {"left": "code", "right": "target"}),
                node("zero", "const", value=0), node("k", "const", value=0),
                node("result", "choose", {"condition": "hit", "then": "k", "else": "zero"}),
            ], "result")
            result = find_witness(source, change(1), change(2), cases, domain(**ordered_axes),
                                  budget=len(points), strategy="uniform", seed=seed)
            self.assertEqual(result["status"], "divergent")
            self.assertEqual(result["witness"]["inputs"], {"a": a, "b": b})
            self.assert_replays(result["witness"], source, change(1), change(2), cases)
            return result["checked"]

        permutations = []
        reversed_axes = dict(reversed(list(axes.items())))
        for seed in (3, 17, -89):
            ranks = [rank_at_target(a, b, axes, seed) for a, b in points]
            self.assertEqual(sorted(ranks), list(range(1, len(points) + 1)))
            self.assertEqual(ranks, [rank_at_target(a, b, reversed_axes, seed) for a, b in points])
            permutations.append(tuple(ranks))
        self.assertGreater(len(set(permutations)), 1)

    def test_domain_indexing_and_both_search_orders_cover_the_cartesian_product(self):
        axes = {"z": [4, -1, 0], "only": [9], "a": [2, 8], "m": [7, 6, 5, 1]}
        source = graph(dict.fromkeys(axes, "int"), [node("k", "const", value=0)], "k")
        space = Domain(Program(source), domain(**axes))
        names = sorted(axes)
        expected = [dict(zip(names, values)) for values in product(*(axes[name] for name in names))]
        self.assertEqual([space.at(i) for i in range(space.size)], expected)
        for invalid in (-1, space.size, True, 1.0):
            with self.subTest(index=invalid), self.assertRaises(LangError) as caught:
                space.at(invalid)
            self.assertEqual((caught.exception.code, caught.exception.details["path"]), ("INVALID_DOMAIN", "/index"))
        for strategy in ("directed", "uniform"):
            order = list(space.indices(strategy, 42, budget=space.size, hints=(5,)))
            self.assertEqual(sorted(order), list(range(space.size)))
            for budget in (1, 4, 8, 18):
                with self.subTest(strategy=strategy, budget=budget):
                    self.assertEqual(list(space.indices(strategy, 42, budget=budget, hints=(5,))), order[:budget])

    def test_domain_rejects_bad_shapes_wrong_types_and_duplicate_structured_values(self):
        # Record order is irrelevant, list order is significant, and bool is not an int.
        record_type = {"record": {"label": "str", "flags": {"list": "int"}}}
        source = binary_graph("mul", row=record_type)
        row = {"label": "A", "flags": [1, 2]}
        cases = contract({"row": row, "x": 0}, 0)
        valid = domain(row=[row, dict(row, flags=[2, 1])], x=[0])
        result = find_witness(source, change(1), change(2), cases, valid, budget=5)
        self.assertEqual((result["status"], result["domain_size"]), ("agree_on_domain", 2))
        invalid_domains = [
            (dict(valid, version=True), "/version"), (dict(valid, extra={}), ""),
            (domain(row=[row]), "/inputs"), (domain(row=[row], x=[1], missing=[False]), "/inputs"),
            (domain(row=[], x=[1]), "/inputs/row"), (domain(row=row, x=[1]), "/inputs/row"),
            (domain(row=[row, {"flags": [1, 2], "label": "A"}], x=[1]), "/inputs/row/1"),
            (domain(row=[row, dict(row, flags=[True, 2])], x=[1]), "/inputs/row/1/flags/0"),
            (domain(row=[row], x=[1, 1]), "/inputs/x/1"), (domain(row=[row], x=[1, True]), "/inputs/x/1"),
        ]
        for invalid, path in invalid_domains:
            with self.subTest(domain=invalid), self.assertRaises(LangError) as caught:
                find_witness(source, change(1), change(2), cases, invalid, budget=1)
            self.assertEqual((caught.exception.code, caught.exception.details["path"]), ("INVALID_DOMAIN", path))

    def test_nullary_domain_has_one_assignment_and_large_options_serialize_exactly(self):
        source = graph({}, [node("k", "const", value=0), node("answer", "const", value="ok")], "answer")
        args = (source, change(1), change(2), contract({}, "ok"), domain())
        for seed, budget in [(42, 1), (-(1 << 20_000), 1 << 2_500)]:
            with self.subTest(seed_bits=seed.bit_length()):
                result = find_witness(*args, budget=budget, strategy="uniform", seed=seed)
                encoded = json.loads(json.dumps(result))
                self.assertEqual((encoded["status"], encoded["checked"], encoded["domain_size"]),
                                 ("agree_on_domain", 1, 1))
                self.assertEqual(encoded["seed"], hex(seed) if seed.bit_length() > 2000 else seed)
                self.assertEqual(encoded["budget"], hex(budget) if budget.bit_length() > 2000 else budget)

    def test_cartesian_search_uses_a_small_budget_on_a_product_beyond_machine_size(self):
        for width, budget in [(72, 2), (2000, 0)]:
            flags = {f"flag{i}": "bool" for i in range(width)}
            source = binary_graph("mul", **flags)
            axes = domain(x=[0], **{name: [False, True] for name in flags})
            cases = contract({"x": 0, **dict.fromkeys(flags, False)}, 0)
            for strategy in ("uniform", "directed"):
                with self.subTest(width=width, strategy=strategy):
                    result = find_witness(source, change(1), change(2), cases, axes,
                                          budget=budget, strategy=strategy, seed=7)
                    cardinality = 1 << width
                    expected_size = hex(cardinality) if cardinality.bit_length() > 2000 else cardinality
                    self.assertEqual((result["status"], result["checked"], result["domain_size"]),
                                     ("inconclusive", budget, expected_size))
                    self.assertIn("budget_exhausted", result["reasons"])
                    self.assertIsNone(result["witness"])

    def test_invalid_budget_seed_or_strategy_produces_a_language_diagnostic(self):
        args = (binary_graph("mul"), change(1), change(2), contract({"x": 0}, 0), domain(x=[0]))
        for options in ({"budget": True}, {"budget": -1}, {"budget": 1.5},
                        {"budget": 1, "seed": False}, {"budget": 1, "strategy": "missing"}):
            with self.subTest(options=options), self.assertRaises(LangError) as caught:
                find_witness(*args, **options)
            self.assertEqual(caught.exception.code, "INVALID_WITNESS")


if __name__ == "__main__":
    unittest.main()
