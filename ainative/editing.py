"""Contracts, graph inspection, and guarded edits for the graph language."""

from collections import deque
from copy import deepcopy
from math import isfinite

from .core import LangError, Program, _V2_SIGNATURES


DEFAULT_SLICE_DEPTH = 2
MAX_SLICE_DEPTH = 16
DEFAULT_SLICE_LIMIT = 12
MAX_SLICE_LIMIT = 64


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


def _body_summary(body, owner_path):
    return {
        "inputs": deepcopy(body.source["inputs"]),
        "output_type": deepcopy(body.node_types[body.output]),
        "output_path": [*owner_path, body.output],
    }


def _local_params(operation):
    return {name: value for name, value in operation.get("params", {}).items() if name != "body"}


def _typed_ports(scope, edges):
    return {port: {"source": source, "type": deepcopy(scope.node_types[source])}
            for port, source in edges}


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
        metadata["body"] = _body_summary(program.bodies[node_id], metadata.get("path", [node_id]))
        operation = {**operation, "params": _local_params(operation)}
    ports = _typed_ports(program, operation["args"].items())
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


def dependency_slice(program: Program, path: str | list[str], *,
                     depth: int = DEFAULT_SLICE_DEPTH, limit: int = DEFAULT_SLICE_LIMIT) -> dict:
    """Return a bounded breadth-first view of a node's dependencies in its lexical scope.

    The target has distance zero. Local node IDs, port sources and frontier IDs
    share the returned scope prefix. Body output paths are absolute.
    """
    if type(depth) is not int or not 0 <= depth <= MAX_SLICE_DEPTH:
        raise LangError("INVALID_SLICE", "Slice depth must be an integer in range.",
                        path="/depth", minimum=0, maximum=MAX_SLICE_DEPTH)
    if type(limit) is not int or not 1 <= limit <= MAX_SLICE_LIMIT:
        raise LangError("INVALID_SLICE", "Slice node limit must be an integer in range.",
                        path="/limit", minimum=1, maximum=MAX_SLICE_LIMIT)
    if isinstance(path, str):
        path = [path]
    scope = _node_scope(program, path, invalid_code="INVALID_SLICE")
    prefix, target = path[:-1], path[-1]
    pending = deque([(target, 0)])
    discovered = {target}
    nodes = []
    while pending and len(nodes) < limit and pending[0][1] <= depth:
        node_id, distance = pending.popleft()
        operation = scope.nodes[node_id]
        dependencies = scope.deps[node_id]
        port_names, _ = _V2_SIGNATURES[operation["op"]]
        row = {
            "id": node_id, "op": operation["op"], "type": deepcopy(scope.node_types[node_id]),
            "params": deepcopy(_local_params(operation)),
            "ports": _typed_ports(scope, zip(port_names, dependencies)),
        }
        if node_id in scope.bodies:
            row["body"] = _body_summary(scope.bodies[node_id], [*prefix, node_id])
        nodes.append(row)
        for source in dependencies:
            if source not in discovered:
                discovered.add(source)
                pending.append((source, distance + 1))
    frontier = [{"id": node, "reason": "depth" if distance > depth else "limit"}
                for node, distance in pending]
    return {"scope": prefix, "nodes": nodes, "frontier": frontier}


def _validate_edit(change):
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


def _stage_edit(base, change, index, writes, edited_bodies):
    """Resolve this field against the base and record its write by literal ID path."""
    scoped = "path" in change
    if scoped:
        path = change["path"]
        scope = _node_scope(base, path, invalid_code="INVALID_PATCH")
    else:
        path = [change["node"]]
        scope = base
    node_id, section, field = path[-1], change["section"], change["field"]
    operation = _get_node(scope, node_id)
    fields = operation.get(section)
    target = {"node": node_id, "section": section, "field": field}
    if scoped:
        target["node_path"] = path.copy()
    if not isinstance(fields, dict) or field not in fields:
        raise LangError("INVALID_PATCH", "The target field does not exist.", **target)

    def overlap(previous):
        return LangError("PATCH_OVERLAP", "Two edits write to overlapping fields.",
                         conflicting_index=previous, **target)

    path = tuple(path)
    body_field = ("params", "body")
    for length in range(1, len(path)):
        owner = path[:length]
        prior = writes.get(owner, {}).get(body_field)
        if prior is not None:
            raise overlap(prior[0])
        # A later replacement of this body must also detect an earlier descendant.
        edited_bodies.setdefault(owner, index)
    node_writes = writes.setdefault(path, {})
    key = (section, field)
    if key in node_writes:
        raise overlap(node_writes[key][0])
    if key == body_field and path in edited_bodies:
        raise overlap(edited_bodies[path])
    if _json_key(fields[field]) != _json_key(change["before"]):
        raise LangError(
            "PATCH_CONFLICT", "The target differs from the expected prior value.",
            **target, expected=deepcopy(change["before"]), actual=fields[field],
        )
    node_writes[key] = (index, change["after"])


def _apply_edits(scope, prefix, writes, edited_bodies):
    """Copy changed occurrences separately, even when the caller shared a node or body."""
    nodes = scope.source["nodes"].copy()
    for index, original in enumerate(nodes):
        node_id = original["id"]
        path = (*prefix, node_id)
        if path not in writes and path not in edited_bodies:
            continue
        updated = dict(original)
        for (section, field), (_, after) in writes.get(path, {}).items():
            updated[section] = {**updated[section], field: after}
        if path in edited_bodies:
            body = _apply_edits(scope.bodies[node_id], path, writes, edited_bodies)
            updated["params"] = {**updated["params"], "body": body}
        nodes[index] = updated
    return {**scope.source, "nodes": nodes}


def _patch_program(source):
    try:
        return Program(source)
    except LangError as error:
        # A rejected graph never reaches Program's detached snapshot. Type errors
        # can still refer to objects in the caller's source or replacement body.
        error.details = deepcopy(error.details)
        raise


def patch(source: dict, change: dict, contracts: dict) -> dict:
    """Apply one guarded edit or a version-1 group, then check the complete candidate."""
    grouped = isinstance(change, dict) and set(change) == {"version", "edits"}
    if grouped:
        if type(change["version"]) is not int or change["version"] != 1:
            raise LangError("INVALID_PATCH", "Expected patch version 1.", path="/version")
        edits = change["edits"]
        if not isinstance(edits, list) or not edits:
            raise LangError("INVALID_PATCH", "Expected a nonempty array of edits.", path="/edits")
    else:
        # Single-edit requests have always reported syntax errors before source errors.
        _validate_edit(change)
        edits = [change]

    base = _patch_program(source)
    writes = {}
    edited_bodies = {}
    for index, edit in enumerate(edits):
        try:
            if grouped:
                _validate_edit(edit)
            _stage_edit(base, edit, index, writes, edited_bodies)
        except LangError as error:
            if grouped:
                error.details["edit_index"] = index
            raise

    try:
        candidate = _patch_program(_apply_edits(base, (), writes, edited_bodies))
        report = verify(candidate, contracts)
        if not report["ok"]:
            raise LangError("CONTRACT_FAILED", "The edited program failed its contract.", report=report)
    except LangError as error:
        if not grouped and "path" in change:
            # A change can invalidate a different node, whose diagnostic keeps its own location.
            error.details["edit_path"] = change["path"].copy()
        raise
    return candidate.source
