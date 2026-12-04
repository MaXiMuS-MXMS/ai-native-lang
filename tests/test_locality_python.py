import unittest

from experiments.locality.python_view import PythonView


SOURCE = """def solve(a: int, b: int, c: int) -> int:
    unused = c * c
    total = a + b
    flag = b < a
    answer = total if flag else a
    return answer
"""


class PythonViewTests(unittest.TestCase):
    def test_slices_actual_definitions_in_canonical_port_order(self):
        view = PythonView(SOURCE)
        self.assertEqual(view.output, "answer")
        self.assertEqual(view.node_ids, ("a", "b", "c", "unused", "total", "flag", "answer"))
        full = view.slice(view.output)
        self.assertEqual([row["id"] for row in full["nodes"]], ["answer", "flag", "total", "a", "b"])
        self.assertEqual(full["nodes"][0], {
            "id": "answer", "type": "int", "expression": "total if flag else a",
            "ports": {"condition": {"source": "flag", "type": "bool"},
                      "then": {"source": "total", "type": "int"},
                      "else": {"source": "a", "type": "int"}},
        })
        self.assertEqual(full["frontier"], [])
        self.assertEqual(view.slice("b")["nodes"], [{"id": "b", "type": "int", "expression": "b", "ports": {}}])
        bounded = view.slice(view.output, depth=1, limit=2)
        self.assertEqual(bounded["frontier"], [
            {"id": "total", "reason": "limit"}, {"id": "a", "reason": "limit"}, {"id": "b", "reason": "depth"},
        ])
        self.assertEqual(view.slice("unused", depth=0)["frontier"], [{"id": "c", "reason": "depth"}])
        for bounds in ({"limit": 0}, {"depth": True}, {"limit": 65}, {"depth": 17}):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                view.slice("answer", **bounds)

    def test_substitution_preserves_every_other_byte_and_runs_as_python(self):
        source = ("def solve(цена: int, шаг: int) -> int:\r\n"
                  "    итог = (цена  +  цена)  # цена + цена\r\n"
                  "    return итог\r\n")
        view = PythonView(source)
        change = {"target": "итог", "port": "right", "before": "цена", "after": "шаг"}
        revised = view.apply(change)
        self.assertEqual(revised, source.replace("цена  +  цена", "цена  +  шаг"))
        env = {}
        exec(revised, env)
        self.assertEqual(env["solve"](10, 4), 14)
        self.assertEqual(view.slice("итог")["nodes"][0]["ports"]["right"]["source"], "цена")
        with self.assertRaisesRegex(ValueError, "Guard"):
            PythonView(revised).apply(change)

    def test_only_visible_compatible_name_reads_can_change(self):
        view = PythonView(SOURCE)
        change = {"target": "total", "port": "left", "before": "a", "after": "c"}
        for invalid in (
            {"after": "total"}, {"after": "answer"}, {"after": "a + b"}, {"after": "missing"},
            {"before": "b"}, {"port": "condition"}, {"target": "a"}, {"extra": "x"},
            {"target": "answer", "port": "else", "after": "flag"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                view.apply({**change, **invalid})
        literal = PythonView("def solve(x: int) -> int:\n    result = x + 3\n    return result")
        self.assertEqual(literal.slice("result")["nodes"][0]["ports"], {"left": {"source": "x", "type": "int"}})
        with self.assertRaises(ValueError):
            literal.apply({"target": "result", "port": "right", "before": "3", "after": "x"})

    def test_rejects_rebinding_calls_and_forward_references_in_the_source(self):
        for statement in ("a = b", "out = flag", "out = abs(a)"):
            with self.subTest(statement=statement), self.assertRaises(ValueError):
                PythonView(SOURCE.replace("unused = c * c", statement))
