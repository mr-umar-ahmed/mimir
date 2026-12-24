"""FastAPI loopback-only orchestrator server for Mimir v1."""

from __future__ import annotations

import json
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from adapters.netlify_runner import deploy_to_netlify, is_netlify_available, resolve_netlify_executable
from adapters.opencode_runner import resolve_opencode_executable, run_opencode
from adapters.pr_agent_runner import run_pr_agent_review
from adapters.research import parse_research_to_spec, render_spec_markdown
from adapters.security_runner import resolve_semgrep_executable, run_semgrep
from adapters.tooling_hooks import check_optional_tools
from adapters.vercel_runner import deploy_to_vercel, resolve_vercel_executable
from orchestrator.gates import Gate, build_handoff_commands, next_phase_after_gate
from orchestrator.phased_coder import run_phased_codegen
from orchestrator.pipeline import PipelineDeps, run_build_check, run_build_security_deploy, run_until_gate, step_pipeline
from orchestrator.ui_upgrade import PALETTES, StyleSource, upgrade_workspace_ui
from orchestrator.router import (
    StackType,
    build_plan_from_spec,
    estimate_dev_seconds,
    list_ollama_models,
    prepare_complex_worktree,
    select_route,
    write_plan_file,
)
from orchestrator.studio import build_studio_router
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
_CORS_ORIGINS = (
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
)
_ARTIFACT_FILES: dict[str, str] = {
    "spec": "SPEC.md",
    "plan": "PLAN.json",
    "build_report": "BUILD_REPORT.json",
    "security_report": "SECURITY_REPORT.json",
    "pr_review": "PR_REVIEW.json",
    "deploy": "DEPLOY.json",
    "phased_progress": "PHASED_PROGRESS.json",
    "ui_upgrade": "UI_UPGRADE.json",
}
_MAX_ARTIFACT_READ_BYTES = 512 * 1024


class CreateRunRequest(BaseModel):
    run_id: str | None = Field(default=None, max_length=64)
    project_name: str = Field(min_length=1, max_length=160)
    research_input: str = Field(min_length=1)
    complexity_hint: str | None = None
    max_retries: int = Field(default=3, ge=1, le=5)
    allow_fallback_writes: bool = False
    deploy_provider: Literal["auto", "vercel", "netlify"] = "auto"
    stack: StackType = "auto"


class ApproveGateRequest(BaseModel):
    gate: Gate
    approved: bool
    notes: str | None = Field(default=None, max_length=1000)
    auto_resume: bool = True


class UpgradeUIRequest(BaseModel):
    accept: bool
    spline_url: str | None = Field(default=None, max_length=512)
    palette: str | None = Field(default=None, max_length=64)
    style_source: StyleSource = "auto"
    include_hero_3d: bool = False


class RunResponse(BaseModel):
    run_id: str
    project_name: str
    phase: RunPhase
    complexity: str
    coder_model: str
    router_model: str
    code_retries: int
    build_retries: int
    security_retries: int
    max_retries: int
    allow_fallback_writes: bool
    execution_mode: str
    deploy_provider: str = "auto"
    stack: str = "auto"
    worktree_path: str | None = None
    deploy_url: str | None = None
    last_error: str | None = None
    coding_duration_s: float | None = None
    coding_started_at: str | None = None
    estimated_dev_seconds_min: int | None = None
    estimated_dev_seconds_max: int | None = None
    iteration_count: int = 0
    satisfied: bool = False
    ui_upgraded: bool = False
    ui_prompt_dismissed: bool = False
    model_warning: str | None = None
    backend_hosting: str | None = None
    local_commands: list[str] = []
    current_progress: str | None = None
    artifacts: dict[str, str] = {}
    handoff_commands: list[str] = []


def _build_response(store: RunStore, rec: RunRecord) -> RunResponse:
    run_dir = resolve_run_dir(store.runs_root, rec.run_id)
    workspace_dir = run_dir / "workspace"
    artifacts = {
        name: str(run_dir / fname)
        for name, fname in (
            ("spec", "SPEC.md"),
            ("plan", "PLAN.json"),
            ("build_report", "BUILD_REPORT.json"),
            ("security_report", "SECURITY_REPORT.json"),
            ("pr_review", "PR_REVIEW.json"),
            ("deploy", "DEPLOY.json"),
            ("phased_progress", "PHASED_PROGRESS.json"),
            ("ui_upgrade", "UI_UPGRADE.json"),
        )
        if (run_dir / fname).exists()
    }
    model_warning: str | None = None
    plan_file = run_dir / "PLAN.json"
    if plan_file.exists():
        try:
            model_warning = json.loads(plan_file.read_text(encoding="utf-8")).get("model_warning")
        except (OSError, ValueError):
            model_warning = None
    backend_hosting: str | None = None
    local_commands: list[str] = []
    deploy_file = run_dir / "DEPLOY.json"
    if deploy_file.exists():
        try:
            dep_data = json.loads(deploy_file.read_text(encoding="utf-8"))
            backend_hosting = dep_data.get("backend_hosting")
            if isinstance(dep_data.get("local_commands"), list):
                local_commands = [str(c) for c in dep_data["local_commands"]]
        except (OSError, ValueError):
            pass
    elif (workspace_dir / "backend" / "package.json").is_file():
        backend_hosting = "local_only"
        local_commands = ["cd backend && npm install && npm start"]
        if (workspace_dir / "frontend" / "package.json").is_file():
            local_commands.append("cd frontend && npm install && npm run dev")
    current_progress: str | None = None
    progress_file = run_dir / "PHASED_PROGRESS.json"
    if progress_file.exists():
        try:
            current_progress = json.loads(progress_file.read_text(encoding="utf-8")).get("current_status")
        except (OSError, ValueError):
            current_progress = None
    return RunResponse(
        run_id=rec.run_id,
        project_name=rec.project_name,
        phase=rec.phase,
        complexity=rec.complexity,
        coder_model=rec.coder_model,
        router_model=rec.router_model,
        code_retries=rec.code_retries,
        build_retries=rec.build_retries,
        security_retries=rec.security_retries,
        max_retries=rec.max_retries,
        allow_fallback_writes=rec.allow_fallback_writes,
        execution_mode=rec.execution_mode,
        deploy_provider=rec.deploy_provider,
        stack=rec.stack,
        worktree_path=rec.worktree_path,
        deploy_url=rec.deploy_url,
        last_error=rec.last_error,
        coding_duration_s=rec.coding_duration_s,
        coding_started_at=rec.coding_started_at,
        estimated_dev_seconds_min=rec.estimated_dev_seconds_min,
        estimated_dev_seconds_max=rec.estimated_dev_seconds_max,
        iteration_count=rec.iteration_count,
        satisfied=rec.satisfied,
        ui_upgraded=rec.ui_upgraded,
        ui_prompt_dismissed=rec.ui_prompt_dismissed,
        model_warning=model_warning,
        backend_hosting=backend_hosting,
        local_commands=local_commands,
        current_progress=current_progress,
        artifacts=artifacts,
        handoff_commands=build_handoff_commands(workspace_dir),
    )


def create_app(
    *,
    db_path: Path | None = None,
    runs_root: Path | None = None,
    tools_dir: Path | None = None,
    api_token: str | None = None,
    opencode_fn: Callable[..., Any] | None = None,
    build_fn: Callable[..., Any] | None = None,
    security_fn: Callable[..., Any] | None = None,
    pr_review_fn: Callable[..., Any] | None = None,
    deploy_fn: Callable[..., Any] | None = None,
    netlify_deploy_fn: Callable[..., Any] | None = None,
    netlify_available_fn: Callable[[], bool] | None = None,
    worktree_fn: Callable[..., dict[str, str | None]] | None = None,
    phased_fn: Callable[..., Any] | None = None,
    helper_chat_fn: Callable[..., str] | None = None,
    ui_upgrade_fn: Callable[..., Any] | None = None,
    model_list_fn: Callable[[], list[str]] | None = None,
) -> FastAPI:
    resolved_db = db_path or (_MIMIR_ROOT / "mimir_state.db")
    resolved_runs = runs_root or (_MIMIR_ROOT / "mimir_runs")
    resolved_tools = tools_dir or (_MIMIR_ROOT / "tools")
    expected_token = api_token if api_token is not None else os.getenv("MIMIR_API_TOKEN")

    deps = PipelineDeps(
        tools_dir=resolved_tools,
        opencode_fn=opencode_fn or run_opencode,
        build_fn=build_fn or run_build_check,
        security_fn=security_fn or run_semgrep,
        pr_review_fn=pr_review_fn or run_pr_agent_review,
        deploy_fn=deploy_fn or deploy_to_vercel,
        netlify_deploy_fn=netlify_deploy_fn or deploy_to_netlify,
        netlify_available_fn=netlify_available_fn or is_netlify_available,
        phased_fn=phased_fn or run_phased_codegen,
    )
    prepare_worktree_impl = worktree_fn or prepare_complex_worktree
    list_models_impl = model_list_fn or list_ollama_models
    ui_upgrade_impl = ui_upgrade_fn or upgrade_workspace_ui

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
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(_CORS_ORIGINS),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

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
            "netlify": resolve_netlify_executable(),
            "netlify_available": (netlify_available_fn or is_netlify_available)(),
            "pr_agent_repo_present": (resolved_tools / "pr-agent").exists(),
            "optional_tools": [t.model_dump() for t in check_optional_tools(resolved_tools)],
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
                stack=body.stack,
                available_models=list_models_impl(),
                workspace_dir=ws_dir,
            )
            spec = parse_research_to_spec(body.project_name, body.research_input)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        ws_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(run_dir / "SPEC.md", render_spec_markdown(spec))
        plan = build_plan_from_spec(spec, route)
        wt_info: dict[str, str | None] = {"worktree_branch": None, "worktree_path": None}
        if plan.complexity == "COMPLEX":
            wt_info = prepare_worktree_impl(run_dir, safe_id)
            plan = plan.model_copy(
                update={
                    "worktree_branch": wt_info.get("worktree_branch"),
                    "worktree_path": wt_info.get("worktree_path"),
                }
            )
        write_plan_file(run_dir, plan)

        avg_duration = store.get_avg_coding_duration(route.coder_model)
        est_min, est_max = estimate_dev_seconds(plan.complexity_score, route.coder_model, avg_duration)
        store.create_run(
            run_id=safe_id,
            project_name=body.project_name,
            complexity=route.complexity,
            coder_model=route.coder_model,
            router_model=route.router_model,
            max_retries=body.max_retries,
            allow_fallback_writes=body.allow_fallback_writes,
            execution_mode=plan.execution_mode,
            deploy_provider=body.deploy_provider,
            stack=body.stack,
            worktree_path=plan.worktree_path,
            estimated_dev_seconds_min=est_min,
            estimated_dev_seconds_max=est_max,
        )
        rec = store.transition(
            safe_id,
            RunPhase.SPEC_REVIEW,
            note=f"SPEC.md and PLAN.json generated ({plan.complexity} score={plan.complexity_score} -> {route.coder_model}); awaiting SPEC_REVIEW.",
        )
        store.add_log(safe_id, "INFO", rec.phase, "Routing plan recorded.", json.loads(plan.model_dump_json()))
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
        if body.approved and body.auto_resume:
            updated = run_until_gate(store, rec.run_id, deps)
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
        try:
            updated = step_pipeline(store, rec, deps)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        return _build_response(store, updated)

    @app.get("/runs/{run_id}/artifacts/{artifact_name}", dependencies=[Depends(require_auth)])
    def get_run_artifact(run_id: str, artifact_name: str) -> dict[str, str]:
        store: RunStore = app.state.store
        filename = _ARTIFACT_FILES.get(artifact_name)
        if filename is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown artifact name.")
        try:
            rec = store.get_run(run_id)
            if rec is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
            run_dir = resolve_run_dir(store.runs_root, rec.run_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        target = run_dir / filename
        if not target.exists() or target.is_symlink():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not available yet.")
        resolved = target.resolve()
        if not resolved.is_relative_to(run_dir.resolve()) or not resolved.is_file():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Artifact path outside run directory.")
        if resolved.stat().st_size > _MAX_ARTIFACT_READ_BYTES:
            raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Artifact exceeds 512 KB preview limit.")
        return {
            "name": artifact_name,
            "filename": filename,
            "content": resolved.read_text(encoding="utf-8", errors="replace"),
        }

    @app.post("/runs/{run_id}/upgrade-ui", dependencies=[Depends(require_auth)])
    def upgrade_ui(run_id: str, body: UpgradeUIRequest) -> RunResponse:
        store: RunStore = app.state.store
        try:
            rec = store.get_run(run_id)
            if rec is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
            run_dir = resolve_run_dir(store.runs_root, rec.run_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        if not body.accept:
            updated = store.update_fields(rec.run_id, ui_prompt_dismissed=1)
            store.add_log(rec.run_id, "INFO", updated.phase, "UI upgrade prompt dismissed; keeping existing build.")
            return _build_response(store, updated)

        ws_dir = run_dir / "workspace"
        if not (ws_dir / "index.html").is_file():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="UI upgrade requires a static workspace index.html.",
            )
        valid_palettes = {p.id for p in PALETTES} | {"random"}
        if body.palette is not None and body.palette not in valid_palettes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown palette: {body.palette}",
            )
        try:
            store.transition(
                rec.run_id,
                RunPhase.BUILD_CHECK,
                note=f"Applying UI upgrade ({body.style_source}).",
                updates={"last_error": None},
            )
        except InvalidTransitionError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

        try:
            report = ui_upgrade_impl(
                ws_dir,
                run_dir,
                style_source=body.style_source,
                palette_id=body.palette,
                spline_url=body.spline_url,
                include_hero_3d=body.include_hero_3d,
                project_name=rec.project_name,
            )
        except (FileNotFoundError, ValueError) as exc:
            store.transition(
                rec.run_id,
                RunPhase.NEEDS_HUMAN_REVIEW,
                note="UI upgrade failed validation.",
                updates={"last_error": str(exc)},
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        store.add_log(
            rec.run_id,
            "INFO",
            RunPhase.BUILD_CHECK,
            f"UI upgrade prepared (mode={report.mode}, palette={report.palette_id}).",
        )
        store.record_gate_decision(rec.run_id, Gate.DEPLOY_REVIEW.value, True, notes=f"UI upgrade: {body.style_source}")
        final = run_build_security_deploy(store, rec.run_id, deps, allow_code_retries=False)
        if final.phase == RunPhase.DEPLOYED:
            final = store.update_fields(rec.run_id, ui_upgraded=1, ui_prompt_dismissed=0)
        return _build_response(store, final)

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

    app.include_router(
        build_studio_router(
            get_store=lambda: app.state.store,
            deps=deps,
            require_auth=require_auth,
            build_response=_build_response,
            helper_chat_fn=helper_chat_fn,
        )
    )

    return app


app = create_app()
