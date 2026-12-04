"""Replay the first edits in the paired, six-task repair study."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from ainative.core import LangError, Program
from ainative.editing import _json_key, _node_scope, patch
from experiments.repair.oracle import cases as oracle_cases
from experiments.repair.packet import SESSIONS

TASKS = "abcdef"
ARMS = ("graph", "python")
SPLITS = ("public", "heldout")
COUNTS = ("total", "passed", "incorrect", "errors", "not_run")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
NESTED = (*FUNCTIONS, ast.Lambda, ast.ClassDef)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
NO_EDIT = object()


def reject_non_json(value):
    # Session parsing retains an ambiguous field as an error so siblings can still be scored.
    if isinstance(value, ValueError):
        raise value
    raise TypeError(f"Unexpected JSON value of type {type(value).__name__}.")


def compact(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=reject_non_json)


def digest(value):
    return hashlib.sha256(compact(value).encode("ascii")).hexdigest()


def unique_fields(pairs, *, keep_siblings=False):
    obj = {}
    for key, value in pairs:
        if key in obj:
            error = ValueError(f"Duplicate JSON object key {key!r}.")
            if not keep_siblings:
                raise error
            value = error
        obj[key] = value
    return obj


def read_json(path, *, keep_siblings=False):
    return json.loads(path.read_text(encoding="utf-8"),
                      object_pairs_hook=lambda pairs: unique_fields(pairs, keep_siblings=keep_siblings))


def detail(error):
    if isinstance(error, LangError):
        return error.as_dict()
    return {"type": type(error).__name__, "message": str(error)}


def case_sets(task, brief):
    public = (brief["input"], brief["expected"])
    heldout = []
    seen = {_json_key(public[0]): public[1]}
    public_key = _json_key(public[0])
    excluded = {"public_repeats": 0, "heldout_repeats": 0}
    for inputs, expected in oracle_cases(task):
        key = _json_key(inputs)
        if key in seen:
            if _json_key(expected) != _json_key(seen[key]):
                raise ValueError(f"Conflicting expected outputs for {task} input {inputs!r}.")
            excluded["public_repeats" if key == public_key else "heldout_repeats"] += 1
            continue
        seen[key] = expected
        heldout.append((inputs, expected))
    if not heldout:
        raise ValueError(f"Task {task} needs at least one distinct held-out input.")
    return {"public": [public], "heldout": heldout}, excluded


def function_locals(function):
    """Names bound in this function; comprehension targets have a separate scope."""
    names = {arg.arg for arg in ast.iter_child_nodes(function.args) if isinstance(arg, ast.arg)}
    external = set()
    pending = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (*NESTED, *COMPREHENSIONS)):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            external.update(node.names)
        pending.extend(ast.iter_child_nodes(node))
    return names - external


def local_reads(node, names):
    if isinstance(node, ast.Name):
        if isinstance(node.ctx, ast.Load) and node.id in names:
            yield node, names
        return
    if isinstance(node, NESTED):
        return
    if isinstance(node, COMPREHENSIONS):
        for generator in node.generators:
            yield from local_reads(generator.iter, names)
            targets = {n.id for n in ast.walk(generator.target) if isinstance(n, ast.Name)}
            names = names | targets
            for predicate in generator.ifs:
                yield from local_reads(predicate, names)
        children = (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,)
    elif isinstance(node, ast.Call):
        # A call's arguments may read locals. Its callable is fixed by the baseline.
        children = (*node.args, *node.keywords)
    else:
        children = ast.iter_child_nodes(node)
    for child in children:
        yield from local_reads(child, names)


def apply_python_edit(module, source, change):
    if not isinstance(change, dict) or set(change) != {"before", "after"}:
        raise ValueError("A Python edit requires before and after.")
    if any(not isinstance(value, str) or not value for value in change.values()):
        raise ValueError("Python before and after must be nonempty source lines.")
    lines = source.splitlines()
    matches = [i for i, line in enumerate(lines, 1) if line.strip() == change["before"]]
    if len(matches) != 1:
        raise ValueError("The original line must match exactly one whole stripped source line.")
    lineno, = matches
    raw = lines[lineno - 1].encode("utf-8")  # AST columns count UTF-8 bytes.
    for function in (n for n in ast.walk(module) if isinstance(n, FUNCTIONS)):
        names = function_locals(function)
        for statement in function.body:
            for read, visible in local_reads(statement, names):
                if read.lineno != lineno:
                    continue
                for replacement in visible - {read.id}:
                    edited = raw[:read.col_offset] + replacement.encode() + raw[read.end_col_offset:]
                    if edited.decode().strip() == change["after"]:
                        # Only an identifier taken from the trusted AST reaches the compiler.
                        read.id = replacement
                        return
    raise ValueError("The corrected line must change a single local variable read.")


def python_runner(source, filename, *, change=NO_EDIT):
    module = ast.parse(source, filename=filename)
    if change is not NO_EDIT:
        apply_python_edit(module, source, change)
    namespace = {"__name__": __name__}
    exec(compile(module, filename, "exec", dont_inherit=True), namespace)
    solve = namespace["solve"]
    return lambda inputs: solve(**inputs)


def graph_repair(source, edit, public):
    fields = {"path", "section", "field", "before", "after"}
    if not isinstance(edit, dict) or set(edit) != fields or edit["section"] != "args":
        raise ValueError("A graph edit requires path, section=args, field, before and after.")
    if (not all(isinstance(edit[k], str) and edit[k] for k in ("before", "after"))
            or edit["before"] == edit["after"]):
        raise ValueError("A graph edit must replace one source ID with a different source ID.")
    inputs, expected = public
    suite = {"version": 1, "cases": [{"id": "public", "inputs": inputs, "expected": expected}]}
    try:
        return Program(patch(source, edit, suite)).run, None
    except LangError as error:
        if error.code not in ("CONTRACT_FAILED", "CONTRACT_CASE_ERROR"):
            raise
        rejection = error.as_dict()
    # Native patch got as far as executing the candidate but declined to commit it.
    # Reconstruct that one validated edge on a private copy for independent scoring.
    base = Program(source)
    target = _node_scope(base, edit["path"]).nodes[edit["path"][-1]]
    target["args"][edit["field"]] = edit["after"]
    return Program(base.source).run, rejection


def observe(run, inputs):
    try:
        return {"actual": run(deepcopy(inputs))}
    except Exception as error:
        # A wrong but well-formed read can fail on just a subset of the input domain.
        return {"error": detail(error)}


def baseline_audit(runners, case_groups):
    audit = {}
    for split, cases in case_groups.items():
        counts = {"total": len(cases), "same_output": 0, "exposes_defect": 0,
                  "errors": {arm: 0 for arm in ARMS}}
        for inputs, expected in cases:
            observations = {arm: observe(run, inputs) for arm, run in runners.items()}
            for arm, observation in observations.items():
                counts["errors"][arm] += "error" in observation
            graph, python = (observations[arm] for arm in ARMS)
            same = ("actual" in graph and "actual" in python
                    and _json_key(graph["actual"]) == _json_key(python["actual"]))
            counts["same_output"] += same
            counts["exposes_defect"] += same and _json_key(graph["actual"]) != _json_key(expected)
            if split == "public":
                counts["observed"] = observations
                counts["expected"] = expected
            if not same and "first_disagreement" not in counts:
                counts["first_disagreement"] = {"inputs": inputs, **observations}
        audit[split] = counts
    audit["ok"] = (all(audit[s]["same_output"] == audit[s]["total"] for s in SPLITS)
                   and audit["public"]["exposes_defect"] == audit["public"]["total"])
    return audit


def empty_score(total):
    return {"total": total, "passed": 0, "incorrect": 0, "errors": 0, "not_run": total}


def score(run, cases):
    counts = empty_score(len(cases))
    for inputs, expected in cases:
        observation = observe(run, inputs)
        counts["not_run"] -= 1
        if "error" in observation:
            counts["errors"] += 1
        elif _json_key(observation["actual"]) != _json_key(expected):
            counts["incorrect"] += 1
        else:
            counts["passed"] += 1
            continue
        if "first_failure" not in counts:
            counts["first_failure"] = {"inputs": inputs, "expected": expected, **observation}
    return counts


def replay_edit(arm, session, task, responses, cases, graph, python, filename):
    row = {"session": session, **{s: empty_score(len(cases[s])) for s in SPLITS}}
    if task not in responses:
        return {**row, "outcome": "missing_response"}
    edit = responses[task]
    try:
        row["response_sha256"] = digest(edit)
        if arm == "graph":
            run, rejection = graph_repair(graph, edit, cases["public"][0])
            if rejection is not None:
                row["public_guard_error"] = rejection
        else:
            run = python_runner(python, filename, change=edit)
    except (ValueError, SyntaxError, TypeError) as error:
        return {**row, "outcome": "invalid_edit", "error": detail(error)}
    row.update({s: score(run, cases[s]) for s in SPLITS})
    if any(row[s]["errors"] for s in SPLITS):
        row["outcome"] = "execution_error"
    elif any(row[s]["incorrect"] for s in SPLITS) or "public_guard_error" in row:
        row["outcome"] = "incorrect"
    else:
        row["outcome"] = "repaired"
    return row


def read_sessions(directory):
    responses, issues = {}, {}
    for session, assigned in SESSIONS.items():
        try:
            record = read_json(directory / f"{session}.json", keep_siblings=True)
            if not isinstance(record, dict):
                raise ValueError("A session response must be an object keyed by task ID.")
        except (OSError, ValueError) as error:
            responses[session], issues[session] = {}, detail(error)
            continue
        responses[session] = record
        if set(record) != set(assigned):
            issues[session] = {"missing": sorted(set(assigned) - set(record)),
                               "unexpected": sorted(set(record) - set(assigned))}
    return responses, issues


def replay_task(task, responses):
    directory = HERE / "tasks" / task
    brief = read_json(directory / "brief.json")
    graph = read_json(directory / "program.json")
    python = (directory / "baseline.py").read_text(encoding="utf-8")
    filename = f"tasks/{task}/baseline.py"
    cases, excluded = case_sets(task, brief)
    runners = {"graph": Program(graph).run, "python": python_runner(python, filename)}
    result = {
        "unique_inputs": {s: len(cases[s]) for s in SPLITS}, "excluded": excluded,
        "fixture_sha256": digest([brief, graph, python]), "cases_sha256": digest(cases),
        "baseline": baseline_audit(runners, cases),
    }
    for arm in ARMS:
        assigned = [s for s, ids in SESSIONS.items() if s.startswith(arm + "-") and task in ids]
        if len(assigned) != 1:
            raise ValueError(f"{task} must have exactly one {arm} reader.")
        session, = assigned
        result[arm] = replay_edit(arm, session, task, responses[session], cases, graph, python, filename)
    return result


def summarize(results):
    prepared = [task for task in results.values() if "baseline" in task]
    unique = {s: sum(task["unique_inputs"][s] for task in prepared) for s in SPLITS}
    summary = {"paired_tasks": len(TASKS), "tasks_with_fixtures": len(prepared),
               "unique_task_inputs": unique,
               "heldout_exposing_baseline_defect": sum(t["baseline"]["heldout"]["exposes_defect"]
                                                       for t in prepared),
               "arms": {}}
    for arm in ARMS:
        rows = [task[arm] for task in prepared]
        outcomes = Counter(row["outcome"] for row in rows)
        if len(rows) < len(TASKS):
            outcomes["fixture_error"] = len(TASKS) - len(rows)
        summary["arms"][arm] = {
            "tasks": len(TASKS), "repaired": outcomes["repaired"], "outcomes": dict(outcomes),
            **{s: {k: sum(row[s][k] for row in rows) for k in COUNTS} for s in SPLITS},
        }
    return summary


def replay(response_dir):
    responses, issues = read_sessions(response_dir)
    results = {}
    for task in TASKS:
        try:
            results[task] = replay_task(task, responses)
        except (OSError, ValueError, SyntaxError, TypeError, KeyError) as error:
            results[task] = {"fixture_error": detail(error)}
    summary = summarize(results)
    integrity = not issues and all(t.get("baseline", {}).get("ok") for t in results.values())
    return {"integrity_ok": integrity, "all_repaired": all(v["repaired"] == len(TASKS)
                                                           for v in summary["arms"].values()),
            "session_issues": issues, "summary": summary, "tasks": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--responses", type=Path, help="score four session JSON files in this directory")
    parser.add_argument("--expect", type=Path, metavar="REPORT",
                        help="compare against a saved report (default for the archived responses: results.json)")
    args = parser.parse_args()
    expected_report = args.expect
    if args.responses is None and expected_report is None:
        expected_report = HERE / "results.json"
    report = replay(args.responses or HERE / "responses")
    reproduced = report["integrity_ok"] and report["all_repaired"]
    if expected_report is not None:
        try:
            expected = read_json(expected_report)
            if not isinstance(expected, dict):
                raise ValueError("Expected a complete saved replay report.")
            reference = {k: v for k, v in expected.items() if k not in (
                "reproduced", "expected_report_matches", "expected_report_error", "changed_sections"
            )}
            changed = sorted(k for k in report.keys() | reference.keys()
                             if k not in report or k not in reference
                             or _json_key(reference[k]) != _json_key(report[k]))
            report["expected_report_matches"] = not changed
            if changed:
                report["changed_sections"] = changed
            reproduced = report["integrity_ok"] and not changed
        except (OSError, ValueError, TypeError, KeyError) as error:
            report["expected_report_error"] = detail(error)
            reproduced = False
    report["reproduced"] = reproduced
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
    return 0 if reproduced else 1


if __name__ == "__main__":
    raise SystemExit(main())
