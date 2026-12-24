"""Gated shell=False subprocess wrapper for Vercel CLI producing DEPLOY.json."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from pydantic import BaseModel

from orchestrator.state import atomic_write_text

_HTTPS_URL_RE = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?(?:/[^\s\"'<>]*)?")


class DeployReport(BaseModel):
    succeeded: bool
    provider: str = "vercel"
    exit_code: int | None
    live_url: str | None = None
    publish_dir: str | None = None
    backend_hosting: str | None = None
    local_commands: list[str] = []
    warning: str | None = None
    command: list[str]
    error: str | None = None
    attempts: list[dict[str, Any]] = []


def resolve_vercel_executable(explicit: str | None = None) -> str:
    """Resolve vercel.cmd / vercel.exe cleanly for Windows shell=False execution."""
    if explicit:
        return explicit
    for candidate in ("vercel.cmd", "vercel.exe", "vercel"):
        found = shutil.which(candidate)
        if found:
            return found
    return "vercel"


def extract_deployment_url(output: str) -> str | None:
    """Extract the first valid HTTPS deployment URL (preferring *.vercel.app)."""
    matches = _HTTPS_URL_RE.findall(output or "")
    candidates: list[str] = []
    for raw in matches:
        cleaned = raw.rstrip(".,);]")
        parsed = urlparse(cleaned)
        if parsed.scheme != "https" or not parsed.hostname:
            continue
        if parsed.username or parsed.password:
            continue
        if parsed.hostname.endswith(".vercel.app"):
            return cleaned
        candidates.append(cleaned)
    return candidates[0] if candidates else None


def deploy_to_vercel(
    workspace_dir: Path,
    report_path: Path,
    *,
    deploy_approved: bool,
    publish_dir: Path | None = None,
    backend_hosting: str | None = None,
    local_commands: list[str] | None = None,
    warning: str | None = None,
    timeout_s: int = 300,
    executable: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> DeployReport:
    """Deploy workspace_dir (or contained publish_dir) to Vercel production only when approved."""
    if not deploy_approved:
        raise PermissionError("Refusing to deploy: DEPLOY_REVIEW approval gate has not been approved.")

    ws_root = workspace_dir.resolve()
    target_dir = (publish_dir or ws_root).resolve()
    if not target_dir.is_relative_to(ws_root):
        raise ValueError("Deploy publish_dir escapes workspace directory.")

    exe = resolve_vercel_executable(executable)
    cmd = [exe, "--prod", "--yes"]
    try:
        completed = runner(
            cmd,
            cwd=str(target_dir),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError:
        report = DeployReport(
            succeeded=False,
            exit_code=None,
            publish_dir=str(target_dir),
            backend_hosting=backend_hosting,
            local_commands=list(local_commands or []),
            warning=warning,
            command=cmd,
            error=f"Vercel CLI executable not found: {exe}",
        )
    except subprocess.TimeoutExpired:
        report = DeployReport(
            succeeded=False,
            exit_code=None,
            publish_dir=str(target_dir),
            backend_hosting=backend_hosting,
            local_commands=list(local_commands or []),
            warning=warning,
            command=cmd,
            error=f"Vercel deployment timed out after {timeout_s}s.",
        )
    else:
        combined = f"{completed.stdout or ''}\n{completed.stderr or ''}"
        live_url = extract_deployment_url(combined)
        ok = completed.returncode == 0 and live_url is not None
        error = None
        if not ok:
            error = (
                "Vercel succeeded but no HTTPS deployment URL was detected."
                if completed.returncode == 0
                else (completed.stderr or f"Vercel exited with code {completed.returncode}")[-500:]
            )
        report = DeployReport(
            succeeded=ok,
            exit_code=completed.returncode,
            live_url=live_url,
            publish_dir=str(target_dir),
            backend_hosting=backend_hosting,
            local_commands=list(local_commands or []),
            warning=warning,
            command=cmd,
            error=error,
        )

    atomic_write_text(report_path, report.model_dump_json(indent=2))
    return report
