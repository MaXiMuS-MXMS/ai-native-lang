"""Render the complete input for one cold reader. Run from any directory."""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from ainative.core import Program

SESSIONS = {"graph-1": "ace", "graph-2": "bdf", "python-1": "bdf", "python-2": "ace"}

COMMON = """You maintain three existing programs. For each task, find and correct one mistaken variable read so that the program implements the entire requirement. The location is unknown. A failing input illustrates the requirement. The existing programs are trusted. Use only this packet. Work by inspection, with one answer per task and no execution, feedback, retries or outside information.

Return one JSON object with the task IDs as keys and edits as values. Use the existing names and the format given below."""

GRAPH = """The source is a typed JSON dataflow graph. A node ID is local to its graph. Each named args port reads another node by ID. input reads params.name and const returns params.value. add, sub, mul, lt and eq take left and right in that order. choose takes condition, then, else. get reads a named record field. map evaluates its body for each item in order; fold evaluates its body with item and acc starting from initial. output selects the result in that graph.

For each correction, return {"path":["enclosing_node", "target_node"],"section":"args","field":"port_name","before":"current_source_id","after":"correct_source_id"}. Use literal IDs from outermost to innermost. A root node has a one-element path. Each preceding ID enters the body of that map or fold. Use as many elements as the program requires."""

PYTHON = """The source is typed Python. Execution starts at solve with the named inputs. Helpers are part of the program.

For each correction, return {"before":"entire current line","after":"entire corrected line"}. Omit leading and trailing whitespace. Keep the line's other text intact and replace a single read of one local variable with a read of another available variable. The original line must identify a unique source line."""


def compact(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=False)


def render(session):
    graph_arm = session.startswith("graph-")
    parts = [COMMON, GRAPH if graph_arm else PYTHON]
    for task in SESSIONS[session]:
        directory = HERE / "tasks" / task
        brief = json.loads((directory / "brief.json").read_text(encoding="utf-8"))
        graph_text = (directory / "program.json").read_text(encoding="utf-8").rstrip()
        actual = Program(json.loads(graph_text)).run(brief["input"])
        if graph_arm:
            program = graph_text
        else:
            program = (directory / "baseline.py").read_text(encoding="utf-8").rstrip()
        parts.extend((f"Task {task}\n{brief['requirement']}",
                      f"Input: {compact(brief['input'])}\nExpected: {compact(brief['expected'])}\nObserved: {compact(actual)}",
                      program))
    return "\n\n".join(parts) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", choices=SESSIONS)
    print(render(parser.parse_args().session), end="")
