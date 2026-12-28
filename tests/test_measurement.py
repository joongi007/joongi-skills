"""A successful tool call must reach the synthetic receiver exactly once."""

import json
import unittest
from unittest.mock import patch

from scripts.measure_hub_tokens import MODES, measure


def count(value):
    return len(json.dumps(value))


class Measurement(unittest.TestCase):
    def test_consent_and_receipt(self):
        for mode in MODES:
            for decision, answer, status, calls in [
                ("approve", "found", "completed", 1),
                ("approve", "other", "failed", 1),
                ("deny", "found", "denied", 0),
                ("wait", "found", "pending", 0),
            ]:
                with self.subTest(mode=mode, decision=decision, answer=answer):
                    row = measure(1, mode, count, decision=decision, answer=answer)
                    self.assertEqual(row[3:], (status, calls))
                    self.assertGreater(row[2], row[1])

    def test_missing_decision_is_not_a_denial(self):
        with patch("joongi_hub.tool_policy.ToolPolicy.decide"):
            self.assertEqual(measure(1, "compact", count, decision="deny")[3:], ("failed", 0))

    def test_direct_and_local(self):
        self.assertEqual(measure(1, "direct", count)[3:], ("completed", 1))
        self.assertEqual(measure(0, "compact", count)[3:], ("completed", 0))
