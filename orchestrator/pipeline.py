"""End-to-end Mimir pipeline runner with deterministic build checks and bounded retries."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from pydantic import BaseModel

from adapters.netlify_runner import deploy_to_netlify, is_netlify_available
from adapters.opencode_runner import load_prompt_template
from adapters.vercel_runner import DeployReport
from orchestrator.gates import Gate
from orchestrator.state import RunPhase, RunRecord, RunStore, atomic_write_text, resolve_run_dir

HUMAN_OR_TERMINAL_PHASES = frozenset(
    {
        RunPhase.SPEC_REVIEW,
        RunPhase.SECURITY_REVIEW,
        RunPhase.DEPLOY_REVIEW,
        RunPhase.DEPLOYED,
        RunPhase.NEEDS_HUMAN_REVIEW,
        RunPhase.FAILED,
        RunPhase.REJECTED,
    }
)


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


@dataclass(frozen=True)
class PipelineDeps:
    tools_dir: Path
    opencode_fn: Callable[..., Any]
    build_fn: Callable[..., BuildCheckResult]
    security_fn: Callable[..., Any]
    pr_review_fn: Callable[..., Any]
    deploy_fn: Callable[..., Any]
    netlify_deploy_fn: Callable[..., Any] | None = None
    netlify_available_fn: Callable[[], bool] | None = None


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


def resolve_deploy_target(workspace_dir: Path) -> tuple[Path, str, str | None, list[str], str | None]:
    """Return (publish_path, publish_rel, backend_hosting, local_commands, warning)."""
    ws_root = workspace_dir.resolve()
    has_backend = (ws_root / "backend" / "package.json").is_file()
    has_frontend = (ws_root / "frontend" / "package.json").is_file()
    fe_dist = (ws_root / "frontend" / "dist").resolve()
    root_dist = (ws_root / "dist").resolve()

    if fe_dist.is_relative_to(ws_root) and (fe_dist / "index.html").is_file():
        publish_path, publish_rel = fe_dist, "frontend/dist"
    elif root_dist.is_relative_to(ws_root) and (root_dist / "index.html").is_file():
        publish_path, publish_rel = root_dist, "dist"
    else:
        publish_path, publish_rel = ws_root, "."

    local_cmds: list[str] = []
    backend_hosting: str | None = None
    warning: str | None = None
    if has_backend:
        backend_hosting = "local_only"
        local_cmds.append("cd backend && npm install && npm start")
        if has_frontend:
            local_cmds.append("cd frontend && npm install && npm run dev")
        warning = (
            "Full-stack backend/ detected: static hosting (Netlify/Vercel) serves frontend only. "
            "Run backend/ locally using the listed commands."
        )
    return publish_path, publish_rel, backend_hosting, local_cmds, warning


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

    if any(workspace_dir.glob("*.html")):
        return "static_html_check", None

    return "no_build_step", None


class _StaticAssetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.local_refs: list[str] = []
        self._in_body = False
        self._in_script = False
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
        elif lower == "link":
            rel = attr_map.get("rel", "").lower()
            href = attr_map.get("href", "")
            if href and any(r in rel.split() for r in ("stylesheet", "icon", "modulepreload", "preload")):
                self.local_refs.append(href)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower == "body":
            self._in_body = False
        elif lower == "script":
            self._in_script = False

    def handle_data(self, data: str) -> None:
        if self._in_script and data.strip():
            self.has_inline_script = True
        elif self._in_body and data.strip():
            self.has_body_text = True


def _validate_static_html(workspace_dir: Path) -> BuildCheckResult:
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
            if rel.startswith("/"):
                candidate = (ws_root / rel.lstrip("/")).resolve()
            else:
                candidate = (html_path.parent / rel).resolve()
            if not candidate.is_relative_to(ws_root):
                problems.append(f"{html_path.name}: local asset escapes workspace: {ref}")
            elif not candidate.exists() or not candidate.is_file() or candidate.stat().st_size == 0:
                problems.append(f"{html_path.name}: missing or empty local asset: {ref}")
        if not parser.has_body_text and not parser.has_inline_script and not parser.local_refs:
            problems.append(f"{html_path.name}: body has no visible content or script")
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
        output_tail=f"Validated {len(html_files)} HTML file(s) and local asset references.",
    )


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
            node_exe = shutil.which("node.exe") or shutil.which("node") or "node"
            js_files = [
                p
                for p in sorted(backend_dir.rglob("*.js"))
                if "node_modules" not in p.parts and p.resolve().is_relative_to(backend_dir.resolve())
            ][:20]
            for js_file in js_files:
                cmd = [node_exe, "--check", str(js_file)]
                ran_cmds.extend(cmd)
                try:
                    cp = runner(
                        cmd,
                        cwd=str(backend_dir.resolve()),
                        shell=False,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                        check=False,
                    )
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    errors.append(f"backend syntax check failed for {js_file.name}: {exc}")
                else:
                    if cp.returncode != 0:
                        errors.append(f"Syntax error in backend/{js_file.relative_to(backend_dir).as_posix()}")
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
            result = _validate_static_html(workspace_dir)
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
        result = BuildCheckResult(
            passed=ok,
            kind=kind,
            command=cmd,
            exit_code=completed.returncode,
            output_tail=combined[-2000:],
            error=None if ok else (combined or f"Build exited with code {completed.returncode}")[-500:],
        )

    atomic_write_text(report_path, result.model_dump_json(indent=2))
    return result


def _prepare_workspace(run_dir: Path) -> Path:
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("SPEC.md", "PLAN.json"):
        src = run_dir / fname
        dst = ws_dir / fname
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
    return ws_dir


def _attempt_entry(provider: str, rep: DeployReport, *, skipped: bool = False) -> dict[str, Any]:
    return {
        "provider": provider,
        "succeeded": rep.succeeded,
        "exit_code": rep.exit_code,
        "live_url": rep.live_url,
        "error": rep.error,
        "skipped": skipped,
    }


def deploy_with_provider(
    ws_dir: Path,
    report_path: Path,
    *,
    deploy_provider: str,
    deploy_approved: bool,
    deps: PipelineDeps,
) -> DeployReport:
    """Route deployment across Vercel and Netlify with publish_dir selection and backend guard."""
    provider = deploy_provider if deploy_provider in {"auto", "vercel", "netlify"} else "auto"
    publish_path, publish_rel, backend_hosting, local_cmds, warning = resolve_deploy_target(ws_dir)
    meta_kwargs: dict[str, Any] = {
        "publish_dir": publish_path,
        "backend_hosting": backend_hosting,
        "local_commands": local_cmds,
        "warning": warning,
    }
    common_update = {
        "publish_dir": publish_rel if publish_rel != "." else str(publish_path),
        "backend_hosting": backend_hosting,
        "local_commands": local_cmds,
        "warning": warning,
    }

    netlify_fn = deps.netlify_deploy_fn or deploy_to_netlify
    netlify_ready = deps.netlify_available_fn or is_netlify_available
    attempts: list[dict[str, Any]] = []

    def _call_deploy(fn: Callable[..., Any]) -> DeployReport:
        try:
            return fn(ws_dir, report_path, deploy_approved=deploy_approved, **meta_kwargs)
        except TypeError:
            # Backward compatibility for minimal injected test stubs.
            return fn(ws_dir, report_path, deploy_approved=deploy_approved)

    if provider == "netlify":
        rep = _call_deploy(netlify_fn)
        attempts.append(_attempt_entry("netlify", rep))
        merged = rep.model_copy(update={"provider": "netlify", "attempts": attempts, **common_update})
        atomic_write_text(report_path, merged.model_dump_json(indent=2))
        return merged

    vercel_rep = _call_deploy(deps.deploy_fn)
    attempts.append(_attempt_entry("vercel", vercel_rep))
    if vercel_rep.succeeded and vercel_rep.live_url:
        merged = vercel_rep.model_copy(update={"provider": "vercel", "attempts": attempts, **common_update})
        atomic_write_text(report_path, merged.model_dump_json(indent=2))
        return merged

    if provider == "auto":
        if netlify_ready():
            nl_rep = _call_deploy(netlify_fn)
            attempts.append(_attempt_entry("netlify", nl_rep))
            merged = nl_rep.model_copy(update={"provider": "netlify", "attempts": attempts, **common_update})
            atomic_write_text(report_path, merged.model_dump_json(indent=2))
            return merged
        attempts.append(
            {
                "provider": "netlify",
                "succeeded": False,
                "exit_code": None,
                "live_url": None,
                "error": "Netlify CLI not installed locally; fallback skipped.",
                "skipped": True,
            }
        )

    merged = vercel_rep.model_copy(update={"provider": "vercel", "attempts": attempts, **common_update})
    atomic_write_text(report_path, merged.model_dump_json(indent=2))
    return merged


def step_pipeline(store: RunStore, rec: RunRecord, deps: PipelineDeps) -> RunRecord:
    """Execute exactly one automated pipeline phase transition."""
    run_dir = resolve_run_dir(store.runs_root, rec.run_id)
    ws_dir = _prepare_workspace(run_dir)
    files = ["SPEC.md"] + (["PLAN.json"] if (ws_dir / "PLAN.json").exists() else [])

    if rec.phase == RunPhase.CODING:
        started_at = rec.coding_started_at or datetime.now(timezone.utc).isoformat()
        store.update_fields(rec.run_id, coding_started_at=started_at)
        extra = f"\nPrevious error to fix:\n{rec.last_error[:1000]}" if rec.last_error else ""
        prompt = load_prompt_template("coder", project_name=rec.project_name, extra_context=extra)
        t0 = time.perf_counter()
        res = deps.opencode_fn(
            ws_dir,
            rec.coder_model,
            prompt,
            files=files,
            auto_approve=True,
            allow_fallback_writes=rec.allow_fallback_writes,
        )
        total_duration = round((rec.coding_duration_s or 0.0) + (time.perf_counter() - t0), 2)
        if res.succeeded:
            return store.transition(
                rec.run_id,
                RunPhase.BUILD_CHECK,
                note=f"Coding succeeded ({len(getattr(res, 'changed_files', []))} file(s) changed, {total_duration:.1f}s).",
                updates={"last_error": None, "coding_duration_s": total_duration},
            )
        retries = store.increment_retry(rec.run_id, "code_retries")
        err = res.error or "OpenCode execution failed."
        if retries >= rec.max_retries:
            return store.transition(
                rec.run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note=f"Coding retries exhausted ({retries}/{rec.max_retries}); needs human review.",
                updates={"last_error": err, "coding_duration_s": total_duration},
            )
        return store.transition(
            rec.run_id,
            RunPhase.CODING,
            note=f"Coding retry {retries}/{rec.max_retries}.",
            updates={"last_error": err, "coding_duration_s": total_duration},
        )

    if rec.phase == RunPhase.BUILD_CHECK:
        rep = deps.build_fn(ws_dir, run_dir / "BUILD_REPORT.json")
        if rep.passed:
            return store.transition(rec.run_id, RunPhase.SECURITY_SCAN, note=f"Build check passed ({rep.kind}).")
        retries = store.increment_retry(rec.run_id, "build_retries")
        err = rep.error or f"Build check failed ({rep.kind})."
        if retries >= rec.max_retries:
            return store.transition(
                rec.run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note=f"Build retries exhausted ({retries}/{rec.max_retries}); needs human review.",
                updates={"last_error": err},
            )
        return store.transition(
            rec.run_id,
            RunPhase.CODING,
            note=f"Build failed; returning to CODING ({retries}/{rec.max_retries}).",
            updates={"last_error": err},
        )

    if rec.phase == RunPhase.SECURITY_SCAN:
        report_path = run_dir / "SECURITY_REPORT.json"
        report = deps.security_fn(ws_dir, report_path, config="auto")
        if report.passed:
            return store.transition(rec.run_id, RunPhase.SECURITY_REVIEW, note="Semgrep passed; awaiting SECURITY_REVIEW.")
        if rec.security_retries >= rec.max_retries:
            return store.transition(
                rec.run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note=f"Security retries exhausted ({rec.security_retries}/{rec.max_retries}); needs human review.",
                updates={"last_error": f"{len(report.findings)} Semgrep finding(s) remain."},
            )
        return store.transition(
            rec.run_id,
            RunPhase.SECURITY_FIX,
            note=f"Semgrep reported {len(report.findings)} finding(s); entering SECURITY_FIX.",
        )

    if rec.phase == RunPhase.SECURITY_FIX:
        report_path = run_dir / "SECURITY_REPORT.json"
        findings_text = report_path.read_text(encoding="utf-8")[:3000] if report_path.exists() else "[]"
        prompt = load_prompt_template("security_fixer", project_name=rec.project_name, findings_summary=findings_text)
        t0 = time.perf_counter()
        res = deps.opencode_fn(
            ws_dir,
            rec.coder_model,
            prompt,
            files=files,
            auto_approve=True,
            allow_fallback_writes=rec.allow_fallback_writes,
        )
        total_duration = round((rec.coding_duration_s or 0.0) + (time.perf_counter() - t0), 2)
        retries = store.increment_retry(rec.run_id, "security_retries")
        if not res.succeeded and retries >= rec.max_retries:
            return store.transition(
                rec.run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note=f"Security fixer exhausted retries ({retries}/{rec.max_retries}); needs human review.",
                updates={"last_error": res.error or "Security fixer failed.", "coding_duration_s": total_duration},
            )
        next_phase = RunPhase.BUILD_CHECK if res.succeeded else RunPhase.SECURITY_SCAN
        return store.transition(
            rec.run_id,
            next_phase,
            note=f"Security fix pass {retries}/{rec.max_retries} complete.",
            updates={"coding_duration_s": total_duration},
        )

    if rec.phase == RunPhase.PR_REVIEW:
        deps.pr_review_fn(ws_dir, run_dir / "PR_REVIEW.json", tools_dir=deps.tools_dir)
        return store.transition(rec.run_id, RunPhase.DEPLOY_REVIEW, note="PR-Agent stub complete; awaiting DEPLOY_REVIEW.")

    if rec.phase == RunPhase.DEPLOYING:
        if not _has_generated_app_files(ws_dir):
            return store.transition(
                rec.run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note="Refusing to deploy: workspace contains no generated application files.",
                updates={"last_error": "NO_BUILD_TARGET: Workspace has no generated files to deploy."},
            )
        _, pub_rel, backend_hosting, local_cmds, warning = resolve_deploy_target(ws_dir)
        if backend_hosting == "local_only" and pub_rel == "." and not (ws_dir / "index.html").is_file():
            rep = DeployReport(
                succeeded=False,
                provider="local_only",
                exit_code=None,
                publish_dir=".",
                backend_hosting="local_only",
                local_commands=local_cmds,
                warning=warning,
                command=[],
                error="Full-stack backend has no built static frontend/dist/index.html; run locally instead.",
            )
            atomic_write_text(run_dir / "DEPLOY.json", rep.model_dump_json(indent=2))
            return store.transition(
                rec.run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note="Backend is local-only and no static frontend build exists; skipping static deploy.",
                updates={"last_error": rep.error},
            )
        decisions = store.list_gate_decisions(rec.run_id)
        approved = any(d["gate"] == Gate.DEPLOY_REVIEW.value and d["approved"] for d in decisions)
        dep = deploy_with_provider(
            ws_dir,
            run_dir / "DEPLOY.json",
            deploy_provider=rec.deploy_provider,
            deploy_approved=approved,
            deps=deps,
        )
        if dep.succeeded and dep.live_url:
            note = (
                f"Deployed frontend preview via {dep.provider} to {dep.live_url} (backend/ is local_only)."
                if dep.backend_hosting == "local_only"
                else f"Deployed via {dep.provider} to {dep.live_url}"
            )
            return store.transition(
                rec.run_id,
                RunPhase.DEPLOYED,
                note=note,
                updates={"deploy_url": dep.live_url, "last_error": None},
            )
        return store.transition(
            rec.run_id,
            RunPhase.FAILED,
            note=f"Deployment failed ({dep.provider}).",
            updates={"last_error": dep.error or f"{dep.provider} deploy failed."},
        )

    raise ValueError(f"Cannot advance automatically from phase '{rec.phase.value}'.")


def run_until_gate(
    store: RunStore,
    run_id: str,
    deps: PipelineDeps,
    *,
    max_steps: int = 24,
) -> RunRecord:
    """Advance a run automatically until it reaches a human approval gate or terminal state."""
    rec = store.get_run(run_id)
    if rec is None:
        raise KeyError(f"Run not found: {run_id}")
    for _ in range(max_steps):
        if rec.phase in HUMAN_OR_TERMINAL_PHASES:
            return rec
        rec = step_pipeline(store, rec, deps)
    return store.transition(
        run_id,
        RunPhase.NEEDS_HUMAN_REVIEW,
        note=f"Pipeline reached safety step limit ({max_steps}); needs human review.",
    )


def run_build_security_deploy(
    store: RunStore,
    run_id: str,
    deps: PipelineDeps,
    *,
    allow_code_retries: bool = True,
) -> RunRecord:
    """Run BUILD_CHECK -> SECURITY_SCAN -> DEPLOY without pausing at review gates."""
    rec = store.get_run(run_id)
    if rec is None:
        raise KeyError(f"Run not found: {run_id}")
    if not allow_code_retries and rec.phase == RunPhase.BUILD_CHECK:
        run_dir = resolve_run_dir(store.runs_root, rec.run_id)
        ws_dir = _prepare_workspace(run_dir)
        rep = deps.build_fn(ws_dir, run_dir / "BUILD_REPORT.json")
        if not rep.passed:
            return store.transition(
                run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note=f"Manual proceed build check failed ({rep.kind}); deployment blocked.",
                updates={"last_error": rep.error or f"Build check failed ({rep.kind})."},
            )
        rec = store.transition(run_id, RunPhase.SECURITY_SCAN, note=f"Build check passed ({rep.kind}).")

    rec = run_until_gate(store, run_id, deps)
    if rec.phase == RunPhase.SECURITY_REVIEW:
        store.record_gate_decision(run_id, Gate.SECURITY_REVIEW.value, True, notes="Auto-passed after Studio iterate Semgrep check.")
        store.record_gate_decision(run_id, Gate.DEPLOY_REVIEW.value, True, notes="Authorized by Studio iterate request.")
        rec = store.transition(run_id, RunPhase.PR_REVIEW, note="Semgrep clean during Studio iteration; running PR stub.")
        rec = step_pipeline(store, rec, deps)  # PR_REVIEW -> DEPLOY_REVIEW
        rec = store.transition(run_id, RunPhase.DEPLOYING, note="Redeploying updated Studio build.")
        rec = step_pipeline(store, rec, deps)  # DEPLOYING -> DEPLOYED, NEEDS_HUMAN_REVIEW, or FAILED
    return rec
