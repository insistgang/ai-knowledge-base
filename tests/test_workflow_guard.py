"""Tests for data-based retry-only guard (scripts/workflow_guard.py)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import workflow_guard as g  # noqa: E402


def write_raw(raw_dir: Path, fname: str, collected_at: str, n: int, prefix: str = "r") -> None:
    items = [{"name": f"{prefix}/repo{i}", "url": f"https://github.com/{prefix}/repo{i}"} for i in range(n)]
    (raw_dir / fname).write_text(json.dumps({"source": "github", "collected_at": collected_at, "items": items}), encoding="utf-8")


class DataGuardTest(unittest.TestCase):
    def test_skips_when_today_has_10_raw_even_if_zero_new_articles(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # 15:00 UTC = 23:00 Shanghai on 2026-12-29
            write_raw(d, "github-2026-12-29.json", "2026-12-29T15:00:00Z", 10)
            skipped, reason = g.evaluate("schedule", d, today="2026-12-29")
            self.assertTrue(skipped)
            self.assertIn("0 raw"[:0] + "10", reason)

    def test_runs_when_today_has_fewer_than_10_raw(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            write_raw(d, "github-2026-12-29.json", "2026-12-29T02:00:00Z", 4)
            skipped, _ = g.evaluate("schedule", d, today="2026-12-29")
            self.assertFalse(skipped)

    def test_yesterday_raw_does_not_count_as_today(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # 12-28 16:30 UTC = 12-29 00:30 SH -> counts as 12-29
            write_raw(d, "github-2026-12-28.json", "2026-12-28T16:30:00Z", 6, prefix="late")
            # 12-28 14:00 UTC = 12-28 22:00 SH -> does not count
            write_raw(d, "github-2026-12-28b.json", "2026-12-28T14:00:00Z", 10, prefix="old")
            skipped, _ = g.evaluate("schedule", d, today="2026-12-29")
            self.assertFalse(skipped)
            # plus 4 more late-night items -> reaches 10 -> skips
            write_raw(d, "github-2026-12-29.json", "2026-12-29T00:30:00Z", 4, prefix="morning")
            skipped2, _ = g.evaluate("schedule", d, today="2026-12-29")
            self.assertTrue(skipped2)

    def test_manual_dispatch_not_blocked_by_guard(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            write_raw(d, "github-2026-12-29.json", "2026-12-29T15:00:00Z", 10)
            skipped, _ = g.evaluate("workflow_dispatch", d, today="2026-12-29")
            self.assertFalse(skipped)

    def test_merged_utc_file_spanning_two_shanghai_days_counts_per_run(self):
        from unittest.mock import patch
        from pipeline.pipeline import save_raw

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            day1_items = [
                {"name": f"d1/repo{i}", "url": f"https://github.com/d1/repo{i}"}
                for i in range(4)
            ]
            day2_items = [
                {"name": f"d2/repo{i}", "url": f"https://github.com/d2/repo{i}"}
                for i in range(10)
            ]
            with patch("pipeline.pipeline.KNOWLEDGE_RAW", d):
                # 2027-01-01 10:00 UTC = 2027-01-01 18:00 Asia/Shanghai
                save_raw("github", "2027-01-01T10:00:00Z", day1_items)
                # 2027-01-01 16:05 UTC = 2027-01-02 00:05 Asia/Shanghai (same UTC file!)
                save_raw("github", "2027-01-01T16:05:00Z", day2_items)

            skip_day1, _ = g.evaluate("schedule", d, today="2027-01-01")
            skip_day2, reason_day2 = g.evaluate("schedule", d, today="2027-01-02")
            self.assertFalse(skip_day1)
            self.assertTrue(skip_day2)
            self.assertIn("10", reason_day2)


if __name__ == "__main__":
    unittest.main()
