"""Incremental, contract-checked construction of version 2 graph programs."""

from copy import deepcopy

from .core import LangError, Program, _check_spec, _check_value, _fields
from .editing import _check_conflicts, _contract_cases, inspect_node, verify


def _validate_contract(program, contract):
    """Check all examples against the signature, including while holes remain."""
    cases = _contract_cases(contract)
    _check_conflicts(program, cases)
    output_type = program.node_types[program.output]
    for index, case in enumerate(cases):
        field = "inputs"
        try:
            program.validate_inputs(case[field])
            field = "expected"
            _check_value(case[field], output_type, "")
        except LangError as error:
            raise LangError(
                "CONTRACT_CASE_ERROR", "A contract value does not match the program signature.",
                case=case["id"], path=f"/cases/{index}/{field}" + error.details["path"],
                cause=error.as_dict(),
            ) from error


def _passing(program, contract):
    report = verify(program, contract)
    if not report["ok"]:
        raise LangError("CONTRACT_FAILED", "The completed program failed its contract.", report=report)


def _envelope(program, signature, contract, revision):
    return {
        "draft_version": 1, "revision": revision,
        "signature": deepcopy(signature), "program": program.source, "contract": deepcopy(contract),
    }


def _signature(signature, path):
    _fields(signature, ("inputs", "output", "goal"), path, code="INVALID_SIGNATURE")
    if not isinstance(signature["goal"], str) or not signature["goal"]:
        raise LangError("INVALID_SIGNATURE", "Expected a nonempty goal.", path=path + "/goal")
    _check_spec(signature["output"], path + "/output")


def start(signature: dict, contract: dict) -> dict:
    """Create revision zero with one typed output hole and a checked example suite."""
    _signature(signature, "")
    program = Program({
        "version": 2, "inputs": signature["inputs"], "output": "result",
        "nodes": [{
            "id": "result", "op": "hole", "args": {},
            "params": {"type": signature["output"], "goal": signature["goal"]},
        }],
    }, allow_holes=True)
    _validate_contract(program, contract)
    return _envelope(program, signature, contract, 0)


def _read(draft):
    _fields(draft, ("draft_version", "revision", "signature", "program", "contract"), "",
            code="INVALID_DRAFT")
    if type(draft["draft_version"]) is not int or draft["draft_version"] != 1:
        raise LangError("INVALID_DRAFT", "Expected draft version 1.", path="/draft_version")
    if type(draft["revision"]) is not int or draft["revision"] < 0:
        raise LangError("INVALID_DRAFT", "Expected a nonnegative integer revision.", path="/revision")
    graph = draft["program"]
    if not isinstance(graph, dict) or graph.get("version") != 2:
        raise LangError("INVALID_DRAFT", "Expected a version 2 graph.", path="/program")
    program = Program(graph, allow_holes=True)
    signature = draft["signature"]
    _signature(signature, "/signature")
    if signature["inputs"] != program.source["inputs"]:
        raise LangError("INVALID_DRAFT", "The graph inputs differ from its signature.",
                        path="/signature/inputs")
    if signature["output"] != program.node_types[program.output]:
        raise LangError("INVALID_DRAFT", "The graph output differs from its signature.",
                        path="/signature/output")
    _validate_contract(program, draft["contract"])
    return program


def status(draft: dict) -> dict:
    """List the typed obligations and the contract cases attached to this revision."""
    program = _read(draft)
    holes = program.holes
    if not holes:
        _passing(program, draft["contract"])
    return {
        "revision": draft["revision"], "complete": not holes,
        "holes": holes, "global_goal": draft["signature"]["goal"], "inputs": program.source["inputs"],
        "output_type": program.node_types[program.output],
        "contract_cases": [case["id"] for case in draft["contract"]["cases"]],
    }


def _node_scope(program, path, *, require_hole=False):
    code = "UNKNOWN_HOLE" if require_hole else "UNKNOWN_NODE"
    if not isinstance(path, list) or not path or any(not isinstance(k, str) or not k for k in path):
        raise LangError(code, "Expected a nonempty array of node IDs.", path="/path")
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


def _reachable(edges, roots):
    seen = set()
    pending = list(roots)
    while pending:
        node = pending.pop()
        if node not in seen:
            seen.add(node)
            pending.extend(edges[node])
    return seen


def context(draft: dict, path: list[str]) -> dict:
    """Describe a hole and the local values a fragment can reference without a cycle."""
    program = _read(draft)
    scope = _node_scope(program, path, require_hole=True)
    root = path[-1]
    consumers = {name: set() for name in scope.nodes}
    for name, refs in scope.deps.items():
        for ref in refs:
            consumers[ref].add(name)
    blocked = _reachable(consumers, [root])
    return {
        "revision": draft["revision"], "path": list(path),
        "type": scope.node_types[root], "goal": scope.nodes[root]["params"]["goal"],
        "global_goal": draft["signature"]["goal"], "blocked_nodes": sorted(blocked),
        "inputs": scope.source["inputs"], "consumers": sorted(consumers[root]),
        "available_nodes": {name: scope.node_types[name] for name in sorted(scope.nodes.keys() - blocked)},
    }


def describe(draft: dict, path: list[str]) -> dict:
    """Inspect one node by its stable path, including nodes inside nested bodies."""
    scope = _node_scope(_read(draft), path)
    return {"revision": draft["revision"], "path": list(path), **inspect_node(scope, path[-1])}


def _fragment_ids(scope, root, nodes):
    if not isinstance(nodes, list) or not nodes:
        raise LangError("INVALID_FILL", "Expected a nonempty array of fragment nodes.", path="/nodes")
    ids = set()
    for index, node in enumerate(nodes):
        name = node.get("id") if isinstance(node, dict) else None
        path = f"/nodes/{index}/id"
        if not isinstance(name, str) or not name:
            raise LangError("INVALID_FILL", "Expected a nonempty node ID.", path=path)
        if name in ids:
            raise LangError("INVALID_FILL", "A fragment node ID occurs more than once.", path=path,
                            node=name)
        if name != root and name in scope.nodes:
            raise LangError("INVALID_FILL", "A helper ID is already in use in this scope.",
                            path=path, node=name)
        if name == root and node.get("op") == "hole":
            raise LangError("INVALID_FILL", "The replacement root must implement an operation.",
                            path=f"/nodes/{index}/op", node=name)
        ids.add(name)
    if root not in ids:
        raise LangError("INVALID_FILL", "The fragment must define the selected hole's ID.",
                        path="/nodes", node=root)
    return ids


def _replace(program, path, nodes, *, prune=()):
    """Splice into just the selected scope, preserving surrounding definitions and order."""
    node, *tail = path
    current = program.source["nodes"]
    if tail:
        owner = program.nodes[node]
        body = _replace(program.bodies[node], tail, nodes, prune=prune)
        nodes = [{**owner, "params": {**owner["params"], "body": body}}]
    elif prune:
        current = [raw for raw in current if raw["id"] not in prune]
    index = next(i for i, raw in enumerate(current) if raw["id"] == node)
    return {**program.source, "nodes": current[:index] + nodes + current[index + 1:]}


def _check_reachability(scope, root, ids, scope_path):
    unused = sorted(ids - _reachable(scope.deps, [root]))
    if unused:
        raise LangError("INVALID_FILL", "Some fragment nodes do not contribute to its result.",
                        path="/nodes", scope=scope_path, nodes=unused)
    for node in sorted(ids & scope.bodies.keys()):
        body = scope.bodies[node]
        body_ids = body.nodes.keys()
        if any(raw["op"] == "hole" for raw in body.nodes.values()):
            # Readers of lexical inputs may be staged for a later fill in this scope.
            body_ids = {name for name, raw in body.nodes.items() if raw["op"] != "input"}
        _check_reachability(body, body.output, body_ids, scope_path + [node])


def _edit_base(draft, edit, payload_key, code):
    _fields(edit, ("base_revision", "path", payload_key), "", code=code)
    revision = edit["base_revision"]
    if type(revision) is not int or revision < 0:
        raise LangError(code, "Expected a nonnegative base revision.", path="/base_revision")
    before = _read(draft)
    if revision != draft["revision"]:
        raise LangError("REVISION_CONFLICT", "The edit was prepared for a different revision.",
                        path="/base_revision", expected=revision, actual=draft["revision"])
    return before


def fill(draft: dict, edit: dict) -> dict:
    """Replace one hole atomically, accepting the final fragment only if all cases pass."""
    before = _edit_base(draft, edit, "nodes", "INVALID_FILL")
    path = edit["path"]
    scope = _node_scope(before, path, require_hole=True)
    root = path[-1]
    ids = _fragment_ids(scope, root, edit["nodes"])
    candidate = Program(_replace(before, path, edit["nodes"]), allow_holes=True)
    updated = candidate
    for parent in path[:-1]:
        updated = updated.bodies[parent]
    expected, actual = scope.node_types[root], updated.node_types[root]
    if expected != actual:
        raise LangError("FILL_TYPE_MISMATCH", "The fragment changed the type of the hole.",
                        path="/nodes", hole_path=list(path), expected=expected, actual=actual)
    _check_reachability(updated, root, ids, path[:-1])
    if not candidate.holes:
        _passing(candidate, draft["contract"])
    return _envelope(candidate, draft["signature"], draft["contract"], draft["revision"] + 1)


def reopen(draft: dict, request: dict) -> dict:
    """Replace a concrete node with a hole of the same ID and type in a new revision.

    Prune its former dependencies in that lexical scope that were used only by
    this node. Keep the scope output, unrelated nodes, and everything they still
    depend on after the replacement. Reopening a map or fold also drops its body.
    """
    before = _edit_base(draft, request, "goal", "INVALID_REOPEN")
    goal = request["goal"]
    if not isinstance(goal, str) or not goal:
        raise LangError("INVALID_REOPEN", "Expected a nonempty goal.", path="/goal")
    path = request["path"]
    scope = _node_scope(before, path)
    node = path[-1]
    if scope.nodes[node]["op"] == "hole":
        raise LangError("INVALID_REOPEN", "The selected node is already a hole.",
                        path="/path", node_path=list(path))

    old_deps = _reachable(scope.deps, scope.deps[node])
    # Cut the site's outgoing references before tracing what the other nodes need.
    new_deps = {**scope.deps, node: ()}
    keep_roots = (scope.nodes.keys() - old_deps) | {scope.output}
    prune = old_deps - _reachable(new_deps, keep_roots)
    hole = {"id": node, "op": "hole", "args": {},
            "params": {"type": scope.node_types[node], "goal": goal}}
    candidate = Program(_replace(before, path, [hole], prune=prune), allow_holes=True)
    return _envelope(candidate, draft["signature"], draft["contract"], draft["revision"] + 1)


def finish(draft: dict) -> dict:
    """Return the standalone program after checking that every hole and contract is satisfied."""
    program = _read(draft)
    holes = program.holes
    if holes:
        raise LangError("INCOMPLETE_DRAFT", "The draft still contains open holes.", holes=holes)
    _passing(program, draft["contract"])
    return program.source
