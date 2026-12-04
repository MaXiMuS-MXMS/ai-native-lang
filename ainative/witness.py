"""Compare two contract-passing changes on a finite input domain."""

from itertools import chain

from .core import LangError, Program
from .editing import _json_key, patch
from .witness_domain import Domain, validate_search


def _candidate(base, change, contract, side):
    try:
        return Program(patch(base, change, contract))
    except LangError as error:
        error.details["candidate"] = side
        raise


def _integer_constants(graph):
    for node in graph.nodes.values():
        if node["op"] == "const":
            value = node["params"]["value"]
            if type(value) is int:
                yield value
    for body in graph.bodies.values():
        yield from _integer_constants(body)


def _outcome(program, inputs):
    try:
        return {"value": program.run(inputs)}
    except LangError as error:
        return {"error": error.as_dict()}


def _report_integer(value):
    # 2000 bits fit within Python's smallest configurable decimal conversion limit.
    return value if value.bit_length() <= 2000 else hex(value)


def find_witness(base: dict, left: dict, right: dict, contract: dict, domain: dict, *,
                 budget: int, strategy: str = "directed", seed: int = 0) -> dict:
    """Find a concrete disagreement, or report exactly how much of the domain was checked.

    Each candidate is a guarded field edit or an atomic version 1 batch of edits.
    Both apply to the same base and must pass the same contract. The budget counts
    distinct input objects run on both programs. Agreement requires two equal,
    typed JSON values on every input. An error on just one side is observable.
    Two errors leave the input unresolved. Reasons describe an inconclusive search.

    Report metadata integers above 2000 magnitude bits use exact signed hexadecimal
    strings (e.g. -0x...) so even large domain sizes can be encoded as JSON.
    """
    validate_search(strategy, seed, budget)
    left_program = _candidate(base, left, contract, "left")
    right_program = _candidate(base, right, contract, "right")
    space = Domain(left_program, domain)
    hints = chain(_integer_constants(left_program), _integer_constants(right_program))

    checked = 0
    unresolved = 0
    causes = set()
    witness = None
    for index in space.indices(strategy, seed, budget=budget, hints=hints):
        inputs = space.at(index)
        left_result = _outcome(left_program, inputs)
        right_result = _outcome(right_program, inputs)
        checked += 1
        if "error" in left_result and "error" in right_result:
            unresolved += 1
            both_limited = left_result["error"]["code"] == right_result["error"]["code"] == "E_LIMIT"
            causes.add("runtime_limit" if both_limited else "runtime_error")
        elif _json_key(left_result) != _json_key(right_result):
            witness = {"inputs": inputs, "left": left_result, "right": right_result}
            break

    reasons = []
    if witness is not None:
        status = "divergent"
    elif checked == space.size and unresolved == 0:
        status = "agree_on_domain"
    else:
        status = "inconclusive"
        if checked < space.size:
            reasons.append("budget_exhausted")
        reasons.extend(sorted(causes))

    return {
        "status": status, "checked": _report_integer(checked),
        "domain_size": _report_integer(space.size), "unresolved": _report_integer(unresolved),
        "strategy": strategy, "seed": _report_integer(seed), "budget": _report_integer(budget),
        "witness": witness, "reasons": reasons,
    }
