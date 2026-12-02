"""Item-level review regression tests through the real workflow graph."""

import json
from unittest.mock import patch

import pytest

from pipeline.workflow_graph import build_workflow_graph
from pipeline.workflow_state import create_initial_state
from workflows.reviewer import SCORE_DIMENSIONS, review_node

USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "model": "test"}


def analysis(name):
    return {"summary": name, "tech_highlights": ["source detail"],
            "relevance_score": 8, "reason": "useful", "suggested_tags": ["agent"],
            "audience": ["developer"], "risks": []}


def scores(index, value):
    return {"index": index, "scores": dict.fromkeys(SCORE_DIMENSIONS, value),
            "issues": [], "overall_comment": "checked"}


def run_graph(tmp_path, responses, count=5, dry_run=False):
    """Keep graph, organizer, article and pending persistence real; stub network."""
    from pipeline import pipeline

    raw = [{"name": f"owner/repo-{i}", "url": f"https://example.com/{i}",
            "summary": f"source {i}", "readme_excerpt": f"source evidence {i}"}
           for i in range(count)]
    # Different group lengths expose accidental global-index/source-index reuse.
    groups = {"github": raw[:2], "rss": raw[2:]}
    pending = tmp_path / "pending"
    article_dir = tmp_path / "articles"
    raw_dir = tmp_path / "raw"
    metric_dir = tmp_path / "metrics"
    for directory in (article_dir, raw_dir, metric_dir):
        directory.mkdir()
    state = create_initial_state(sources=["github", "rss"], limit=5, dry_run=dry_run)
    with (
        patch("pipeline.workflow_nodes.COLLECTORS", {
            key: (lambda limit, items=items: items) for key, items in groups.items()
        }),
        patch("pipeline.workflow_nodes.analyze", side_effect=lambda source, items, **kw:
              [analysis(item["name"]) for item in items]),
        patch("workflows.reviewer.chat_json", side_effect=responses) as chat,
        patch("workflows.human_flag.PENDING_DIR", pending),
        patch.object(pipeline, "KNOWLEDGE_ARTICLES", article_dir),
        patch.object(pipeline, "KNOWLEDGE_RAW", raw_dir),
        patch("pipeline.workflow_nodes.save_cost_metrics", return_value=metric_dir / "cost.json"),
    ):
        result = build_workflow_graph().invoke(state, config={"recursion_limit": 30})
    articles = [json.loads(path.read_text()) for path in article_dir.glob("*.json")]
    flags = [json.loads(path.read_text()) for path in pending.glob("*.json")]
    return result, articles, flags, chat


def test_mixed_review_saves_only_passing_items_with_original_identity(tmp_path):
    response = {"items": [scores(5, 9), scores(2, 2), scores(4, 8), scores(1, 3), scores(3, 7)]}
    result, articles, flags, chat = run_graph(tmp_path, [(response, USAGE)])
    assert {article["source_url"] for article in articles} == {
        "https://example.com/2", "https://example.com/3", "https://example.com/4"}
    assert all(article["summary"] == f"owner/repo-{article['source_url'].rsplit('/', 1)[1]}"
               and article["status"] == "reviewed" for article in articles)
    assert len(flags) == 1
    assert [item["raw"]["url"] for item in flags[0]["pending_items"]] == [
        "https://example.com/0", "https://example.com/1"]
    assert result["needs_human_review"]
    assert result["review_status"] == "pass"
    assert chat.call_count == 1


def test_all_held_gets_one_revision_before_manual_queue(tmp_path):
    low = {"items": [scores(i, 4) for i in range(1, 6)]}
    revised = {"analyses": [{"index": i + 1, **analysis(f"revised {i}")} for i in range(5)]}
    result, articles, flags, chat = run_graph(
        tmp_path, [(low, USAGE), (revised, USAGE), (low, USAGE)])
    assert articles == []
    assert len(flags) == 1
    assert result["iteration"] == 2
    assert chat.call_count == 3
    prompt = json.loads(chat.call_args_list[1].kwargs["prompt"])
    assert prompt["items"][4]["evidence"]["readme_excerpt"] == "source evidence 4"
    assert len(flags[0]["pending_items"]) == 5


def test_revision_recovery_preserves_sources_when_responses_reordered(tmp_path):
    low = {"items": [scores(i, 4) for i in range(1, 6)]}
    revised = {"analyses": [{"index": i + 1, **analysis(f"revised {i}")} for i in reversed(range(5))]}
    high = {"items": [scores(i, 8) for i in range(1, 6)]}
    result, articles, flags, _ = run_graph(
        tmp_path, [(low, USAGE), (revised, USAGE), (high, USAGE)])
    assert len(articles) == 5
    assert flags == []
    assert result["iteration"] == 2
    assert all(article["summary"] == f"revised {article['source_url'].rsplit('/', 1)[1]}"
               for article in articles)


@pytest.mark.parametrize("feedback", [
    {"scores": dict.fromkeys(SCORE_DIMENSIONS, 9)},  # batch-wide score is ambiguous
    {"items": [scores(1, 9), scores(1, 9)]},  # duplicate indices
    {"items": [scores(1, True), scores(2, 11)]},
    {"items": [{"index": 1, "scores": {"relevance": 9}}, scores(2, "9")]},
    {"items": [scores(0, 9), scores(3, 9)]},
])
def test_invalid_or_missing_scores_never_approve_batch(feedback):
    state = create_initial_state()
    state["analyses"] = [analysis("one"), analysis("two")]
    with patch("workflows.reviewer.chat_json", return_value=(feedback, USAGE)):
        result = review_node(state)
    assert not result["review_passed"]
    assert not result["review_verified"]


def test_compact_review_batches_cover_every_item_and_bound_source_evidence():
    state = create_initial_state()
    state["raw_items"] = {"github": [
        {"name": f"repo-{i}", "url": f"https://example.com/{i}",
         "readme_excerpt": "x" * 20000} for i in range(7)]}
    state["analyzed_items"] = {"github": [analysis(str(i)) for i in range(7)]}
    state["analyses"] = state["analyzed_items"]["github"]
    with patch("workflows.reviewer.chat_json", side_effect=[
        ({"items": [scores(i, 8) for i in range(1, 6)]}, USAGE),
        ({"items": [scores(6, 8), scores(7, 8)]}, USAGE),
    ]) as chat:
        result = review_node(state)
    assert chat.call_count == 2
    assert result["review_feedback"]["_computed"]["reviewed_count"] == 7
    assert len(chat.call_args_list[0].kwargs["prompt"]) < 16000


def test_mixed_dry_run_writes_neither_articles_nor_pending(tmp_path):
    response = {"items": [scores(i, 8 if i == 3 else 4) for i in range(1, 6)]}
    result, articles, flags, _ = run_graph(tmp_path, [(response, USAGE)], dry_run=True)
    assert articles == flags == []
    assert result["needs_human_review"]


def test_initial_review_failure_keeps_drafts_and_audits_source_identities(tmp_path):
    result, articles, flags, _ = run_graph(tmp_path, [RuntimeError("offline")])
    assert len(articles) == 5
    assert all(article["status"] == "draft" for article in articles)
    assert not result["review_verified"]
    assert len(flags[0]["pending_items"]) == 5
    assert flags[0]["pending_items"][4]["issue"] == "LLM review failed: RuntimeError"


def test_review_failure_after_explicit_rejection_cannot_resurrect_drafts(tmp_path):
    low = {"items": [scores(i, 4) for i in range(1, 6)]}
    result, articles, flags, _ = run_graph(
        tmp_path, [(low, USAGE), RuntimeError("revision offline"), RuntimeError("review offline")])
    assert articles == []
    assert result["iteration"] == 2
    assert len(flags[0]["pending_items"]) == 5
    assert flags[0]["review_history"][1]["errors"] == ["Revision failed: RuntimeError"]


def test_group_insertion_order_cannot_cross_source_revision_identity():
    from workflows.reviser import revise_node

    state = create_initial_state(sources=["github", "rss"])
    state["raw_items"] = {"github": [{"name": "github", "url": "https://example.com/g"}],
                          "rss": [{"name": "rss", "url": "https://example.com/r"}]}
    state["analyzed_items"] = {"rss": [analysis("rss")], "github": [analysis("github")]}
    state["analyses"] = [analysis("github"), analysis("rss")]
    state["review_feedback"] = {"issues": [{"field": "summary"}]}
    with patch("workflows.reviewer.chat_json", return_value=(
            {"analyses": [analysis("better github"), analysis("better rss")]}, USAGE)):
        result = revise_node(state)
    assert result["analyzed_items"]["github"][0]["summary"] == "better github"
    assert result["analyzed_items"]["rss"][0]["summary"] == "better rss"


def test_missing_score_holds_only_its_original_item(tmp_path):
    response = {"items": [scores(i, 8) for i in (5, 1, 3, 4)]}
    _, articles, flags, _ = run_graph(tmp_path, [(response, USAGE)])
    assert len(articles) == 4
    assert all(article["source_url"] != "https://example.com/1" for article in articles)
    assert flags[0]["pending_items"][0]["raw"]["url"] == "https://example.com/1"


def test_invalid_revision_cannot_replace_analysis_structure(tmp_path):
    low = {"items": [scores(i, 4) for i in range(1, 6)]}
    invalid = {"analyses": ["bad", None, 3, [], {}]}
    _, articles, flags, _ = run_graph(tmp_path, [(low, USAGE), (invalid, USAGE), (low, USAGE)])
    assert articles == []
    assert flags[0]["pending_items"][3]["analysis"]["summary"] == "owner/repo-3"
    assert flags[0]["review_history"][1]["errors"]


def test_single_item_legacy_scores_still_require_recomputed_threshold():
    state = create_initial_state()
    state["analyses"] = [analysis("one")]
    feedback = {"scores": {"summary_quality": 6, "technical_depth": 6, "relevance": 8,
                           "originality": 8, "formatting": 8}, "weighted_total": 10}
    with patch("workflows.reviewer.chat_json", return_value=(feedback, USAGE)):
        result = review_node(state)
    assert result["review_passed"]  # hand-computed total is exactly 7.0
    assert result["review_feedback"]["_computed"]["weighted_total"] == 7.0
    feedback["scores"]["summary_quality"] = 5
    with patch("workflows.reviewer.chat_json", return_value=(feedback, USAGE)):
        result = review_node(state)
    assert not result["review_passed"]
    assert result["review_feedback"]["_computed"]["weighted_total"] == 6.75


def test_revision_prompt_bounds_even_invalid_model_feedback():
    from workflows.reviser import revise_node

    state = create_initial_state()
    state["analyses"] = [analysis("one")]
    state["review_feedback"] = {"issues": [{"field": "x", "note": "x" * 50000}],
                                "scores": {"relevance": "x" * 50000}}
    with patch("workflows.reviewer.chat_json", return_value=(
            {"analyses": [analysis("better")]}, USAGE)) as chat:
        revise_node(state)
    assert len(chat.call_args.kwargs["prompt"]) < 5000


def test_budget_fallback_cannot_override_an_existing_rejection():
    from pipeline.cost_tracker import CostTracker

    state = create_initial_state()
    state["analyses"] = [analysis("one")]
    with patch("workflows.reviewer.chat_json", return_value=({"scores": dict.fromkeys(
            SCORE_DIMENSIONS, 4)}, USAGE)):
        rejected = review_node(state)
    tracker = CostTracker()
    rejected["llm_cost_tracker"] = tracker
    with patch.object(tracker, "is_budget_exceeded", return_value=True):
        result = review_node(rejected)
    assert not result["review_passed"]
    assert not result["item_reviews"][0]["eligible"]


def test_real_save_failure_is_kept_with_original_sources_for_recovery(tmp_path):
    high = {"items": [scores(i, 8) for i in range(1, 6)]}
    with patch("pipeline.workflow_nodes.save_raw", side_effect=OSError("disk unavailable")):
        result, articles, flags, _ = run_graph(tmp_path, [(high, USAGE)])
    assert len(articles) == 5
    assert "Raw save failed for github: disk unavailable" in result["errors"]
    assert flags[0]["errors"] == result["errors"]
    assert flags[0]["pending_items"][2]["raw"]["url"] == "https://example.com/2"
    assert len(flags[0]["pending_items"]) == 5


def test_source_analysis_count_mismatch_is_never_paired_by_truncating_zip():
    state = create_initial_state()
    state["raw_items"] = {"github": [{"name": "one"}, {"name": "two"}]}
    state["analyzed_items"] = {"github": [analysis("unknown original identity")]}
    state["analyses"] = state["analyzed_items"]["github"]
    with patch("workflows.reviewer.chat_json", return_value=({"scores": dict.fromkeys(
            SCORE_DIMENSIONS, 9)}, USAGE)):
        result = review_node(state)
    assert not result["review_passed"]
    assert not result["review_verified"]
    assert "identity cannot be verified" in result["item_reviews"][0]["issue"]


@pytest.mark.parametrize("index", [0, 2, True, "1"])
def test_single_item_legacy_shape_cannot_override_an_explicit_wrong_index(index):
    state = create_initial_state()
    state["analyses"] = [analysis("one")]
    feedback = {"index": index, "scores": dict.fromkeys(SCORE_DIMENSIONS, 9)}
    with patch("workflows.reviewer.chat_json", return_value=(feedback, USAGE)):
        result = review_node(state)
    assert not result["review_passed"]


def test_malformed_model_json_enters_revision_then_manual_review(tmp_path):
    malformed = json.JSONDecodeError("truncated response", '{"items":[', 10)
    result, articles, flags, chat = run_graph(tmp_path, [malformed, malformed, malformed])
    assert articles == []
    assert result["iteration"] == 2
    assert chat.call_count == 3
    assert flags[0]["analyses_count"] == 5
    assert all(not item["eligible"] for item in flags[0]["pending_items"])


def test_actual_json_decode_failure_is_scored_invalid_and_usage_stays_accounted():
    from unittest.mock import Mock
    from pipeline.cost_tracker import CostTracker
    from pipeline.model_client import LLMResponse, Usage

    state = create_initial_state()
    state["analyses"] = [analysis("one")]
    state["llm_cost_tracker"] = CostTracker()
    provider = Mock(model="deepseek-v4-flash")
    reply = LLMResponse('{"items":[', Usage(prompt_tokens=10, completion_tokens=5),
                        model="deepseek-v4-flash")
    with (patch("pipeline.model_client.create_provider", return_value=provider),
          patch("pipeline.model_client.chat_with_retry", return_value=reply)):
        result = review_node(state)
    assert not result["review_passed"]
    assert not result["item_reviews"][0]["eligible"]
    assert result["cost_tracker"]["api_calls"] == 1
    assert state["llm_cost_tracker"].total()["calls"] == 1


def test_mixed_pending_legacy_fields_include_held_items_only_without_repeated_evidence(tmp_path):
    response = {"items": [scores(i, 4 if i in (1, 4) else 8) for i in range(1, 6)]}
    result, articles, flags, _ = run_graph(tmp_path, [(response, USAGE)])
    flag = flags[0]
    assert len(articles) == 3
    assert flag["analyses_count"] == 2
    assert [item["summary"] for item in flag["analyses"]] == ["owner/repo-0", "owner/repo-3"]
    assert [(item["source"], item["source_index"], item["raw"]["url"])
            for item in flag["pending_items"]] == [
        ("github", 0, "https://example.com/0"), ("rss", 1, "https://example.com/3")]
    serialized = json.dumps(flag)
    assert serialized.count("source evidence 0") == 1
    assert "source evidence 2" not in serialized
    for feedback in (result["review_feedback"], *result["review_history"]):
        for item in feedback.get("items", []):
            assert "raw" not in item and "analysis" not in item
    from pathlib import Path
    assert all(not Path(path).is_absolute() for path in flag.get("saved_paths", []))


def test_review_and_revision_output_caps_fit_five_items_and_remain_bounded():
    from unittest.mock import Mock
    from pipeline.model_client import LLMResponse
    from workflows.reviser import revise_node

    state = create_initial_state()
    state["analyses"] = [analysis(str(i)) for i in range(5)]
    provider = Mock(model="deepseek-v4-flash")
    low = LLMResponse(json.dumps({"items": [scores(i, 4) for i in range(1, 6)]}))
    revised = LLMResponse(json.dumps({"analyses": [analysis(f"better {i}") for i in range(5)]}))
    with (patch("pipeline.model_client.create_provider", return_value=provider),
          patch("pipeline.model_client.chat_with_retry", side_effect=[low, revised]) as chat):
        reviewed = review_node(state)
        revise_node(reviewed)
    assert 2048 <= chat.call_args_list[0].kwargs["max_tokens"] <= 4096
    assert 4096 <= chat.call_args_list[1].kwargs["max_tokens"] <= 8192


def test_failure_before_analysis_keeps_original_collected_sources_in_recovery_flag(tmp_path):
    from workflows.human_flag import human_flag_node

    state = create_initial_state()
    state["raw_items"] = {"github": [{"name": "original/repo", "url": "https://example.com/raw",
                                      "readme_excerpt": "one original evidence copy"}]}
    state["analyzed_items"] = {"github": []}
    state["errors"] = ["Analysis failed for github: unavailable"]
    with patch("workflows.human_flag.PENDING_DIR", tmp_path):
        human_flag_node(state)
    flag = json.loads(next(tmp_path.glob("flag-*.json")).read_text())
    assert flag["analyses_count"] == 1
    assert flag["pending_items"][0]["raw"]["url"] == "https://example.com/raw"
    assert flag["pending_items"][0]["source"] == "github"
    assert flag["errors"] == state["errors"]
    assert json.dumps(flag).count("one original evidence copy") == 1
