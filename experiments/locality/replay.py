"""Verify the eight first-answer journals and score their edits on independent inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from tempfile import mkstemp

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from ainative.core import Program
from ainative.editing import _json_key
from experiments.locality.control import matched_reads
from experiments.locality.fixtures import fixture
from experiments.locality.oracle import cases as oracle_cases
from experiments.locality.python_view import PythonView
from experiments.locality.reader import ARMS, MAX_BYTES, MAX_CALLS, MAX_OPEN, Session, compact
from experiments.repair.replay import (
    COUNTS, detail, digest, empty_score, graph_repair, observe, python_runner, score, unique_fields,
)

SELECTORS = {"a": "route", "b": "channel"}
GROUPS = ("public", "selected", "neighbors")
SPLITS = (*GROUPS, "heldout")
CHARGES = ("requests", "bytes", "request_bytes", "opened", "rows", "denials")
AUDIT_COUNTS = ("total", "same_output", "exposes_defect", "graph_errors", "python_errors")
EDIT_FIELDS = {"target", "port", "before", "after"}


def read_json(path):
    def reject_constant(value):
        raise ValueError(f"Non-finite JSON number {value!r}.")

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields,
                      parse_constant=reject_constant)


def sums(rows, fields):
    rows = list(rows)
    return {key: sum(row[key] for row in rows) for key in fields}


def case_groups(task, graph, brief):
    field = SELECTORS[task]
    public = (brief["input"], brief["expected"])
    selected = public[0][field]
    if type(selected) is not int or selected not in range(12) or type(public[1]) is not int:
        raise ValueError("Invalid public selector or expected result.")
    groups = {"public": [public], "selected": [], "neighbors": []}
    seen = {_json_key(public[0])}
    lanes = Counter()
    for inputs, expected in oracle_cases(task):
        if (not isinstance(inputs, dict) or inputs.keys() != graph["inputs"].keys()
                or any(type(v) is not int for v in inputs.values()) or type(expected) is not int):
            raise ValueError("A held-out case must have the fixture's integer inputs and result.")
        lane = inputs[field]
        if lane not in range(12):
            raise ValueError(f"Unknown held-out selector {lane}.")
        key = _json_key(inputs)
        if key in seen:
            raise ValueError(f"Repeated public or held-out input {inputs!r}.")
        seen.add(key)
        lanes[lane] += 1
        groups["selected" if lane == selected else "neighbors"].append((inputs, expected))
    if lanes.keys() != set(range(12)):
        raise ValueError("The held-out inputs must cover all 12 selectors.")
    return groups, {str(i): lanes[i] for i in range(12)}


def fixture_sizes(graph, python, program, view):
    if tuple(program.nodes) != view.node_ids or program.output != view.output:
        raise ValueError("Paired programs must share definition order and output ID.")
    reachable = {program.output}
    pending = [program.output]
    while pending:
        for dependency in program.deps[pending.pop()]:
            if dependency not in reachable:
                reachable.add(dependency)
                pending.append(dependency)
    if len(reachable) != len(program.nodes):
        raise ValueError("Every fixture definition must be reachable from its output.")
    return {"graph_nodes": len(program.nodes), "reachable_nodes": len(reachable),
            "python_bindings": len(view.node_ids), "python_lines": len(python.splitlines()),
            "graph_compact_json_bytes": len(compact(graph).encode("utf-8")),
            "python_source_bytes": len(python.encode("utf-8"))}


def audit_baselines(graph_run, python_run, groups):
    audit = {}
    for group, items in groups.items():
        counts = dict.fromkeys(AUDIT_COUNTS, 0)
        counts["total"] = len(items)
        for inputs, expected in items:
            graph = observe(graph_run, inputs)
            python = observe(python_run, inputs)
            counts["graph_errors"] += "error" in graph
            counts["python_errors"] += "error" in python
            same = ("actual" in graph and "actual" in python
                    and _json_key(graph["actual"]) == _json_key(python["actual"]))
            counts["same_output"] += same
            counts["exposes_defect"] += same and _json_key(graph["actual"]) != _json_key(expected)
            if group == "public" or (not same and "first_disagreement" not in counts):
                counts["example" if group == "public" else "first_disagreement"] = {
                    "inputs": inputs, "expected": expected, "graph": graph, "python": python,
                }
        audit[group] = counts
    audit["heldout"] = sums((audit["selected"], audit["neighbors"]), AUDIT_COUNTS)
    audit["ok"] = (all(audit[g]["same_output"] == audit[g]["total"] for g in GROUPS)
                   and audit["public"]["exposes_defect"] == 1
                   and audit["selected"]["exposes_defect"] > 0
                   and audit["neighbors"]["exposes_defect"] == 0)
    return audit


def verify_journal(path, session, trace):
    if not path.is_file():
        raise ValueError(f"Missing journal {path.name!r}.")
    archive = read_json(path)
    if not isinstance(archive, dict) or set(archive) != {"events", "answer"}:
        raise ValueError("A journal must contain events and a single answer.")
    if archive["answer"] is not None and not isinstance(archive["answer"], dict):
        raise ValueError("Archive one edit object or null for an abstention.")
    events = archive["events"]
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_CALLS:
        raise ValueError(f"A journal must have between 1 and {MAX_CALLS} events.")
    trace.update(events=len(events), archive_sha256=digest(archive))
    reply_bytes = request_bytes = 0
    for index, event in enumerate(events, 1):
        if (not isinstance(event, dict) or set(event) != {"request", "sha256"}
                or not isinstance(event["request"], dict)):
            raise ValueError(f"Malformed journal event {index}.")
        request = event["request"]
        if (index == 1) != (request == {"op": "start"}):
            raise ValueError("START must be the first event and occur exactly once.")
        response = session.step(request).encode("utf-8")
        if hashlib.sha256(response).hexdigest() != event["sha256"]:
            raise ValueError(f"Response SHA-256 mismatch at event {index}.")
        trace["verified_events"] += 1
        reply_bytes += len(response)
        request_bytes += len(compact(request).encode("utf-8"))
    metrics = session.metrics()
    if (metrics["requests"] != len(events) or metrics["bytes"] != reply_bytes
            or metrics["request_bytes"] != request_bytes or reply_bytes > MAX_BYTES
            or not 0 <= metrics["opened"] <= min(MAX_OPEN, metrics["rows"])
            or not 0 <= metrics["denials"] <= len(events)):
        raise ValueError("Journal and session accounting disagree.")
    trace["ok"] = True
    return archive


def scores_for(run, groups):
    counts = {g: empty_score(len(items)) if run is None else score(run, items)
              for g, items in groups.items()}
    counts["heldout"] = sums((counts["selected"], counts["neighbors"]), COUNTS)
    return counts


def replay_arm(task, arm, directory, graph, view, groups, baseline_ok):
    trace = {"ok": False, "verified_events": 0}
    row = {"trace": trace, "status": "trace_error", "outcome": "not_scored", "metrics": None,
           "admitted": None, "scores": scores_for(None, groups)}
    session = Session(task, arm)
    try:
        archive = verify_journal(directory / f"{arm}-{task}.json", session, trace)
    except (OSError, ValueError, TypeError) as error:
        trace["error"] = detail(error)
        return row
    row["metrics"] = session.metrics()
    answer = row["answer"] = archive["answer"]
    if arm.endswith("-local"):
        try:
            row["matched_reads"] = matched_reads(task, archive["events"])
        except (ValueError, KeyError, TypeError) as error:
            return {**row, "status": "control_error", "error": detail(error)}
    if not baseline_ok:
        return {**row, "status": "baseline_error"}
    if answer is None:
        return {**row, "status": "abstained"}
    if (set(answer) != EDIT_FIELDS or not all(isinstance(v, str) and v for v in answer.values())
            or answer["before"] == answer["after"]):
        return {**row, "status": "invalid_edit",
                "error": {"message": "An edit requires four nonempty names and a changed read."}}
    row["admitted"] = session.admits(answer)
    if not row["admitted"]:
        return {**row, "status": "unadmitted_edit"}
    is_graph = arm.startswith("graph-")
    try:
        if is_graph:
            edit = {"path": [answer["target"]], "section": "args", "field": answer["port"],
                    "before": answer["before"], "after": answer["after"]}
            # A candidate rejected only by the public contract is still scored privately.
            run, rejection = graph_repair(graph, edit, groups["public"][0])
            if rejection is not None:
                row["public_guard_error"] = rejection
        else:
            # apply() validates one read against the trusted Python definition index.
            run = python_runner(view.apply(answer), f"<locality-{task}>")
    except (ValueError, SyntaxError, TypeError) as error:
        return {**row, "status": "invalid_edit", "error": detail(error)}
    counts = row["scores"] = scores_for(run, groups)
    public_pass = counts["public"]["passed"] == 1
    if is_graph and public_pass != ("public_guard_error" not in row):
        return {**row, "status": "scoring_error",
                "error": {"message": "Native public guard and independent scoring disagree."}}
    if counts["public"]["errors"] or counts["heldout"]["errors"]:
        outcome = "execution_error"
    elif not public_pass:
        outcome = "public_failure"
    elif counts["heldout"]["passed"] != counts["heldout"]["total"]:
        outcome = "heldout_failure"
    else:
        outcome = "repaired"
    return {**row, "status": "scored", "outcome": outcome}


def replay_task(task, directory):
    graph, python, brief = fixture(task)
    program, view = Program(graph), PythonView(python)
    groups, lanes = case_groups(task, graph, brief)
    baseline = audit_baselines(program.run, python_runner(python, f"<locality-{task}>"), groups)
    field = SELECTORS[task]
    return {
        "sizes": fixture_sizes(graph, python, program, view),
        "selector": {"field": field, "public_lane": brief["input"][field]}, "heldout_by_lane": lanes,
        "fixture_sha256": digest([graph, python, brief]), "cases_sha256": digest(groups),
        "baseline": baseline,
        "arms": {arm: replay_arm(task, arm, directory, graph, view, groups, baseline["ok"])
                 for arm in ARMS},
    }


def replay(directory):
    directory = Path(directory)
    tasks = {}
    for task in SELECTORS:
        try:
            tasks[task] = replay_task(task, directory)
        except (OSError, ValueError, SyntaxError, TypeError, KeyError) as error:
            tasks[task] = {"fixture_error": detail(error)}
    prepared = [task for task in tasks.values() if "baseline" in task]
    expected_names = {f"{arm}-{task}.json" for arm in ARMS for task in tasks}
    extra = sorted(path.name for path in directory.glob("*.json") if path.name not in expected_names)
    summary = {"tasks": len(tasks), "tasks_with_fixtures": len(prepared),
               "unique_inputs": {s: sum(t["baseline"][s]["total"] for t in prepared) for s in SPLITS},
               "original_defect_exposing_inputs": {
                   s: sum(t["baseline"][s]["exposes_defect"] for t in prepared) for s in SPLITS},
               "arms": {}}
    integrity = not extra and len(prepared) == len(tasks) and all(t["baseline"]["ok"] for t in prepared)
    for arm in ARMS:
        rows = [t["arms"][arm] for t in prepared]
        statuses = Counter(r["status"] for r in rows)
        outcomes = Counter(r["outcome"] for r in rows)
        missing = len(tasks) - len(prepared)
        if missing:
            statuses["fixture_error"] = missing
            outcomes["not_scored"] += missing
        integrity = integrity and not any(
            s in statuses for s in ("trace_error", "baseline_error", "control_error", "scoring_error"))
        charged = [r["metrics"] for r in rows if r["metrics"] is not None]
        summary["arms"][arm] = {
            "tasks": len(tasks), "repaired": outcomes["repaired"], "statuses": dict(statuses),
            "outcomes": dict(outcomes), "verified_journals": len(charged), "metrics": sums(charged, CHARGES),
            "scores": {s: sums((r["scores"][s] for r in rows), COUNTS) for s in SPLITS},
        }
    return {"integrity_ok": integrity, "unexpected_archives": extra, "summary": summary, "tasks": tasks}


def save_report(path, report):
    fd, name = mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            json.dump(report, output, ensure_ascii=True, indent=2, allow_nan=False)
            output.write("\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=HERE / "runs", help="directory of eight journals")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--record", type=Path, nargs="?", const=HERE / "results.json", metavar="REPORT",
                      help="write the verified report (default path: results.json)")
    mode.add_argument("--expect", type=Path, metavar="REPORT", help="compare with a saved report")
    args = parser.parse_args()
    report = replay(args.runs)
    reference = args.expect
    if not reference and not args.record and (HERE / "results.json").exists():
        reference = HERE / "results.json"
    ok = report["integrity_ok"]
    try:
        if args.record:
            if ok:
                save_report(args.record, report)
            report["recorded"] = ok
        elif reference:
            expected = read_json(reference)
            if not isinstance(expected, dict):
                raise ValueError("The reference must contain the recorded report.")
            changed = sorted(k for k in report.keys() | expected.keys()
                             if k not in report or k not in expected
                             or _json_key(report[k]) != _json_key(expected[k]))
            report["expected_report_matches"] = not changed
            if changed:
                report["changed_sections"] = changed
            ok = ok and not changed
    except (OSError, ValueError, TypeError) as error:
        report["report_error"] = detail(error)
        ok = False
    report["reproduced"] = ok if reference else None
    print(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
