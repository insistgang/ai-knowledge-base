"""KBState — typed definition of the knowledge-base pipeline workflow state.

This module provides the data structure that LangGraph nodes will read and
write.  It does *not* import langgraph; it only defines the shape of the
state dict so nodes can be built independently.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, TypedDict


class KBState(TypedDict, total=False):
    """Workflow state shared across all pipeline nodes.

    Fields are all optional at creation time so nodes can populate them
    incrementally.  Consumers should guard against missing keys with
    ``.get()`` or explicit ``key in state`` checks.
    """

    # ── Input / configuration ────────────────────────────────────────
    sources: list[str]
    """Data sources to collect from, e.g. ``['github']`` or ``['github', 'rss']``."""

    limit: int
    """Maximum items to collect per source."""

    provider: str | None
    """LLM provider for analysis (``deepseek``, ``qwen``, ``openai``, ``minimax``)."""

    analysis_depth: str
    """Analysis tier: ``normal`` or ``deep``."""

    dry_run: bool
    """Skip writing article files when ``True``."""

    # ── Timestamp ─────────────────────────────────────────────────────
    collected_at: str
    """ISO 8601 UTC timestamp set once at pipeline start."""

    # ── Intermediate data ─────────────────────────────────────────────
    raw_items: dict[str, list[dict[str, Any]]]
    """source name → list of raw collected items."""

    analyzed_items: dict[str, list[dict[str, Any]]]
    """source name → list of analysed item dicts."""

    articles: dict[str, list[dict[str, Any]]]
    """source name → list of standard-format article dicts."""

    # ── Review / quality gate ─────────────────────────────────────────
    review_status: str
    """Current review phase: ``pending`` → ``reviewed`` → ``passed`` | ``failed``."""

    review_findings: list[dict[str, Any]]
    """List of findings dicts from the Supervisor agent."""

    review_verified: bool
    """Whether the LLM review completed successfully instead of degrading."""

    # ── Outputs ───────────────────────────────────────────────────────
    saved_paths: list[str]
    """File-system paths where articles were written."""

    stats: dict[str, Any]
    """Aggregated metrics produced by the pipeline."""

    # ── Error tracking ────────────────────────────────────────────────
    errors: list[str]
    """Non-fatal error messages collected during execution."""

    # ── Planning / iteration control (Section 11+) ────────────────────
    plan: dict[str, Any]
    """Planner output: selected collection and review strategy."""

    analyses: list[dict[str, Any]]
    """Merged analysis results across sources (flat list)."""

    iteration: int
    """Current review/revision loop iteration."""

    max_iterations: int
    """Hard ceiling for the review → revise loop."""

    cost_tracker: dict[str, Any]
    """Running tally of token usage and API cost."""

    llm_cost_tracker: Any
    """In-memory CostTracker shared by analysis, review, revision, and save."""

    review_passed: bool
    """Whether the last review passed the quality gate."""

    review_feedback: dict[str, Any] | str
    """Structured feedback from the reviewer node."""

    item_reviews: list[dict[str, Any]]
    """Per-item scores and original source positions from the reviewer."""

    pending_review_items: list[dict[str, Any]]
    """Held or unverified items requiring an auditable recovery record."""

    review_history: list[dict[str, Any]]
    """Review and revision outcomes, including original failed analyses."""

    article_reviews: dict[str, dict[str, Any]]
    """Article ID to the exact item decision used during organization."""

    needs_human_review: bool
    """HumanFlag node sets this to ``True`` when the loop is exhausted."""


def create_initial_state(
    sources: list[str] | None = None,
    limit: int = 5,
    provider: str | None = None,
    analysis_depth: str = "normal",
    dry_run: bool = False,
) -> KBState:
    """Build a fresh KBState with sensible defaults.

    All mutable fields (lists, dicts) are newly created on each call so
    state objects cannot accidentally share references.
    """
    return KBState(
        sources=sources if sources is not None else ["github"],
        limit=limit,
        provider=provider,
        analysis_depth=analysis_depth,
        dry_run=dry_run,
        collected_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        raw_items={},
        analyzed_items={},
        articles={},
        review_status="pending",
        review_findings=[],
        review_verified=False,
        saved_paths=[],
        stats={},
        errors=[],
        plan={},
        analyses=[],
        iteration=0,
        max_iterations=3,
        cost_tracker={},
        llm_cost_tracker=None,
        review_passed=False,
        review_feedback={},
        needs_human_review=False,
    )
