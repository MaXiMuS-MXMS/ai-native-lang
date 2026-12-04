"""Lossless named-port encoding for dependency slices in a single lexical scope."""

from copy import deepcopy

from .core import LangError, _V2_SIGNATURES, _at, _check_spec, _fields, _name
from .editing import _require_json


FORMAT = "named-slice-v1"


def compact_slice(view: dict) -> dict:
    """Encode the expanded view returned by dependency_slice as named-slice-v1."""
    nodes = []
    boundary_types = {}
    boundary_ids = {entry["id"] for entry in view["frontier"]}
    for row in view["nodes"]:
        args = {}
        for port, edge in row["ports"].items():
            source = edge["source"]
            args[port] = source
            if source in boundary_ids:
                boundary_types[source] = edge["type"]
        node = {"id": row["id"], "op": row["op"], "type": deepcopy(row["type"]), "args": args}
        if row["params"]:
            node["params"] = deepcopy(row["params"])
        if "body" in row:
            node["body"] = deepcopy(row["body"])
        nodes.append(node)
    frontier = [{**entry, "type": deepcopy(boundary_types[entry["id"]])} for entry in view["frontier"]]
    return {"format": FORMAT, "scope": view["scope"].copy(), "nodes": nodes, "frontier": frontier}


def _array(value, path):
    if not isinstance(value, list):
        raise LangError("INVALID_SLICE", "Expected an array.", path=path)


def _add_type(types, row, path):
    name = row["id"]
    _name(name, path + "/id")
    if name in types:
        raise LangError("INVALID_SLICE", "Duplicate ID in slice.", path=path + "/id", node=name)
    _check_spec(row["type"], path + "/type")
    types[name] = row["type"]


def _check_body(body, scope, node, path):
    _fields(body, ("inputs", "output_type", "output_path"), path)
    names = ("item", "acc") if node["op"] == "fold" else ("item",)
    _fields(body["inputs"], names, path + "/inputs")
    for name in names:
        _check_spec(body["inputs"][name], _at(path + "/inputs", name))
    _check_spec(body["output_type"], path + "/output_type")
    output = body["output_path"]
    if not isinstance(output, list) or output[:-1] != [*scope, node["id"]]:
        raise LangError("INVALID_SLICE", "Expected the output path inside this node's body.", path=path + "/output_path")
    _name(output[-1], _at(path + "/output_path", len(output) - 1))


def expand_slice(compact: dict) -> dict:
    """Restore typed ports and empty params. Format and reference errors raise LangError."""
    _fields(compact, ("format", "scope", "nodes", "frontier"), "")
    if compact["format"] != FORMAT:
        raise LangError("INVALID_SLICE", f"Expected slice format {FORMAT}.", path="/format")
    for field in ("scope", "nodes", "frontier"):
        _array(compact[field], "/" + field)
    scope = compact["scope"]
    for index, name in enumerate(scope):
        _name(name, _at("/scope", index))
    if not compact["nodes"]:
        raise LangError("INVALID_SLICE", "Expected a target node.", path="/nodes")

    # A source may be declared later in the breadth-first list or only at its boundary.
    types = {}
    for index, row in enumerate(compact["nodes"]):
        path = _at("/nodes", index)
        _fields(row, ("id", "op", "type", "args"), path, optional=("params", "body"))
        _add_type(types, row, path)
    frontier = []
    for index, entry in enumerate(compact["frontier"]):
        path = _at("/frontier", index)
        _fields(entry, ("id", "reason", "type"), path)
        _add_type(types, entry, path)
        if entry["reason"] not in ("depth", "limit"):
            raise LangError("INVALID_SLICE", "Expected frontier reason depth or limit.", path=path + "/reason")
        frontier.append({"id": entry["id"], "reason": entry["reason"]})

    nodes = []
    reachable = {compact["nodes"][0]["id"]}
    for index, row in enumerate(compact["nodes"]):
        path = _at("/nodes", index)
        if row["id"] not in reachable:
            raise LangError("INVALID_SLICE", "Expected an upstream node of the target.", path=path + "/id")
        op = row["op"]
        if not isinstance(op, str) or op not in _V2_SIGNATURES:
            raise LangError("INVALID_SLICE", "Unknown operation in slice.", path=path + "/op")
        port_names, param_names = _V2_SIGNATURES[op]
        _fields(row["args"], port_names, path + "/args")
        params = row.get("params", {})
        _fields(params, set(param_names) - {"body"}, path + "/params")
        _require_json(params, "INVALID_SLICE", path + "/params")
        ports = {}
        for port in port_names:
            source = row["args"][port]
            source_path = _at(path + "/args", port)
            _name(source, source_path)
            if source not in types:
                raise LangError("INVALID_SLICE", "Unknown source ID in slice.", path=source_path, reference=source)
            reachable.add(source)
            ports[port] = {"source": source, "type": deepcopy(types[source])}
        node = {"id": row["id"], "op": op, "type": deepcopy(row["type"]), "params": deepcopy(params), "ports": ports}
        if ("body" in row) != ("body" in param_names):
            raise LangError("INVALID_SLICE", "Only map and fold require a body summary.", path=path + "/body")
        if "body" in row:
            _check_body(row["body"], scope, row, path + "/body")
            node["body"] = deepcopy(row["body"])
        nodes.append(node)
    for index, entry in enumerate(frontier):
        if entry["id"] not in reachable:
            raise LangError("INVALID_SLICE", "Frontier ID has no incoming port.", path=f"/frontier/{index}/id")
    return {"scope": scope.copy(), "nodes": nodes, "frontier": frontier}
