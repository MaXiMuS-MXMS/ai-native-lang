"""Contracts, node inspection, and guarded edits for the graph language."""

from copy import deepcopy
from math import isfinite

from .core import LangError, Program


def _is_json(value):
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_json(v) for k, v in value.items())
    if isinstance(value, list):
        return all(_is_json(item) for item in value)
    if isinstance(value, float):
        return isfinite(value)
    return value is None or isinstance(value, (str, bool, int))


def _require_json(value, code, path, **details):
    try:
        valid = _is_json(value)
    except RecursionError:
        valid = False
    if not valid:
        raise LangError(code, "Expected a finite JSON value.", path=path, **details)


def _json_key(value):
    """Make an order-independent object key while preserving list order and scalar types."""
    if isinstance(value, dict):
        return (dict, frozenset((k, _json_key(v)) for k, v in value.items()))
    if isinstance(value, list):
        return (list, tuple(_json_key(item) for item in value))
    # Python otherwise considers True equal to 1, even inside containers.
    return (type(value), value)


def _contract_cases(contracts):
    if not isinstance(contracts, dict) or set(contracts) != {"version", "cases"}:
        raise LangError("INVALID_CONTRACT", "A suite requires version and cases.", path="")
    if type(contracts["version"]) is not int or contracts["version"] != 1:
        raise LangError("INVALID_CONTRACT", "Expected contract version 1.", path="/version")
    cases = contracts["cases"]
    if not isinstance(cases, list) or not cases:
        raise LangError("INVALID_CONTRACT", "Expected at least one contract case.", path="/cases")
    seen = set()
    for index, case in enumerate(cases):
        path = f"/cases/{index}"
        if not isinstance(case, dict) or set(case) != {"id", "inputs", "expected"}:
            raise LangError(
                "INVALID_CONTRACT", "A case requires id, inputs, and expected.", path=path
            )
        case_id = case["id"]
        if not isinstance(case_id, str) or not case_id:
            raise LangError("INVALID_CONTRACT", "Expected a nonempty case ID.", path=f"{path}/id")
        if case_id in seen:
            raise LangError(
                "DUPLICATE_CASE", "Repeated contract case ID.", path=f"{path}/id", case=case_id
            )
        seen.add(case_id)
        if not isinstance(case["inputs"], dict):
            raise LangError(
                "INVALID_CONTRACT", "Expected an input object.",
                path=f"{path}/inputs", case=case_id,
            )
        for key in ("inputs", "expected"):
            _require_json(case[key], "INVALID_CONTRACT", f"{path}/{key}", case=case_id)
    return cases


def _check_conflicts(program, cases):
    first_by_input = {}
    for index, case in enumerate(cases):
        inputs = case["inputs"]
        first = first_by_input.setdefault(_json_key(inputs), case)
        if first is case or _json_key(first["expected"]) == _json_key(case["expected"]):
            continue
        try:
            program.validate_inputs(inputs)
        except LangError:
            # The normal case diagnostic identifies the invalid input and its type error.
            continue
        raise LangError(
            "CONTRACT_CONFLICT", "The same input has different expected results.",
            path=f"/cases/{index}/expected", inputs=deepcopy(inputs),
            cases=[{"id": item["id"], "expected": deepcopy(item["expected"])}
                   for item in (first, case)],
        )


def verify(program: Program, contracts: dict) -> dict:
    """Run each case and report the observed output for every mismatch."""
    cases = _contract_cases(contracts)
    _check_conflicts(program, cases)
    failures = []
    for case in cases:
        try:
            actual = program.run(case["inputs"])
        except LangError as exc:
            raise LangError(
                "CONTRACT_CASE_ERROR", "Could not evaluate this contract case.",
                case=case["id"], cause=exc.as_dict(),
            ) from exc
        if _json_key(case["expected"]) != _json_key(actual):
            failures.append({
                "case": case["id"],
                "node": program.output,
                "inputs": deepcopy(case["inputs"]),
                "expected": deepcopy(case["expected"]),
                "actual": deepcopy(actual),
            })
    return {
        "ok": not failures,
        "passed": len(cases) - len(failures),
        "total": len(cases),
        "failures": failures,
    }


def _get_node(program, node_id):
    if not isinstance(node_id, str) or node_id not in program.nodes:
        raise LangError("UNKNOWN_NODE", "Unknown node ID.", node=node_id)
    return program.nodes[node_id]


def _node_scope(program, path, *, require_hole=False, invalid_code=None):
    """Resolve literal node IDs through checked map and fold bodies."""
    code = "UNKNOWN_HOLE" if require_hole else "UNKNOWN_NODE"
    if not isinstance(path, list) or not path or any(not isinstance(k, str) or not k for k in path):
        raise LangError(invalid_code or code, "Expected a nonempty array of node IDs.", path="/path")
    scope = program
    for node in path[:-1]:
        if node not in scope.bodies:
            raise LangError(code, "The path does not enter a body.", node_path=list(path),
                            path="/path", node=node)
        scope = scope.bodies[node]
    if path[-1] not in scope.nodes:
        raise LangError(code, "The path names an unknown node.", path="/path", node_path=list(path))
    if require_hole and scope.nodes[path[-1]]["op"] != "hole":
        raise LangError("UNKNOWN_HOLE", "The path does not name an open hole.", path="/path",
                        hole_path=list(path))
    return scope


def _replace_nodes(program, path, nodes, *, prune=()):
    """Splice into just the selected scope, preserving surrounding definitions and order."""
    node, *tail = path
    current = program.source["nodes"]
    if tail:
        owner = program.nodes[node]
        body = _replace_nodes(program.bodies[node], tail, nodes, prune=prune)
        nodes = [{**owner, "params": {**owner["params"], "body": body}}]
    elif prune:
        current = [raw for raw in current if raw["id"] not in prune]
    index = next(i for i, raw in enumerate(current) if raw["id"] == node)
    return {**program.source, "nodes": current[:index] + nodes + current[index + 1:]}


def inspect_node(program: Program, node_id: str | list[str], *, local: bool = False) -> dict:
    """Inspect a root ID or a literal ID path, with types and edges from its own scope.

    With local=True, a map or fold omits the body graph from operation.params.
    The separate body summary gives its input types, inferred output_type and
    absolute output_path. Pass that path to inspect_node to enter the body.
    """
    metadata = {}
    if isinstance(node_id, list):
        program = _node_scope(program, node_id)
        metadata["path"] = node_id.copy()
        node_id = node_id[-1]
    operation = _get_node(program, node_id)
    if local and node_id in program.bodies:
        body = program.bodies[node_id]
        metadata["body"] = {
            "inputs": deepcopy(body.source["inputs"]),
            "output_type": deepcopy(body.node_types[body.output]),
            "output_path": [*metadata.get("path", [node_id]), body.output],
        }
        params = {name: value for name, value in operation["params"].items() if name != "body"}
        operation = {**operation, "params": params}
    ports = {
        port: {"source": source, "type": deepcopy(program.node_types[source])}
        for port, source in operation["args"].items()
    }
    result = {
        **metadata,
        "node": node_id,
        "operation": deepcopy(operation),
        "type": deepcopy(program.node_types[node_id]),
        "ports": ports,
        "dependencies": list(program.deps[node_id]),
        "consumers": [other for other, deps in program.deps.items() if node_id in deps],
    }
    if operation["op"] in ("unique", "filter_eq"):
        fields = ports["rows"]["type"]["list"]["record"]
        result["key_fields"] = sorted(name for name, spec in fields.items() if isinstance(spec, str))
    return result


def patch(source: dict, change: dict, contracts: dict) -> dict:
    """Replace one guarded field at a root ID or a scoped path and verify the whole graph."""
    required = {"section", "field", "before", "after"}
    if not isinstance(change, dict) or set(change) not in (required | {"node"}, required | {"path"}):
        raise LangError(
            "INVALID_PATCH", "Supply section, field, before, after, and exactly one selector (node or path).",
            path="",
        )
    for key in ("node", "field"):
        if key in change and (not isinstance(change[key], str) or not change[key]):
            raise LangError("INVALID_PATCH", "Expected a nonempty name.", path=f"/{key}")
    section = change["section"]
    if section not in ("params", "args"):
        raise LangError("INVALID_PATCH", "Expected params or args.", path="/section")
    for key in ("before", "after"):
        _require_json(change[key], "INVALID_PATCH", f"/{key}")

    base = Program(source)
    scoped = "path" in change
    if scoped:
        path = change["path"]
        scope = _node_scope(base, path, invalid_code="INVALID_PATCH")
    else:
        path = [change["node"]]
        scope = base
    node_id, field = path[-1], change["field"]
    operation = _get_node(scope, node_id)
    fields = operation.get(section)
    target = {"node": node_id, "section": section, "field": field}
    if scoped:
        target["node_path"] = path.copy()
    if not isinstance(fields, dict) or field not in fields:
        raise LangError("INVALID_PATCH", "The target field does not exist.", **target)
    if _json_key(fields[field]) != _json_key(change["before"]):
        raise LangError(
            "PATCH_CONFLICT", "The target differs from the expected prior value.",
            **target, expected=change["before"], actual=fields[field],
        )
    replacement = {**operation, section: {**fields, field: change["after"]}}
    try:
        candidate = Program(_replace_nodes(base, path, [replacement]))
        report = verify(candidate, contracts)
        if not report["ok"]:
            raise LangError("CONTRACT_FAILED", "The edited program failed its contract.", report=report)
    except LangError as error:
        if scoped:
            # A change can invalidate a different node, whose diagnostic keeps its own location.
            error.details["edit_path"] = path.copy()
        raise
    return candidate.source
