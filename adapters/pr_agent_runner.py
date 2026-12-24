"""Phase 2 ready PR-Agent wrapper/stub with zero outbound network calls in v1."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

from orchestrator.state import atomic_write_text

_DEFAULT_TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
MIMIR_REPO_URL = "https://github.com/mr-umar-ahmed/mimir.git"


class PRReviewReport(BaseModel):
    status: str
    repo_present: bool
    has_git_diff: bool
    repo_url: str = MIMIR_REPO_URL
    recommended_command: str
    summary: str
    diff_bytes: int = 0


def run_pr_agent_review(
    workspace_dir: Path,
    report_path: Path,
    *,
    tools_dir: Path | None = None,
    repo_url: str = MIMIR_REPO_URL,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> PRReviewReport:
    """Inspect local tools/pr-agent & workspace git diff without making external API calls."""
    resolved_tools = (tools_dir or _DEFAULT_TOOLS_DIR).resolve()
    pr_agent_dir = resolved_tools / "pr-agent"
    repo_present = pr_agent_dir.exists()
    pr_base = repo_url.removesuffix(".git").rstrip("/") + "/pull"
    recommended_cmd = (
        f'python -m pr_agent.cli --pr_url="{pr_base}/<PR_NUMBER>" review  # from "{pr_agent_dir}" (Phase 2)'
    )

    if not (workspace_dir / ".git").exists():
        report = PRReviewReport(
            status="skipped_no_git_repo",
            repo_present=repo_present,
            has_git_diff=False,
            repo_url=repo_url,
            recommended_command=recommended_cmd,
            summary="Workspace has no .git directory yet; PR-Agent review deferred to Phase 2.",
        )
        atomic_write_text(report_path, report.model_dump_json(indent=2))
        return report

    git_exe = shutil.which("git.exe") or shutil.which("git") or "git"
    try:
        completed = runner(
            [git_exe, "diff", "--no-color", "HEAD"],
            cwd=str(workspace_dir.resolve()),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        diff_text = completed.stdout or ""
        diff_bytes = len(diff_text.encode("utf-8"))
        has_diff = bool(diff_text.strip())
        status = "stubbed_phase2_ready" if has_diff else "skipped_clean_diff"
        summary = (
            f"Captured local git diff ({diff_bytes} bytes). Enable Phase 2 PR-Agent with provider credentials to post automated reviews."
            if has_diff
            else "No uncommitted changes against HEAD; PR-Agent stub complete."
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        diff_bytes = 0
        has_diff = False
        status = "git_check_unavailable"
        summary = f"Local git diff check skipped: {exc}"

    report = PRReviewReport(
        status=status,
        repo_present=repo_present,
        has_git_diff=has_diff,
        repo_url=repo_url,
        recommended_command=recommended_cmd,
        summary=summary,
        diff_bytes=diff_bytes,
    )
    atomic_write_text(report_path, report.model_dump_json(indent=2))
    return report
