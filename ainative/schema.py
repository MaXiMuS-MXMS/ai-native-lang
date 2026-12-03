"""Generate versioned graph schemas from the interpreter's operation signatures."""

from typing import Any

from . import core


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
    "hole": (
        "Declare the type of an unfinished expression and describe the missing computation "
        "in goal. A hole in any scope blocks execution of the graph."
    ),
    "get": "Read the named field of a record. The result has the field's declared type.",
    "map": (
        "Evaluate the body once per list element, in order. Its only input is item, of the "
        "element type. All node references and input names are local to the body. Return "
        "a list whose element type is the body's output type."
    ),
    "fold": (
        "Visit the list in order, starting with initial. The body declares item of the "
        "element type and acc of the initial type as its only inputs. All node references "
        "and input names are local to the body. Each body output must have the initial "
        "type and becomes the next acc. Return the final acc, or initial for an empty list."
    ),
}
_PARAMETER_TYPES = {
    "name": "name", "field": "name", "value": "scalar", "keys": "keyFields",
    "type": "valueType", "goal": "name",
}
_BODY_INPUTS = {"map": ("item",), "fold": ("item", "acc")}


def _ref(definition: str) -> dict[str, str]:
    return {"$ref": "#/$defs/" + definition}


def _closed(properties: dict[str, Any], *, optional: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": [name for name in properties if name not in optional],
        "additionalProperties": False,
    }


def _parameter(op: str, name: str) -> dict[str, Any]:
    if name == "body":
        # A body is another complete graph in this schema's dialect. Draft 2020-12
        # applies the sibling constraint to its inputs as well as resolving the ref.
        return {
            "$ref": "#",
            "description": (
                f"The interpreter accepts at most {core.MAX_BODY_DEPTH} nested bodies "
                "along each graph path."
            ),
            "properties": {
                "inputs": _closed({key: _ref("valueType") for key in _BODY_INPUTS[op]}),
            },
        }
    return _ref(_PARAMETER_TYPES[name])


def graph_schema(version: int = 1) -> dict[str, Any]:
    """Return a fresh JSON Schema Draft 2020-12 document for the selected graph version."""
    if type(version) is not int or version not in (1, 2):
        raise ValueError("Expected graph schema version 1 or 2.")
    signatures = core._SIGNATURES if version == 1 else core._V2_SIGNATURES
    variants = []
    for op, (ports, parameters) in signatures.items():
        properties = {
            "id": _ref("name"),
            "op": {"const": op},
            "args": _closed({port: _ref("name") for port in ports}),
            "params": _closed({name: _parameter(op, name) for name in parameters}),
        }
        variant = _closed(properties, optional=() if parameters else ("params",))
        variant["description"] = _OPERATIONS[op]
        variants.append(variant)

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": f"AI-native graph v{version}",
        "description": (
            "Each args value is a node ID. Nodes may appear in any order. The interpreter checks "
            "ID uniqueness, references, acyclicity, record fields and operand types, and evaluates "
            "every node. Write integers as JSON numbers without a fractional part or exponent."
        ),
        **_closed({
            "version": {"type": "integer", "const": version},
            "inputs": _ref("typeMap"),
            "nodes": {"type": "array", "minItems": 1, "items": _ref("node")},
            "output": {**_ref("name"), "description": "ID of the result node."},
        }),
        "$defs": {
            "name": {"type": "string", "minLength": 1},
            "scalar": {
                "type": ["integer", "boolean", "string"],
                "description": f"The interpreter limits integer magnitudes to {core.MAX_INT_BITS} bits.",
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
                    f"The interpreter accepts at most {core.MAX_TYPE_DEPTH} nested list or record "
                    "constructors along each type path."
                ),
                "oneOf": [
                    {"enum": list(core._SCALARS.values())},
                    _closed({"list": _ref("valueType")}),
                    _closed({"record": _ref("typeMap")}),
                ],
            },
            "node": {"oneOf": variants},
        },
    }
