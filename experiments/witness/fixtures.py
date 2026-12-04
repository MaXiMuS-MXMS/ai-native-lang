"""Held-out patch pairs. The Python oracles use only the supplied input values."""

from itertools import product


def _node(node_id, op, args=None, **params):
    node = {"id": node_id, "op": op, "args": args or {}}
    if params:
        node["params"] = params
    return node


def _graph(inputs, nodes, output, version=2):
    reads = [_node(name, "input", name=name) for name in inputs]
    return {"version": version, "inputs": inputs, "nodes": reads + nodes, "output": output}


def _edit(target, section, field, before, after):
    selector = "path" if isinstance(target, list) else "node"
    return {selector: target, "section": section, "field": field, "before": before, "after": after}


def _task(name, graph, left, right, examples, axes, oracle):
    cases = [{"id": label, "inputs": values, "expected": expected}
             for label, values, expected in examples]
    return {
        "id": name, "base": graph, "left": left, "right": right,
        "contract": {"version": 1, "cases": cases},
        "domain": {"version": 1, "inputs": axes}, "oracle": oracle,
    }


def _sequences(alphabet, max_length):
    return [list(values) for length in range(max_length + 1)
            for values in product(alphabet, repeat=length)]


def _caption_oracle(inputs):
    if not inputs["compact"]:
        return "full", "full"
    column, origin = inputs["column"], inputs["origin"]
    return ("inline" if column < origin + 2 else "overflow",
            "inline" if column < origin + 3 else "overflow")


def _caption_layout():
    graph = _graph({"column": "int", "origin": "int", "compact": "bool"}, [
        _node("distance", "sub", {"left": "column", "right": "origin"}),
        _node("span", "const", value=0),
        _node("inside", "lt", {"left": "distance", "right": "span"}),
        _node("inline", "const", value="inline"),
        _node("overflow", "const", value="overflow"),
        _node("full", "const", value="full"),
        _node("short_form", "choose", {"condition": "inside", "then": "inline", "else": "overflow"}),
        _node("layout", "choose", {"condition": "compact", "then": "short_form", "else": "full"}),
    ], "layout")
    return _task("caption-layout", graph,
                 _edit("span", "params", "value", 0, 2), _edit("span", "params", "value", 0, 3),
                 [("near", {"column": 4, "origin": 3, "compact": True}, "inline"),
                  ("far", {"column": 9, "origin": 4, "compact": True}, "overflow"),
                  ("expanded", {"column": 7, "origin": 7, "compact": False}, "full")],
                 {"column": [0, 2, 4, 5, 7, 9, 12, 16], "origin": [0, 1, 3, 4, 7, 10],
                  "compact": [False, True]}, _caption_oracle)


def _headlines_oracle(inputs):
    def headlines(field):
        return [next((mark["text"] for mark in reversed(page) if mark[field]), "")
                for page in inputs["edition"]]
    return headlines("press"), headlines("web")


def _edition_headlines():
    mark = {"record": {"text": "str", "proof": "bool", "press": "bool", "web": "bool"}}
    page = {"list": mark}
    pick = _graph({"item": mark, "acc": "str"}, [
        _node("eligible", "get", {"record": "item"}, field="proof"),
        _node("text", "get", {"record": "item"}, field="text"),
        _node("picked", "choose", {"condition": "eligible", "then": "text", "else": "acc"}),
    ], "picked")
    headline = _graph({"item": page}, [
        _node("blank", "const", value=""),
        _node("last", "fold", {"items": "item", "initial": "blank"}, body=pick),
    ], "last")
    graph = _graph({"edition": {"list": page}}, [
        _node("heads", "map", {"items": "edition"}, body=headline),
    ], "heads")

    north = {"text": "north", "proof": False, "press": True, "web": True}
    revised = {"text": "revised", "proof": True, "press": True, "web": True}
    blue = {"text": "blue", "proof": False, "press": True, "web": False}
    gold = {"text": "gold", "proof": False, "press": False, "web": True}
    aside = {"text": "aside", "proof": True, "press": False, "web": False}
    pages = [[], [north], [aside], [blue, gold], [north, blue], [gold, blue, revised], [revised, aside]]
    target = ["heads", "last", "eligible"]
    return _task("edition-headlines", graph,
                 _edit(target, "params", "field", "proof", "press"),
                 _edit(target, "params", "field", "proof", "web"),
                 [("no-pages", {"edition": []}, []),
                  ("opening", {"edition": [[], [north]]}, ["", "north"]),
                  ("late-revision", {"edition": [[gold, blue, revised], [revised, aside]]},
                   ["revised", "revised"])],
                 {"edition": _sequences(pages, 2)}, _headlines_oracle)


def _mosaic_oracle(inputs):
    tiles, carry = inputs["tiles"], inputs["carry"]
    last_crack = max((index for index, tile in enumerate(tiles) if tile < 0), default=-1)
    suffix = sum(tiles[last_crack + 1:])
    return suffix + (carry if last_crack < 0 else 0), suffix + carry


def _mosaic_score():
    step = _graph({"item": "int", "acc": "int"}, [
        _node("zero", "const", value=0),
        _node("crack", "lt", {"left": "item", "right": "zero"}),
        _node("extended", "add", {"left": "acc", "right": "item"}),
        _node("run", "choose", {"condition": "crack", "then": "zero", "else": "extended"}),
    ], "run")
    graph = _graph({"tiles": {"list": "int"}, "carry": "int"}, [
        _node("zero", "const", value=0),
        _node("streak", "fold", {"items": "tiles", "initial": "zero"}, body=step),
        _node("score", "add", {"left": "streak", "right": "zero"}),
    ], "score")
    return _task("mosaic-score", graph,
                 _edit("streak", "args", "initial", "zero", "carry"),
                 _edit("score", "args", "right", "zero", "carry"),
                 [("intact", {"tiles": [2, 0, 2], "carry": 4}, 8),
                  ("fresh-run", {"tiles": [2, -1, 2], "carry": 0}, 2),
                  ("empty", {"tiles": [], "carry": 1}, 1)],
                 {"tiles": _sequences([-1, 0, 2], 3), "carry": [0, 1, 2, 4]}, _mosaic_oracle)


def _symbol_oracle(inputs):
    cards = inputs["cards"]
    return (sum(card["verso"] == inputs["shown"] for card in cards),
            sum(card["recto"] == inputs["paired"] for card in cards))


def _symbol_cards():
    card = {"record": {"recto": "str", "verso": "str"}}
    graph = _graph({"cards": {"list": card}, "shown": "str", "paired": "str"}, [
        _node("matches", "filter_eq", {"rows": "cards", "value": "shown"}, field="recto"),
        _node("count", "count", {"rows": "matches"}),
    ], "count", version=1)
    ring_star = {"recto": "ring", "verso": "star"}
    star_ring = {"recto": "star", "verso": "ring"}
    leaf_leaf = {"recto": "leaf", "verso": "leaf"}
    ring_leaf = {"recto": "ring", "verso": "leaf"}
    symbols = ["ring", "star", "leaf"]
    return _task("symbol-cards", graph,
                 _edit("matches", "params", "field", "recto", "verso"),
                 _edit("matches", "args", "value", "shown", "paired"),
                 [("reverse", {"cards": [ring_star, leaf_leaf], "shown": "star", "paired": "ring"}, 1),
                  ("missing", {"cards": [ring_star, star_ring], "shown": "leaf", "paired": "leaf"}, 0),
                  ("mirrors", {"cards": [ring_star, star_ring], "shown": "ring", "paired": "star"}, 1)],
                 {"cards": _sequences([ring_star, star_ring, leaf_leaf, ring_leaf], 2),
                  "shown": symbols, "paired": list(symbols)}, _symbol_oracle)


def _swatch_oracle(inputs):
    face, proof = inputs["face"], inputs["proof"]
    return (face == proof,
            proof["ink"] == face["ink"] and tuple(proof["bands"]) == tuple(face["bands"]))


def _swatch_match():
    swatch = {"record": {"ink": "str", "bands": {"list": "bool"}}}
    graph = _graph({"face": swatch, "proof": swatch}, [
        _node("matches", "eq", {"left": "face", "right": "face"}),
    ], "matches")
    samples = [{"ink": ink, "bands": bands} for ink in ["umber", "lilac"]
               for bands in [[], [True], [True, False], [False, True]]]
    return _task("swatch-match", graph,
                 _edit("matches", "args", "right", "face", "proof"),
                 _edit("matches", "args", "left", "face", "proof"),
                 [("same", {"face": samples[2], "proof": samples[2]}, True),
                  ("reversed", {"face": samples[2], "proof": samples[3]}, False),
                  ("other-ink", {"face": samples[2], "proof": samples[6]}, False)],
                 {"face": samples, "proof": list(samples)}, _swatch_oracle)


def _folio_oracle(inputs):
    first = []
    by_leaf_book = {}
    for card in inputs["cards"]:
        if not any(old["book"] == card["book"] and old["leaf"] == card["leaf"] for old in first):
            first.append(card)
        by_leaf_book.setdefault((card["leaf"], card["book"]), card)
    return first, list(by_leaf_book.values())


def _folio_index():
    card = {"record": {"book": "str", "leaf": "int", "caption": "str"}}
    graph = _graph({"cards": {"list": card}}, [
        _node("index", "unique", {"rows": "cards"}, keys=["book"]),
    ], "index", version=1)
    preface = {"book": "P", "leaf": 1, "caption": "preface"}
    alias = {"book": "P", "leaf": 1, "caption": "second copy"}
    table = {"book": "P", "leaf": 2, "caption": "table"}
    note = {"book": "N", "leaf": 1, "caption": "note"}
    return _task("folio-index", graph,
                 _edit("index", "params", "keys", ["book"], ["book", "leaf"]),
                 _edit("index", "params", "keys", ["book"], ["leaf", "book"]),
                 [("first-print", {"cards": [preface, alias, table]}, [preface, table]),
                  ("first-reprint", {"cards": [alias, note, preface]}, [alias, note]),
                  ("empty", {"cards": []}, [])],
                 {"cards": _sequences([preface, alias, table, note], 3)}, _folio_oracle)


def fixtures() -> list[dict]:
    """Return fresh graphs, patches, suites, finite domains and independent Python callables."""
    return [_caption_layout(), _edition_headlines(), _mosaic_score(), _symbol_cards(),
            _swatch_match(), _folio_index()]
