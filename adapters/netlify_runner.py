"""Gated shell=False subprocess wrapper for Netlify CLI producing DEPLOY.json."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from adapters.vercel_runner import DeployReport
from orchestrator.state import atomic_write_text

_HTTPS_URL_RE = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?(?:/[^\s\"'<>]*)?")
_SITE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def resolve_netlify_executable(explicit: str | None = None) -> str:
    """Resolve netlify.cmd / netlify.exe cleanly for Windows shell=False execution."""
    if explicit:
        return explicit
    for candidate in ("netlify.cmd", "netlify.exe", "netlify"):
        found = shutil.which(candidate)
        if found:
            return found
    return "netlify"


def is_netlify_available(explicit: str | None = None) -> bool:
    """Return True when the Netlify CLI executable is installed locally."""
    if explicit:
        return Path(explicit).exists() or shutil.which(explicit) is not None
    return any(shutil.which(name) is not None for name in ("netlify.cmd", "netlify.exe", "netlify"))


def _is_safe_https_url(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().rstrip(".,);]")
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    return cleaned


def extract_netlify_url(stdout: str, stderr: str = "") -> str | None:
    """Extract a validated HTTPS production URL from Netlify --json output or text fallback."""
    if stdout and stdout.strip():
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            nested = payload.get("deploy") if isinstance(payload.get("deploy"), dict) else payload
            for field in ("ssl_url", "url", "deploy_ssl_url", "deploy_url"):
                candidate = _is_safe_https_url(nested.get(field))
                if candidate:
                    return candidate
                if nested is not payload:
                    top = _is_safe_https_url(payload.get(field))
                    if top:
                        return top

    combined = f"{stdout or ''}\n{stderr or ''}"
    fallback: str | None = None
    for raw in _HTTPS_URL_RE.findall(combined):
        candidate = _is_safe_https_url(raw)
        if not candidate:
            continue
        if urlparse(candidate).hostname and urlparse(candidate).hostname.endswith(".netlify.app"):  # type: ignore[union-attr]
            return candidate
        if fallback is None:
            fallback = candidate
    return fallback


def _run_netlify_subprocess(
    cmd: list[str],
    *,
    cwd: str,
    timeout_s: int,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str]:
    if runner is not subprocess.run or os.name != "nt":
        return runner(
            cmd,
            cwd=cwd,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        taskkill = shutil.which("taskkill.exe") or "taskkill"
        subprocess.run([taskkill, "/T", "/F", "/PID", str(proc.pid)], shell=False, capture_output=True, check=False)
        proc.wait(timeout=5)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout=stdout, stderr=stderr)


def deploy_to_netlify(
    workspace_dir: Path,
    report_path: Path,
    *,
    deploy_approved: bool,
    publish_dir: Path | None = None,
    backend_hosting: str | None = None,
    local_commands: list[str] | None = None,
    warning: str | None = None,
    site_id: str | None = None,
    timeout_s: int = 300,
    executable: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> DeployReport:
    """Deploy workspace_dir (or contained publish_dir) to Netlify production only when approved."""
    if not deploy_approved:
        raise PermissionError("Refusing to deploy: DEPLOY_REVIEW approval gate has not been approved.")

    resolved_site = (site_id if site_id is not None else os.getenv("NETLIFY_SITE_ID") or "").strip()
    if resolved_site and not _SITE_ID_RE.fullmatch(resolved_site):
        raise ValueError(f"Invalid Netlify site ID: {resolved_site!r}")

    ws_root = workspace_dir.resolve()
    target_dir = (publish_dir or ws_root).resolve()
    if not target_dir.is_relative_to(ws_root):
        raise ValueError("Deploy publish_dir escapes workspace directory.")

    exe = resolve_netlify_executable(executable)
    cmd = [exe, "deploy", "--prod", "--json", "--dir", str(target_dir)]
    if resolved_site:
        cmd.extend(["--site", resolved_site])

    try:
        completed = _run_netlify_subprocess(
            cmd,
            cwd=str(ws_root),
            timeout_s=timeout_s,
            runner=runner,
        )
    except FileNotFoundError:
        report = DeployReport(
            succeeded=False,
            provider="netlify",
            exit_code=None,
            publish_dir=str(target_dir),
            backend_hosting=backend_hosting,
            local_commands=list(local_commands or []),
            warning=warning,
            command=cmd,
            error=f"Netlify CLI executable not found: {exe}",
        )
    except subprocess.TimeoutExpired:
        report = DeployReport(
            succeeded=False,
            provider="netlify",
            exit_code=None,
            publish_dir=str(target_dir),
            backend_hosting=backend_hosting,
            local_commands=list(local_commands or []),
            warning=warning,
            command=cmd,
            error=f"Netlify deployment timed out after {timeout_s}s.",
        )
    else:
        live_url = extract_netlify_url(completed.stdout or "", completed.stderr or "")
        ok = completed.returncode == 0 and live_url is not None
        error = None
        if not ok:
            error = (
                "Netlify succeeded but no HTTPS deployment URL was detected."
                if completed.returncode == 0
                else ((completed.stderr or completed.stdout or f"Netlify exited with code {completed.returncode}")[-500:])
            )
        report = DeployReport(
            succeeded=ok,
            provider="netlify",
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
