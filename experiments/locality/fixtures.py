"""Build matched graph and straight-line Python programs for the locality study."""

import random


_ROUTES = (
    "alder", "birch", "cedar", "dogwood", "elm", "fir",
    "gum", "hazel", "larch", "maple", "oak", "pine",
)
_CHANNELS = (
    "amber", "bronze", "cobalt", "denim", "ember", "flax",
    "gold", "indigo", "jade", "lilac", "mauve", "navy",
)


class _Builder:
    def __init__(self, inputs: tuple[str, ...], seed: int):
        self.inputs = dict.fromkeys(inputs, "int")
        self.nodes = [
            {"id": name, "op": "input", "args": {}, "params": {"name": name}}
            for name in inputs
        ]
        # Draw unique identifiers independently of the roles of the nodes.
        self._ids = iter(random.Random(seed).sample(range(0x10000), 300))

    def _emit(self, op: str, args: dict, params: dict | None = None) -> str:
        node_id = f"n_{next(self._ids):04x}"
        node = {"id": node_id, "op": op, "args": args}
        if params is not None:
            node["params"] = params
        self.nodes.append(node)
        return node_id

    def constant(self, value: int) -> str:
        return self._emit("const", {}, {"value": value})

    def binary(self, op: str, left: str, right: str) -> str:
        return self._emit(op, {"left": left, "right": right})

    def choose(self, condition: str, yes: str, no: str) -> str:
        return self._emit("choose", {"condition": condition, "then": yes, "else": no})

    def select_lane(self, index: str, scales: list[str], values: list[str]) -> dict:
        # scales[i] is i+1. A midpoint splits [low, high) at scales[mid-1].
        def select(low: int, high: int) -> str:
            if high - low == 1:
                return values[low]
            mid = (low + high) // 2
            left = select(low, mid)
            right = select(mid, high)
            below_mid = self.binary("lt", index, scales[mid - 1])
            return self.choose(below_mid, left, right)

        output = select(0, len(values))
        return {"version": 2, "inputs": self.inputs, "nodes": self.nodes, "output": output}


def _route_quote() -> tuple[dict, dict]:
    builder = _Builder(("route", "weight", "distance", "reserve"), seed=47109)
    scales = [builder.constant(k) for k in range(1, len(_ROUTES) + 1)]
    load = builder.binary("add", "weight", "distance")
    headroom = builder.binary("sub", "reserve", "distance")
    coverage = builder.binary("add", "reserve", "weight")

    quotes = []
    for route_id, k in enumerate(scales):
        span = builder.binary("add", "distance", k)
        haul = builder.binary("mul", load, k)
        allowance = builder.binary("mul", headroom, k)
        metered = builder.binary("add", haul, span)
        insured = builder.binary("add", allowance, coverage)
        below_insured = builder.binary("lt", metered, insured)
        subtotal = builder.choose(below_insured, insured, metered)
        rebate_weight = builder.binary("sub", "weight", k)
        rebate = builder.binary("mul", rebate_weight, "distance" if route_id == 8 else span)
        quotes.append(builder.binary("sub", subtotal, rebate))

    graph = builder.select_lane("route", scales, quotes)
    brief = {
        "requirement": (
            "Return a quote for the selected route. Route IDs 0 through 11 name, in order, "
            + ", ".join(_ROUTES) + ". The example selects larch (route 8). "
            "Weight, distance and reserve are signed integers. For any route i set k = i + 1. "
            "Its span is distance + k, haul is (weight + distance) * k, and allowance is "
            "(reserve - distance) * k. The metered charge is haul + span, and the insured "
            "charge is allowance + (reserve + weight). The rebate is (weight - k) * span. "
            "Return the greater of the two charges minus the rebate."
        ),
        "input": {"route": 8, "weight": 15, "distance": 7, "reserve": 12},
        "expected": 118,
    }
    return graph, brief


def _channel_reading() -> tuple[dict, dict]:
    builder = _Builder(("channel", "signal", "reference", "drift"), seed=83017)
    scales = [builder.constant(k) for k in range(1, len(_CHANNELS) + 1)]
    centered = builder.binary("sub", "signal", "reference")
    bias_rate = builder.binary("add", "reference", "drift")
    limit = builder.binary("add", "signal", "drift")

    readings = []
    for channel_id, k in enumerate(scales):
        width = builder.binary("add", "drift", k)
        projection = builder.binary("mul", centered, k)
        bias = builder.binary("mul", bias_rate, width)
        sample = builder.binary("add", projection, bias)
        threshold = builder.binary("sub", limit, k)
        lower = builder.binary("sub", sample, width)
        uplift = builder.binary("mul", k, width)
        upper = builder.binary("add", sample, uplift)
        below = builder.binary("lt", sample if channel_id == 3 else projection, threshold)
        readings.append(builder.choose(below, lower, upper))

    graph = builder.select_lane("channel", scales, readings)
    brief = {
        "requirement": (
            "Return a calibrated reading for the selected channel. Channel IDs 0 through 11 "
            "name, in order, " + ", ".join(_CHANNELS) + ". The example selects denim "
            "(channel 3). Signal, reference and drift are signed integers. For any channel "
            "i set k = i + 1. Its width is drift + k, projection is (signal - reference) * k, "
            "and bias is (reference + drift) * width. Set sample = projection + bias and "
            "threshold = (signal + drift) - k. Return sample - width when projection is "
            "strictly below threshold. Otherwise return sample + k * width."
        ),
        "input": {"channel": 3, "signal": 10, "reference": 9, "drift": 2},
        "expected": 64,
    }
    return graph, brief


def _render_python(graph: dict) -> str:
    operators = {"add": "+", "sub": "-", "mul": "*", "lt": "<"}
    parameters = ", ".join(f"{name}: int" for name in graph["inputs"])
    lines = [f"def solve({parameters}) -> int:"]
    for node in graph["nodes"]:
        op = node["op"]
        args = node["args"]
        if op == "input":
            continue
        if op == "const":
            expression = str(node["params"]["value"])
        elif op == "choose":
            expression = f"{args['then']} if {args['condition']} else {args['else']}"
        else:
            expression = f"{args['left']} {operators[op]} {args['right']}"
        lines.append(f"    {node['id']} = {expression}")
    lines.append(f"    return {graph['output']}")
    return "\n".join(lines) + "\n"


def fixture(task: str) -> tuple[dict, str, dict]:
    """Return a fresh graph, its Python translation and the public task brief."""
    if task == "a":
        graph, brief = _route_quote()
    elif task == "b":
        graph, brief = _channel_reading()
    else:
        raise ValueError(f"Unknown locality task {task!r}")
    return graph, _render_python(graph), brief
