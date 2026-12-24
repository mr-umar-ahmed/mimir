"""Non-fatal availability probes for optional Phase 2/3 CLI and Docker tools."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Callable

from pydantic import BaseModel

_DEFAULT_TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"


class OptionalToolStatus(BaseModel):
    name: str
    available: bool
    path: str | None = None
    mode: str
    note: str


def _find_exe(candidates: tuple[str, ...], which_fn: Callable[[str], str | None]) -> str | None:
    for cand in candidates:
        found = which_fn(cand)
        if found:
            return found
    return None


def check_optional_tools(
    tools_dir: Path | None = None,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> list[OptionalToolStatus]:
    """Probe docker, pr-agent, strix, and openhands locally without installing or failing."""
    resolved_tools = (tools_dir or _DEFAULT_TOOLS_DIR).resolve()

    docker_path = _find_exe(("docker.exe", "docker"), which_fn)

    pr_agent_dir = resolved_tools / "pr-agent"
    pr_agent_cli = _find_exe(("pr-agent.exe", "pr-agent"), which_fn)
    if pr_agent_cli:
        pr_agent_status = OptionalToolStatus(
            name="pr-agent",
            available=True,
            path=pr_agent_cli,
            mode="cli",
            note="Automated PR review CLI detected (API key required only when enabled).",
        )
    elif pr_agent_dir.is_dir():
        pr_agent_status = OptionalToolStatus(
            name="pr-agent",
            available=True,
            path=str(pr_agent_dir),
            mode="local_repo",
            note="Local repo present under tools/pr-agent (Phase 2 stub ready).",
        )
    else:
        pr_agent_status = OptionalToolStatus(
            name="pr-agent",
            available=False,
            path=None,
            mode="missing",
            note="Optional Phase 2 PR reviewer not installed.",
        )

    strix_path = _find_exe(("strix.exe", "strix"), which_fn)

    openhands_dir = resolved_tools / "openhands"
    openhands_cli = _find_exe(("openhands.exe", "openhands"), which_fn)
    if openhands_cli:
        openhands_status = OptionalToolStatus(
            name="openhands",
            available=True,
            path=openhands_cli,
            mode="cli",
            note="OpenHands CLI detected for optional containerized runs.",
        )
    elif openhands_dir.is_dir():
        openhands_status = OptionalToolStatus(
            name="openhands",
            available=True,
            path=str(openhands_dir),
            mode="local_repo",
            note="Local repo present under tools/openhands (requires Docker).",
        )
    else:
        openhands_status = OptionalToolStatus(
            name="openhands",
            available=False,
            path=None,
            mode="missing",
            note="Optional multi-agent runtime (requires Docker/WSL2).",
        )

    return [
        OptionalToolStatus(
            name="docker",
            available=docker_path is not None,
            path=docker_path,
            mode="cli" if docker_path else "missing",
            note="Optional for OpenHands/containerized Phase 2+ hooks."
            if docker_path
            else "Not installed; default Ollama + OpenCode + Semgrep path needs no Docker.",
        ),
        pr_agent_status,
        OptionalToolStatus(
            name="strix",
            available=strix_path is not None,
            path=strix_path,
            mode="cli" if strix_path else "missing",
            note="Optional offensive security scanner detected."
            if strix_path
            else "Optional Phase 3 security hook; Semgrep remains default.",
        ),
        openhands_status,
    ]
