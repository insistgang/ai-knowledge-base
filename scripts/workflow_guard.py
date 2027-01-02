#!/usr/bin/env python3
"""Guard for retry-only scheduling based on on-disk raw data, not run status.

Rule:
- Only applies when EVENT_NAME == "schedule" (manual dispatch still allowed).
- If today (Asia/Shanghai date) already has >= 10 unique GitHub repo URLs in
  knowledge/raw, skip subsequent scheduled slots.
- Supports per-run timestamps (``runs``) inside merged UTC-day raw files so
  late-night Shanghai runs (UTC >= 16:00) are attributed to the correct
  Shanghai date.
- Zero-new-article runs do NOT count as failures once today has its raw
  candidates.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")
TARGET_RAW_COUNT = 10


def today_shanghai(now: datetime | None = None) -> str:
    """Return today's YYYY-MM-DD date string in Asia/Shanghai."""
    override = os.environ.get("AI_KB_TODAY_SH", "").strip()
    if override:
        return override
    now = now or datetime.now(timezone.utc)
    return now.astimezone(SH).strftime("%Y-%m-%d")


def _norm(url: str) -> str:
    """Normalize a GitHub repository URL for set deduplication."""
    return (url or "").strip().lower().rstrip("/")


def _shanghai_day(timestamp: str | None) -> str | None:
    """Convert an ISO-8601 timestamp to an Asia/Shanghai YYYY-MM-DD date."""
    raw = str(timestamp or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(SH).strftime("%Y-%m-%d")


def today_raw_url_count(raw_dir: Path, today: str) -> int:
    """Count unique GitHub repo URLs collected on ``today`` (Asia/Shanghai)."""
    urls: set[str] = set()
    if not raw_dir.exists():
        return 0
    for f in raw_dir.glob("github-*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(d, dict):
            continue

        runs = d.get("runs")
        if isinstance(runs, list) and runs:
            for run in runs:
                if not isinstance(run, dict):
                    continue
                if _shanghai_day(run.get("collected_at")) != today:
                    continue
                for raw_url in run.get("urls") or []:
                    u = _norm(str(raw_url or ""))
                    if u:
                        urls.add(u)
            continue

        day = _shanghai_day(d.get("collected_at"))
        if day is None:
            # Fallback: filename date for legacy records lacking collected_at
            day = f.stem.replace("github-", "")[:10]
        if day != today:
            continue
        for it in d.get("items") or []:
            u = _norm(str((it or {}).get("url") or ""))
            if u:
                urls.add(u)
    return len(urls)


def evaluate(
    event_name: str,
    raw_dir: Path,
    today: str | None = None,
    target: int = TARGET_RAW_COUNT,
) -> tuple[bool, str]:
    """Decide whether the current workflow invocation should be skipped."""
    today = today or today_shanghai()
    if event_name != "schedule":
        return (
            False,
            f"event={event_name}: guard only applies to schedule (manual run allowed)",
        )
    n = today_raw_url_count(raw_dir, today)
    if n >= target:
        return (
            True,
            f"today {today} (Shanghai) already has {n} unique raw candidates "
            f"(>= {target}); skip subsequent slots (incl. zero-new-article case)",
        )
    return (
        False,
        f"today {today} (Shanghai) has only {n} raw candidates (< {target}); "
        "run retry collection",
    )


def main() -> int:
    """CLI entry point writing ``skipped=true|false`` to GITHUB_OUTPUT."""
    event_name = os.environ.get("EVENT_NAME", "schedule")
    root = Path(__file__).resolve().parent.parent
    raw_dir = root / "knowledge" / "raw"
    skipped, reason = evaluate(event_name, raw_dir)
    print(reason)
    out = os.environ.get("GITHUB_OUTPUT", "")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write("skipped=" + ("true" if skipped else "false") + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
