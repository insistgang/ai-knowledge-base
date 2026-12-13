"""Exercise the real offline CLI without site-packages or external services."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class OfflineBrowseTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-S", str(ROOT / "browse.py"), *args],
            cwd=ROOT.parent, capture_output=True, text=True, timeout=15,
        )

    def test_stats_and_search_work_without_dependencies_from_another_directory(self):
        stats = self.run_cli()
        self.assertEqual(stats.returncode, 0, stats.stderr)
        self.assertGreater(json.loads(stats.stdout)["total_articles"], 0)
        search = self.run_cli("--search", "agent", "--limit", "1")
        self.assertEqual(search.returncode, 0, search.stderr)
        items = json.loads(search.stdout)["items"]
        self.assertEqual(len(items), 1)
        article = self.run_cli("--article", items[0]["id"])
        self.assertEqual(article.returncode, 0, article.stderr)
        self.assertEqual(json.loads(article.stdout)["id"], items[0]["id"])

    def test_missing_id_and_invalid_limit_have_actionable_exit_codes(self):
        missing = self.run_cli("--article", "nonexistent-offline-demo-id")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("error", json.loads(missing.stdout))
        invalid = self.run_cli("--search", "agent", "--limit", "0")
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("between 1 and 50", invalid.stderr)
