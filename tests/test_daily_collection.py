"""Exercise the daily job’s commit and publication check against a local Git remote."""

import os
from pathlib import Path
import subprocess

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/daily-collect.yml"


@pytest.mark.parametrize("new_articles", [0, 1])
def test_pending_records_are_pushed_and_only_new_articles_count(tmp_path, new_articles):
    remote = tmp_path / "origin.git"
    repo = tmp_path / "checkout"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=repo, check=True, capture_output=True, text=True,
        ).stdout

    git("init", "--bare", str(remote))
    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("remote", "add", "origin", str(remote))
    for name in ("reports/index.html", "reports/dashboard.html", "knowledge/articles/old.json"):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
    git("add", ".")
    git("commit", "-m", "Initial state")
    git("push", "-u", "origin", "main")

    flag = Path("knowledge/pending_review/flag.json")
    (repo / flag.parent).mkdir()
    (repo / flag).write_text("{}")
    if new_articles:
        (repo / "knowledge/articles/new.json").write_text("{}")

    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["collect"]["steps"]
    command = next(step["run"] for step in steps if step["name"] == "Commit and push results")
    summary = tmp_path / "summary.md"
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", command], cwd=repo,
        env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary)}, capture_output=True, text=True,
    )
    assert git("--git-dir", str(remote), "show", f"main:{flag}") == "{}"
    # Option A: zero new articles is NOT a failure (avoids endless retry on deduplicated days)
    assert result.returncode == 0, result.stderr
    assert f"New articles: {new_articles}" in summary.read_text()
    assert "Pending review records: 1" in summary.read_text()
