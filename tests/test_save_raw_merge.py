"""Test that save_raw merges items by URL instead of overwriting same-day records."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.pipeline import save_raw


class SaveRawMergeTest(unittest.TestCase):
    def test_same_day_merge_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            raw_dir = Path(td)
            with patch("pipeline.pipeline.KNOWLEDGE_RAW", raw_dir):
                save_raw("github", "2026-12-29T00:10:00Z", [
                    {"name": "a/one", "url": "https://github.com/a/one"},
                    {"name": "a/two", "url": "https://github.com/a/two"},
                ])
                p = save_raw("github", "2026-12-29T01:10:00Z", [
                    {"name": "a/two", "url": "https://github.com/a/two/"},
                    {"name": "b/new", "url": "https://github.com/b/new"},
                ])
            data = json.loads(p.read_text(encoding="utf-8"))
            urls = [it["url"] for it in data["items"]]
            self.assertEqual(len(data["items"]), 3)
            self.assertIn("https://github.com/b/new", urls)
            self.assertEqual(data["collected_at"], "2026-12-29T00:10:00Z")

    def test_save_raw_empty_items_still_writes_initial(self):
        with tempfile.TemporaryDirectory() as td:
            with patch("pipeline.pipeline.KNOWLEDGE_RAW", Path(td)):
                p = save_raw("github", "2026-12-29T00:00:00Z", [])
            self.assertTrue(p.exists())


if __name__ == "__main__":
    unittest.main()
