"""FastAPI loopback-only orchestrator server for Mimir v1."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from adapters.opencode_runner import load_prompt_template, resolve_opencode_executable, run_opencode
from adapters.pr_agent_runner import run_pr_agent_review
from adapters.research import parse_research_to_spec, render_spec_markdown
from adapters.security_runner import resolve_semgrep_executable, run_semgrep
from adapters.vercel_runner import deploy_to_vercel, resolve_vercel_executable
from orchestrator.gates import Gate, build_handoff_commands, next_phase_after_gate
from orchestrator.router import list_ollama_models, select_route
from orchestrator.state import (
    InvalidTransitionError,
    RunPhase,
    RunRecord,
    RunStore,
    atomic_write_text,
    resolve_run_dir,
    validate_run_id,
)

_MIMIR_ROOT = Path(__file__).resolve().parent.parent


class CreateRunRequest(BaseModel):
    run_id: str | None = Field(default=None, max_length=64)
    project_name: str = Field(min_length=1, max_length=160)
    research_input: str = Field(min_length=1)
    complexity_hint: str | None = None
    max_retries: int = Field(default=2, ge=1, le=5)


class ApproveGateRequest(BaseModel):
    gate: Gate
    approved: bool
    notes: str | None = Field(default=None, max_length=1000)


class RunResponse(BaseModel):
    run_id: str
    project_name: str
    phase: RunPhase
    complexity: str
    coder_model: str
    router_model: str
    code_retries: int
    security_retries: int
    max_retries: int
    deploy_url: str | None = None
    last_error: str | None = None
    artifacts: dict[str, str] = {}
    handoff_commands: list[str] = []


def _build_response(store: RunStore, rec: RunRecord) -> RunResponse:
    run_dir = resolve_run_dir(store.runs_root, rec.run_id)
    workspace_dir = run_dir / "workspace"
    artifacts = {
        name: str(run_dir / fname)
        for name, fname in (
            ("spec", "SPEC.md"),
            ("security_report", "SECURITY_REPORT.json"),
            ("pr_review", "PR_REVIEW.json"),
            ("deploy", "DEPLOY.json"),
        )
        if (run_dir / fname).exists()
    }
    return RunResponse(
        run_id=rec.run_id,
        project_name=rec.project_name,
        phase=rec.phase,
        complexity=rec.complexity,
        coder_model=rec.coder_model,
        router_model=rec.router_model,
        code_retries=rec.code_retries,
        security_retries=rec.security_retries,
        max_retries=rec.max_retries,
        deploy_url=rec.deploy_url,
        last_error=rec.last_error,
        artifacts=artifacts,
        handoff_commands=build_handoff_commands(workspace_dir),
    )


def _execute_advance_step(
    store: RunStore,
    rec: RunRecord,
    *,
    tools_dir: Path,
    opencode_fn: Callable[..., Any],
    security_fn: Callable[..., Any],
    pr_review_fn: Callable[..., Any],
    deploy_fn: Callable[..., Any],
) -> RunRecord:
    run_dir = resolve_run_dir(store.runs_root, rec.run_id)
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    spec_path = run_dir / "SPEC.md"
    ws_spec = ws_dir / "SPEC.md"
    if spec_path.exists() and not ws_spec.exists():
        shutil.copy2(spec_path, ws_spec)

    if rec.phase == RunPhase.CODING:
        prompt = load_prompt_template("coder", project_name=rec.project_name, extra_context="")
        res = opencode_fn(ws_dir, rec.coder_model, prompt, files=["SPEC.md"], auto_approve=True)
        if res.succeeded:
            return store.transition(rec.run_id, RunPhase.SECURITY_SCAN, note="Coding step succeeded.")
        retries = store.increment_retry(rec.run_id, "code_retries")
        if retries >= rec.max_retries:
            return store.transition(
                rec.run_id,
                RunPhase.FAILED,
                note=f"Coding failed after {retries} retries.",
                updates={"last_error": res.error or "OpenCode execution failed."},
            )
        return store.transition(
            rec.run_id,
            RunPhase.CODING,
            note=f"Coding retry {retries}/{rec.max_retries}.",
            updates={"last_error": res.error or "OpenCode execution failed."},
        )

    if rec.phase == RunPhase.SECURITY_SCAN:
        report_path = run_dir / "SECURITY_REPORT.json"
        report = security_fn(ws_dir, report_path, config="auto")
        if report.passed or rec.security_retries >= rec.max_retries:
            return store.transition(
                rec.run_id,
                RunPhase.SECURITY_REVIEW,
                note="Semgrep scan complete; paused for SECURITY_REVIEW.",
            )
        return store.transition(
            rec.run_id,
            RunPhase.SECURITY_FIX,
            note=f"Semgrep reported {len(report.findings)} finding(s); entering SECURITY_FIX.",
        )

    if rec.phase == RunPhase.SECURITY_FIX:
        report_path = run_dir / "SECURITY_REPORT.json"
        findings_text = report_path.read_text(encoding="utf-8")[:3000] if report_path.exists() else "[]"
        prompt = load_prompt_template(
            "security_fixer",
            project_name=rec.project_name,
            findings_summary=findings_text,
        )
        res = opencode_fn(ws_dir, rec.coder_model, prompt, files=["SPEC.md"], auto_approve=True)
        retries = store.increment_retry(rec.run_id, "security_retries")
        if not res.succeeded and retries >= rec.max_retries:
            return store.transition(
                rec.run_id,
                RunPhase.SECURITY_REVIEW,
                note="Security fixer hit max retries; escalating to SECURITY_REVIEW.",
                updates={"last_error": res.error},
            )
        return store.transition(rec.run_id, RunPhase.SECURITY_SCAN, note=f"Security fix pass {retries} complete.")

    if rec.phase == RunPhase.PR_REVIEW:
        pr_review_fn(ws_dir, run_dir / "PR_REVIEW.json", tools_dir=tools_dir)
        return store.transition(rec.run_id, RunPhase.DEPLOY_REVIEW, note="PR-Agent stub complete; awaiting DEPLOY_REVIEW.")

    if rec.phase == RunPhase.DEPLOYING:
        decisions = store.list_gate_decisions(rec.run_id)
        approved = any(d["gate"] == Gate.DEPLOY_REVIEW.value and d["approved"] for d in decisions)
        dep = deploy_fn(ws_dir, run_dir / "DEPLOY.json", deploy_approved=approved)
        if dep.succeeded and dep.live_url:
            return store.transition(
                rec.run_id,
                RunPhase.DEPLOYED,
                note=f"Deployed to {dep.live_url}",
                updates={"deploy_url": dep.live_url},
            )
        return store.transition(
            rec.run_id,
            RunPhase.FAILED,
            note="Deployment failed.",
            updates={"last_error": dep.error or "Vercel deploy failed."},
        )

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Cannot advance automatically from phase '{rec.phase.value}'.",
    )


def create_app(
    *,
    db_path: Path | None = None,
    runs_root: Path | None = None,
    tools_dir: Path | None = None,
    api_token: str | None = None,
    opencode_fn: Callable[..., Any] | None = None,
    security_fn: Callable[..., Any] | None = None,
    pr_review_fn: Callable[..., Any] | None = None,
    deploy_fn: Callable[..., Any] | None = None,
    model_list_fn: Callable[[], list[str]] | None = None,
) -> FastAPI:
    resolved_db = db_path or (_MIMIR_ROOT / "mimir_state.db")
    resolved_runs = runs_root or (_MIMIR_ROOT / "mimir_runs")
    resolved_tools = tools_dir or (_MIMIR_ROOT / "tools")
    expected_token = api_token if api_token is not None else os.getenv("MIMIR_API_TOKEN")

    run_opencode_impl = opencode_fn or run_opencode
    run_security_impl = security_fn or run_semgrep
    run_pr_impl = pr_review_fn or run_pr_agent_review
    run_deploy_impl = deploy_fn or deploy_to_vercel
    list_models_impl = model_list_fn or list_ollama_models

    def require_auth(authorization: str | None = Header(default=None)) -> None:
        if not expected_token:
            return
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token.")
        presented = authorization.removeprefix("Bearer ").strip()
        if not secrets.compare_digest(presented, expected_token):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token.")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = RunStore(db_path=resolved_db, runs_root=resolved_runs)
        app.state.store = store
        try:
            yield
        finally:
            store.close()

    app = FastAPI(title="Mimir Orchestrator", version="0.1.0", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, Any]:
        models = list_models_impl()
        return {
            "status": "ok",
            "ollama_reachable": len(models) > 0,
            "ollama_models": models,
            "opencode": resolve_opencode_executable(),
            "semgrep": resolve_semgrep_executable(),
            "vercel": resolve_vercel_executable(),
            "pr_agent_repo_present": (resolved_tools / "pr-agent").exists(),
        }

    @app.post("/runs", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_auth)])
    def create_run(body: CreateRunRequest) -> RunResponse:
        store: RunStore = app.state.store
        raw_id = body.run_id or f"run-{uuid.uuid4().hex[:12]}"
        try:
            safe_id = validate_run_id(raw_id)
            run_dir = resolve_run_dir(store.runs_root, safe_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if store.get_run(safe_id) is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Run already exists: {safe_id}")

        ws_dir = run_dir / "workspace"
        try:
            route = select_route(
                body.research_input,
                complexity_hint=body.complexity_hint,
                available_models=list_models_impl(),
                workspace_dir=ws_dir,
            )
            spec = parse_research_to_spec(body.project_name, body.research_input)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        ws_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(run_dir / "SPEC.md", render_spec_markdown(spec))

        store.create_run(
            run_id=safe_id,
            project_name=body.project_name,
            complexity=route.complexity,
            coder_model=route.coder_model,
            router_model=route.router_model,
            max_retries=body.max_retries,
        )
        rec = store.transition(
            safe_id,
            RunPhase.SPEC_REVIEW,
            note=f"SPEC.md generated ({route.complexity} -> {route.coder_model}); awaiting SPEC_REVIEW.",
        )
        store.add_log(safe_id, "INFO", rec.phase, "Routing decision recorded.", json.loads(route.model_dump_json()))
        return _build_response(store, rec)

    @app.get("/runs", dependencies=[Depends(require_auth)])
    def list_runs(
        phase: RunPhase | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> list[RunResponse]:
        store: RunStore = app.state.store
        return [_build_response(store, rec) for rec in store.list_runs(status=phase, limit=limit, offset=offset)]

    @app.get("/runs/{run_id}", dependencies=[Depends(require_auth)])
    def get_run(run_id: str) -> RunResponse:
        store: RunStore = app.state.store
        try:
            rec = store.get_run(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
        return _build_response(store, rec)

    @app.post("/runs/{run_id}/approve", dependencies=[Depends(require_auth)])
    def approve_gate(run_id: str, body: ApproveGateRequest) -> RunResponse:
        store: RunStore = app.state.store
        try:
            rec = store.get_run(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
        try:
            next_phase = next_phase_after_gate(rec.phase, body.gate, body.approved)
        except InvalidTransitionError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        store.record_gate_decision(rec.run_id, body.gate.value, body.approved, notes=body.notes)
        action = "approved" if body.approved else "rejected"
        updated = store.transition(rec.run_id, next_phase, note=f"Gate {body.gate.value} {action}.")
        return _build_response(store, updated)

    @app.post("/runs/{run_id}/advance", dependencies=[Depends(require_auth)])
    def advance_run(run_id: str) -> RunResponse:
        store: RunStore = app.state.store
        try:
            rec = store.get_run(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
        updated = _execute_advance_step(
            store,
            rec,
            tools_dir=resolved_tools,
            opencode_fn=run_opencode_impl,
            security_fn=run_security_impl,
            pr_review_fn=run_pr_impl,
            deploy_fn=run_deploy_impl,
        )
        return _build_response(store, updated)

    @app.get("/runs/{run_id}/logs", dependencies=[Depends(require_auth)])
    def get_run_logs(run_id: str, limit: int = Query(default=200, ge=1, le=1000)) -> list[dict[str, Any]]:
        store: RunStore = app.state.store
        try:
            rec = store.get_run(run_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if rec is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
        return store.get_logs(rec.run_id, limit=limit)

    return app


app = create_app()
