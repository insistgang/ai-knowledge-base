"""Read the bundled knowledge corpus offline, without model dependencies."""
from __future__ import annotations

import argparse
import json
import sys

import mcp_knowledge_server as server


def main(argv: list[str] | None = None) -> int:
    """Query existing MCP handlers through a one-shot, read-only CLI.

    Args:
        argv: Optional command-line arguments for embedding and tests.

    Returns:
        Zero on success, one when an article ID does not exist.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--search",
        metavar="KEYWORDS",
        help="Search article text (NFKC-normalized, case-insensitive terms)",
    )
    group.add_argument("--article", metavar="ID", help="Read a complete article by ID")
    parser.add_argument("--limit", type=int, default=5, help="Search results, 1–50 (default: 5)")
    parser.add_argument(
        "--match-all",
        action="store_true",
        help="Require every whitespace-separated search term to match",
    )
    parser.add_argument("--tag", metavar="TAG", help="Require this exact article tag")
    parser.add_argument(
        "--min-score",
        type=int,
        metavar="1-10",
        help="Require this minimum article relevance score",
    )
    args = parser.parse_args(argv)
    if not 1 <= args.limit <= 50:
        parser.error("--limit must be between 1 and 50")
    if args.min_score is not None and not 1 <= args.min_score <= 10:
        parser.error("--min-score must be between 1 and 10")
    if args.tag is not None and not args.tag.strip():
        parser.error("--tag must be a non-empty string")
    has_search_filter = (
        args.match_all or args.tag is not None or args.min_score is not None
    )
    if has_search_filter and args.search is None:
        parser.error("--match-all, --tag and --min-score require --search")
    if args.search is not None:
        result = server.handle_search_articles({
            "keyword": args.search,
            "limit": args.limit,
            "match_all": args.match_all,
            "tag": args.tag,
            "min_score": args.min_score,
        })
    elif args.article is not None:
        result = server.handle_get_article({"article_id": args.article})
    else:
        result = server.handle_knowledge_stats({})
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return 1 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
