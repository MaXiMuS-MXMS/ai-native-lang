"""Serve one budgeted, reproducible view of a paired repair task."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from ainative.core import Program
from ainative.editing import dependency_slice
from experiments.locality.fixtures import fixture
from experiments.locality.python_view import PythonView

ARMS = ("graph-full", "graph-local", "python-full", "python-local")
MAX_BYTES = 24 * 1024
MAX_CALLS = 16
MAX_OPEN = 300


def compact(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def fingerprint(message):
    return hashlib.sha256(message.encode("utf-8")).hexdigest()


class Session:
    def __init__(self, task, arm):
        if arm not in ARMS or task not in ("a", "b"):
            raise ValueError("Unknown task or arm.")
        source, python, self.brief = fixture(task)
        program = Program(source)
        self.observed = program.run(self.brief["input"])
        self.language, self.access = arm.split("-")
        self.view = program if self.language == "graph" else PythonView(python)
        self.ids = tuple(program.nodes) if self.language == "graph" else self.view.node_ids
        self.output = self.view.output
        self.started = False
        self.visible = set()
        self.opened = set()
        self.last_ids = ()
        self.calls = self.bytes = self.request_bytes = self.denials = self.rows = 0

    def metrics(self):
        return {"requests": self.calls, "bytes": self.bytes, "request_bytes": self.request_bytes,
                "opened": len(self.opened), "rows": self.rows, "denials": self.denials}

    def admits(self, change):
        keys = {"target", "port", "before", "after"}
        return (isinstance(change, dict) and set(change) == keys
                and all(isinstance(v, str) and v for v in change.values())
                and change["target"] in self.opened and change["before"] in self.visible
                and change["after"] in self.visible and change["before"] != change["after"])

    def _slice(self, target, depth, limit):
        if self.language == "graph":
            return dependency_slice(self.view, [target], depth=depth, limit=limit)
        return self.view.slice(target, depth=depth, limit=limit)

    def _row(self, item):
        # Both views print an ID, an inferred type and one exact local expression.
        if self.language == "python":
            return f"{item['id']}: {item['type']} = {item['expression']}"
        ports = {p: v["source"] for p, v in item["ports"].items()}
        expression = {"op": item["op"], "args": ports}
        if item["params"]:
            expression["params"] = item["params"]
        return f"{item['id']}: {item['type']} = {compact(expression)}"

    def _start_text(self):
        return (f"{self.brief['requirement']}\nInput {compact(self.brief['input'])}\n"
                f"Expected {self.brief['expected']}; observed {self.observed}. Output ID {self.output}.\n"
                "Find the single mistaken variable read. Submit {target,port,before,after}. "
                "Arithmetic and comparisons use left/right. Conditional reads use condition/then/else. "
                "Only opened targets and disclosed source IDs may be used. No feedback.\n")

    def step(self, request):
        if self.calls >= MAX_CALLS:
            raise ValueError("Session has reached its request limit.")
        self.calls += 1
        self.request_bytes += len(compact(request).encode("utf-8"))
        start = request == {"op": "start"}
        rows = []
        boundary = []
        message = ""
        denied = ""
        if start and not self.started:
            message = self._start_text()
            if self.access == "full":
                rows = [self._slice(key, 0, 1)["nodes"][0] for key in self.ids]
        elif (self.started and self.access == "local" and isinstance(request, dict)
              and set(request) == {"op", "target", "depth", "limit"} and request["op"] == "read"
              and isinstance(request["target"], str) and request["target"] in self.visible
              and type(request["depth"]) is int and 0 <= request["depth"] <= 16
              and type(request["limit"]) is int and 1 <= request["limit"] <= 64):
            part = self._slice(request["target"], request["depth"], request["limit"])
            rows, boundary = part["nodes"], [entry["id"] for entry in part["frontier"]]
        else:
            denied = "request unavailable"
        ids = {row["id"] for row in rows}
        if len(self.opened | ids) > MAX_OPEN:
            denied = "distinct-node budget"
        if rows and not denied:
            message += "\n".join(self._row(row) for row in rows) + "\n"
            if boundary:
                message += "Frontier " + compact(boundary) + "\n"
        remaining = MAX_BYTES - self.bytes
        if len(message.encode("utf-8")) > remaining:
            denied = "read budget"
        if denied:
            self.denials += 1
            self.last_ids = ()
            message = ("Denied: " + denied + "\n")[:remaining]
        else:
            self.started = True
            self.last_ids = tuple(row["id"] for row in rows)
            self.visible.add(self.output)
            self.opened.update(ids)
            self.visible.update(ids)
            self.visible.update(v["source"] for row in rows for v in row["ports"].values())
            self.rows += len(rows)
        self.bytes += len(message.encode("utf-8"))
        return message


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=ARMS)
    parser.add_argument("task", choices=("a", "b"))
    parser.add_argument("target", help="START, or an ID disclosed by an earlier call")
    parser.add_argument("--depth", type=int, default=3)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--log", type=Path, required=True, help="one append-only JSONL file per arm and task")
    args = parser.parse_args()
    session = Session(args.task, args.arm)
    # Each reader is the sole writer of its assigned journal. Prior answers are
    # regenerated to verify the receipt and reconstruct its disclosure state.
    if args.log.exists():
        for line in args.log.read_text(encoding="utf-8").splitlines():
            saved = json.loads(line)
            if fingerprint(session.step(saved["request"])) != saved["sha256"]:
                raise ValueError("Journal receipt differs from the current fixture or reader.")
    request = ({"op": "start"} if args.target == "START" else
               {"op": "read", "target": args.target, "depth": args.depth, "limit": args.limit})
    try:
        message = session.step(request)
    except ValueError as exc:
        parser.exit(2, str(exc) + "\n")
    args.log.parent.mkdir(parents=True, exist_ok=True)
    with args.log.open("a", encoding="utf-8", newline="\n") as journal:
        journal.write(compact({"request": request, "sha256": fingerprint(message)}) + "\n")
    sys.stdout.buffer.write(message.encode("utf-8"))


if __name__ == "__main__":
    main()
