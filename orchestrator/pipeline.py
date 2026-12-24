"""End-to-end Mimir pipeline runner with deterministic build checks and bounded retries."""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from adapters.opencode_runner import load_prompt_template
from adapters.vercel_runner import DeployReport
from orchestrator.build_checks import (
    BuildCheckResult,
    _has_generated_app_files,
    _validate_static_html,
    detect_build_command,
    run_build_check,
    run_node_syntax_check,
)
from orchestrator.deploy_router import deploy_with_provider, resolve_deploy_target
from orchestrator.gates import Gate
from orchestrator.state import RunPhase, RunRecord, RunStore, atomic_write_text, resolve_run_dir

__all__ = [
    "BuildCheckResult",
    "HUMAN_OR_TERMINAL_PHASES",
    "PipelineDeps",
    "_has_generated_app_files",
    "_validate_static_html",
    "deploy_with_provider",
    "detect_build_command",
    "resolve_deploy_target",
    "run_build_check",
    "run_build_security_deploy",
    "run_node_syntax_check",
    "run_until_gate",
    "step_pipeline",
]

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
    phased_fn: Callable[..., Any] | None = None


def _prepare_workspace(run_dir: Path) -> Path:
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("SPEC.md", "PLAN.json"):
        src = run_dir / fname
        dst = ws_dir / fname
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
    return ws_dir


def _run_coding_phase(store: RunStore, rec: RunRecord, run_dir: Path, ws_dir: Path, files: list[str], deps: PipelineDeps) -> RunRecord:
    started_at = rec.coding_started_at or datetime.now(timezone.utc).isoformat()
    store.update_fields(rec.run_id, coding_started_at=started_at)
    t0 = time.perf_counter()

    if (rec.complexity == "complex" or rec.stack in {"react_vite", "fullstack_react_express", "python_fastapi"}) and deps.phased_fn is not None:
        spec_text = (run_dir / "SPEC.md").read_text(encoding="utf-8", errors="replace") if (run_dir / "SPEC.md").exists() else ""
        manifest: list[str] | None = None
        plan_file = run_dir / "PLAN.json"
        if plan_file.exists():
            try:
                plan_data = json.loads(plan_file.read_text(encoding="utf-8"))
                if isinstance(plan_data.get("manifest"), list) and plan_data["manifest"]:
                    manifest = [str(item) for item in plan_data["manifest"]]
            except (OSError, ValueError):
                manifest = None

        def _on_progress(msg: str) -> None:
            store.add_log(rec.run_id, "INFO", RunPhase.CODING, msg)

        try:
            res = deps.phased_fn(
                ws_dir,
                run_dir,
                project_name=rec.project_name,
                spec_text=spec_text,
                coder_model=rec.coder_model,
                manifest=manifest,
                stack=rec.stack,
                progress_cb=_on_progress,
            )
        except TypeError:
            res = deps.phased_fn(
                ws_dir,
                run_dir,
                project_name=rec.project_name,
                spec_text=spec_text,
                coder_model=rec.coder_model,
                manifest=manifest,
                progress_cb=_on_progress,
            )
    else:
        extra = f"\nPrevious error to fix:\n{rec.last_error[:1000]}" if rec.last_error else ""
        prompt = load_prompt_template("coder", project_name=rec.project_name, extra_context=extra)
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


def step_pipeline(store: RunStore, rec: RunRecord, deps: PipelineDeps) -> RunRecord:
    """Execute exactly one automated pipeline phase transition."""
    run_dir = resolve_run_dir(store.runs_root, rec.run_id)
    ws_dir = _prepare_workspace(run_dir)
    files = ["SPEC.md"] + (["PLAN.json"] if (ws_dir / "PLAN.json").exists() else [])

    if rec.phase == RunPhase.CODING:
        return _run_coding_phase(store, rec, run_dir, ws_dir, files, deps)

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


def run_until_gate(store: RunStore, run_id: str, deps: PipelineDeps, *, max_steps: int = 24) -> RunRecord:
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
        rec = step_pipeline(store, rec, deps)
        rec = store.transition(run_id, RunPhase.DEPLOYING, note="Redeploying updated Studio build.")
        rec = step_pipeline(store, rec, deps)
    return rec
