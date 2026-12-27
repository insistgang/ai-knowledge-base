"""Tests for the MCP server's canonical knowledge view."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_knowledge_server as server


def _article(article_id: str, url: str, collected_at: str) -> dict:
    """Build one MCP-readable article."""
    return {
        "id": article_id,
        "title": article_id,
        "source": "github-trending",
        "source_url": url,
        "collected_at": collected_at,
        "summary": "agent workflow",
        "analysis": {"relevance_score": 8, "reason": "useful", "tech_highlights": []},
        "tags": ["agent"],
        "status": "reviewed",
    }


class MCPServerCanonicalViewTest(unittest.TestCase):
    """Verify MCP tools expose canonical counts and exact tool names."""

    def setUp(self) -> None:
        server._articles = []
        server._articles_by_id = {}
        server._raw_article_count = 0

    def tearDown(self) -> None:
        server._articles = []
        server._articles_by_id = {}
        server._raw_article_count = 0

    def test_stats_reports_hidden_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            article_dir = Path(tmp)
            (article_dir / "old.json").write_text(
                json.dumps(_article(
                    "old",
                    "https://github.com/owner/repo",
                    "2026-08-01T00:00:00Z",
                )),
                encoding="utf-8",
            )
            (article_dir / "new.json").write_text(
                json.dumps(_article(
                    "new",
                    "https://github.com/OWNER/REPO/",
                    "2026-08-02T00:00:00Z",
                )),
                encoding="utf-8",
            )

            with patch.object(server, "ARTICLES_DIR", article_dir):
                stats = server.handle_knowledge_stats({})
                result = server.handle_get_article({"article_id": "new"})

        self.assertEqual(stats["raw_total_articles"], 2)
        self.assertEqual(stats["total_articles"], 1)
        self.assertEqual(stats["duplicates_hidden"], 1)
        self.assertEqual(result["id"], "new")

    def test_tools_list_uses_documented_stats_name(self) -> None:
        response = server.handle_request({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {},
        })

        names = {tool["name"] for tool in response["result"]["tools"]}
        self.assertEqual(
            names,
            {"search_articles", "get_article", "knowledge_stats"},
        )

    def test_search_matches_nfkc_text_across_supported_fields(self) -> None:
        article = _article("item-id-token", "https://example.test/url-token", "2026-08-01T00:00:00Z")
        article.update({
            "title": "Ｆｕｌｌｗｉｄｔｈ title-token",
            "source": "source-token",
            "status": "status-token",
            "summary": "summary-token",
            "tags": ["tag-token"],
            "highlights": ["highlight-token"],
            "risks": ["risk-token"],
            "reason": "reason-token",
            "audience": ["audience-token"],
            "analysis": {
                "relevance_score": 8,
                "reason": "analysis-reason-token",
                "tech_highlights": ["tech-token"],
                "risks": ["analysis-risk-token"],
            },
        })
        server._articles = [article]

        for keyword in (
            "fullwidth", "title-token", "source-token", "url-token",
            "status-token", "summary-token", "tag-token", "highlight-token",
            "risk-token", "tech-token", "analysis-risk-token", "reason-token",
            "analysis-reason-token", "audience-token", "item-id-token",
        ):
            with self.subTest(keyword=keyword):
                result = server.handle_search_articles({"keyword": keyword})
                self.assertEqual(result["matched_total"], 1)

    def test_search_combines_all_terms_exact_tag_min_score_and_limit_counts(self) -> None:
        articles = []
        for article_id, title, tags, score in (
            ("first", "alpha beta one", ["Ｔａｒｇｅｔ"], 9),
            ("second", "alpha only", ["target"], 8),
            ("third", "alpha only", ["target-extra"], 10),
            ("fourth", "beta only", ["target"], 9),
        ):
            article = _article(
                article_id,
                f"https://example.test/{article_id}",
                "2026-08-01T00:00:00Z",
            )
            article.update({
                "title": title,
                "tags": tags,
                "analysis": {"relevance_score": score, "reason": "", "tech_highlights": []},
            })
            articles.append(article)
        server._articles = articles

        default = server.handle_search_articles({"keyword": "alpha beta"})
        self.assertEqual(default["total"], 4)
        self.assertEqual(default["matched_total"], 4)
        self.assertEqual(
            [item["id"] for item in default["items"]],
            ["first", "second", "third", "fourth"],
        )
        self.assertEqual(
            [item["search_score"] for item in default["items"]],
            [1.0, 0.5, 0.5, 0.5],
        )

        filtered = server.handle_search_articles({
            "keyword": "alpha beta",
            "match_all": True,
            "tag": "target",
            "min_score": 9,
            "limit": 1,
        })
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["matched_total"], 1)
        self.assertEqual([item["id"] for item in filtered["items"]], ["first"])

        limited = server.handle_search_articles({
            "keyword": "alpha",
            "tag": "target",
            "min_score": 8,
            "limit": 1,
        })
        self.assertEqual(limited["total"], 1)
        self.assertEqual(limited["matched_total"], 2)

    def test_search_reports_empty_keyword_compatibility_and_validates_filters(self) -> None:
        server._articles = [_article("one", "https://example.test/one", "2026-08-01T00:00:00Z")]
        empty = server.handle_search_articles({"keyword": ""})
        self.assertEqual(empty["items"], [])
        self.assertEqual(empty["total"], 1)
        self.assertEqual(empty["matched_total"], 0)

        for params in (
            {"keyword": "agent", "match_all": "yes"},
            {"keyword": "agent", "tag": "  "},
            {"keyword": "agent", "min_score": 0},
            {"keyword": "agent", "min_score": True},
        ):
            with self.subTest(params=params), self.assertRaises(ValueError):
                server.handle_search_articles(params)

    def test_tools_list_documents_search_filters(self) -> None:
        response = server.handle_request({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        })
        search = next(
            tool for tool in response["result"]["tools"]
            if tool["name"] == "search_articles"
        )
        properties = search["inputSchema"]["properties"]
        self.assertEqual(set(properties), {"keyword", "limit", "match_all", "tag", "min_score"})
        self.assertEqual(properties["min_score"]["minimum"], 1)
        self.assertEqual(properties["min_score"]["maximum"], 10)


if __name__ == "__main__":
    unittest.main()
