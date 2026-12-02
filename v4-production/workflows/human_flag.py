"""Human Flag node — writes flagged items for manual review.

When the review/revision loop exceeds the iteration ceiling this node
persists the problem entries to ``knowledge/pending_review/`` so a human
can inspect and resolve them later.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pipeline.workflow_state import KBState

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PENDING_DIR = PROJECT_ROOT / "knowledge" / "pending_review"


def _flag_filename() -> str:
    """Generate a unique filename for the flag file."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"flag-{ts}-{uuid4().hex[:12]}.json"


def human_flag_node(state: KBState) -> KBState:
    """Write flagged analyses to ``knowledge/pending_review/`` and signal
    that human intervention is required.

    This node is the safety net when the ``review → revise`` loop
    exceeds the maximum allowed iterations.  Instead of looping forever
    it archives the current state for an operator to triage.

    Args:
        state: Current workflow state.

    Returns:
        Updated state with ``needs_human_review`` set and the flag
        file path appended to ``saved_paths``.
    """
    iteration = state.get("iteration", 0)
    errors = list(state.get("errors") or [])

    from workflows.reviewer import compact_decision, compact_review_record, review_items

    pending = state.get("pending_review_items")
    if pending is None or errors:
        pending = review_items(state)
        by_source_position = {(item["source"], item["source_index"]): item
                              for item in pending}
        for source, raw_items in (state.get("raw_items") or {}).items():
            for offset, raw in enumerate(raw_items):
                candidate = by_source_position.get((source, offset))
                if candidate is None:
                    pending.append({"index": len(pending) + 1, "source": source,
                                    "source_index": offset, "raw": raw, "analysis": {},
                                    "alignment_valid": False,
                                    "issue": "No aligned analysis available for collected item"})
                elif not candidate.get("raw"):
                    candidate["raw"] = raw
    # Legacy lists represent the held subset; source evidence lives only on
    # the corresponding pending candidate, never in feedback/history copies.
    analyses = [item.get("analysis", {}) for item in pending]
    pending = [{**compact_decision(item), "raw": item.get("raw", {}),
                "analysis": item.get("analysis", {})} for item in pending]
    public_paths = []
    for saved in state.get("saved_paths", []):
        reference = Path(saved)
        if reference.is_absolute():
            try:
                reference = reference.resolve().relative_to(PROJECT_ROOT.resolve())
            except ValueError:
                continue
        if ".." not in reference.parts:
            public_paths.append(reference.as_posix())
    payload = {
        "schema_version": 2,
        "collected_at": state.get("collected_at"),
        "sources": state.get("sources", []),
        "pending_items": pending,
        "review_history": [compact_review_record(record)
                           for record in state.get("review_history", [])],
        "saved_paths": public_paths,
        "flagged_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "iteration": iteration,
        "analyses_count": len(analyses),
        "analyses": analyses,
        "review_feedback": compact_review_record(state.get("review_feedback", {})),
        "errors": errors,
    }

    path = PENDING_DIR / _flag_filename()
    if state.get("dry_run", False):
        logger.warning(
            "HumanFlag: dry-run would write %d analyses to %s",
            len(analyses),
            path,
        )
    else:
        PENDING_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        logger.warning(
            "HumanFlag: written %d analyses to %s for manual review",
            len(analyses),
            path,
        )

    saved_paths: list[str] = list(state.get("saved_paths") or [])
    saved_paths.append(str(path))

    return {
        **state,  # type: ignore[typeddict-item]
        "needs_human_review": True,
        "saved_paths": saved_paths,
    }
