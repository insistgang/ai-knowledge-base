"""Generate a static HTML dashboard from knowledge article JSON files."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pipeline.article_store import normalized_tags, select_canonical_articles

logger = logging.getLogger(__name__)

ARTICLES_DIR = PROJECT_ROOT / "knowledge" / "articles"
METRICS_DIR = PROJECT_ROOT / "knowledge" / "metrics"
TEMPLATE_DIR = PROJECT_ROOT / "dashboard"
DEFAULT_OUTPUT = PROJECT_ROOT / "reports" / "dashboard.html"


def parse_datetime(value: str) -> datetime:
    """Parse an ISO datetime string, falling back to epoch on invalid input."""
    if not value:
        return datetime.fromtimestamp(0, tz=timezone.utc)

    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        logger.warning("Invalid datetime: %s", value)
        return datetime.fromtimestamp(0, tz=timezone.utc)


def safe_score(value: Any) -> int:
    """Normalize a relevance score into the 0-10 range."""
    try:
        score = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, min(10, score))


def normalize_list(value: Any) -> list[str]:
    """Normalize a JSON value into a clean list of strings."""
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def safe_float(value: Any) -> float:
    """Normalize a JSON value into a float."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _load_view(articles_dir: Path) -> tuple[list[dict[str, Any]], int]:
    """Normalize public article fields and collapse historical URL duplicates.

    Args:
        articles_dir: Directory of article records, excluding raw and pending files.

    Returns:
        Newest-first canonical rows and the number of input records before folding.
    """
    articles: list[dict[str, Any]] = []

    for path in sorted(articles_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("Skipping invalid JSON: %s", path)
            continue

        if not isinstance(raw, dict):
            logger.warning("Skipping non-object article: %s", path)
            continue
        analysis = raw.get("analysis") if isinstance(raw.get("analysis"), dict) else {}
        collected_at = str(raw.get("collected_at", ""))
        score = safe_score(analysis.get("relevance_score"))

        articles.append({
            "id": str(raw.get("id", path.stem)),
            "file": str(path.relative_to(PROJECT_ROOT)) if path.is_relative_to(PROJECT_ROOT) else path.name,
            "title": str(raw.get("title", "Untitled")),
            "source": str(raw.get("source", "unknown")),
            "source_url": str(raw.get("source_url", "")),
            "collected_at": collected_at,
            "date": collected_at[:10] if collected_at else "unknown",
            "summary": str(raw.get("summary", "")),
            "score": score,
            "reason": str(analysis.get("reason", "")),
            "tech_highlights": normalize_list(analysis.get("tech_highlights")),
            "risks": normalize_list(analysis.get("risks")),
            "tags": normalize_list(raw.get("tags")),
            "audience": normalize_list(raw.get("audience")),
            "status": str(raw.get("status", "draft")),
        })

    raw_total = len(articles)
    articles = select_canonical_articles(articles)
    articles.sort(
        key=lambda item: (parse_datetime(item["collected_at"]), item["score"]),
        reverse=True,
    )
    return articles, raw_total


def load_articles(articles_dir: Path) -> list[dict[str, Any]]:
    """Return the canonical article view used by the public dashboard."""
    return _load_view(articles_dir)[0]


def empty_cost_metrics() -> dict[str, Any]:
    """Return the default cost metrics payload when no metrics file exists."""
    return {
        "available": False,
        "date": "-",
        "generated_at": "-",
        "budget": {
            "budget_usd": 0.0,
            "current_cost_usd": 0.0,
            "remaining_usd": 0.0,
            "exceeded": False,
        },
        "total": {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
        },
        "runs": [],
    }


def normalize_cost_metrics(raw: dict[str, Any], path: Path) -> dict[str, Any]:
    """Normalize one cost metrics JSON payload for dashboard rendering."""
    budget = raw.get("budget") if isinstance(raw.get("budget"), dict) else {}
    total = raw.get("total") if isinstance(raw.get("total"), dict) else {}
    runs = raw.get("runs") if isinstance(raw.get("runs"), list) else []
    try:
        file_path = str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        file_path = path.name

    normalized_runs = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        normalized_runs.append({
            "source": str(run.get("source", "unknown")),
            "model": str(run.get("model", "unknown")),
            "calls": int(run.get("calls", 0) or 0),
            "prompt_tokens": int(run.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(run.get("completion_tokens", 0) or 0),
            "total_tokens": int(run.get("total_tokens", 0) or 0),
            "estimated_cost_usd": safe_float(run.get("estimated_cost_usd")),
        })

    return {
        "available": True,
        "file": file_path,
        "date": str(raw.get("date", path.stem.replace("cost-", ""))),
        "generated_at": str(raw.get("generated_at", "")),
        "budget": {
            "budget_usd": safe_float(budget.get("budget_usd")),
            "current_cost_usd": safe_float(budget.get("current_cost_usd")),
            "remaining_usd": safe_float(budget.get("remaining_usd")),
            "exceeded": bool(budget.get("exceeded", False)),
        },
        "total": {
            "calls": int(total.get("calls", 0) or 0),
            "prompt_tokens": int(total.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(total.get("completion_tokens", 0) or 0),
            "total_tokens": int(total.get("total_tokens", 0) or 0),
            "estimated_cost_usd": safe_float(total.get("estimated_cost_usd")),
        },
        "runs": normalized_runs,
    }


def load_latest_cost_metrics(metrics_dir: Path) -> dict[str, Any]:
    """Load the newest cost metrics file."""
    paths = sorted(metrics_dir.glob("cost-*.json"), reverse=True)
    for path in paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("Skipping invalid cost metrics JSON: %s", path)
            continue
        if not isinstance(raw, dict):
            logger.warning("Skipping non-object cost metrics JSON: %s", path)
            continue
        return normalize_cost_metrics(raw, path)

    return empty_cost_metrics()


def build_stats(articles: list[dict[str, Any]]) -> dict[str, Any]:
    """Build dashboard-level aggregate statistics."""
    source_counts = Counter(article["source"] for article in articles)
    tag_counts = Counter(
        tag for article in articles for tag in normalized_tags(article)
    )
    status_counts = Counter(article["status"] for article in articles)
    score_counts = Counter(article["score"] for article in articles)
    daily_counts: dict[str, int] = defaultdict(int)

    for article in articles:
        daily_counts[article["date"]] += 1

    latest_date = max(daily_counts.keys(), default="-")
    latest_count = daily_counts.get(latest_date, 0)
    total = len(articles)
    score_sum = sum(article["score"] for article in articles)

    return {
        "total": total,
        "latest_date": latest_date,
        "latest_count": latest_count,
        "avg_score": round(score_sum / total, 1) if total else 0,
        "high_score_count": sum(1 for article in articles if article["score"] >= 9),
        "source_counts": dict(source_counts),
        "status_counts": dict(status_counts),
        "score_counts": {str(score): score_counts.get(score, 0) for score in range(10, -1, -1)},
        "top_tags": tag_counts.most_common(16),
        "tag_counts": dict(tag_counts),
        "daily_counts": dict(sorted(daily_counts.items(), reverse=True)),
    }


def data_timestamp(articles: list[dict[str, Any]], cost_metrics: dict[str, Any]) -> str:
    """Return a stable timestamp based on the newest article or cost data."""
    timestamps = [
        parse_datetime(article["collected_at"])
        for article in articles
    ]
    cost_generated_at = str(cost_metrics.get("generated_at", ""))
    if cost_generated_at and cost_generated_at != "-":
        timestamps.append(parse_datetime(cost_generated_at))

    if not timestamps:
        return "-"

    latest = max(timestamps)
    return latest.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def json_for_script(payload: dict[str, Any]) -> str:
    """Keep arbitrary article text inside the script's JSON data block."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c"
    )


def render_html(payload: dict[str, Any]) -> str:
    """Build a standalone, offline page with the existing OPS data contract.

    Args:
        payload: Normalized public articles, metrics and snapshot metadata.

    Returns:
        Complete HTML. Insert corpus text last so it cannot act as a template.
    """
    template = (TEMPLATE_DIR / "page.html").read_text(encoding="utf-8")
    style = (TEMPLATE_DIR / "reader.css").read_text(encoding="utf-8")
    scripts = "\n".join(
        (TEMPLATE_DIR / name).read_text(encoding="utf-8")
        for name in ("catalog.js", "reader.js")
    )
    return (
        template.replace("__STYLE__", style)
        .replace("__SCRIPTS__", scripts)
        .replace("__DATA__", json_for_script(payload))
    )


def generate_dashboard(
    articles_dir: Path,
    output_path: Path,
    metrics_dir: Path = METRICS_DIR,
) -> Path:
    """Generate the dashboard HTML files and return the main output path."""
    articles, raw_total = _load_view(articles_dir)
    cost_metrics = load_latest_cost_metrics(metrics_dir)
    payload = {
        "generated_at": data_timestamp(articles, cost_metrics),
        "articles": articles,
        "stats": {
            **build_stats(articles),
            "raw_total": raw_total,
            "duplicates_hidden": raw_total - len(articles),
        },
        "cost": cost_metrics,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    html = render_html(payload)
    output_path.write_text(html, encoding="utf-8")

    index_path = output_path.parent / "index.html"
    if index_path != output_path:
        index_path.write_text(html, encoding="utf-8")
        logger.info("Generated index page: %s", index_path)

    logger.info("Generated dashboard: %s (%d articles)", output_path, len(articles))
    return output_path


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(description="Generate AI knowledge dashboard")
    parser.add_argument(
        "--articles-dir",
        type=Path,
        default=ARTICLES_DIR,
        help="Directory containing article JSON files",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Dashboard HTML output path",
    )
    parser.add_argument(
        "--metrics-dir",
        type=Path,
        default=METRICS_DIR,
        help="Directory containing cost metrics JSON files",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable DEBUG logging",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the dashboard generator."""
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    generate_dashboard(args.articles_dir, args.output, args.metrics_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
