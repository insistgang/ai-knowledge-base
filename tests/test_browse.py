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
        result = json.loads(search.stdout)
        items = result["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(result["total"], 1)
        self.assertGreaterEqual(result["matched_total"], result["total"])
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

        invalid_score = self.run_cli("--search", "agent", "--min-score", "11")
        self.assertEqual(invalid_score.returncode, 2)
        self.assertIn("--min-score must be between 1 and 10", invalid_score.stderr)

        blank_tag = self.run_cli("--search", "agent", "--tag", "  ")
        self.assertEqual(blank_tag.returncode, 2)
        self.assertNotIn("Traceback", blank_tag.stderr)

        missing_search = self.run_cli("--tag", "rag")
        self.assertEqual(missing_search.returncode, 2)
        self.assertIn("require --search", missing_search.stderr)

    def test_search_filters_accept_combined_cli_options(self):
        initial = self.run_cli("--search", "agent", "--limit", "50")
        self.assertEqual(initial.returncode, 0, initial.stderr)
        items = json.loads(initial.stdout)["items"]
        candidate = next((item for item in items if item.get("tags")), None)
        self.assertIsNotNone(candidate, "Bundled corpus should include a tagged agent article")
        assert candidate is not None

        relevance_score = candidate.get("relevance_score")
        minimum_score = relevance_score if isinstance(relevance_score, int) else 1
        filtered = self.run_cli(
            "--search", candidate["title"],
            "--match-all",
            "--tag", candidate["tags"][0],
            "--min-score", str(minimum_score),
            "--limit", "1",
        )
        self.assertEqual(filtered.returncode, 0, filtered.stderr)
        result = json.loads(filtered.stdout)
        self.assertEqual(result["total"], 1)
        self.assertGreaterEqual(result["matched_total"], 1)
        self.assertEqual(result["items"][0]["id"], candidate["id"])
