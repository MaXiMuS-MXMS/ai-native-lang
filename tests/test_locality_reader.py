import unittest
from unittest.mock import patch

from experiments.locality.control import matched_reads
from experiments.locality.reader import MAX_CALLS, Session


class ReadingBudgetTests(unittest.TestCase):
    def test_denial_and_repeat_are_charged_without_identifying_an_unseen_node(self):
        session = Session("a", "graph-local")
        start = session.step({"op": "start"})
        self.assertEqual(session.visible, {session.output})
        hidden = next(key for key in session.ids if key not in session.visible)
        read = {"op": "read", "target": hidden, "depth": 0, "limit": 1}
        denied = session.step(read)
        self.assertNotIn(hidden, session.visible)
        self.assertFalse(session.opened)
        read["target"] = session.output
        first = session.step(read)
        self.assertEqual(session.step(read), first)
        metrics = session.metrics()
        self.assertEqual((metrics["requests"], metrics["denials"], metrics["opened"], metrics["rows"]),
                         (4, 1, 1, 2))
        self.assertEqual(metrics["bytes"], len((start + denied + first + first).encode("utf-8")))
        self.assertFalse(session.admits({"target": session.output, "port": "else",
                                         "before": session.output, "after": hidden}))

    def test_exceeding_remaining_credit_never_reveals_a_partial_definition(self):
        session = Session("b", "python-local")
        session.step({"op": "start"})
        old = session.metrics()
        with patch("experiments.locality.reader.MAX_BYTES", old["bytes"] + 4):
            message = session.step({"op": "read", "target": session.output, "depth": 3, "limit": 12})
        self.assertEqual(message, "Deni")
        self.assertEqual(session.opened, set())
        self.assertEqual(session.visible, {session.output})
        self.assertEqual(session.bytes, old["bytes"] + 4)

    def test_request_ceiling_and_equal_node_exposure(self):
        session = Session("a", "graph-local")
        events = [{"request": {"op": "start"}},
                  {"request": {"op": "read", "target": session.output, "depth": 2, "limit": 8}}]
        control = matched_reads("a", events)
        self.assertTrue(control["all_matched"])
        self.assertGreater(control["distinct_definitions"], 1)
        for _ in range(MAX_CALLS):
            session.step({"op": "start"})
        with self.assertRaises(ValueError):
            session.step({"op": "start"})
        self.assertEqual(session.calls, MAX_CALLS)
