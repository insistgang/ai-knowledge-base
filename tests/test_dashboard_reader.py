"""Test the offline artifact consumed by the reader and the OPS workbench."""

from __future__ import annotations

import json
import re
from pathlib import Path

from reports.generate_dashboard import generate_dashboard


def build_page(tmp_path: Path, items: list[dict]) -> tuple[str, dict]:
    """Render a custom article set and extract it with the OPS script contract."""
    source = tmp_path / "articles"
    source.mkdir()
    for index, item in enumerate(items):
        (source / f"{index}.json").write_text(json.dumps(item), encoding="utf-8")
    target = tmp_path / "dashboard.html"
    generate_dashboard(source, target, tmp_path / "metrics")
    assert target.read_bytes() == (tmp_path / "index.html").read_bytes()
    original = target.read_bytes()
    generate_dashboard(source, target, tmp_path / "metrics")
    assert original == target.read_bytes()
    page = original.decode()
    match = re.search(r'<script id="dashboard-data" type="application/json">(.*?)</script>', page, re.S)
    assert match
    return page, json.loads(match[1])


def test_canonical_counts_and_literal_summary(tmp_path):
    summary = "A </script> & <b> __DATA__ __STYLE__ __GENERATED_AT__"
    old = {"id": "old", "source_url": "https://github.com/One/Two/", "collected_at": "2026-01-01T09:00:00Z"}
    new = dict(old, id="new", collected_at="2026-02-01T12:00:00Z", summary=summary)
    page, payload = build_page(tmp_path, [old, new])
    assert [(row["id"], row["summary"]) for row in payload["articles"]] == [("new", summary)]
    assert summary not in page
    assert payload["stats"]["raw_total"] == 2
    assert payload["stats"]["duplicates_hidden"] == 1
    assert payload["stats"]["total"] == 1
    assert str(tmp_path) not in page


def test_empty_offline_view_does_not_require_network(tmp_path):
    page, payload = build_page(tmp_path, [])
    assert payload["articles"] == []
    assert payload["stats"]["raw_total"] == 0
    assert not payload["cost"]["available"]
    assert '<script src=' not in page and 'rel="stylesheet"' not in page
    assert 'id="reader"' in page
    assert 'id="query"' in page


def test_topic_counts_match_exact_search_without_rewriting_saved_tags(tmp_path):
    from mcp_knowledge_server import handle_knowledge_stats, handle_search_articles
    from unittest.mock import patch

    items = [
        {"id": "a", "tags": ["rag", "ＲＡＧ"], "title": "One"},
        {"id": "b", "tags": ["RAG"], "title": "Two"},
        {"id": "c", "tags": ["storage"], "title": "Three"},
    ]
    _, data = build_page(tmp_path, items)
    assert data["stats"]["tag_counts"]["rag"] == 2
    assert data["stats"]["top_tags"][0] == ["rag", 2]
    assert next(row for row in data["articles"] if row["id"] == "a")["tags"] == ["rag", "ＲＡＧ"]
    with patch("mcp_knowledge_server._articles", items):
        assert handle_knowledge_stats({})["top_tags"][0] == {"tag": "rag", "count": 2}
        result = handle_search_articles({"keyword": "rag", "tag": "ＲＡＧ"})
        assert result["matched_total"] == 2
