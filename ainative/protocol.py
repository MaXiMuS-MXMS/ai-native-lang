"""Machine-readable authoring protocol for version 2 graph programs."""

from typing import Any

from .core import MAX_TRACE_SAMPLES
from .editing import DEFAULT_SLICE_DEPTH, DEFAULT_SLICE_LIMIT, MAX_SLICE_DEPTH, MAX_SLICE_LIMIT
from .schema import _closed, _ref


_GRAPH_URI = "urn:ainative:graph:2"
_FORMATS_URI = "urn:ainative:authoring:1"


def _graph_type(definition: str) -> dict[str, str]:
    return {"$ref": f"{_GRAPH_URI}#/$defs/{definition}"}


def _witness_formats() -> dict[str, Any]:
    named_values = {"type": "object", "propertyNames": _graph_type("name")}
    count = {**_ref("reportInteger"), "minimum": 0, "pattern": "^0x"}
    return {
        "left": _ref("change"),
        "right": _ref("change"),
        "concreteValue": {"oneOf": [
            _graph_type("scalar"),
            {"type": "array", "items": _ref("concreteValue")},
            {**named_values, "additionalProperties": _ref("concreteValue")},
        ]},
        "domain": _closed({
            "version": {"type": "integer", "const": 1},
            "inputs": {**named_values, "additionalProperties": {
                "type": "array", "minItems": 1, "uniqueItems": True, "items": _ref("concreteValue"),
            }},
        }),
        "reportInteger": {
            "description": "Integer through 2000 magnitude bits, otherwise its exact signed hexadecimal string.",
            "oneOf": [{"type": "integer"}, {"type": "string", "pattern": "^-?0x[1-9a-f][0-9a-f]*$"}],
        },
        "witnessObservation": {"oneOf": [
            _closed({"value": _ref("concreteValue")}),
            _closed({"error": {"type": "object", "required": ["code", "message"],
                               "properties": {"code": {"type": "string"}, "message": {"type": "string"}}}}),
        ]},
        "witnessEvidence": _closed({
            "inputs": {**named_values, "additionalProperties": _ref("concreteValue")},
            "left": _ref("witnessObservation"), "right": _ref("witnessObservation"),
        }),
        "witnessResult": {
            **_closed({
                "status": {"enum": ["divergent", "agree_on_domain", "inconclusive"]},
                "checked": count, "domain_size": {**count, "minimum": 1}, "unresolved": count,
                "strategy": {"enum": ["directed", "uniform"]}, "seed": _ref("reportInteger"),
                "budget": count, "witness": {},
                "reasons": {"type": "array", "uniqueItems": True,
                            "items": {"enum": ["budget_exhausted", "runtime_limit", "runtime_error"]}},
            }),
            "if": {"properties": {"status": {"const": "divergent"}}},
            "then": {"properties": {"witness": _ref("witnessEvidence")}},
            "else": {"properties": {"witness": {"type": "null"}}},
        },
    }


def _formats() -> dict[str, Any]:
    """The graph URI resolves to the local schema command in the protocol's resource map."""
    field_edit = {
        "section": {"enum": ["args", "params"]}, "field": _graph_type("name"),
        "before": {}, "after": {},
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": _FORMATS_URI,
        "oneOf": [_ref(key) for key in ("signature", "contract", "fill", "reopen", "change", "draft",
                                         "program", "domain", "witnessResult")],
        "$defs": {
            **_witness_formats(),
            "signature": _closed({
                "inputs": _graph_type("typeMap"), "output": _graph_type("valueType"),
                "goal": _graph_type("name"),
            }),
            "case": _closed({
                "id": _graph_type("name"),
                "inputs": {"type": "object", "description": "Values for every declared input."},
                "expected": {"description": "A value of the declared output type."},
            }),
            "contract": _closed({
                "version": {"type": "integer", "const": 1},
                "cases": {"type": "array", "minItems": 1, "items": _ref("case")},
            }),
            "revision": {"type": "integer", "minimum": 0},
            "path": {"type": "array", "minItems": 1, "items": _graph_type("name")},
            "edit": _closed({
                "base_revision": _ref("revision"), "path": _ref("path"),
                "nodes": {"type": "array", "minItems": 1, "items": _graph_type("node")},
            }),
            "fill": {"oneOf": [
                _ref("edit"), {"type": "array", "minItems": 1, "items": _ref("edit")},
            ]},
            "reopen": _closed({
                "base_revision": _ref("revision"), "path": _ref("path"), "goal": _graph_type("name"),
            }),
            "singleChange": {"oneOf": [
                _closed({"path": _ref("path"), **field_edit}),
                _closed({"node": _graph_type("name"), **field_edit}),
            ]},
            "change": {"oneOf": [
                _ref("singleChange"),
                _closed({
                    "version": {"type": "integer", "const": 1},
                    "edits": {"type": "array", "minItems": 1, "uniqueItems": True, "items": _ref("singleChange")},
                }),
            ]},
            "program": {"$ref": _GRAPH_URI},
            "draft": _closed({
                "draft_version": {"type": "integer", "const": 1}, "revision": _ref("revision"),
                "signature": _ref("signature"), "program": _ref("program"), "contract": _ref("contract"),
            }),
        },
    }


def agent_protocol() -> dict[str, Any]:
    """Return CLI invocations, message schemas, editing rules and a runnable example."""
    return {
        "protocol_version": 1,
        "graph_version": 2,
        "cli": ["python", "-m", "ainative"],
        "commands": {
            "protocol": {"argv": ["protocol"], "returns": "This authoring protocol."},
            "schema": {"argv": ["schema", "--version", "2"], "returns": "Graph and operation JSON Schema."},
            "start": {"argv": ["start", "SIGNATURE", "CONTRACT"],
                      "returns": "Revision 0 draft with one output hole at [\"result\"]."},
            "status": {"argv": ["status", "DRAFT"],
                       "returns": "Revision, global goal, signature types, contract case IDs and open holes."},
            "context": {"argv": ["context", "DRAFT", "ID..."],
                        "returns": "Hole type and goal, local inputs, consumers, available_nodes and blocked_nodes."},
            "describe": {"argv": ["describe", "DRAFT", "ID..."],
                         "returns": "Any local node's definition, type, typed ports, dependencies and consumers."},
            "fill": {"argv": ["fill", "DRAFT", "FILL"], "returns": "Draft after one edit or a sequence of edits."},
            "reopen": {"argv": ["reopen", "DRAFT", "REOPEN"], "returns": "Draft with a new goal at a concrete node."},
            "finish": {"argv": ["finish", "DRAFT"], "returns": "Raw graph after all holes close and every case passes."},
            "check": {"argv": ["check", "PROGRAM"], "returns": "Object with ok, output ID and types for a hole-free graph."},
            "run": {"argv": ["run", "PROGRAM", "INPUT"], "returns": "Object with ok and the output in value."},
            "inspect": {"argv": ["inspect", "PROGRAM", "ID..."],
                        "options": {"--local": {"default": False, "type": "flag"}},
                        "returns": "Operation, typed ports, dependencies and consumers of a finished node. "
                                   "A multiple-ID CLI result also includes the supplied path. With "
                                   "--local, map/fold bodies become a top-level body summary with inputs, output_type "
                                   "and output_path. Pass those path elements to inspect to follow the body result."},
            "slice": {"argv": ["slice", "PROGRAM", "ID..."],
                      "options": {
                          "--depth": {"type": "integer", "default": DEFAULT_SLICE_DEPTH,
                                      "minimum": 0, "maximum": MAX_SLICE_DEPTH},
                          "--limit": {"type": "integer", "default": DEFAULT_SLICE_LIMIT,
                                      "minimum": 1, "maximum": MAX_SLICE_LIMIT},
                          "--compact": {"type": "flag", "default": False},
                      },
                      "returns": "scope is the common path prefix. nodes lists distinct definitions breadth first, "
                                 "starting at the target (depth zero) and following canonical port order. Each has "
                                 "id, op, type, params and ports with source IDs and types. For a map or fold, "
                                 "body.output_path enters its body in a separate request. frontier lists the first "
                                 "omitted dependencies as {id, reason}, with reason depth beyond the requested "
                                 "distance and limit otherwise. Append a local ID to scope to request it. "
                                 "With --compact, format is named-slice-v1. args maps every port name to its source "
                                 "ID. Look up its type on the node or frontier entry with that ID. Omitted params "
                                 "expand to {}."},
            "patch": {"argv": ["patch", "PROGRAM", "CHANGE", "CONTRACT"],
                      "returns": "The complete edited program after applying one guarded edit or an atomic batch, "
                                 "type-checking the result and passing all contract cases."},
            "witness": {"argv": ["witness", "PROGRAM", "LEFT", "RIGHT", "CONTRACT", "DOMAIN", "--budget", "N"],
                        "options": {
                            "--budget": {"type": "integer", "minimum": 0, "required": True},
                            "--strategy": {"enum": ["directed", "uniform"], "default": "directed"},
                            "--seed": {"type": "integer", "default": 0},
                        },
                        "result_schema": {"$ref": _FORMATS_URI + "#/$defs/witnessResult"},
                        "returns": "divergent includes the distinguishing inputs and both observations. "
                                   "agree_on_domain means every input in DOMAIN returned equal values. "
                                   "inconclusive reports budget_exhausted for remaining inputs, runtime_limit "
                                   "for paired resource failures, or runtime_error for other paired errors. "
                                   "checked counts distinct inputs tried, unresolved counts paired failures."},
            "trace": {"argv": ["trace", "PROGRAM", "INPUT", "ID..."],
                      "options": {"--limit": {"default": 4, "minimum": 1, "maximum": MAX_TRACE_SAMPLES}},
                      "returns": "Execution result with samples of the selected node's inputs and outputs. "
                                 "Execution continues after the sample limit."},
            "verify": {"argv": ["verify", "PROGRAM", "CONTRACT"],
                       "returns": "Contract pass count and case-level mismatches."},
        },
        "io": (
            "Append argv to cli. Uppercase operands are paths to JSON files except N (a decimal integer) "
            "and ID... (one or more "
            "literal node IDs as separate arguments). For IDs beginning with a hyphen, put -- before the IDs. "
            "Use - for one JSON file operand to read stdin. "
            "Write versions and revisions as JSON integers without a decimal point or exponent. "
            "Valid command invocations emit one JSON value on stdout. Exit 0 signals success, 1 a verify mismatch "
            "and 2 a diagnostic. All three witness statuses exit 0. Save successful draft outputs for subsequent edits."
        ),
        "schema_resources": {_GRAPH_URI: ["schema", "--version", "2"]},
        "format_usage": "Register formats under its $id and each schema_resources URI with the JSON returned by "
                        "its local argv. Validate a message by referencing formats.$id plus #/$defs/ followed by "
                        "the lowercase operand name. INPUT is an object of concrete values for the program's inputs.",
        "formats": _formats(),
        "rules": {
            "contracts": "Use unique case IDs. Equal inputs must have equal expected values. "
                         "Start checks case values against the signature. The global goal persists in the draft signature.",
            "paths": "Use a nonempty array of literal IDs. Each preceding ID enters that map or fold node's body. "
                     "Use paths from status for open holes. In the CLI, pass one argument per ID.",
            "field_edits": "Address an existing args or params field by path, or by node for a root ID. Supply "
                           "section, field, before and after. CHANGE accepts one edit or a version 1 object with a "
                           "nonempty edits array of single edits. Each before must match the value and type in "
                           "the original PROGRAM. Writing the same field twice or replacing params.body alongside "
                           "an edit inside that body raises PATCH_OVERLAP. Batch member errors carry a zero-based "
                           "edit_index. PATCH_OVERLAP also carries conflicting_index for the earlier write. "
                           "Type checks and the contract run on the combined candidate. To publish concurrently, "
                           "compare the storage revision separately.",
            "witness": "LEFT and RIGHT each accept either CHANGE form. Both apply to the same PROGRAM and must pass "
                       "CONTRACT independently. DOMAIN lists every declared input exactly once. Each array holds "
                       "distinct values of that input's declared type. Search their Cartesian product, which "
                       "contains one empty input object for an input-free graph. One budget unit runs both candidates "
                       "on one domain input. directed prioritizes inputs using the graph. uniform samples without "
                       "replacement. A witness records unequal values or one value and one execution diagnostic.",
            "revisions": "base_revision must equal the supplied draft's revision. Each successful fill step or reopen "
                         "returns a new revision increased by one and preserves the signature and contract. "
                         "A fill array uses successive base revisions and returns the final draft. If a step fails, "
                         "its diagnostic includes its zero-based edit_index. REVISION_CONFLICT reports the requested revision "
                         "as expected and the supplied draft's revision as actual. The supplied draft remains usable.",
            "replacement": "Define the selected hole ID exactly once with a concrete operation of its declared type. "
                           "Give every helper a fresh ID in the same scope. Helpers may be typed holes for later fills.",
            "references": "Every args value is a node ID in the same scope. Reference other fragment nodes in any order "
                          "or existing IDs from context.available_nodes. blocked_nodes contains the hole and its transitive "
                          "consumers. To read a declared input, use an input node with params.name or reuse a local reader.",
            "reachability": "Every helper added in the edited scope must contribute to the replacement. Every node in a "
                            "new map or fold body must contribute to its output, except local input readers may be staged "
                            "in a newly inserted body with a direct hole. A later fill can reference their IDs.",
            "reopen": "A concrete node becomes a hole with the supplied goal and the same ID and type. Reopening prunes "
                      "its former dependencies except those still needed by the scope output or another node. "
                      "Reopening a map or fold removes its body.",
            "completion": "Each fill type-checks the whole graph. The last fill runs every contract case before issuing the "
                          "next draft. Any hole, including one in an unused node or an empty loop's body, blocks check, "
                          "finish and execution. Finish verifies the stored contract and emits the program.",
        },
        "example": {
            "signature": {"inputs": {"x": "int"}, "output": "int", "goal": "Add one to x."},
            "contract": {"version": 1, "cases": [{"id": "negative", "inputs": {"x": -2}, "expected": -1}]},
            "fill": [
                {"base_revision": 0, "path": ["result"], "nodes": [
                    {"id": "result", "op": "add", "args": {"left": "value", "right": "amount"}},
                    {"id": "value", "op": "input", "args": {}, "params": {"name": "x"}},
                    {"id": "amount", "op": "hole", "args": {}, "params": {"type": "int", "goal": "Unit increment."}},
                ]},
                {"base_revision": 1, "path": ["amount"], "nodes": [
                    {"id": "amount", "op": "const", "args": {}, "params": {"value": 1}},
                ]},
            ],
            "change": {"version": 1, "edits": [
                {"node": "result", "section": "args", "field": "left", "before": "value", "after": "amount"},
                {"path": ["result"], "section": "args", "field": "right", "before": "amount", "after": "value"},
            ]},
        },
    }
