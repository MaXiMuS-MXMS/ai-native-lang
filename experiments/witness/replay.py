"""Replay the bounded witness pilot against independent, exhaustive finite-domain oracles."""

from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from itertools import product
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ainative.core import LangError, Program
from ainative.editing import patch

BUDGETS = (1, 4, 8)
UNIFORM_SEEDS = tuple(range(16))


def compact(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":"))


def same_literal(left, right):
    """Compare nested graph values without Python's implicit bool-to-int equality."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_literal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(same_literal(a, b) for a, b in zip(left, right))
    return left == right


def observe(program, inputs):
    try:
        return {"value": program.run(deepcopy(inputs))}
    except LangError as error:
        return {"error": error.as_dict()}


def exhaustive_truth(pair):
    programs = [Program(patch(pair["base"], pair[side], pair["contract"]))
                for side in ("left", "right")]
    axes = pair["domain"]["inputs"]
    names = sorted(axes)
    truth = {}
    for coordinates in product(*(axes[name] for name in names)):
        inputs = dict(zip(names, coordinates))
        key = compact(inputs)
        if key in truth:
            raise ValueError(f"{pair['id']} repeats domain input {key}")
        expected = pair["oracle"](deepcopy(inputs))
        if not isinstance(expected, tuple) or len(expected) != 2:
            raise ValueError(f"{pair['id']} oracle must return a pair of literal outputs")
        for side, program, value in zip(("left", "right"), programs, expected):
            actual = observe(program, inputs)
            if not same_literal(actual, {"value": value}):
                raise ValueError(f"{pair['id']} {side} returned {actual!r} for {key}, "
                                 f"oracle expected {value!r}")
        truth[key] = expected
    if not truth:
        raise ValueError(f"{pair['id']} has an empty input domain")
    return programs, truth


def checked_search(search, pair, programs, truth, disagreements, *, budget, strategy, seed=0):
    report = search(pair["base"], pair["left"], pair["right"], pair["contract"], pair["domain"],
                    budget=budget, strategy=strategy, seed=seed)
    label = f"{pair['id']} {strategy} budget {budget} seed {seed}"
    size = len(truth)
    limit = min(budget, size)
    checked = report["checked"]
    expected_metadata = {"strategy": strategy, "budget": budget, "seed": seed,
                         "domain_size": size, "unresolved": 0}
    metadata = {key: report[key] for key in expected_metadata}
    if not same_literal(metadata, expected_metadata):
        raise ValueError(f"{label} reported metadata {metadata!r}, expected {expected_metadata!r}")
    if type(checked) is not int or not 1 <= checked <= limit:
        raise ValueError(f"{label} reported an invalid input count {checked!r}")

    witness = report["witness"]
    if report["status"] == "divergent":
        key = compact(witness.get("inputs")) if isinstance(witness, dict) else None
        if key not in truth:
            raise ValueError(f"{label} returned a witness outside the declared domain")
        left, right = truth[key]
        replayed = [observe(program, witness["inputs"]) for program in programs]
        reported = [witness["left"], witness["right"]]
        if same_literal(left, right) or not same_literal(replayed, [{"value": left}, {"value": right}]):
            raise ValueError(f"{label} could not replay an oracle disagreement for {key}")
        if not same_literal(reported, replayed):
            raise ValueError(f"{label} reported {reported!r} for {key}, replay gave {replayed!r}")
        if checked - 1 > size - disagreements:
            raise ValueError(f"{label} exceeded the possible first-hit cost on distinct inputs")
    else:
        if witness is not None or checked != limit or checked > size - disagreements:
            raise ValueError(f"{label} missed a required witness or misstated its search cost")
        expected_status = "agree_on_domain" if checked == size else "inconclusive"
        if report["status"] != expected_status:
            raise ValueError(f"{label} returned {report['status']!r}, expected {expected_status!r}")
    expected_reasons = ["budget_exhausted"] if report["status"] == "inconclusive" else []
    if not same_literal(report["reasons"], expected_reasons):
        raise ValueError(f"{label} reported reasons {report['reasons']!r}, "
                         f"expected {expected_reasons!r}")
    return report


def first_hit(report):
    return report["checked"] if report["status"] == "divergent" else None


def empty_counts():
    return {
        "positive_pairs": 0, "directed_hits": 0, "uniform_hits": 0, "uniform_runs": 0,
        "controls": {strategy: {"agree_on_domain": 0, "inconclusive": 0}
                     for strategy in ("directed", "uniform")},
    }


def replay_pair(pair, search, aggregate):
    programs, truth = exhaustive_truth(pair)
    disagreements = sum(not same_literal(left, right) for left, right in truth.values())

    def trial(strategy, budget, seed=0):
        return checked_search(search, pair, programs, truth, disagreements,
                              budget=budget, strategy=strategy, seed=seed)

    full = trial("directed", len(truth))
    by_budget = {}
    for budget in BUDGETS:
        directed = trial("directed", budget)
        uniform = [trial("uniform", budget, seed) for seed in UNIFORM_SEEDS]
        costs = [first_hit(run) for run in uniform]
        hits = sum(cost is not None for cost in costs)
        by_budget[str(budget)] = {"directed_first_hit": first_hit(directed), "uniform_hits": hits,
                                  "uniform_first_hit_by_seed": costs}
        counts = aggregate[str(budget)]
        if disagreements:
            counts["positive_pairs"] += 1
            counts["directed_hits"] += directed["status"] == "divergent"
            counts["uniform_runs"] += len(uniform)
            counts["uniform_hits"] += hits
        else:
            counts["controls"]["directed"][directed["status"]] += 1
            for run in uniform:
                counts["controls"]["uniform"][run["status"]] += 1
    return {
        "id": pair["id"], "domain_size": len(truth),
        "truth": {"agree": len(truth) - disagreements, "diverge": disagreements},
        "full_directed": {key: full[key] for key in ("status", "checked", "witness")},
        "by_budget": by_budget,
    }


def replay(pairs, search):
    pairs = sorted(pairs, key=lambda pair: pair["id"])
    if not pairs or len({pair["id"] for pair in pairs}) != len(pairs):
        raise ValueError("The pilot requires at least one pair and unique pair IDs")
    aggregate = {str(budget): empty_counts() for budget in BUDGETS}
    rows = [replay_pair(pair, search, aggregate) for pair in pairs]
    return {
        "version": 1, "budgets": list(BUDGETS), "uniform_seeds": list(UNIFORM_SEEDS),
        "pairs": rows, "aggregate": aggregate,
        "equivalence_controls": [row["id"] for row in rows if row["truth"]["diverge"] == 0],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", type=Path, help="fail if the replay differs from this JSON report")
    parser.add_argument("--output", type=Path, help="write the JSON report here (default: stdout)")
    args = parser.parse_args(argv)
    from ainative.witness import find_witness
    from experiments.witness.fixtures import fixtures

    try:
        report = replay(fixtures(), find_witness)
        if args.check is not None:
            recorded = json.loads(args.check.read_text(encoding="utf-8-sig"))
            if not same_literal(report, recorded):
                raise ValueError(f"Replay differs from {args.check}")
        encoded = compact(report) + "\n"
        if args.output is None:
            sys.stdout.write(encoded)
        else:
            args.output.write_text(encoded, encoding="utf-8", newline="\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
