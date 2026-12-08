# -*- coding: utf-8 -*-
"""Offline harness failure propagation regressions: python tests/test_harness.py."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.bridge import Bridge
from core.harness import HarnessEngine
from core.selectors import SelectorNotFound


class HarnessFailures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pkg = "com.example.harness"
        self.folder = self.root / self.pkg
        self.folder.mkdir()
        self.bridge = Mock(spec=Bridge)
        self.bridge.find.side_effect = self.find
        self.bridge.clear_input.return_value = {"ok": True}
        self.bridge.click.return_value = {"ok": True}
        self.transcript = Mock()
        self.engine = HarnessEngine(self.bridge, str(self.root), self.transcript)

    @staticmethod
    def find(selector, pkg=None, timeout=None):
        if selector == "text@Missing":
            raise SelectorNotFound(selector)
        return [SimpleNamespace(res_id="present", text="Present", desc="",
                                cls="Button", center=(10, 20))]

    def run_flow(self, steps, dry_run=False, **fields):
        tool = {"name": "flow", "steps": steps, **fields}
        (self.folder / "harness.json5").write_text(json.dumps({
            "package": self.pkg, "trust": "confirmed", "tools": [tool],
        }), encoding="utf-8")
        return self.engine.run(self.pkg, "flow", dry_run=dry_run)

    def assert_failed(self, result):
        self.assertIs(result["ok"], False)
        self.assertEqual(len(result["steps"]), 1)
        self.assertIs(result["steps"][0]["ok"], False)
        self.assertIs(result["stale_marked"], True)
        state = json.loads((self.folder / "state.json").read_text(encoding="utf-8"))
        self.assertIn("flow", state["stale"])
        event, = self.transcript.log.call_args.args
        self.assertEqual(event, "harness_end")
        self.assertIs(self.transcript.log.call_args.kwargs["ok"], False)

    def test_failed_assert_stops_before_actions_and_postconditions(self):
        result = self.run_flow([
            {"action": "assert", "target": "exists(text@Missing)"},
            {"action": "click", "target": "text@Present"},
        ], postconditions=["exists(text@Present)"])
        self.assert_failed(result)
        self.bridge.click.assert_not_called()
        self.bridge.find.assert_called_once_with("text@Missing", self.pkg, timeout=0)
        self.assertIn("assert", result["steps"][0]["error"])

    def test_unsatisfied_back_until_stops_before_next_action(self):
        result = self.run_flow([
            {"action": "back_until", "target": "text@Missing", "max": 1},
            {"action": "click", "target": "text@Present"},
        ])
        self.assert_failed(result)
        self.bridge.back.assert_called_once_with()
        self.bridge.click.assert_not_called()
        self.assertEqual(result["steps"][0]["presses"], 1)

    def test_failed_action_preserves_result_and_stops_before_then_wait(self):
        failure = {"ok": False, "error": "input is not empty", "rounds": 8}
        self.bridge.clear_input.return_value = failure
        result = self.run_flow([
            {"action": "clear_input", "target": "text@Present",
             "then_wait": {"selector": "text@Present"}},
            {"action": "click", "target": "text@Present"},
        ])
        self.assert_failed(result)
        self.assertEqual(result["steps"][0]["result"], failure)
        self.assertEqual(result["steps"][0]["error"], failure["error"])
        self.bridge.find.assert_not_called()
        self.bridge.click.assert_not_called()

    def test_failed_action_without_message_still_marks_stale(self):
        self.bridge.clear_input.return_value = {"ok": False, "rounds": 8}
        result = self.run_flow([{"action": "clear_input", "target": "text@Present"}])
        self.assert_failed(result)
        self.assertTrue(result["steps"][0]["error"])

    def test_successful_steps_and_postcondition_stay_successful(self):
        result = self.run_flow([
            {"action": "assert", "target": "exists(text@Present)"},
            {"action": "clear_input", "target": "text@Present"},
            {"action": "click", "target": "text@Present"},
        ], postconditions=["exists(text@Present)"])
        self.assertIs(result["ok"], True)
        self.assertEqual(len(result["steps"]), 3)
        self.assertIs(result["postconditions"][0]["ok"], True)
        self.bridge.click.assert_called_once_with("text@Present", self.pkg, long_click=False)
        self.assertFalse((self.folder / "state.json").exists())

    def test_selector_exception_still_stops_and_marks_stale(self):
        error = SelectorNotFound("gone")
        self.bridge.click.side_effect = error
        result = self.run_flow([
            {"action": "click", "target": "text@Present"}, {"action": "home"},
        ])
        self.assert_failed(result)
        self.bridge.home.assert_not_called()
        self.assertEqual(result["steps"][0]["error"], str(error))

    def test_unsupported_action_still_stops_and_marks_stale(self):
        result = self.run_flow([{"action": "unsupported"}, {"action": "home"}])
        self.assert_failed(result)
        self.bridge.home.assert_not_called()

    def test_failed_postcondition_retains_existing_behavior(self):
        result = self.run_flow([{"action": "home"}],
                               postconditions=["exists(text@Missing)"])
        self.assertIs(result["ok"], False)
        self.assertIs(result["steps"][0]["ok"], True)
        self.assertIs(result["stale_marked"], True)
        self.assertIs(result["postconditions"][0]["ok"], False)

    def test_dry_run_assert_is_still_explicitly_skipped(self):
        result = self.run_flow([
            {"action": "assert", "target": "exists(text@Missing)"}, {"action": "home"},
        ], dry_run=True)
        self.assertIs(result["ok"], True)
        self.assertEqual(len(result["steps"]), 2)
        self.assertTrue(all(step["dry_run"] for step in result["steps"]))
        self.assertIn("note", result["steps"][0])
        self.bridge.find.assert_not_called()
        self.bridge.home.assert_not_called()
        self.assertFalse((self.folder / "state.json").exists())

    def test_dry_run_missing_target_fails_without_stale_or_device_actions(self):
        result = self.run_flow([
            {"action": "click", "target": "text@Missing"}, {"action": "home"},
        ], dry_run=True)
        self.assertIs(result["ok"], False)
        self.assertEqual(len(result["steps"]), 1)
        self.assertIs(result["steps"][0]["ok"], False)
        self.bridge.click.assert_not_called()
        self.bridge.home.assert_not_called()
        self.assertFalse((self.folder / "state.json").exists())
        self.assertNotIn("stale_marked", result)


if __name__ == "__main__":
    unittest.main()
