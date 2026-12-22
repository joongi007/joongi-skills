"""Synthetic fixtures only. Do not trigger real memory pressure."""

import unittest
from unittest.mock import patch

from joongi_hub.workspace_metrics import HubMemory, record, summarize


def history(values, restart=False, gap=False):
    data = {}
    for i, floor in enumerate([500, *values, 200]):
        for j in range(10):
            record(
                data,
                {
                    "time": 1000 + i * 300 + j * 30 + (300 if gap and i >= 3 else 0),
                    "memory_mib": floor + (j % 3) * 3,
                    "cpu": (i * 10 + j) * 1000,
                    "group": "second" if restart and i >= 3 else "first",
                },
            )
    return data


class GrowthTest(unittest.TestCase):
    def test_sustained_growth_holds_back_recommendations(self):
        data = history([100, 112, 125, 140])
        result = summarize([("running", data)], {"memory_mib": 1024, "cpu_millicores": 500})
        self.assertEqual(result["growth"]["floor_mib"], [100, 112, 125, 140])
        self.assertIn("memory_growth", result["flags"])
        self.assertIsNone(result["recommended"])

    def test_spike_warmup_small_change_restart_and_gap_are_not_alerts(self):
        for floors in ([150, 400, 150, 150], [150, 151, 152, 153], [500, 515, 530, 540]):
            self.assertIsNone(history(floors)["growth"])
        for option in ("restart", "gap"):
            self.assertIsNone(history([100, 120, 140, 160], **{option: True})["growth"])

    def test_self_sample_is_optional_cached_and_reset(self):
        watcher = HubMemory()
        with patch(
            "joongi_hub.workspace_metrics.Path.read_text", return_value="VmRSS:  4096 kB\n"
        ) as read:
            self.assertIsNone(watcher.sample(False))
            read.assert_not_called()
            self.assertEqual(watcher.sample(True)["rss_mib"], 4)
            watcher.sample(True)
            self.assertEqual(read.call_count, 1)
            watcher.sample(False)
            self.assertFalse(watcher.history)
            read.side_effect = FileNotFoundError
            self.assertIsNone(watcher.sample(True))
