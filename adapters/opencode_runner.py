"""Safe shell=False subprocess wrapper for OpenCode CLI v2 + local Ollama."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

_ALLOWED_TEMPLATES = frozenset({"planner", "coder", "security_fixer"})
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "prompts"


class OpenCodeResult(BaseModel):
    succeeded: bool
    command: list[str]
    exit_code: int | None
    model: str
    events: list[dict[str, Any]] = []
    stdout_tail: str = ""
    stderr_tail: str = ""
    error: str | None = None


def resolve_opencode_executable(explicit: str | None = None) -> str:
    """Resolve opencode.cmd / opencode.exe cleanly for Windows shell=False execution."""
    if explicit:
        return explicit
    for candidate in ("opencode.cmd", "opencode.exe", "opencode"):
        found = shutil.which(candidate)
        if found:
            return found
    return "opencode"


def load_prompt_template(
    template_name: str,
    templates_dir: Path | None = None,
    **context: str,
) -> str:
    """Load an allowlisted prompt template and apply safe literal placeholder substitution."""
    if template_name not in _ALLOWED_TEMPLATES:
        raise ValueError(f"Unsupported prompt template: {template_name!r}")
    root = (templates_dir or _DEFAULT_TEMPLATES_DIR).resolve()
    target = (root / f"{template_name}.md").resolve()
    if not target.is_relative_to(root):
        raise ValueError("Template path escapes templates directory.")
    rendered = target.read_text(encoding="utf-8")
    for key, value in context.items():
        rendered = rendered.replace("{" + key + "}", str(value))
    return rendered


def _validate_workspace_file(workspace_dir: Path, rel_path: str) -> str:
    ws_root = workspace_dir.resolve()
    candidate = (ws_root / rel_path).resolve()
    if not candidate.is_relative_to(ws_root) or candidate == ws_root:
        raise ValueError(f"Attachment escapes workspace directory: {rel_path!r}")
    return str(candidate.relative_to(ws_root))


def build_opencode_command(
    exe: str,
    model: str,
    prompt: str,
    workspace_dir: Path,
    *,
    files: list[str] | None = None,
    auto_approve: bool = False,
    standalone: bool = True,
) -> list[str]:
    """Construct verified OpenCode v2 headless command list without shell interpolation."""
    if not _MODEL_RE.fullmatch(model):
        raise ValueError(f"Invalid Ollama model identifier: {model!r}")
    model_ref = model if model.startswith("ollama/") else f"ollama/{model}"
    cmd = [exe, "run", "--model", model_ref, "--format", "json", "--archived"]
    if standalone:
        cmd.append("--standalone")
    if auto_approve:
        cmd.append("--auto")
    for rel_path in files or []:
        safe_rel = _validate_workspace_file(workspace_dir, rel_path)
        cmd.extend(["--file", safe_rel])
    cmd.append(prompt)
    return cmd


def parse_opencode_ndjson(raw_stdout: str) -> list[dict[str, Any]]:
    """Parse newline-delimited JSON events resiliently, ignoring non-JSON log lines."""
    events: list[dict[str, Any]] = []
    for line in raw_stdout.splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def run_opencode(
    workspace_dir: Path,
    model: str,
    prompt: str,
    *,
    files: list[str] | None = None,
    auto_approve: bool = False,
    standalone: bool = True,
    timeout_s: int = 300,
    executable: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> OpenCodeResult:
    """Execute OpenCode CLI headlessly inside workspace_dir using shell=False."""
    exe = resolve_opencode_executable(executable)
    cmd = build_opencode_command(
        exe,
        model,
        prompt,
        workspace_dir,
        files=files,
        auto_approve=auto_approve,
        standalone=standalone,
    )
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
        return OpenCodeResult(
            succeeded=False,
            command=cmd[:-1] + ["<prompt>"],
            exit_code=None,
            model=model,
            error=f"OpenCode executable not found: {exe}",
        )
    except subprocess.TimeoutExpired:
        return OpenCodeResult(
            succeeded=False,
            command=cmd[:-1] + ["<prompt>"],
            exit_code=None,
            model=model,
            error=f"OpenCode timed out after {timeout_s}s.",
        )

    events = parse_opencode_ndjson(completed.stdout or "")
    ok = completed.returncode == 0
    return OpenCodeResult(
        succeeded=ok,
        command=cmd[:-1] + ["<prompt>"],
        exit_code=completed.returncode,
        model=model,
        events=events,
        stdout_tail=(completed.stdout or "")[-2000:],
        stderr_tail=(completed.stderr or "")[-2000:],
        error=None if ok else (completed.stderr or f"OpenCode exited with code {completed.returncode}")[-500:],
    )
