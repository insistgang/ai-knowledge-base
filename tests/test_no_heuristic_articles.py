"""Ensure heuristic fallback analyses never enter formal articles/."""
from __future__ import annotations
import unittest
from pipeline.workflow_nodes import organize_node


class NoHeuristicArticlesTest(unittest.TestCase):
    def test_heuristic_fallback_not_organized_into_articles(self):
        state = {
            "raw_items": {"github": [{"name": "a/b", "url": "https://github.com/a/b"}]},
            "analyzed_items": {"github": [{"summary": "占位", "reason": "基于热度(100 stars)和标签()的启发式评分。"}]},
            "collected_at": "2026-12-29T15:00:00Z",
            "articles": {},
            "stats": {},
            "errors": [],
            "item_reviews": [{
                "source": "github", "eligible": True, "alignment_valid": True,
                "raw": {"name": "a/b", "url": "https://github.com/a/b"},
                "analysis": {"summary": "占位", "reason": "基于热度(100 stars)和标签()的启发式评分。"},
            }],
        }
        out = organize_node(state)
        self.assertEqual(out["articles"]["github"], [])


if __name__ == "__main__":
    unittest.main()
