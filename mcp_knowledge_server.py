"""MCP Knowledge Base Server — JSON-RPC 2.0 over stdio.

Three tools:
    search_articles(keyword, limit=5)  – full-text search across articles
    get_article(article_id)            – retrieve a single article by id
    knowledge_stats()                  – summary statistics of the knowledge base

Run:
    python mcp_knowledge_server.py
    # Reads from stdin, writes JSON-RPC responses to stdout.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pipeline.article_store import normalized_tags, select_canonical_articles

ARTICLES_DIR = Path(__file__).resolve().parent / "knowledge" / "articles"

# ─── Article Cache ───────────────────────────────────────────────────
_articles: list[dict[str, Any]] = []
_articles_by_id: dict[str, dict[str, Any]] = {}
_raw_article_count = 0


def _load_articles() -> None:
    """Load a canonical, source-URL-deduplicated article view into memory."""
    global _articles, _articles_by_id, _raw_article_count
    if _articles:
        return
    raw_articles: list[dict[str, Any]] = []
    _articles_by_id = {}
    _raw_article_count = 0
    if not ARTICLES_DIR.is_dir():
        return
    for path in sorted(ARTICLES_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw_articles.append(data)
        except (json.JSONDecodeError, OSError):
            pass

    _raw_article_count = len(raw_articles)
    _articles = select_canonical_articles(raw_articles)
    for article in _articles:
        article_id = str(article.get("id", "")).strip()
        if article_id:
            _articles_by_id[article_id] = article


def _text_value(value: Any) -> str:
    """Convert searchable strings and string lists into searchable text."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(_text_value(item) for item in value)
    return ""


def _search_blob(article: dict[str, Any]) -> str:
    """Build normalized searchable text from the supported article fields."""
    analysis = article.get("analysis", {})
    if not isinstance(analysis, dict):
        analysis = {}
    fields = (
        article.get("title", ""),
        article.get("source", ""),
        article.get("source_url", ""),
        article.get("url", ""),
        article.get("status", ""),
        article.get("summary", ""),
        article.get("tags", []),
        article.get("highlights", []),
        article.get("risks", []),
        analysis.get("tech_highlights", []),
        analysis.get("highlights", []),
        analysis.get("risks", []),
        article.get("reason", ""),
        analysis.get("reason", ""),
        article.get("audience", []),
        article.get("id", ""),
    )
    text = " ".join(_text_value(value) for value in fields)
    return unicodedata.normalize("NFKC", text).lower()


def _score_item(article: dict[str, Any], tokens: list[str]) -> float:
    """Calculate the fraction of normalized query terms found in this article.

    Args:
        article: One canonical article.
        tokens: Normalized search terms prepared once per query.

    Returns:
        A score in [0, 1]. A full match means every term occurred.
    """
    if not tokens:
        return 0.0
    blob = _search_blob(article)
    return sum(term in blob for term in tokens) / len(tokens)


# ─── Tool Handlers ────────────────────────────────────────────────────

TOOL_SEARCH = "search_articles"
TOOL_GET = "get_article"
TOOL_STATS = "knowledge_stats"


def handle_search_articles(params: dict[str, Any]) -> dict[str, Any]:
    """Search normalized article text with optional exact tag and score filters.

    Args:
        params: Search arguments: keyword, limit, match_all, tag, and min_score.

    Returns:
        A ranked result page with display and pre-limit match counts.

    Raises:
        ValueError: If a filter has an unsupported type or value.
    """
    _load_articles()
    raw_keyword = params.get("keyword")
    if raw_keyword is None:
        raw_keyword = ""
    if not isinstance(raw_keyword, str):
        raise ValueError("keyword must be a string")
    keyword = raw_keyword.strip()
    limit = max(1, min(int(params.get("limit", 5)), 50))
    match_all = params.get("match_all", False)
    if not isinstance(match_all, bool):
        raise ValueError("match_all must be a boolean")

    raw_tag = params.get("tag")
    tag = None
    if raw_tag is not None:
        if not isinstance(raw_tag, str) or not raw_tag.strip():
            raise ValueError("tag must be a non-empty string")
        tag = unicodedata.normalize("NFKC", raw_tag.strip()).lower()

    min_score = params.get("min_score")
    if min_score is not None:
        if isinstance(min_score, bool) or not isinstance(min_score, int):
            raise ValueError("min_score must be an integer between 1 and 10")
        if not 1 <= min_score <= 10:
            raise ValueError("min_score must be between 1 and 10")

    if not keyword:
        return {"items": [], "total": len(_articles), "matched_total": 0}

    normalized_keyword = unicodedata.normalize("NFKC", keyword).lower()
    tokens = normalized_keyword.split()
    scored = []
    for article in _articles:
        if tag is not None and tag not in normalized_tags(article):
            continue
        if min_score is not None:
            analysis = article.get("analysis", {})
            relevance_score = (
                analysis.get("relevance_score") if isinstance(analysis, dict) else None
            )
            if (
                isinstance(relevance_score, bool)
                or not isinstance(relevance_score, (int, float))
                or relevance_score < min_score
            ):
                continue
        score = _score_item(article, tokens)
        if score > 0 and (not match_all or score == 1):
            scored.append((score, article))
    scored.sort(key=lambda x: x[0], reverse=True)

    results = []
    for score, article in scored[:limit]:
        results.append({
            "id": article.get("id"),
            "title": article.get("title"),
            "summary": article.get("summary"),
            "source": article.get("source"),
            "source_url": article.get("source_url"),
            "relevance_score": article.get("analysis", {}).get("relevance_score"),
            "tags": article.get("tags", []),
            "status": article.get("status"),
            "search_score": round(score, 2),
        })
    return {
        "items": results,
        "total": len(results),
        "matched_total": len(scored),
        "keyword": keyword,
    }


def handle_get_article(params: dict[str, Any]) -> dict[str, Any]:
    """Retrieve a single article by id."""
    _load_articles()
    article_id = (params.get("article_id") or "").strip()
    article = _articles_by_id.get(article_id)
    if article is None:
        return {"error": f"Article not found: {article_id}"}
    return article


def handle_knowledge_stats(_params: dict[str, Any]) -> dict[str, Any]:
    """Return summary statistics of the knowledge base."""
    _load_articles()
    sources: dict[str, int] = {}
    tags: dict[str, int] = {}
    scores: list[int] = []
    statuses: dict[str, int] = {}

    for a in _articles:
        src = a.get("source", "unknown")
        sources[src] = sources.get(src, 0) + 1

        for t in normalized_tags(a):
            tags[t] = tags.get(t, 0) + 1

        s = a.get("analysis", {}).get("relevance_score")
        if isinstance(s, (int, float)):
            scores.append(int(s))

        st = a.get("status", "unknown")
        statuses[st] = statuses.get(st, 0) + 1

    top_tags = sorted(tags.items(), key=lambda x: x[1], reverse=True)[:10]

    return {
        "total_articles": len(_articles),
        "raw_total_articles": _raw_article_count,
        "duplicates_hidden": max(0, _raw_article_count - len(_articles)),
        "by_source": sources,
        "by_status": statuses,
        "score_distribution": {
            "min": min(scores) if scores else 0,
            "max": max(scores) if scores else 0,
            "avg": round(sum(scores) / len(scores), 1) if scores else 0,
        },
        "top_tags": [{"tag": t, "count": c} for t, c in top_tags],
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


TOOL_DEFINITIONS = [
    {
        "name": TOOL_SEARCH,
        "description": (
            "搜索本地知识库文章。关键词按 NFKC 与小写规范化后以空白分词，"
            "可要求全部词命中，并组合精确标签和最低文章评分筛选。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {
                    "type": "string",
                    "description": (
                        "搜索关键词，NFKC 与小写规范化后按空白分词；"
                        "匹配标题、来源、URL、状态、摘要、标签、亮点、风险、理由、受众和 ID。"
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "返回结果数量上限，默认 5，最大 50。",
                    "default": 5,
                },
                "match_all": {
                    "type": "boolean",
                    "description": "为 true 时要求每个关键词词项都命中；默认 false，保留任一词命中。",
                    "default": False,
                },
                "tag": {
                    "type": "string",
                    "description": "可选的精确标签筛选；按 NFKC 和小写比较完整标签值。",
                },
                "min_score": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "description": "可选的文章最低 relevance_score，范围 1–10。",
                },
            },
            "required": ["keyword"],
        },
    },
    {
        "name": TOOL_GET,
        "description": "按 ID 获取单篇知识文章全文。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "article_id": {
                    "type": "string",
                    "description": "文章的 id 字段，如 github-20260429-001。",
                },
            },
            "required": ["article_id"],
        },
    },
    {
        "name": TOOL_STATS,
        "description": "获取知识库统计信息：总数、来源分布、评分分布、热门标签。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]

TOOL_HANDLERS = {
    TOOL_SEARCH: handle_search_articles,
    TOOL_GET: handle_get_article,
    TOOL_STATS: handle_knowledge_stats,
}

# ─── JSON-RPC 2.0 Dispatcher ──────────────────────────────────────────

SERVER_NAME = "ai-knowledge-base-mcp"
SERVER_VERSION = "0.1.0"


def make_response(id_: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def make_error(id_: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def handle_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """Dispatch a single JSON-RPC request. Returns None for notifications."""
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params", {})

    # ── initialize ──
    if method == "initialize":
        return make_response(req_id, {
            "protocolVersion": "2024-11-05",
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "capabilities": {"tools": {}},
        })

    # ── notifications (no id) ──
    if req_id is None:
        if method == "notifications/initialized":
            return None
        return None

    # ── tools/list ──
    if method == "tools/list":
        return make_response(req_id, {"tools": TOOL_DEFINITIONS})

    # ── tools/call ──
    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})
        handler = TOOL_HANDLERS.get(tool_name)
        if handler is None:
            return make_error(req_id, -32601, f"Unknown tool: {tool_name}")
        try:
            result = handler(arguments)
            return make_response(req_id, {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            })
        except (TypeError, ValueError) as exc:
            return make_error(req_id, -32602, str(exc))
        except Exception as exc:
            return make_error(req_id, -32603, f"Tool error: {exc}")

    # ── Unknown method ──
    return make_error(req_id, -32601, f"Method not found: {method}")


def main() -> int:
    """Run the MCP server via stdio JSON-RPC 2.0."""
    # Stderr for server logs, stdout for JSON-RPC
    log = sys.stderr

    log.write(f"[{SERVER_NAME} v{SERVER_VERSION}] Starting...\n")
    log.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            log.write(f"Invalid JSON: {line[:100]}\n")
            continue

        response = handle_request(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    log.write(f"[{SERVER_NAME}] Shutting down.\n")
    log.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
