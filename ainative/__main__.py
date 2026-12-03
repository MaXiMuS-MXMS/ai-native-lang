"""Command-line entry point. Every successful command emits one JSON value."""

import argparse
import json
import math
import sys
from pathlib import Path

from .core import LangError, Program
from .editing import inspect_node, patch, verify
from .schema import graph_schema


def load_json(path):
    def unique_fields(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError(f"duplicate JSON field: {key}")
            fields[key] = value
        return fields

    def reject_constant(value):
        raise ValueError(f"invalid JSON number: {value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            reject_constant(value)
        return number

    try:
        return json.loads(
            Path(path).read_bytes(),
            object_pairs_hook=unique_fields,
            parse_constant=reject_constant,
            parse_float=finite_float,
        )
    except (OSError, ValueError, RecursionError) as error:
        raise LangError("E_FILE", str(error), path=str(path)) from error


def arguments():
    parser = argparse.ArgumentParser(prog="python -m ainative")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("schema", help="Emit the graph grammar as JSON Schema")
    for name, description, extra in [
        ("check", "Validate the graph and infer node types", []),
        ("run", "Evaluate a graph on one input object", ["input"]),
        ("inspect", "Read one operation and its immediate neighbors", ["node"]),
        ("verify", "Run the independent contract cases", ["contract"]),
        ("patch", "Emit the corrected graph after all contract cases pass", ["change", "contract"]),
    ]:
        command = commands.add_parser(name, help=description)
        command.add_argument("program")
        for field in extra:
            command.add_argument(field)
    return parser.parse_args()


def main():
    args = arguments()
    if args.command == "schema":
        print(json.dumps(graph_schema(), indent=2))
        return 0
    status = 0
    try:
        source = load_json(args.program)
        if args.command == "patch":
            result = patch(source, load_json(args.change), load_json(args.contract))
        else:
            program = Program(source)
            if args.command == "check":
                result = {"ok": True, "output": program.output, "types": program.node_types}
            elif args.command == "run":
                result = {"ok": True, "value": program.run(load_json(args.input))}
            elif args.command == "inspect":
                result = inspect_node(program, args.node)
            else:
                result = verify(program, load_json(args.contract))
                status = 0 if result["ok"] else 1
    except LangError as error:
        result = {"ok": False, "error": error.as_dict()}
        status = 2
    except RecursionError:
        result = {"ok": False, "error": {"code": "E_LIMIT", "message": "JSON nesting exceeds the runtime limit."}}
        status = 2
    # ASCII escaping keeps redirected JSON portable across terminal encodings.
    print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))
    return status


if __name__ == "__main__":
    sys.exit(main())
