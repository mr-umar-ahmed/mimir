"""Phased file-by-file code generator with per-file validation and checkpoint/resume."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

import httpx
from pydantic import BaseModel

from adapters.opencode_runner import OpenCodeResult
from orchestrator.build_checks import run_node_syntax_check
from orchestrator.state import atomic_write_text

_DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
_MAX_MANIFEST_FILES = 12
_MAX_FILE_BYTES = 256 * 1024
_FENCE_RE = re.compile(r"```[A-Za-z0-9_+-]*\s*\r?\n(.*?)\r?\n```", re.DOTALL)
_SKIP_DIRS = frozenset({".git", ".netlify", "node_modules", "__pycache__"})
_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

_FULLSTACK_MANIFEST = (
    "backend/package.json",
    "backend/server.js",
    "frontend/package.json",
    "frontend/vite.config.js",
    "frontend/index.html",
    "frontend/src/main.jsx",
    "frontend/src/index.css",
    "frontend/src/App.jsx",
    "README.md",
)

_STACK_MANIFESTS: dict[str, tuple[str, ...]] = {
    "react_vite": (
        "package.json",
        "vite.config.js",
        "index.html",
        "src/main.jsx",
        "src/index.css",
        "src/App.jsx",
        "README.md",
    ),
    "fullstack_react_express": _FULLSTACK_MANIFEST,
    "python_fastapi": (
        "requirements.txt",
        "main.py",
        "static/index.html",
        "README.md",
    ),
}


class PhasedProgress(BaseModel):
    project_name: str
    coder_model: str
    manifest: list[str]
    completed_files: list[str] = []
    failed_file: str | None = None
    last_error: str | None = None
    current_status: str = "pending"


def _sanitize_rel_path(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        return None
    norm = raw.strip().replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        return None
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or ".." in parts:
        return None
    for seg in parts:
        if seg.lower() in _SKIP_DIRS or seg.split(".", 1)[0].upper() in _WIN_RESERVED:
            return None
    return "/".join(parts)


def build_file_manifest(
    spec_text: str,
    project_name: str,
    target_files: list[str] | None = None,
    *,
    stack: str = "auto",
    max_files: int = _MAX_MANIFEST_FILES,
) -> list[str]:
    """Build a deterministic, strictly safe ordered file manifest for phased codegen."""
    cap = max(1, min(max_files, _MAX_MANIFEST_FILES))
    lowered = f"{project_name}\n{spec_text}".lower()
    if stack in _STACK_MANIFESTS:
        seed = list(_STACK_MANIFESTS[stack])
    else:
        is_split_fullstack = ("backend" in lowered and "frontend" in lowered) or (
            "express" in lowered and ("react" in lowered or "vite" in lowered)
        )
        seed = list(_FULLSTACK_MANIFEST) if is_split_fullstack else []
    ordered: list[str] = []
    for item in seed:
        if item != "README.md" and item not in ordered:
            ordered.append(item)

    if stack not in _STACK_MANIFESTS:
        for raw in target_files or []:
            safe = _sanitize_rel_path(raw)
            if safe and safe != "README.md" and safe not in ordered:
                ordered.append(safe)

    if not ordered:
        ordered = ["index.html", "app.css", "app.js"]

    # Always reserve last slot for README.md
    body = ordered[: max(1, cap - 1)]
    if "README.md" not in body:
        body.append("README.md")
    return body[:cap]


def extract_single_file_content(raw_text: str, rel_path: str) -> str:
    """Unwrap at most one outer markdown fence; reject empty or multi-file prose dumps."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError(f"Empty output generated for {rel_path}.")

    fences = _FENCE_RE.findall(text)
    if len(fences) >= 2:
        raise ValueError(f"Multi-file or multi-block output rejected for {rel_path}.")

    if len(fences) == 1:
        outer_match = _FENCE_RE.search(text)
        assert outer_match is not None
        prefix = text[: outer_match.start()].strip()
        suffix = text[outer_match.end() :].strip()
        # Reject heavy multi-file prose outside a single fenced file
        if re.search(r"(?m)^#{1,4}\s+\S+\.[A-Za-z0-9]{1,8}\s*$", prefix + "\n" + suffix):
            raise ValueError(f"Multi-file heading prose rejected for {rel_path}.")
        if len(prefix) > 160 or len(suffix) > 160:
            raise ValueError(f"Excess prose around code fence rejected for {rel_path}.")
        content = fences[0].strip()
        if not content:
            raise ValueError(f"Empty fenced code block for {rel_path}.")
        return content

    if re.search(r"(?m)^#{1,4}\s+(?:file:|`?[\w./-]+\.(?:js|jsx|ts|tsx|json|html|css|py)`?)", text):
        if text.count("```") > 0:
            raise ValueError(f"Malformed markdown dump rejected for {rel_path}.")
    return text


def _resolve_contained_target(workspace_dir: Path, rel_path: str) -> Path:
    safe = _sanitize_rel_path(rel_path)
    if not safe:
        raise ValueError(f"Unsafe target path rejected: {rel_path!r}")
    ws_root = workspace_dir.resolve()
    current = ws_root
    for seg in safe.split("/"):
        current = current / seg
        if current.is_symlink():
            raise ValueError(f"Symlink target rejected: {rel_path!r}")
    resolved = current.resolve()
    if not resolved.is_relative_to(ws_root) or resolved == ws_root:
        raise ValueError(f"Target path escapes workspace: {rel_path!r}")
    return resolved


def validate_generated_file(
    workspace_dir: Path,
    rel_path: str,
    content: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str | None]:
    """Validate path containment, size, JSON syntax, and JS syntax before atomic write."""
    try:
        _resolve_contained_target(workspace_dir, rel_path)
    except ValueError as exc:
        return False, str(exc)

    if not content or not content.strip():
        return False, f"Generated content for {rel_path} is empty."
    if len(content.encode("utf-8")) > _MAX_FILE_BYTES:
        return False, f"Generated content for {rel_path} exceeds 256 KB limit."

    lower = rel_path.lower()
    if lower.endswith(".json"):
        try:
            json.loads(content)
        except ValueError as exc:
            return False, f"Invalid JSON in {rel_path}: {exc}"
    elif lower.endswith((".js", ".mjs", ".cjs")):
        fd, tmp_name = tempfile.mkstemp(prefix=".mimir_chk_", suffix=".js")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            ok, err = run_node_syntax_check(tmp_path, cwd=tmp_path.parent, runner=runner)
            if not ok:
                return False, err or f"JS syntax error in {rel_path}"
        finally:
            tmp_path.unlink(missing_ok=True)
    elif lower.endswith(".py"):
        try:
            compile(content, rel_path, "exec")
        except SyntaxError as exc:
            return False, f"Python syntax error in {rel_path}: {exc.msg} (line {exc.lineno})"
    elif lower.endswith(".html"):
        if "<html" not in content.lower() and "<!doctype" not in content.lower() and "<div" not in content.lower():
            return False, f"HTML file {rel_path} appears incomplete."
    return True, None


def _summarize_completed(workspace_dir: Path, completed_files: list[str]) -> str:
    snippets: list[str] = []
    for rel in completed_files[-6:]:
        try:
            target = _resolve_contained_target(workspace_dir, rel)
            if not target.is_file():
                continue
            raw = target.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue
        if rel.endswith(".json"):
            snippets.append(f"- {rel}: {raw[:180].replace(chr(10), ' ')}")
        else:
            routes = re.findall(r"(?:app|router)\.(?:get|post|patch|put|delete)\(['\"]([^'\"]+)", raw)
            exports = re.findall(r"export\s+(?:default\s+)?(?:function|const|class)\s+([A-Za-z0-9_]+)", raw)
            detail = []
            if routes:
                detail.append(f"routes={routes[:6]}")
            if exports:
                detail.append(f"exports={exports[:4]}")
            snippets.append(f"- {rel}: {', '.join(detail) if detail else raw[:100].replace(chr(10), ' ')}")
    return "\n".join(snippets)[:1200]


def _default_ollama_generate(
    rel_path: str,
    prompt: str,
    *,
    model: str,
    base_url: str | None = None,
    timeout_s: float = 180.0,
) -> str:
    resolved_url = (base_url or os.getenv("OLLAMA_BASE_URL") or _DEFAULT_OLLAMA_URL).rstrip("/")
    if not resolved_url.startswith(("http://", "https://")):
        raise ValueError(f"Invalid Ollama URL: {resolved_url!r}")
    with httpx.Client(timeout=timeout_s) as client:
        resp = client.post(
            f"{resolved_url}/api/chat",
            json={
                "model": model,
                "stream": False,
                "options": {"num_ctx": 8192, "temperature": 0.2},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            f"Output ONLY the complete raw file content for `{rel_path}`. "
                            "Do NOT output multiple files, explanations, or prose. "
                            "Never hardcode secrets or use unsafe innerHTML."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            },
        )
        resp.raise_for_status()
        payload = resp.json()
    msg = payload.get("message") if isinstance(payload, dict) else None
    return str(msg.get("content") or "") if isinstance(msg, dict) else ""


def _load_or_init_progress(progress_path: Path, project_name: str, coder_model: str, manifest: list[str]) -> PhasedProgress:
    if progress_path.is_file():
        try:
            loaded = PhasedProgress.model_validate_json(progress_path.read_text(encoding="utf-8"))
            if loaded.manifest == manifest:
                return loaded
        except (OSError, ValueError):
            pass
    return PhasedProgress(project_name=project_name, coder_model=coder_model, manifest=manifest)


def run_phased_codegen(
    workspace_dir: Path,
    run_dir: Path,
    *,
    project_name: str,
    spec_text: str,
    coder_model: str,
    manifest: list[str] | None = None,
    stack: str = "auto",
    max_retries_per_file: int = 2,
    generate_file_fn: Callable[..., str] | None = None,
    progress_cb: Callable[[str], None] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> OpenCodeResult:
    """Generate a multi-file workspace one validated file at a time with checkpoint/resume."""
    resolved_manifest = manifest or build_file_manifest(spec_text, project_name, stack=stack)
    if stack == "python_fastapi":
        stack_contract = "FastAPI server on 127.0.0.1:8000 serving static/index.html."
    elif stack == "react_vite":
        stack_contract = "React + Vite SPA on port 5173 building to dist/."
    else:
        stack_contract = "backend=5000 (Express REST API /api/*), frontend=5173 (React Vite)."
    progress_path = run_dir / "PHASED_PROGRESS.json"
    progress = _load_or_init_progress(progress_path, project_name, coder_model, resolved_manifest)
    gen_fn = generate_file_fn or _default_ollama_generate
    changed: list[str] = []
    total = len(resolved_manifest)

    def _save(status_text: str, failed_file: str | None = None, last_error: str | None = None) -> None:
        progress.current_status = status_text
        progress.failed_file = failed_file
        progress.last_error = last_error
        atomic_write_text(progress_path, progress.model_dump_json(indent=2))

    spec_summary = spec_text.strip()[:1200]
    for idx, rel_path in enumerate(resolved_manifest, start=1):
        try:
            target = _resolve_contained_target(workspace_dir, rel_path)
        except ValueError as exc:
            _save(f"Failed {idx}/{total}: {rel_path}", failed_file=rel_path, last_error=str(exc))
            return OpenCodeResult(
                succeeded=False,
                status="PHASED_PATH_REJECTED",
                command=["phased_coder"],
                exit_code=1,
                model=coder_model,
                changed_files=changed,
                error=str(exc),
            )

        if rel_path in progress.completed_files and target.is_file() and target.stat().st_size > 0:
            if progress_cb:
                progress_cb(f"Skipping completed {idx}/{total}: {rel_path}")
            continue

        status_line = f"Generating {idx}/{total}: {rel_path}"
        _save(status_line)
        if progress_cb:
            progress_cb(status_line)

        ctx_summary = _summarize_completed(workspace_dir, progress.completed_files)
        last_err: str | None = None
        written = False
        for attempt in range(max_retries_per_file):
            retry_note = f"\nPrevious validation error to fix: {last_err}" if last_err else ""
            prompt = (
                f"Project: {project_name}\n"
                f"Target file: {rel_path}\n"
                f"Directory layout: {', '.join(resolved_manifest)}\n"
                f"Stack contract: {stack_contract}\n"
                f"Spec summary:\n{spec_summary}\n"
                + (f"\nAlready generated files:\n{ctx_summary}\n" if ctx_summary else "")
                + retry_note
                + f"\nWrite ONLY the complete file `{rel_path}`."
            )
            try:
                raw = gen_fn(rel_path, prompt, model=coder_model)
                content = extract_single_file_content(raw, rel_path)
                ok, err = validate_generated_file(workspace_dir, rel_path, content, runner=runner)
                if not ok:
                    last_err = err
                    continue
                atomic_write_text(target, content + ("\n" if not content.endswith("\n") else ""))
                changed.append(rel_path)
                if rel_path not in progress.completed_files:
                    progress.completed_files.append(rel_path)
                _save(f"Completed {idx}/{total}: {rel_path}")
                written = True
                break
            except Exception as exc:
                last_err = str(exc)[:400]

        if not written:
            err_msg = f"PHASED_FILE_FAILED on {rel_path} after {max_retries_per_file} attempts: {last_err}"
            _save(f"Failed {idx}/{total}: {rel_path}", failed_file=rel_path, last_error=err_msg)
            return OpenCodeResult(
                succeeded=False,
                status="PHASED_FILE_FAILED",
                command=["phased_coder"],
                exit_code=1,
                model=coder_model,
                changed_files=changed,
                error=err_msg,
            )

    _save(f"Completed {total}/{total} files")
    return OpenCodeResult(
        succeeded=True,
        status="ok",
        command=["phased_coder"],
        exit_code=0,
        model=coder_model,
        changed_files=changed,
    )
