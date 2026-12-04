"""Command-line entry point. Every successful command emits one JSON value."""

import argparse
import json
import math
import sys
from pathlib import Path

from .core import LangError, Program
from . import __version__, drafts, find_witness, patch
from .editing import (DEFAULT_SLICE_DEPTH, DEFAULT_SLICE_LIMIT, MAX_SLICE_DEPTH, MAX_SLICE_LIMIT,
                      dependency_slice, inspect_node, verify)
from .protocol import agent_protocol
from .schema import graph_schema
from .slice_format import compact_slice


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
            sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes(),
            object_pairs_hook=unique_fields,
            parse_constant=reject_constant,
            parse_float=finite_float,
        )
    except (OSError, ValueError, RecursionError) as error:
        raise LangError("E_FILE", str(error), path=str(path)) from error


def arguments():
    parser = argparse.ArgumentParser(prog="python -m ainative")
    parser.add_argument("--version", action="version", version=f"ai-native-lang {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("protocol", help="Discover the authoring commands and message formats")
    schema = commands.add_parser("schema", help="Emit the graph grammar as JSON Schema")
    schema.add_argument("--version", type=int, choices=(1, 2), default=1)
    for name, description, fields in [
        ("start", "Create a typed draft from a signature and a contract", ("signature", "contract")),
        ("status", "List unfinished goals in a draft", ("draft",)),
        ("context", "Describe the lexical scope of a hole", ("draft", "path")),
        ("describe", "Inspect any draft node by scoped path", ("draft", "path")),
        ("fill", "Apply a fill or a sequence of fills and emit the resulting draft", ("draft", "edit")),
        ("reopen", "Replace a calculation with a typed goal in a new revision", ("draft", "edit")),
        ("finish", "Verify a complete draft and emit its executable graph", ("draft",)),
    ]:
        command = commands.add_parser(name, help=description)
        for field in fields:
            if field == "path":
                command.add_argument("path", nargs="+", help="node IDs from outer scope to hole")
            else:
                command.add_argument(field)
    for name, description, extra in [
        ("check", "Validate the graph and infer node types", []),
        ("run", "Evaluate a graph on one input object", ["input"]),
        ("inspect", "Read one operation and its immediate neighbors", ["path"]),
        ("slice", "Read a bounded slice of upstream data dependencies", ["path"]),
        ("verify", "Run the independent contract cases", ["contract"]),
        ("patch", "Apply guarded field edits atomically and emit the contract-passing graph", ["change", "contract"]),
        ("witness", "Find an input that distinguishes two contract-passing changes",
         ["left", "right", "contract", "domain"]),
    ]:
        command = commands.add_parser(name, help=description)
        command.add_argument("program")
        if name == "inspect":
            command.add_argument("--local", action="store_true",
                                 help="Summarize nested bodies and show their output paths")
        if name == "slice":
            command.add_argument("--depth", type=int, default=DEFAULT_SLICE_DEPTH,
                                 help=f"Maximum edges from the target (0..{MAX_SLICE_DEPTH}, default %(default)s)")
            command.add_argument("--limit", type=int, default=DEFAULT_SLICE_LIMIT,
                                 help=f"Maximum node definitions (1..{MAX_SLICE_LIMIT}, default %(default)s)")
            command.add_argument("--compact", action="store_true",
                                 help="Emit single-line JSON with named sources and one type per node or frontier ID")
        if name == "witness":
            command.add_argument("--budget", type=int, required=True,
                                 help="Maximum number of distinct domain inputs to check (zero or more)")
            command.add_argument("--strategy", choices=("directed", "uniform"), default="directed",
                                 help="Order in which to search the input domain (default %(default)s)")
            command.add_argument("--seed", type=int, default=0,
                                 help="Integer search seed (default %(default)s)")
        for field in extra:
            if field == "path":
                command.add_argument("path", nargs="+", help="node IDs from outer scope to inspected node")
            elif field in ("change", "left", "right"):
                command.add_argument(field, help='JSON file containing one guarded field edit or {"version": 1, '
                                                 '"edits": [...]}')
            else:
                command.add_argument(field)
    trace = commands.add_parser("trace", help="Observe a node during execution")
    trace.add_argument("program")
    trace.add_argument("input")
    trace.add_argument("path", nargs="+", help="node IDs from outer scope to observed node")
    trace.add_argument("--limit", type=int, default=4)
    return parser.parse_args()


def dispatch(args):
    if args.command == "protocol":
        return agent_protocol(), 0
    if args.command == "schema":
        return graph_schema(args.version), 0
    if args.command == "start":
        return drafts.start(load_json(args.signature), load_json(args.contract)), 0
    if args.command in ("status", "context", "describe", "fill", "reopen", "finish"):
        draft = load_json(args.draft)
        if args.command == "status":
            return drafts.status(draft), 0
        if args.command == "context":
            return drafts.context(draft, args.path), 0
        if args.command == "describe":
            return drafts.describe(draft, args.path), 0
        if args.command == "finish":
            return drafts.finish(draft), 0
        edit = load_json(args.edit)
        if args.command == "reopen":
            return drafts.reopen(draft, edit), 0
        if not isinstance(edit, list):
            return drafts.fill(draft, edit), 0
        if not edit:
            raise LangError("INVALID_FILL", "A sequence must contain at least one fill.")
        for index, step in enumerate(edit):
            try:
                draft = drafts.fill(draft, step)
            except LangError as error:
                raise LangError(error.code, error.message, **error.details, edit_index=index) from error
        return draft, 0
    source = load_json(args.program)
    if args.command == "patch":
        return patch(source, load_json(args.change), load_json(args.contract)), 0
    if args.command == "witness":
        return find_witness(source, load_json(args.left), load_json(args.right),
                            load_json(args.contract), load_json(args.domain), budget=args.budget,
                            strategy=args.strategy, seed=args.seed), 0
    program = Program(source)
    if args.command == "check":
        return {"ok": True, "output": program.output, "types": program.node_types}, 0
    if args.command == "run":
        return {"ok": True, "value": program.run(load_json(args.input))}, 0
    if args.command == "trace":
        trace = program.trace(load_json(args.input), args.path, limit=args.limit)
        return trace, 0 if trace["ok"] else 2
    if args.command == "inspect":
        target = args.path[0] if len(args.path) == 1 else args.path
        return inspect_node(program, target, local=args.local), 0
    if args.command == "slice":
        view = dependency_slice(program, args.path, depth=args.depth, limit=args.limit)
        return (compact_slice(view) if args.compact else view), 0
    report = verify(program, load_json(args.contract))
    return report, 0 if report["ok"] else 1


def main():
    args = arguments()
    try:
        result, status = dispatch(args)
    except LangError as error:
        result = {"ok": False, "error": error.as_dict()}
        status = 2
    except RecursionError:
        result = {"ok": False, "error": {"code": "E_LIMIT", "message": "JSON nesting exceeds the runtime limit."}}
        status = 2
    # ASCII escaping keeps redirected JSON portable across terminal encodings.
    layout = {"separators": (",", ":")} if getattr(args, "compact", False) else {"indent": 2}
    print(json.dumps(result, ensure_ascii=True, allow_nan=False, **layout))
    return status


if __name__ == "__main__":
    sys.exit(main())
