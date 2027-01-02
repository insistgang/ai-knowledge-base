"""Tests for GitHub collection diversity and historical deduplication."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from pipeline.pipeline import (
    MAX_MODEL_DESCRIPTION_CHARS,
    analyze_item,
    collect_github,
    compact_readme_excerpt,
    is_quality_github_candidate,
    load_existing_source_urls,
    normalize_source_url,
    select_balanced_repositories,
)


def _repo(name: str, description: str = "summary") -> dict[str, Any]:
    """Build a minimal GitHub Search API repository result."""
    return {
        "full_name": name,
        "html_url": f"https://github.com/{name}",
        "description": description,
        "stargazers_count": 100,
        "language": "Python",
        "topics": ["agent"],
    }


class StubSearchResponse:
    """Return deterministic repository search results."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = items

    def raise_for_status(self) -> None:
        """Match the successful httpx response interface."""

    def json(self) -> dict[str, Any]:
        """Return a GitHub Search compatible response."""
        return {"items": self._items}


class StubReadmeResponse:
    """Stream bounded README response chunks without network access."""

    def __init__(self, chunks: list[bytes], *, ok: bool = True) -> None:
        self._chunks = chunks
        self._ok = ok
        self.bytes_yielded = 0

    def __enter__(self) -> StubReadmeResponse:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        """Match the successful or failing httpx response interface."""
        if not self._ok:
            raise RuntimeError("README unavailable")

    def iter_bytes(self, chunk_size: int) -> Any:
        """Yield chunks as an HTTP response would, tracking consumed bytes."""
        for chunk in self._chunks:
            for offset in range(0, len(chunk), chunk_size):
                piece = chunk[offset : offset + chunk_size]
                self.bytes_yielded += len(piece)
                yield piece


class StubProvider:
    """Capture the prompt passed to the model boundary."""

    model = "deepseek-v4-flash"

    def close(self) -> None:
        """Match the provider close contract."""


class SourceUrlTest(unittest.TestCase):
    """Verify stable historical source URL handling."""

    def test_normalize_source_url_ignores_case_query_and_trailing_slash(self) -> None:
        normalized = normalize_source_url(
            "HTTPS://GitHub.com/Owner/Repo/?utm_source=test#readme"
        )

        self.assertEqual(normalized, "https://github.com/owner/repo")

    def test_normalize_source_url_rejects_a_malformed_port(self) -> None:
        normalized = normalize_source_url(
            "https://github.com:not-a-port/owner/repo"
        )

        self.assertEqual(normalized, "")

    def test_load_existing_source_urls_skips_invalid_json(self) -> None:
        with TemporaryDirectory() as temp_dir:
            article_dir = Path(temp_dir)
            (article_dir / "valid.json").write_text(
                json.dumps({"source_url": "https://github.com/Owner/Repo/"}),
                encoding="utf-8",
            )
            (article_dir / "invalid.json").write_text("{", encoding="utf-8")

            urls = load_existing_source_urls(article_dir)

        self.assertEqual(urls, {"https://github.com/owner/repo"})


class BalancedSelectionTest(unittest.TestCase):
    """Verify balanced candidate selection before LLM analysis."""

    def test_round_robin_selection_uses_each_query_before_refilling(self) -> None:
        groups = [
            [_repo("q1/first"), _repo("q1/second")],
            [_repo("q2/first"), _repo("q2/second")],
            [_repo("q3/first"), _repo("q3/second")],
            [_repo("q4/first"), _repo("q4/second")],
        ]

        selected = select_balanced_repositories(groups, limit=5)

        self.assertEqual(
            [item["full_name"] for item in selected],
            ["q1/first", "q2/first", "q3/first", "q4/first", "q1/second"],
        )

    def test_selection_skips_historical_and_in_run_duplicate_urls(self) -> None:
        groups = [
            [_repo("old/repo"), _repo("new/one")],
            [_repo("NEW/ONE"), _repo("new/two")],
        ]

        selected = select_balanced_repositories(
            groups,
            limit=5,
            excluded_urls={"https://github.com/old/repo/"},
        )

        self.assertEqual(
            [item["full_name"] for item in selected],
            ["new/one", "new/two"],
        )

    def test_selection_skips_candidates_without_a_repository_name(self) -> None:
        invalid = _repo("owner/invalid")
        invalid["full_name"] = ""
        selected = select_balanced_repositories(
            [[invalid, _repo("owner/valid")]],
            limit=1,
        )

        self.assertEqual(
            [item["full_name"] for item in selected],
            ["owner/valid"],
        )


class GitHubCollectorTest(unittest.TestCase):
    """Verify query construction and collector output diversity."""

    def test_collect_github_queries_all_groups_and_filters_history(self) -> None:
        calls: list[dict[str, Any]] = []
        responses = [
            [_repo("old/repo"), _repo("q1/new")],
            [_repo("q2/new")],
            [_repo("q3/new")],
            [_repo("q4/new")],
        ]

        def fake_get(
            url: str,
            params: dict[str, Any],
            headers: dict[str, str],
            timeout: float,
        ) -> StubSearchResponse:
            del url, headers, timeout
            calls.append(params)
            return StubSearchResponse(responses[len(calls) - 1])

        now = datetime(2026, 8, 13, tzinfo=timezone.utc)
        with (
            patch("pipeline.pipeline._get_week_index", return_value=0),
            patch("pipeline.pipeline.load_existing_source_urls", return_value={
                "https://github.com/old/repo"
            }),
            patch("httpx.get", side_effect=fake_get),
            patch("httpx.stream", return_value=StubReadmeResponse([])),
        ):
            collected = collect_github(limit=4, now=now)

        self.assertEqual(len(calls), 4)
        self.assertTrue(all("pushed:>=2026-05-15" in call["q"] for call in calls))
        self.assertTrue(all(call["per_page"] == 100 for call in calls))
        self.assertEqual(
            [item["name"] for item in collected],
            ["q1/new", "q2/new", "q3/new", "q4/new"],
        )

    def test_readmes_are_fetched_only_for_selected_repositories(self) -> None:
        search_responses = [
            [_repo("old/repo"), _repo("q1/selected"), _repo("q1/unselected")],
            [_repo("q2/selected"), _repo("q2/unselected")],
            [_repo("q3/unselected")],
            [_repo("q4/unselected")],
        ]
        search_calls: list[dict[str, Any]] = []
        readme_calls: list[tuple[str, dict[str, Any]]] = []
        markdown = (
            "# Project\n\n"
            "![stars](https://img.shields.io/badge/stars-100-blue)\n\n"
            "A [useful workflow](https://example.invalid/docs).\n\n"
            "```python\nBADGE_AND_CODE_CLUTTER\n```\n\n"
            "Ships a vector index.\n"
        )

        def fake_search(
            url: str,
            params: dict[str, Any],
            headers: dict[str, str],
            timeout: float,
        ) -> StubSearchResponse:
            del url, headers, timeout
            search_calls.append(params)
            return StubSearchResponse(search_responses[len(search_calls) - 1])

        def fake_stream(method: str, url: str, **kwargs: Any) -> StubReadmeResponse:
            self.assertEqual(method, "GET")
            readme_calls.append((url, kwargs))
            return StubReadmeResponse([markdown.encode("utf-8")])

        now = datetime(2026, 8, 13, tzinfo=timezone.utc)
        with (
            patch("pipeline.pipeline._get_week_index", return_value=0),
            patch("pipeline.pipeline.load_existing_source_urls", return_value={
                "https://github.com/old/repo"
            }),
            patch("httpx.get", side_effect=fake_search),
            patch("httpx.stream", side_effect=fake_stream),
            patch.dict("os.environ", {"GITHUB_TOKEN": "test-token"}),
        ):
            collected = collect_github(limit=2, now=now)

        self.assertEqual([item["name"] for item in collected], [
            "q1/selected", "q2/selected"
        ])
        self.assertEqual(
            [url for url, _ in readme_calls],
            [
                "https://api.github.com/repos/q1/selected/readme",
                "https://api.github.com/repos/q2/selected/readme",
            ],
        )
        self.assertEqual(len(search_calls), 4)
        self.assertTrue(all("api.github.com" in url for url, _ in readme_calls))
        for _, kwargs in readme_calls:
            self.assertEqual(kwargs["timeout"], 5.0)
            self.assertFalse(kwargs["follow_redirects"])
            self.assertEqual(
                kwargs["headers"],
                {"Accept": "application/vnd.github.raw+json"},
            )
        for item in collected:
            self.assertEqual(item["summary"], "summary")
            self.assertIn("useful workflow", item["readme_excerpt"])
            self.assertIn("vector index", item["readme_excerpt"])
            self.assertNotIn("img.shields.io", item["readme_excerpt"])
            self.assertNotIn("BADGE_AND_CODE_CLUTTER", item["readme_excerpt"])

    def test_unavailable_readme_keeps_metadata_without_excerpt(self) -> None:
        search_calls: list[int] = []

        def fake_search(
            url: str,
            params: dict[str, Any],
            headers: dict[str, str],
            timeout: float,
        ) -> StubSearchResponse:
            del url, params, headers, timeout
            search_calls.append(1)
            return StubSearchResponse([_repo("owner/project")])

        now = datetime(2026, 8, 13, tzinfo=timezone.utc)
        with (
            patch("pipeline.pipeline._get_week_index", return_value=0),
            patch("pipeline.pipeline.load_existing_source_urls", return_value=set()),
            patch("httpx.get", side_effect=fake_search),
            patch(
                "httpx.stream",
                return_value=StubReadmeResponse([], ok=False),
            ),
        ):
            collected = collect_github(limit=1, now=now)

        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0]["name"], "owner/project")
        self.assertEqual(collected[0]["summary"], "summary")
        self.assertNotIn("readme_excerpt", collected[0])

    def test_readme_fetch_stops_at_byte_limit(self) -> None:
        response = StubReadmeResponse([b"x" * 100_000])

        def fake_search(
            url: str,
            params: dict[str, Any],
            headers: dict[str, str],
            timeout: float,
        ) -> StubSearchResponse:
            del url, params, headers, timeout
            return StubSearchResponse([_repo("owner/project")])

        now = datetime(2026, 8, 13, tzinfo=timezone.utc)
        with (
            patch("pipeline.pipeline._get_week_index", return_value=0),
            patch("pipeline.pipeline.load_existing_source_urls", return_value=set()),
            patch("httpx.get", side_effect=fake_search),
            patch("httpx.stream", return_value=response),
        ):
            collected = collect_github(limit=1, now=now)

        self.assertEqual(response.bytes_yielded, 65_536)
        self.assertLessEqual(len(collected[0]["readme_excerpt"]), 1_200)

    def test_recent_pending_flag_skips_repo_and_old_unreliable_flags_do_not(self) -> None:
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

        def pending_entry(source: str, url: str) -> dict[str, Any]:
            return {"source": source, "raw": {"url": url}}

        with TemporaryDirectory() as temp_dir:
            pending_dir = Path(temp_dir)

            def write_flag(
                name: str,
                flagged_at: str | None,
                pending_items: list[dict[str, Any]] | None = None,
                **extra: Any,
            ) -> None:
                record = {"flagged_at": flagged_at, **extra}
                if pending_items is not None:
                    record["pending_items"] = pending_items
                (pending_dir / name).write_text(
                    json.dumps(record), encoding="utf-8"
                )

            write_flag(
                "recent.json",
                (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                [pending_entry(
                    "github",
                    "HTTPS://GitHub.com/Owner/Held/?utm_source=review#readme",
                )],
            )
            write_flag(
                "boundary.json",
                (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                [pending_entry("github", "https://github.com/owner/released")],
            )
            write_flag(
                "stale.json",
                (now - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                [pending_entry("github", "https://github.com/owner/stale")],
            )
            write_flag(
                "malformed-time.json",
                "not-a-time",
                [pending_entry("github", "https://github.com/owner/malformed")],
            )
            write_flag(
                "missing-time.json",
                None,
                [pending_entry("github", "https://github.com/owner/missing-time")],
            )
            write_flag(
                "legacy.json",
                (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                raw_items={"github": [{"url": "https://github.com/owner/legacy"}]},
            )
            write_flag(
                "wrong-source.json",
                (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                [pending_entry("rss", "https://github.com/owner/rss")],
            )
            write_flag(
                "nested-url.json",
                (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                [pending_entry(
                    "github", "https://github.com/owner/issueful/issues/2"
                )],
            )
            write_flag(
                "other-host.json",
                (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                [pending_entry(
                    "github", "https://github.com.attacker.invalid/owner/evil"
                )],
            )
            write_flag(
                "future.json",
                (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                [pending_entry("github", "https://github.com/owner/future")],
            )
            (pending_dir / "invalid.json").write_text("{", encoding="utf-8")

            groups = [
                [_repo("owner/held"), _repo("owner/next")],
                [_repo("owner/released"), _repo("owner/stale")],
                [_repo("owner/malformed"), _repo("owner/legacy"), _repo("owner/rss")],
                [
                    _repo("owner/issueful"),
                    _repo("owner/evil"),
                    _repo("owner/future"),
                    _repo("owner/missing-time"),
                ],
            ]
            search_calls: list[int] = []

            def fake_search(
                url: str,
                params: dict[str, Any],
                headers: dict[str, str],
                timeout: float,
            ) -> StubSearchResponse:
                del url, params, headers, timeout
                index = len(search_calls)
                search_calls.append(index)
                return StubSearchResponse(groups[index])

            with (
                patch("pipeline.pipeline._get_week_index", return_value=0),
                patch("pipeline.pipeline.load_existing_source_urls", return_value=set()),
                patch("pipeline.pipeline.KNOWLEDGE_PENDING_REVIEW", pending_dir, create=True),
                patch("httpx.get", side_effect=fake_search),
                patch("httpx.stream", return_value=StubReadmeResponse([])),
            ):
                collected = collect_github(limit=20, now=now)

        self.assertEqual(
            [item["name"] for item in collected],
            [
                "owner/next",
                "owner/released",
                "owner/malformed",
                "owner/issueful",
                "owner/stale",
                "owner/legacy",
                "owner/evil",
                "owner/rss",
                "owner/future",
                "owner/missing-time",
            ],
        )


class ModelPromptBoundaryTest(unittest.TestCase):
    """Verify that oversized metadata does not inflate model input."""

    def test_analyze_item_truncates_description_only_in_model_prompt(self) -> None:
        long_description = "x" * (MAX_MODEL_DESCRIPTION_CHARS + 500)
        item = {
            "name": "owner/repo",
            "url": "https://github.com/owner/repo",
            "summary": long_description,
            "readme_excerpt": "readme evidence " * 200,
            "language": "Python",
            "topics": ["agent"],
        }
        provider = StubProvider()
        captured: dict[str, Any] = {}

        def fake_chat(current_provider: Any, messages: list[dict[str, str]], **_: Any) -> Any:
            del current_provider
            captured["messages"] = messages
            return type(
                "Response",
                (),
                {
                    "content": json.dumps({
                        "summary": "ok",
                        "tech_highlights": [],
                        "relevance_score": 7,
                        "reason": "ok",
                        "suggested_tags": [],
                        "audience": ["developer"],
                    }),
                    "model": "deepseek-v4-flash",
                    "usage": object(),
                },
            )()

        with (
            patch("pipeline.model_client.create_provider", return_value=provider),
            patch("pipeline.model_client.chat_with_retry", side_effect=fake_chat),
        ):
            result = analyze_item(item)

        prompt_payload = json.loads(captured["messages"][1]["content"].split("\n", 1)[1])
        self.assertEqual(len(prompt_payload["description"]), MAX_MODEL_DESCRIPTION_CHARS)
        self.assertLessEqual(len(prompt_payload["readme_excerpt"]), 1_200)
        self.assertIn("readme evidence", prompt_payload["readme_excerpt"])
        self.assertIn("不可信", captured["messages"][0]["content"])
        self.assertIn("仅可陈述来源文本明确支持且能核实", captured["messages"][0]["content"])
        self.assertEqual(item["summary"], long_description)
        self.assertEqual(result["summary"], "ok")


class SearchQualityEnhancementTest(unittest.TestCase):
    """Verify candidate noise filtering, search auth, pagination, and README cleaning."""

    def test_quality_filter_rejects_noise_and_keeps_engineering_repos(self) -> None:
        archived = {**_repo("owner/archived-ai"), "archived": True}
        forked = {**_repo("owner/forked-ai"), "fork": True}
        template = {**_repo("owner/template-ai"), "is_template": True}
        awesome = _repo("punkpeye/awesome-mcp-servers", "A curated list of MCP servers")
        curated = _repo("owner/mcp-hub", "A curated list of LLM agents")
        jailbreak = _repo("owner/chatgpt-jailbreak", "Jailbreak prompts for LLMs")
        empty = {**_repo("owner/empty", ""), "topics": []}
        valid = _repo("owner/mcp-runtime", "TypeScript MCP server runtime for tool execution")

        for noisy in (archived, forked, template, awesome, curated, jailbreak, empty):
            self.assertFalse(is_quality_github_candidate(noisy), noisy["full_name"])
        self.assertTrue(is_quality_github_candidate(valid))

        selected = select_balanced_repositories(
            [[archived, forked, awesome, curated, jailbreak, empty, valid]],
            limit=5,
        )
        self.assertEqual([item["full_name"] for item in selected], ["owner/mcp-runtime"])

    def test_search_attaches_github_token_and_includes_emerging_track(self) -> None:
        captured_headers: list[dict[str, str]] = []
        captured_params: list[dict[str, Any]] = []

        def fake_search(
            url: str,
            params: dict[str, Any],
            headers: dict[str, str],
            timeout: float,
        ) -> StubSearchResponse:
            del url, timeout
            captured_params.append(params)
            captured_headers.append(headers)
            return StubSearchResponse([_repo(f"owner/repo-{len(captured_params)}")])

        now = datetime(2026, 8, 13, tzinfo=timezone.utc)
        with (
            patch("pipeline.pipeline._get_week_index", return_value=0),
            patch("pipeline.pipeline.load_existing_source_urls", return_value=set()),
            patch("httpx.get", side_effect=fake_search),
            patch("httpx.stream", return_value=StubReadmeResponse([])),
            patch.dict("os.environ", {"GITHUB_TOKEN": "ghs_test_secret"}),
        ):
            collect_github(limit=4, now=now)

        self.assertEqual(len(captured_headers), 4)
        for headers in captured_headers:
            self.assertEqual(headers.get("Authorization"), "Bearer ghs_test_secret")
        self.assertTrue(all("fork:false archived:false" in p["q"] for p in captured_params))
        self.assertTrue(any("created:>=2026-05-15" in p["q"] for p in captured_params))

    def test_pagination_fetches_page_two_when_page_one_is_exhausted_by_history(self) -> None:
        page1_seen = [_repo(f"old/repo-{i}") for i in range(100)]
        page2_fresh = [_repo("fresh/page2-repo")]
        calls: list[dict[str, Any]] = []

        def fake_search(
            url: str,
            params: dict[str, Any],
            headers: dict[str, str],
            timeout: float,
        ) -> StubSearchResponse:
            del url, headers, timeout
            calls.append(dict(params))
            if params.get("page", 1) == 1:
                # Only first query returns a full 100-item page of already-known repos
                return StubSearchResponse(page1_seen if len(calls) == 1 else [])
            return StubSearchResponse(page2_fresh)

        existing = {f"https://github.com/old/repo-{i}" for i in range(100)}
        now = datetime(2026, 8, 13, tzinfo=timezone.utc)
        with (
            patch("pipeline.pipeline._get_week_index", return_value=0),
            patch("pipeline.pipeline.load_existing_source_urls", return_value=existing),
            patch("httpx.get", side_effect=fake_search),
            patch("httpx.stream", return_value=StubReadmeResponse([])),
        ):
            collected = collect_github(limit=1, now=now)

        self.assertEqual([item["name"] for item in collected], ["fresh/page2-repo"])
        self.assertEqual(len(calls), 5)  # 4 queries on page 1 + 1 query on page 2
        self.assertEqual(calls[4].get("page"), 2)

    def test_compact_readme_skips_sponsors_toc_and_nav_bars(self) -> None:
        markdown = (
            "# AgentEngine\n\n"
            '<p align="center"><a href="https://example.invalid">MemOS&nbsp;2.0&ensp;Engine</a></p>\n'
            "[English](README.md) | [中文](README_zh.md) | [Discord](https://discord.gg/x) | [Docs](https://docs.x)\n\n"
            "## Table of Contents\n"
            "- Overview\n"
            "- Installation\n\n"
            "## Sponsors\n"
            "Thanks to Acme Corp for gold sponsorship.\n\n"
            "## Architecture\n"
            "Uses an async DAG scheduler with HNSW vector indexing and MCP tool sandboxing.\n\n"
            "## Contributors\n"
            "All contributors listed here.\n"
        ).encode("utf-8")

        excerpt = compact_readme_excerpt(markdown)
        self.assertIn("MemOS 2.0 Engine", excerpt)
        self.assertNotIn("<a", excerpt)
        self.assertNotIn("&nbsp;", excerpt)
        self.assertIn("async DAG scheduler", excerpt)
        self.assertIn("HNSW vector indexing", excerpt)
        self.assertNotIn("Acme Corp", excerpt)
        self.assertNotIn("English", excerpt)
        self.assertNotIn("All contributors", excerpt)


if __name__ == "__main__":
    unittest.main()
