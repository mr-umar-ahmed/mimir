"""Safe shell=False subprocess wrapper for OpenCode CLI v2 + local Ollama."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable

from pydantic import BaseModel

from orchestrator.state import atomic_write_text

_ALLOWED_TEMPLATES = frozenset({"planner", "coder", "security_fixer"})
_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*\r?\n(.*?)\r?\n```", re.DOTALL | re.IGNORECASE)
_SKIP_DIRS = frozenset({".git", "__pycache__"})
_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_MAX_FALLBACK_BYTES = 512 * 1024
_MAX_FALLBACK_WRITES = 20
_DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "prompts"


class OpenCodeResult(BaseModel):
    succeeded: bool
    status: str = "ok"
    command: list[str]
    exit_code: int | None
    model: str
    changed_files: list[str] = []
    fallback_writes_applied: list[str] = []
    fallback_writes_rejected: list[str] = []
    events: list[dict[str, Any]] = []
    stdout_tail: str = ""
    stderr_tail: str = ""
    error: str | None = None


def resolve_opencode_executable(explicit: str | None = None) -> str:
    """Resolve native opencode.exe (preferred on Windows) to avoid cmd.exe newline truncation."""
    if explicit:
        return explicit
    direct = shutil.which("opencode.exe")
    if direct:
        return direct
    cmd_shim = shutil.which("opencode.cmd")
    if cmd_shim:
        native_exe = Path(cmd_shim).parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
        if native_exe.exists():
            return str(native_exe)
        return cmd_shim
    return shutil.which("opencode") or "opencode"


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
    safe_prompt = " ".join(prompt.splitlines()).strip() if exe.lower().endswith((".cmd", ".bat")) else prompt
    cmd.append(safe_prompt)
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


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_workspace(workspace_dir: Path) -> dict[str, str]:
    """Snapshot relative POSIX paths to SHA-256 hashes inside workspace_dir without following symlinks."""
    ws_root = workspace_dir.resolve()
    if not ws_root.exists():
        return {}
    snapshot: dict[str, str] = {}
    for root, dirs, files in os.walk(ws_root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not (Path(root) / d).is_symlink()]
        root_path = Path(root)
        for fname in files:
            candidate = root_path / fname
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if not resolved.is_relative_to(ws_root) or not resolved.is_file():
                continue
            rel = resolved.relative_to(ws_root).as_posix()
            snapshot[rel] = _hash_file(resolved)
    return snapshot


def extract_fallback_write_calls(events: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """Extract fenced JSON `write` tool calls printed as plain text by small local models."""
    calls: list[tuple[str, str]] = []
    for event in events:
        if event.get("type") != "text":
            continue
        part = event.get("part")
        raw_text = part.get("text") if isinstance(part, dict) else event.get("text")
        if not isinstance(raw_text, str):
            continue
        for block in _FENCED_BLOCK_RE.findall(raw_text):
            try:
                obj = json.loads(block.strip())
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or obj.get("name") != "write":
                continue
            args = obj.get("arguments")
            if isinstance(args, dict) and isinstance(args.get("path"), str) and isinstance(args.get("content"), str):
                calls.append((args["path"], args["content"]))
    return calls


def _resolve_safe_fallback_target(workspace_dir: Path, raw_path: str) -> Path:
    if not raw_path or "\x00" in raw_path:
        raise ValueError(f"Empty or NUL-containing path rejected: {raw_path!r}")
    normalized = raw_path.replace("\\", "/")
    if PureWindowsPath(raw_path).drive or normalized.startswith("/") or PurePosixPath(normalized).is_absolute():
        raise ValueError(f"Absolute path rejected: {raw_path!r}")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts or ".." in parts:
        raise ValueError(f"Traversal or empty path rejected: {raw_path!r}")
    for segment in parts:
        if segment.lower() == ".git" or segment.split(".", 1)[0].upper() in _WIN_RESERVED:
            raise ValueError(f"Forbidden path segment rejected: {raw_path!r}")
    ws_root = workspace_dir.resolve()
    current = ws_root
    for segment in parts:
        current = current / segment
        if current.is_symlink():
            raise ValueError(f"Symlink target rejected: {raw_path!r}")
    target = current.resolve()
    if not target.is_relative_to(ws_root) or target == ws_root:
        raise ValueError(f"Path escapes workspace directory: {raw_path!r}")
    return target


def _apply_fallback_writes(workspace_dir: Path, calls: list[tuple[str, str]]) -> tuple[list[str], list[str]]:
    applied: list[str] = []
    rejected: list[str] = []
    for raw_path, content in calls[:_MAX_FALLBACK_WRITES]:
        if len(content.encode("utf-8")) > _MAX_FALLBACK_BYTES:
            rejected.append(f"{raw_path}: exceeds max fallback size")
            continue
        try:
            target = _resolve_safe_fallback_target(workspace_dir, raw_path)
            atomic_write_text(target, content)
            applied.append(target.relative_to(workspace_dir.resolve()).as_posix())
        except ValueError as exc:
            rejected.append(str(exc))
    return applied, rejected


def _run_subprocess_safe(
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


def run_opencode(
    workspace_dir: Path,
    model: str,
    prompt: str,
    *,
    files: list[str] | None = None,
    auto_approve: bool = False,
    standalone: bool = True,
    require_mutation: bool = True,
    allow_fallback_writes: bool = False,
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
    safe_cmd = cmd[:-1] + ["<prompt>"]
    before = _snapshot_workspace(workspace_dir)
    try:
        completed = _run_subprocess_safe(
            cmd,
            cwd=str(workspace_dir.resolve()),
            timeout_s=timeout_s,
            runner=runner,
        )
    except FileNotFoundError:
        return OpenCodeResult(
            succeeded=False,
            status="NOT_FOUND",
            command=safe_cmd,
            exit_code=None,
            model=model,
            error=f"OpenCode executable not found: {exe}",
        )
    except subprocess.TimeoutExpired:
        return OpenCodeResult(
            succeeded=False,
            status="TIMEOUT",
            command=safe_cmd,
            exit_code=None,
            model=model,
            error=f"OpenCode timed out after {timeout_s}s.",
        )

    events = parse_opencode_ndjson(completed.stdout or "")
    after = _snapshot_workspace(workspace_dir)
    changed = sorted(rel for rel, digest in after.items() if before.get(rel) != digest)
    applied: list[str] = []
    rejected: list[str] = []
    fallback_calls = extract_fallback_write_calls(events) if (completed.returncode == 0 and not changed) else []

    if completed.returncode == 0 and not changed and allow_fallback_writes and fallback_calls:
        applied, rejected = _apply_fallback_writes(workspace_dir, fallback_calls)
        after = _snapshot_workspace(workspace_dir)
        changed = sorted(rel for rel, digest in after.items() if before.get(rel) != digest)

    if completed.returncode != 0:
        ok, status, error = (
            False,
            "EXECUTION_FAILED",
            (completed.stderr or f"OpenCode exited with code {completed.returncode}")[-500:],
        )
    elif require_mutation and not changed:
        hint = (
            f" Detected {len(fallback_calls)} fenced JSON write block(s) in text output (allow_fallback_writes=False)."
            if fallback_calls and not allow_fallback_writes
            else ""
        )
        ok, status, error = (
            False,
            "NO_WORKSPACE_MUTATION",
            f"NO_WORKSPACE_MUTATION: OpenCode exited 0 without creating or modifying workspace files.{hint}",
        )
    else:
        ok, status, error = True, "ok", None

    return OpenCodeResult(
        succeeded=ok,
        status=status,
        command=safe_cmd,
        exit_code=completed.returncode,
        model=model,
        changed_files=changed,
        fallback_writes_applied=applied,
        fallback_writes_rejected=rejected,
        events=events,
        stdout_tail=(completed.stdout or "")[-2000:],
        stderr_tail=(completed.stderr or "")[-2000:],
        error=error,
    )
