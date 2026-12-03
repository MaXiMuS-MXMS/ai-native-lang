"""Type checker and deterministic interpreter for the v1 JSON graph language."""

from __future__ import annotations

import operator
from copy import deepcopy
from typing import Any, Iterable


TypeSpec = str | dict[str, Any]
MAX_INT_BITS = 4096
MAX_TYPE_DEPTH = 64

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


def _check_spec(spec: Any, path: str, depth: int = 0) -> None:
    if isinstance(spec, str) and spec in _SCALARS.values():
        return
    if isinstance(spec, dict) and len(spec) == 1 and ("list" in spec or "record" in spec):
        if depth >= MAX_TYPE_DEPTH:
            raise _error("E_LIMIT", "Declared type exceeds the supported nesting depth.",
                         path, resource="type_depth", limit=MAX_TYPE_DEPTH, actual=depth + 1)
        if "list" in spec:
            _check_spec(spec["list"], _at(path, "list"), depth + 1)
            return
        fields = spec["record"]
        field_path = _at(path, "record")
        _object(fields, field_path, "E_TYPE")
        for name, field_spec in fields.items():
            path = _at(field_path, name)
            _name(name, path)
            _check_spec(field_spec, path, depth + 1)
        return
    raise _error("E_TYPE", "Invalid type declaration.", path)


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


class Program:
    """A checked graph. Node references and port types are resolved at construction."""

    def __init__(self, source: dict[str, Any]):
        _fields(source, ("version", "inputs", "nodes", "output"), "")
        self.source = source
        if type(self.source["version"]) is not int or self.source["version"] != 1:
            raise _error("E_SCHEMA", "Expected graph version 1.", "/version")

        inputs = self.source["inputs"]
        _object(inputs, "/inputs", "E_SCHEMA")
        for name, spec in inputs.items():
            path = _at("/inputs", name)
            _name(name, path)
            _check_spec(spec, path)

        if not isinstance(self.source["nodes"], list):
            raise _error("E_SCHEMA", "Expected an array of nodes.", "/nodes")
        self.nodes: dict[str, dict[str, Any]] = {}
        self.deps: dict[str, list[str]] = {}
        self._paths: dict[str, str] = {}
        for index, raw in enumerate(self.source["nodes"]):
            path = _at("/nodes", index)
            _fields(raw, ("id", "op", "args"), path, optional=("params",))
            node, op = raw["id"], raw["op"]
            _name(node, _at(path, "id"))
            if node in self.nodes:
                raise _error("E_SCHEMA", "Duplicate node ID.", _at(path, "id"), node)
            if not isinstance(op, str) or op not in _SIGNATURES:
                details = {"op": op} if isinstance(op, str) else {"actual": _kind(op)}
                raise _error("E_OP", "Unknown operation.", _at(path, "op"), node, **details)
            ports, params = _SIGNATURES[op]
            _fields(raw["args"], ports, _at(path, "args"), node=node)
            _fields(raw.get("params", {}), params, _at(path, "params"), node=node)
            for port in ports:
                _name(raw["args"][port], _at(_at(path, "args"), port), node)
            self.nodes[node] = raw
            self.deps[node] = [raw["args"][port] for port in ports]
            self._paths[node] = path

        self.output = self.source["output"]
        _name(self.output, "/output")
        if self.output not in self.nodes:
            raise _error("E_REF", "Unknown output node.", "/output", reference=self.output)
        for node, raw in self.nodes.items():
            for port, ref in raw["args"].items():
                if ref not in self.nodes:
                    path = _at(_at(self._paths[node], "args"), port)
                    raise _error("E_REF", "Unknown node reference.", path, node, reference=ref)

        self._order = self._topological_order()
        self.node_types: dict[str, TypeSpec] = {}
        for node in self._order:
            self.node_types[node] = self._infer(node)
        # All nested source data now has validated shape and depth. One copy
        # isolates caller mutations and preserves the indexes' shared references.
        self.source, self.nodes, self.node_types = deepcopy((source, self.nodes, self.node_types))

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

    def _infer(self, node: str) -> TypeSpec:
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
        if not isinstance(rows, dict) or "list" not in rows:
            raise _error("E_TYPE", "Expected a list operand.", path, node, actual=rows)
        if op == "count":
            return "int"
        item = rows["list"]
        if not isinstance(item, dict) or "record" not in item:
            raise _error("E_TYPE", "Expected a list of records.", path, node, actual=rows)
        fields = item["record"]

        def scalar_field(name: Any, field_path: str) -> str:
            _name(name, field_path, node)
            if name not in fields:
                raise _error("E_TYPE", "Unknown record field.", field_path, node, field=name)
            if not isinstance(fields[name], str):
                raise _error("E_TYPE", "Expected a scalar record field.", field_path, node,
                             field=name, actual=fields[name])
            return fields[name]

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

    def run(self, inputs: dict[str, Any]) -> Any:
        """Validate all inputs and evaluate every node in dependency order."""
        self.validate_inputs(inputs)
        values: dict[str, Any] = {}
        for node in self._order:
            raw = self.nodes[node]
            op = raw["op"]
            args = {port: values[ref] for port, ref in raw["args"].items()}
            params = raw.get("params", {})
            if op == "input":
                result = inputs[params["name"]]
            elif op == "const":
                result = params["value"]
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
        return deepcopy(values[self.output])
