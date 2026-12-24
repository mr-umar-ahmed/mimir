"""Safe shell=False subprocess wrapper for Semgrep CLI producing SECURITY_REPORT.json."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from orchestrator.state import atomic_write_text

_ALLOWED_CONFIG_RE = re.compile(r"^(?:auto|p/[a-z0-9][a-z0-9_-]{0,63})$")


class SecurityFinding(BaseModel):
    check_id: str
    path: str
    line: int | None = None
    severity: str = "WARNING"
    message: str


class SecurityReport(BaseModel):
    passed: bool
    config: str
    tool_version: str | None = None
    findings: list[SecurityFinding] = []
    severity_counts: dict[str, int] = {}
    errors: list[str] = []


def resolve_semgrep_executable(explicit: str | None = None) -> str:
    """Locate semgrep.exe on PATH or under ~/.local/bin (uv tool install default)."""
    if explicit:
        return explicit
    for candidate in ("semgrep.exe", "semgrep"):
        found = shutil.which(candidate)
        if found:
            return found
    uv_default = Path.home() / ".local" / "bin" / "semgrep.exe"
    if uv_default.exists():
        return str(uv_default)
    return "semgrep"


def validate_semgrep_config(config: str, workspace_dir: Path) -> str:
    """Allow only Semgrep registry shorthand (auto, p/*) or a local YAML file inside workspace_dir."""
    cfg = config.strip()
    if _ALLOWED_CONFIG_RE.fullmatch(cfg):
        return cfg
    if "://" in cfg or any(ch in cfg for ch in (";", "&", "|", "`", "$", "\n", "\r")):
        raise ValueError(f"Unsafe Semgrep config rejected: {config!r}")
    ws_root = workspace_dir.resolve()
    candidate = (ws_root / cfg).resolve()
    if not candidate.is_relative_to(ws_root) or candidate.suffix.lower() not in {".yml", ".yaml"}:
        raise ValueError(f"Semgrep config must be allowlisted or a YAML file inside workspace: {config!r}")
    return str(candidate)


def _normalize_semgrep_output(raw_stdout: str, config: str) -> SecurityReport:
    payload: dict[str, Any] = json.loads(raw_stdout)
    findings: list[SecurityFinding] = []
    counts: Counter[str] = Counter()
    for item in payload.get("results", []):
        if not isinstance(item, dict):
            continue
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        start = item.get("start") if isinstance(item.get("start"), dict) else {}
        severity = str(extra.get("severity", "WARNING")).upper()
        counts[severity] += 1
        findings.append(
            SecurityFinding(
                check_id=str(item.get("check_id", "unknown")),
                path=str(item.get("path", "")),
                line=int(start["line"]) if isinstance(start.get("line"), int) else None,
                severity=severity,
                message=str(extra.get("message", "")),
            )
        )
    errors = [str(e.get("message", e)) if isinstance(e, dict) else str(e) for e in payload.get("errors", [])]
    return SecurityReport(
        passed=len(findings) == 0 and len(errors) == 0,
        config=config,
        tool_version=str(payload.get("version")) if payload.get("version") else None,
        findings=findings,
        severity_counts=dict(counts),
        errors=errors,
    )


def run_semgrep(
    workspace_dir: Path,
    report_path: Path,
    *,
    config: str = "auto",
    timeout_s: int = 180,
    executable: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> SecurityReport:
    """Run Semgrep SAST scan with --json and persist normalized SECURITY_REPORT.json."""
    safe_config = validate_semgrep_config(config, workspace_dir)
    exe = resolve_semgrep_executable(executable)
    cmd = [exe, "scan", "--config", safe_config, "--json", "--quiet", str(workspace_dir.resolve())]
    try:
        completed = runner(
            cmd,
            cwd=str(workspace_dir.resolve()),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except FileNotFoundError:
        report = SecurityReport(passed=False, config=safe_config, errors=[f"Semgrep executable not found: {exe}"])
    except subprocess.TimeoutExpired:
        report = SecurityReport(passed=False, config=safe_config, errors=[f"Semgrep timed out after {timeout_s}s."])
    else:
        try:
            report = _normalize_semgrep_output(completed.stdout or "{}", safe_config)
        except (ValueError, TypeError) as exc:
            msg = (completed.stderr or str(exc))[:500]
            report = SecurityReport(passed=False, config=safe_config, errors=[f"Invalid Semgrep JSON: {msg}"])

    atomic_write_text(report_path, report.model_dump_json(indent=2))
    return report
