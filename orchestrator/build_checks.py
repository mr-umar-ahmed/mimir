"""Deterministic workspace build, static HTML, and full-stack validation checks."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from pydantic import BaseModel

from orchestrator.state import atomic_write_text


class BuildCheckResult(BaseModel):
    passed: bool
    kind: str
    command: list[str]
    exit_code: int | None
    publish_dir: str | None = None
    backend_hosting: str | None = None
    local_commands: list[str] = []
    warning: str | None = None
    output_tail: str = ""
    error: str | None = None


def _has_generated_app_files(workspace_dir: Path) -> bool:
    ignored = {"spec.md", "plan.json"}
    skip_dirs = {".git", ".netlify", "node_modules", "__pycache__"}
    if not workspace_dir.exists():
        return False
    for child in workspace_dir.rglob("*"):
        if any(part.lower() in skip_dirs for part in child.relative_to(workspace_dir).parts):
            continue
        if child.is_file() and child.name.lower() not in ignored:
            return True
    return False


def detect_build_command(workspace_dir: Path) -> tuple[str, list[str] | None]:
    """Select an allowlisted shell=False verification command from workspace files."""
    if (workspace_dir / "frontend" / "package.json").is_file() or (
        workspace_dir / "backend" / "package.json"
    ).is_file():
        return "fullstack_check", None

    pkg_json = workspace_dir / "package.json"
    if pkg_json.exists():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        scripts = data.get("scripts") if isinstance(data, dict) else None
        if isinstance(scripts, dict) and isinstance(scripts.get("build"), str):
            npm_exe = shutil.which("npm.cmd") or shutil.which("npm") or "npm"
            return "npm_build", [npm_exe, "run", "build"]

    if (
        (workspace_dir / "pytest.ini").exists()
        or (workspace_dir / "pyproject.toml").exists()
        or (workspace_dir / "tests").is_dir()
    ):
        return "pytest", [sys.executable, "-m", "pytest", "-q"]

    py_files = [
        p
        for p in sorted(workspace_dir.rglob("*.py"))
        if not any(part.lower() in {".git", ".venv", "__pycache__", "node_modules"} for part in p.relative_to(workspace_dir).parts)
    ]
    if py_files and ((workspace_dir / "main.py").is_file() or (workspace_dir / "requirements.txt").is_file()):
        return "python_py_compile", [sys.executable, "-m", "py_compile", *[str(p) for p in py_files[:25]]]

    if any(workspace_dir.glob("*.html")):
        return "static_html_check", None

    return "no_build_step", None


_JS_SCRIPT_TYPES = frozenset({"", "text/javascript", "application/javascript", "module"})


class _StaticAssetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.local_refs: list[str] = []
        self.inline_scripts: list[tuple[str, str]] = []
        self._in_body = False
        self._in_script = False
        self._script_type = ""
        self._script_chunks: list[str] = []
        self.has_body_text = False
        self.has_inline_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "").strip() for k, v in attrs}
        lower = tag.lower()
        if lower == "body":
            self._in_body = True
        elif lower == "script":
            src = attr_map.get("src", "")
            if src:
                self.local_refs.append(src)
            else:
                self._in_script = True
                self._script_type = attr_map.get("type", "").split(";", 1)[0].strip().lower()
                self._script_chunks = []
        elif lower == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "")
            if href and any(r in rel.split() for r in ("stylesheet", "icon", "modulepreload", "preload")):
                self.local_refs.append(href)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower == "body":
            self._in_body = False
        elif lower == "script" and self._in_script:
            code = "".join(self._script_chunks)
            if code.strip():
                self.has_inline_script = True
                if self._script_type in _JS_SCRIPT_TYPES:
                    self.inline_scripts.append((self._script_type, code))
            self._in_script = False
            self._script_type = ""
            self._script_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_chunks.append(data)
        elif self._in_body and data.strip():
            self.has_body_text = True


def _validate_inline_scripts(
    html_name: str,
    inline_scripts: list[tuple[str, str]],
    *,
    cwd: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> list[str]:
    errors: list[str] = []
    for idx, (script_type, code) in enumerate(inline_scripts, start=1):
        suffix = ".mjs" if script_type == "module" else ".js"
        fd, tmp_name = tempfile.mkstemp(prefix=".mimir_inline_", suffix=suffix)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(code)
            ok, err = run_node_syntax_check(tmp_path, cwd=cwd, runner=runner)
            if not ok:
                errors.append(f"{html_name}: inline script #{idx} {err or 'syntax error'}")
        finally:
            tmp_path.unlink(missing_ok=True)
    return errors


def _validate_static_html(
    workspace_dir: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> BuildCheckResult:
    ws_root = workspace_dir.resolve()
    html_files = [p for p in workspace_dir.glob("*.html") if p.is_file() and p.stat().st_size > 0]
    if not html_files:
        return BuildCheckResult(
            passed=False,
            kind="static_html_check",
            command=[],
            exit_code=1,
            error="All HTML files are empty.",
        )
    problems: list[str] = []
    checked_scripts = 0
    for html_path in html_files:
        parser = _StaticAssetParser()
        parser.feed(html_path.read_text(encoding="utf-8", errors="replace"))
        for ref in parser.local_refs:
            parts = urlsplit(ref)
            if parts.scheme or parts.netloc or ref.startswith("//"):
                continue
            rel = parts.path
            if not rel:
                continue
            candidate = (ws_root / rel.lstrip("/")).resolve() if rel.startswith("/") else (html_path.parent / rel).resolve()
            if not candidate.is_relative_to(ws_root):
                problems.append(f"{html_path.name}: local asset escapes workspace: {ref}")
            elif not candidate.exists() or not candidate.is_file() or candidate.stat().st_size == 0:
                problems.append(f"{html_path.name}: missing or empty local asset: {ref}")
        if not parser.has_body_text and not parser.has_inline_script and not parser.local_refs:
            problems.append(f"{html_path.name}: body has no visible content or script")
        if parser.inline_scripts:
            checked_scripts += len(parser.inline_scripts)
            problems.extend(
                _validate_inline_scripts(
                    html_path.name,
                    parser.inline_scripts,
                    cwd=ws_root,
                    runner=runner,
                )
            )
    if problems:
        return BuildCheckResult(
            passed=False,
            kind="static_html_check",
            command=[],
            exit_code=1,
            output_tail="\n".join(problems),
            error="; ".join(problems)[:500],
        )
    return BuildCheckResult(
        passed=True,
        kind="static_html_check",
        command=[],
        exit_code=0,
        output_tail=f"Validated {len(html_files)} HTML file(s), local asset references, and {checked_scripts} inline script(s).",
    )


def run_node_syntax_check(
    js_path: Path,
    *,
    cwd: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str | None]:
    """Run `node --check <file>` with shell=False and return (ok, error_message)."""
    node_exe = shutil.which("node.exe") or shutil.which("node") or "node"
    try:
        cp = runner(
            [node_exe, "--check", str(js_path)],
            cwd=str(cwd.resolve()),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return False, f"node syntax check failed for {js_path.name}: {exc}"
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout or f"exit {cp.returncode}").strip()[:300]
        return False, f"Syntax error in {js_path.name}: {detail}"
    return True, None


def _run_fullstack_check(
    workspace_dir: Path,
    *,
    timeout_s: int,
    runner: Callable[..., subprocess.CompletedProcess[str]],
) -> BuildCheckResult:
    ws_root = workspace_dir.resolve()
    notes: list[str] = []
    errors: list[str] = []
    ran_cmds: list[str] = []
    backend_dir = ws_root / "backend"
    frontend_dir = ws_root / "frontend"
    backend_hosting: str | None = None
    local_cmds: list[str] = []
    warning: str | None = None

    if (backend_dir / "package.json").is_file():
        backend_hosting = "local_only"
        local_cmds.append("cd backend && npm install && npm start")
        try:
            be_pkg = json.loads((backend_dir / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"Invalid backend/package.json: {exc}")
            be_pkg = {}
        if isinstance(be_pkg, dict):
            main_entry = be_pkg.get("main")
            if isinstance(main_entry, str) and main_entry.strip():
                entry_path = (backend_dir / main_entry.strip()).resolve()
                if not entry_path.is_relative_to(backend_dir.resolve()) or not entry_path.is_file():
                    errors.append(f"backend entry missing or escapes backend/: {main_entry}")
            js_files = [
                p
                for p in sorted(backend_dir.rglob("*.js"))
                if "node_modules" not in p.parts and p.resolve().is_relative_to(backend_dir.resolve())
            ][:20]
            node_exe = shutil.which("node.exe") or shutil.which("node") or "node"
            for js_file in js_files:
                ran_cmds.extend([node_exe, "--check", str(js_file)])
                ok, err = run_node_syntax_check(js_file, cwd=backend_dir, runner=runner)
                if not ok and err:
                    errors.append(f"Syntax error in backend/{js_file.relative_to(backend_dir).as_posix()}: {err}")
            notes.append(f"Checked backend manifest and {len(js_files)} JS file(s).")

    publish_dir: str | None = None
    if (frontend_dir / "package.json").is_file():
        local_cmds.append("cd frontend && npm install && npm run dev")
        try:
            fe_pkg = json.loads((frontend_dir / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"Invalid frontend/package.json: {exc}")
            fe_pkg = {}
        scripts = fe_pkg.get("scripts") if isinstance(fe_pkg, dict) else None
        if not isinstance(scripts, dict) or not isinstance(scripts.get("build"), str):
            errors.append("frontend/package.json is missing scripts.build.")
        else:
            npm_exe = shutil.which("npm.cmd") or shutil.which("npm") or "npm"
            steps: list[list[str]] = []
            if not (frontend_dir / "node_modules").is_dir():
                steps.append([npm_exe, "install", "--no-audit", "--no-fund"])
            steps.append([npm_exe, "run", "build"])
            for step_cmd in steps:
                ran_cmds = step_cmd
                try:
                    cp = runner(
                        step_cmd,
                        cwd=str(frontend_dir.resolve()),
                        shell=False,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout_s,
                        check=False,
                    )
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    errors.append(f"frontend command failed ({' '.join(step_cmd)}): {exc}")
                    break
                if cp.returncode != 0:
                    err_tail = (cp.stderr or cp.stdout or f"exit {cp.returncode}")[-300:]
                    errors.append(f"frontend {' '.join(step_cmd[1:])} failed: {err_tail}")
                    break
            if not errors:
                dist_index = frontend_dir / "dist" / "index.html"
                if dist_index.is_file() and dist_index.stat().st_size > 0:
                    publish_dir = "frontend/dist"
                    notes.append("Verified frontend/dist/index.html.")
                else:
                    errors.append("frontend build finished but frontend/dist/index.html is missing.")

    if backend_hosting == "local_only":
        warning = (
            "Full-stack backend/ detected: static hosting serves frontend/dist only. "
            "Run backend/ locally with the listed commands."
        )

    passed = len(errors) == 0
    return BuildCheckResult(
        passed=passed,
        kind="fullstack_check",
        command=ran_cmds,
        exit_code=0 if passed else 1,
        publish_dir=publish_dir,
        backend_hosting=backend_hosting,
        local_commands=local_cmds,
        warning=warning,
        output_tail="\n".join(notes + errors)[-2000:],
        error=None if passed else "; ".join(errors)[:500],
    )


def run_build_check(
    workspace_dir: Path,
    report_path: Path,
    *,
    timeout_s: int = 180,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> BuildCheckResult:
    """Run deterministic workspace build/test check and persist BUILD_REPORT.json."""
    kind, cmd = detect_build_command(workspace_dir)
    if cmd is None:
        if kind == "fullstack_check":
            result = _run_fullstack_check(workspace_dir, timeout_s=timeout_s, runner=runner)
        elif kind == "static_html_check":
            result = _validate_static_html(workspace_dir, runner=runner)
        else:
            result = BuildCheckResult(
                passed=False,
                kind="no_build_step",
                command=[],
                exit_code=1,
                output_tail="NO_BUILD_TARGET: No recognized build target found in workspace.",
                error=(
                    "NO_BUILD_TARGET: No recognized root or subdirectory build target "
                    "(index.html, package.json, frontend/package.json, backend/package.json, "
                    "pytest.ini, or pyproject.toml) found in workspace."
                ),
            )
        atomic_write_text(report_path, result.model_dump_json(indent=2))
        return result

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
        result = BuildCheckResult(
            passed=False,
            kind=kind,
            command=cmd,
            exit_code=None,
            error=f"Build executable not found: {cmd[0]}",
        )
    except subprocess.TimeoutExpired:
        result = BuildCheckResult(
            passed=False,
            kind=kind,
            command=cmd,
            exit_code=None,
            error=f"Build check timed out after {timeout_s}s.",
        )
    else:
        ok = completed.returncode == 0
        combined = f"{completed.stdout or ''}\n{completed.stderr or ''}".strip()
        is_local_py = kind == "python_py_compile" and (workspace_dir / "main.py").is_file()
        result = BuildCheckResult(
            passed=ok,
            kind=kind,
            command=cmd,
            exit_code=completed.returncode,
            backend_hosting="local_only" if is_local_py else None,
            local_commands=(
                ["pip install -r requirements.txt", "uvicorn main:app --host 127.0.0.1 --port 8000"]
                if is_local_py
                else []
            ),
            output_tail=combined[-2000:],
            error=None if ok else (combined or f"Build exited with code {completed.returncode}")[-500:],
        )

    atomic_write_text(report_path, result.model_dump_json(indent=2))
    return result
