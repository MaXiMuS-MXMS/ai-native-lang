"""Generate the JSON Schema for a v1 graph from the interpreter's signatures."""

from typing import Any

from .core import MAX_INT_BITS, MAX_TYPE_DEPTH, _SCALARS, _SIGNATURES


_OPERATIONS = {
    "input": "Read the declared input named by params.name.",
    "const": "Produce the scalar literal in params.value.",
    "add": "Add two integers.",
    "sub": "Subtract the right integer from the left integer.",
    "mul": "Multiply two integers.",
    "lt": "Test whether the left integer is less than the right integer.",
    "eq": "Compare two values of the same type for structural equality.",
    "choose": "Select then or else using a boolean condition. Both branches have the same type.",
    "filter_eq": "Keep records whose scalar field equals value, preserving input order.",
    "unique": "Keep the first record for each tuple of scalar key fields, preserving input order.",
    "count": "Return the number of items in a list.",
}
_PARAMETER_TYPES = {"name": "name", "field": "name", "value": "scalar", "keys": "keyFields"}


def _ref(definition: str) -> dict[str, str]:
    return {"$ref": "#/$defs/" + definition}


def _closed(properties: dict[str, Any], *, optional: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": [name for name in properties if name not in optional],
        "additionalProperties": False,
    }


def graph_schema() -> dict[str, Any]:
    """Return a fresh JSON Schema Draft 2020-12 document for the raw graph."""
    variants = []
    for op, (ports, parameters) in _SIGNATURES.items():
        properties = {
            "id": _ref("name"),
            "op": {"const": op},
            "args": _closed({port: _ref("name") for port in ports}),
            "params": _closed({name: _ref(_PARAMETER_TYPES[name]) for name in parameters}),
        }
        variant = _closed(properties, optional=() if parameters else ("params",))
        variant["description"] = _OPERATIONS[op]
        variants.append(variant)

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "AI-native graph v1",
        "description": (
            "Each args value is a node ID. Nodes may appear in any order. The interpreter checks "
            "ID uniqueness, references, acyclicity, record fields and operand types, and evaluates "
            "every node. Write integers as JSON numbers without a fractional part or exponent."
        ),
        **_closed({
            "version": {"type": "integer", "const": 1},
            "inputs": _ref("typeMap"),
            "nodes": {"type": "array", "minItems": 1, "items": _ref("node")},
            "output": {**_ref("name"), "description": "ID of the result node."},
        }),
        "$defs": {
            "name": {"type": "string", "minLength": 1},
            "scalar": {
                "type": ["integer", "boolean", "string"],
                "description": f"The interpreter limits integer magnitudes to {MAX_INT_BITS} bits.",
            },
            "keyFields": {
                "type": "array", "minItems": 1, "uniqueItems": True, "items": _ref("name"),
            },
            "typeMap": {
                "type": "object",
                "propertyNames": _ref("name"),
                "additionalProperties": _ref("valueType"),
            },
            "valueType": {
                "description": (
                    f"The interpreter accepts at most {MAX_TYPE_DEPTH} nested list or record "
                    "constructors along each type path."
                ),
                "oneOf": [
                    {"enum": list(_SCALARS.values())},
                    _closed({"list": _ref("valueType")}),
                    _closed({"record": _ref("typeMap")}),
                ],
            },
            "node": {"oneOf": variants},
        },
    }
