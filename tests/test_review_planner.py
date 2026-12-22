"""Synthetic planning and closed tool bindings. No network or store."""
import unittest

import review_clauses
import review_planner as planner


class Planning(unittest.TestCase):
    def setUp(self):
        self.msg = review_clauses.build(dict(requirement="显示图例。周报默认折叠。",
                                             user_context=[dict(user="显示图例")],
                                             history=[dict(ref="R1", text="周报显示图例")]), {})
        self.first = dict(tool="inspect_turn", focus="C1", goal="support")
        self.done = dict(self.first, result=["U1"])

    def test_observe_replan_and_stop(self):
        request = planner.build(self.msg, [], 2)
        self.assertIsNone(planner.parse(dict(self.first, tool="decide"), request))
        self.assertEqual(planner.parse(self.first, request), self.first)
        request = planner.build(self.msg, [self.done], 1)
        self.assertIsNone(planner.parse(dict(self.first, goal="scope"), request))
        second = dict(self.first, tool="search_history", goal="timeline")
        self.assertEqual(planner.parse(second, request), second)
        self.assertTrue(planner.parse(dict(self.first, focus="C2"), request))
        stop = dict(second, tool="decide")
        self.assertEqual(planner.parse(stop, request), stop)
        request = planner.build(self.msg, [self.done, dict(second, result=[])], 0)
        self.assertIsNone(planner.parse(second, request))
        self.assertEqual(planner.parse(stop, request), stop)

    def test_only_bound_queries_and_observations(self):
        request = planner.build(self.msg, [], 1)
        for change in (dict(tool="share"), dict(focus="C3"), dict(goal=["scope"]),
                       dict(query="free text"), dict(goal="external")):
            self.assertIsNone(planner.parse(dict(self.first, **change), request))
        for steps in ([self.done, self.done], [dict(self.done, result=["R1"])],
                      [dict(self.done, result=["U2"])], [dict(self.done, raw="text")]):
            with self.assertRaises(ValueError):
                planner.build(self.msg, steps, 1)
