"""Type checker and deterministic interpreter for the versioned JSON graph language."""

from __future__ import annotations

import operator
from copy import deepcopy
from itertools import count, islice
from typing import Any, Iterable, Iterator


TypeSpec = str | dict[str, Any]
MAX_INT_BITS = 4096
MAX_TYPE_DEPTH = 64
MAX_BODY_DEPTH = 16
MAX_NODE_EVALUATIONS = 100_000
MAX_TRACE_SAMPLES = 16
_TRACE_ITEMS = 3
_TRACE_DEPTH = 2
_TRACE_TEXT = 80
_TRACE_INT_BITS = 256

# Ports have a canonical order even when JSON object members are reordered.
_SIGNATURES = {
    "input": ((), ("name",)),
    "const": ((), ("value",)),
    "add": (("left", "right"), ()),
    "sub": (("left", "right"), ()),
    "mul": (("left", "right"), ()),
    "lt": (("left", "right"), ()),
    "eq": (("left", "right"), ()),
    "choose": (("condition", "then", "else"), ()),
    "filter_eq": (("rows", "value"), ("field",)),
    "unique": (("rows",), ("keys",)),
    "count": (("rows",), ()),
}
_V2_SIGNATURES = {
    **_SIGNATURES,
    "hole": ((), ("type", "goal")),
    "get": (("record",), ("field",)),
    "map": (("items",), ("body",)),
    "fold": (("items", "initial"), ("body",)),
}
_BINARY = {
    "add": operator.add,
    "sub": operator.sub,
    "mul": operator.mul,
    "lt": operator.lt,
    "eq": operator.eq,
}
_SCALARS = {int: "int", bool: "bool", str: "str"}


class LangError(ValueError):
    """A language diagnostic whose fields can be serialized directly to JSON."""

    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.details}


def _at(path: str, key: str | int) -> str:
    """Append one token to a JSON Pointer."""
    return path + "/" + str(key).replace("~", "~0").replace("/", "~1")


def _error(code: str, message: str, path: str, node: str | None = None,
           **details: Any) -> LangError:
    if node is not None:
        details["node"] = node
    return LangError(code, message, path=path, **details)


def _kind(value: Any) -> str:
    kinds = {dict: "record", list: "list", type(None): "null", float: "float"}
    return _SCALARS.get(type(value)) or kinds.get(type(value), type(value).__name__)


def _object(value: Any, path: str, code: str, node: str | None = None) -> None:
    if not isinstance(value, dict):
        raise _error(code, "Expected an object.", path, node, actual=_kind(value))
    if any(not isinstance(key, str) for key in value):
        raise _error(code, "Object keys must be strings.", path, node)


def _fields(value: Any, required: Iterable[str], path: str, *, optional: Iterable[str] = (),
            code: str = "E_SCHEMA", node: str | None = None) -> None:
    _object(value, path, code, node)
    required_keys = set(required)
    missing = sorted(required_keys.difference(value))
    extra = sorted(set(value).difference(required_keys, optional))
    if missing or extra:
        raise _error(code, "Object fields do not match the schema.", path, node,
                     missing=missing, extra=extra)


def _name(value: Any, path: str, node: str | None = None) -> None:
    if not isinstance(value, str) or not value:
        raise _error("E_SCHEMA", "Expected a nonempty name.", path, node)


def _check_integer(value: int, path: str, node: str | None = None) -> None:
    bits = value.bit_length()
    if bits > MAX_INT_BITS:
        raise _error("E_LIMIT", "Integer magnitude exceeds the supported bit length.",
                     path, node, resource="integer_bits", limit=MAX_INT_BITS, actual=bits)


def _check_spec(spec: Any, path: str, depth: int = 0, node: str | None = None) -> None:
    if isinstance(spec, str) and spec in _SCALARS.values():
        return
    if isinstance(spec, dict) and len(spec) == 1 and ("list" in spec or "record" in spec):
        if depth >= MAX_TYPE_DEPTH:
            raise _error("E_LIMIT", "Declared type exceeds the supported nesting depth.",
                         path, node, resource="type_depth", limit=MAX_TYPE_DEPTH, actual=depth + 1)
        if "list" in spec:
            _check_spec(spec["list"], _at(path, "list"), depth + 1, node)
            return
        fields = spec["record"]
        field_path = _at(path, "record")
        _object(fields, field_path, "E_TYPE", node)
        for name, field_spec in fields.items():
            path = _at(field_path, name)
            _name(name, path, node)
            _check_spec(field_spec, path, depth + 1, node)
        return
    raise _error("E_TYPE", "Invalid type declaration.", path, node)


def _type_depth(spec: TypeSpec) -> int:
    if isinstance(spec, str):
        return 0
    if "list" in spec:
        return 1 + _type_depth(spec["list"])
    return 1 + max((_type_depth(field) for field in spec["record"].values()), default=0)


def _list_item(spec: TypeSpec, path: str, node: str) -> TypeSpec:
    if not isinstance(spec, dict) or "list" not in spec:
        raise _error("E_TYPE", "Expected a list operand.", path, node, actual=spec)
    return spec["list"]


def _field_type(fields: dict[str, TypeSpec], name: Any, path: str, node: str) -> TypeSpec:
    _name(name, path, node)
    if name not in fields:
        raise _error("E_TYPE", "Unknown record field.", path, node, field=name)
    return fields[name]


def _check_value(value: Any, spec: TypeSpec, path: str) -> None:
    if isinstance(spec, str):
        if _SCALARS.get(type(value)) == spec:
            if spec == "int":
                _check_integer(value, path)
            return
    elif "list" in spec:
        if isinstance(value, list):
            for index, item in enumerate(value):
                _check_value(item, spec["list"], _at(path, index))
            return
    else:
        fields = spec["record"]
        _fields(value, fields, path, code="E_INPUT")
        for field, field_spec in fields.items():
            _check_value(value[field], field_spec, _at(path, field))
        return
    raise _error("E_INPUT", "Value does not match the declared type.", path,
                 expected=spec, actual=_kind(value))


def _trace_summary(value: Any, depth: int = 0) -> Any:
    """Preview data with bounded work per value, counting children without traversing them."""
    if isinstance(value, str) and len(value) > _TRACE_TEXT:
        return {"kind": "str", "length": len(value), "prefix": value[:_TRACE_TEXT]}
    if type(value) is int and value.bit_length() > _TRACE_INT_BITS:
        return {"kind": "int", "bits": value.bit_length(), "sign": 1 if value > 0 else -1}
    if isinstance(value, list):
        summary = {"kind": "list", "length": len(value)}
        if depth < _TRACE_DEPTH:
            summary["items"] = [_trace_summary(item, depth + 1) for item in islice(value, _TRACE_ITEMS)]
        return summary
    if isinstance(value, dict):
        summary = {"kind": "record", "length": len(value)}
        if depth < _TRACE_DEPTH:
            summary["fields"] = [
                {"name": _trace_summary(name), "value": _trace_summary(item, depth + 1)}
                for name, item in islice(value.items(), _TRACE_ITEMS)
            ]
        return summary
    return value


def _trace_error(error: LangError) -> dict[str, Any]:
    """Keep diagnostic identifiers readable and bound any attached schema or field lists."""
    diagnostic = error.as_dict()
    for name, value in error.details.items():
        if isinstance(value, (list, dict)):
            diagnostic[name] = _trace_summary(value)
        elif isinstance(value, str) and len(value) > 1024:
            diagnostic[name] = value[:1024]
            diagnostic[name + "_length"] = len(value)
    return diagnostic


class _Trace:
    def __init__(self, root: _CheckedGraph, path: list[str], limit: int):
        if type(limit) is not int or not 1 <= limit <= MAX_TRACE_SAMPLES:
            raise _error("INVALID_TRACE", "Trace sample limit must be an integer in range.",
                         "/limit", minimum=1, maximum=MAX_TRACE_SAMPLES)
        if not isinstance(path, list) or not 1 <= len(path) <= MAX_BODY_DEPTH + 1:
            raise _error("INVALID_TRACE", "Expected a nonempty array of scoped node IDs.", "/path")
        self.levels: dict[_CheckedGraph, int] = {}
        self.scope = root
        for index, name in enumerate(path):
            pointer = _at("/path", index)
            if not isinstance(name, str) or not name:
                raise _error("INVALID_TRACE", "Expected a nonempty node ID.", pointer)
            if name not in self.scope.nodes:
                raise _error("UNKNOWN_NODE", "Unknown node in the selected scope.", pointer)
            if index < len(path) - 1:
                if name not in self.scope.bodies:
                    raise _error("UNKNOWN_NODE", "This node has no body scope.", pointer)
                self.scope = self.scope.bodies[name]
                self.levels[self.scope] = index
        self.node = path[-1]
        self.iterations = [0] * len(self.levels)
        self.limit = limit
        self.observed_count = 0
        self.samples: list[dict[str, Any]] = []
        self.pending_args: dict[str, Any] | None = None

    def indexed_items(self, items: list[Any], level: int) -> Iterator[Any]:
        for index, item in enumerate(items):
            self.iterations[level] = index
            yield item

    def sample(self, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "occurrence": self.observed_count + 1, "iterations": self.iterations.copy(),
            "args": {port: _trace_summary(value) for port, value in args.items()},
        }

    def observe(self, args: dict[str, Any], result: Any) -> None:
        if len(self.samples) < self.limit:
            self.samples.append({**self.sample(args), "result": _trace_summary(result)})
        self.observed_count += 1
        self.pending_args = None


class _CheckedGraph:
    """One lexical scope, including the checked bodies of its collection operators."""

    def __init__(self, source: dict[str, Any], graph_path: str, depth: int,
                 expected_inputs: dict[str, TypeSpec] | None = None):
        _fields(source, ("version", "inputs", "nodes", "output"), graph_path)
        self.source = source
        version = source["version"]
        allowed_versions = (2,) if depth else (1, 2)
        if type(version) is not int or version not in allowed_versions:
            message = "Expected body graph version 2." if depth else "Expected graph version 1 or 2."
            raise _error("E_SCHEMA", message, _at(graph_path, "version"))
        signatures = _SIGNATURES if version == 1 else _V2_SIGNATURES

        inputs = self.source["inputs"]
        inputs_path = _at(graph_path, "inputs")
        _object(inputs, inputs_path, "E_SCHEMA")
        for name, spec in inputs.items():
            path = _at(inputs_path, name)
            _name(name, path)
            _check_spec(spec, path)
        if expected_inputs is not None:
            if inputs.keys() != expected_inputs.keys():
                raise _error("E_TYPE", "Body inputs must match the bindings of the operator.",
                             inputs_path, expected=expected_inputs, actual=inputs)
            for name, expected in expected_inputs.items():
                if inputs[name] != expected:
                    raise _error("E_TYPE", "Body input type mismatch.", _at(inputs_path, name),
                                 expected=expected, actual=inputs[name])

        nodes_path = _at(graph_path, "nodes")
        if not isinstance(self.source["nodes"], list):
            raise _error("E_SCHEMA", "Expected an array of nodes.", nodes_path)
        self.nodes: dict[str, dict[str, Any]] = {}
        self.deps: dict[str, list[str]] = {}
        self._paths: dict[str, str] = {}
        for index, raw in enumerate(self.source["nodes"]):
            path = _at(nodes_path, index)
            _fields(raw, ("id", "op", "args"), path, optional=("params",))
            node, op = raw["id"], raw["op"]
            _name(node, _at(path, "id"))
            if node in self.nodes:
                raise _error("E_SCHEMA", "Duplicate node ID.", _at(path, "id"), node)
            if not isinstance(op, str) or op not in signatures:
                details = {"op": op} if isinstance(op, str) else {"actual": _kind(op)}
                raise _error("E_OP", "Unknown operation.", _at(path, "op"), node, **details)
            ports, params = signatures[op]
            _fields(raw["args"], ports, _at(path, "args"), node=node)
            _fields(raw.get("params", {}), params, _at(path, "params"), node=node)
            for port in ports:
                _name(raw["args"][port], _at(_at(path, "args"), port), node)
            self.nodes[node] = raw
            self.deps[node] = [raw["args"][port] for port in ports]
            self._paths[node] = path

        self.output = self.source["output"]
        output_path = _at(graph_path, "output")
        _name(self.output, output_path)
        if self.output not in self.nodes:
            raise _error("E_REF", "Unknown output node.", output_path, reference=self.output)
        for node, raw in self.nodes.items():
            for port, ref in raw["args"].items():
                if ref not in self.nodes:
                    path = _at(_at(self._paths[node], "args"), port)
                    raise _error("E_REF", "Unknown node reference.", path, node, reference=ref)

        self._order = self._topological_order()
        self.node_types: dict[str, TypeSpec] = {}
        self.bodies: dict[str, _CheckedGraph] = {}
        self._holes: list[dict[str, Any]] = []
        for node in self._order:
            self.node_types[node] = self._infer(node, depth)
        self._holes.sort(key=lambda hole: hole["path"])

    @property
    def holes(self) -> list[dict[str, Any]]:
        """Return open goals in stable ID-path order, relative to this graph."""
        return deepcopy(self._holes)

    def _topological_order(self) -> list[str]:
        """Iterative DFS also yields the exact cycle in an invalid graph."""
        order: list[str] = []
        complete: set[str] = set()
        for root in self.nodes:
            if root in complete:
                continue
            trail = [root]
            positions = {root: 0}
            children = [iter(self.deps[root])]
            while trail:
                dep = next(children[-1], None)
                if dep is None:
                    node = trail.pop()
                    children.pop()
                    del positions[node]
                    complete.add(node)
                    order.append(node)
                elif dep in positions:
                    cycle = trail[positions[dep]:] + [dep]
                    node = trail[-1]
                    raise _error("E_CYCLE", "Cycle in node dependencies.",
                                 _at(self._paths[node], "args"), node, cycle=cycle)
                elif dep not in complete:
                    positions[dep] = len(trail)
                    trail.append(dep)
                    children.append(iter(self.deps[dep]))
        return order

    def _infer_body(self, node: str, types: dict[str, TypeSpec], depth: int) -> TypeSpec:
        raw = self.nodes[node]
        path = self._paths[node]
        item = _list_item(types["items"], _at(_at(path, "args"), "items"), node)
        bindings = {"item": item}
        if raw["op"] == "fold":
            bindings["acc"] = types["initial"]

        body_path = _at(_at(path, "params"), "body")
        if depth >= MAX_BODY_DEPTH:
            raise _error("E_LIMIT", "Body nesting exceeds the supported depth.", body_path, node,
                         resource="body_depth", limit=MAX_BODY_DEPTH, actual=depth + 1)
        body = _CheckedGraph(raw["params"]["body"], body_path, depth + 1, bindings)
        self.bodies[node] = body
        self._holes.extend({**hole, "path": [node, *hole["path"]]} for hole in body._holes)
        output_type = body.node_types[body.output]

        if raw["op"] == "fold":
            if output_type != bindings["acc"]:
                raise _error("E_TYPE", "Fold body must return the accumulator type.",
                             _at(body_path, "output"), node,
                             expected=bindings["acc"], actual=output_type)
            return output_type
        result_depth = 1 + _type_depth(output_type)
        if result_depth > MAX_TYPE_DEPTH:
            raise _error("E_LIMIT", "Inferred map type exceeds the supported nesting depth.",
                         _at(path, "op"), node, resource="type_depth",
                         limit=MAX_TYPE_DEPTH, actual=result_depth)
        return {"list": output_type}

    def _infer(self, node: str, depth: int) -> TypeSpec:
        raw = self.nodes[node]
        op = raw["op"]
        params = raw.get("params", {})
        types = {port: self.node_types[ref] for port, ref in raw["args"].items()}
        args_path = _at(self._paths[node], "args")
        params_path = _at(self._paths[node], "params")

        def require(port: str, expected: TypeSpec) -> None:
            if types[port] != expected:
                raise _error("E_TYPE", "Operand type mismatch.", _at(args_path, port), node,
                             expected=expected, actual=types[port])

        if op == "input":
            name = params["name"]
            path = _at(params_path, "name")
            _name(name, path, node)
            if name not in self.source["inputs"]:
                raise _error("E_REF", "Unknown input name.", path, node, reference=name)
            return self.source["inputs"][name]
        if op == "const":
            spec = _SCALARS.get(type(params["value"]))
            if spec is None:
                raise _error("E_TYPE", "Constants must be int, bool or str.",
                             _at(params_path, "value"), node, actual=_kind(params["value"]))
            if spec == "int":
                _check_integer(params["value"], _at(params_path, "value"), node)
            return spec
        if op == "hole":
            spec = params["type"]
            _check_spec(spec, _at(params_path, "type"), node=node)
            goal = params["goal"]
            if not isinstance(goal, str) or not goal:
                raise _error("E_SCHEMA", "Expected a nonempty hole goal.",
                             _at(params_path, "goal"), node)
            self._holes.append({"path": [node], "type": spec, "goal": goal})
            return spec
        if op == "get":
            record = types["record"]
            if not isinstance(record, dict) or "record" not in record:
                raise _error("E_TYPE", "Expected a record operand.",
                             _at(args_path, "record"), node, actual=record)
            return _field_type(record["record"], params["field"], _at(params_path, "field"), node)
        if op in ("map", "fold"):
            return self._infer_body(node, types, depth)
        if op == "eq":
            require("right", types["left"])
            return "bool"
        if op in _BINARY:
            require("left", "int")
            require("right", "int")
            return "bool" if op == "lt" else "int"
        if op == "choose":
            require("condition", "bool")
            require("else", types["then"])
            return types["then"]

        rows = types["rows"]
        path = _at(args_path, "rows")
        item = _list_item(rows, path, node)
        if op == "count":
            return "int"
        if not isinstance(item, dict) or "record" not in item:
            raise _error("E_TYPE", "Expected a list of records.", path, node, actual=rows)
        fields = item["record"]

        def scalar_field(name: Any, field_path: str) -> str:
            field_type = _field_type(fields, name, field_path, node)
            if not isinstance(field_type, str):
                raise _error("E_TYPE", "Expected a scalar record field.", field_path, node,
                             field=name, actual=field_type)
            return field_type

        if op == "filter_eq":
            require("value", scalar_field(params["field"], _at(params_path, "field")))
            return rows
        keys = params["keys"]
        path = _at(params_path, "keys")
        if not isinstance(keys, list) or not keys:
            raise _error("E_SCHEMA", "Expected a nonempty array of key fields.", path, node)
        seen: set[str] = set()
        for index, key in enumerate(keys):
            field_path = _at(path, index)
            scalar_field(key, field_path)
            if key in seen:
                raise _error("E_SCHEMA", "Duplicate key field.", field_path, node, field=key)
            seen.add(key)
        return rows

    def validate_inputs(self, inputs: dict[str, Any]) -> None:
        """Check values against the declared input types without evaluating nodes."""
        schema = self.source["inputs"]
        _fields(inputs, schema, "", code="E_INPUT")
        for name, spec in schema.items():
            _check_value(inputs[name], spec, _at("", name))

    def _evaluate(self, inputs: dict[str, Any], steps: Iterator[int] | None,
                  trace: _Trace | None = None) -> Any:
        """Evaluate checked inputs, sharing the top-level counter across all bodies."""
        values: dict[str, Any] = {}
        target = trace.node if trace is not None and trace.scope is self else None
        for node in self._order:
            if steps is not None and next(steps) > MAX_NODE_EVALUATIONS:
                raise _error("E_LIMIT", "Node evaluation budget exhausted.",
                             _at(self._paths[node], "op"), node, resource="node_evaluations",
                             limit=MAX_NODE_EVALUATIONS, actual=MAX_NODE_EVALUATIONS + 1)
            raw = self.nodes[node]
            op = raw["op"]
            args = {port: values[ref] for port, ref in raw["args"].items()}
            params = raw.get("params", {})
            selected = trace if node == target else None
            if selected is not None:
                selected.pending_args = args
            if op == "input":
                result = inputs[params["name"]]
            elif op == "const":
                result = params["value"]
            elif op == "get":
                result = args["record"][params["field"]]
            elif op in ("map", "fold"):
                body = self.bodies[node]
                items = args["items"]
                body_trace = None
                if trace is not None and body in trace.levels:
                    body_trace = trace
                    items = trace.indexed_items(items, trace.levels[body])
                if op == "map":
                    result = [body._evaluate({"item": item}, steps, body_trace) for item in items]
                else:
                    result = args["initial"]
                    for item in items:
                        result = body._evaluate({"acc": result, "item": item}, steps, body_trace)
            elif op in _BINARY:
                result = _BINARY[op](args["left"], args["right"])
                if type(result) is int:
                    _check_integer(result, _at(self._paths[node], "op"), node)
            elif op == "choose":
                result = args["then"] if args["condition"] else args["else"]
            elif op == "count":
                result = len(args["rows"])
            elif op == "filter_eq":
                result = [row for row in args["rows"] if row[params["field"]] == args["value"]]
            else:  # unique
                result = []
                seen = set()
                for row in args["rows"]:
                    key = tuple(row[name] for name in params["keys"])
                    if key not in seen:
                        seen.add(key)
                        result.append(row)
            values[node] = result
            if selected is not None:
                selected.observe(args, result)
        return values[self.output]


class Program(_CheckedGraph):
    """A checked program. Drafts expose typed holes and require completion before execution."""

    def __init__(self, source: dict[str, Any], *, allow_holes: bool = False):
        super().__init__(source, "", 0)
        if not allow_holes:
            self._require_complete()
        # Snapshot the validated graph once. A shared deepcopy memo keeps each
        # body and its node indexes pointed at the same detached source objects.
        self.source, self.nodes, self.node_types, self.bodies, self._holes = deepcopy(
            (self.source, self.nodes, self.node_types, self.bodies, self._holes)
        )

    def _require_complete(self) -> None:
        if self._holes:
            raise _error("E_INCOMPLETE", "Complete all typed holes before execution.",
                         "", holes=self.holes)

    def _execute(self, inputs: dict[str, Any], trace: _Trace | None = None) -> Any:
        self.validate_inputs(inputs)
        steps = count(1) if self.source["version"] == 2 else None
        return self._evaluate(inputs, steps, trace)

    def run(self, inputs: dict[str, Any]) -> Any:
        """Validate all inputs, evaluate every node, and return a detached result."""
        self._require_complete()
        return deepcopy(self._execute(inputs))

    def trace(self, inputs: dict[str, Any], path: list[str], *, limit: int = 4) -> dict[str, Any]:
        """Sample the first completed evaluations at a scoped node path during a normal run."""
        self._require_complete()
        observer = _Trace(self, path, limit)
        try:
            output = self._execute(inputs, observer)
        except LangError as error:
            result = {"ok": False, "error": _trace_error(error)}
            if observer.pending_args is not None:
                result["interrupted"] = observer.sample(observer.pending_args)
        else:
            result = {"ok": True, "output": _trace_summary(output)}
        return {**result, "observed_count": observer.observed_count, "samples": observer.samples}
