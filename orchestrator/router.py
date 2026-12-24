"""Small vs. complex project router and local Ollama model selector."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from adapters.research import SpecDocument
from orchestrator.gates import build_handoff_commands
from orchestrator.state import atomic_write_text, validate_run_id

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_CODER_MODEL = "qwen2.5-coder:3b"
DEFAULT_ROUTER_MODEL = "llama3.2:1b"
COMPLEX_CANDIDATE_CODER = "qwen2.5-coder:7b"
COMPLEX_CANDIDATE_ROUTER = "llama3.2:3b"

_COMPLEX_KEYWORDS = (
    "microservice",
    "multi-tenant",
    "kubernetes",
    "postgres",
    "postgresql",
    "redis",
    "oauth",
    "rbac",
    "billing",
    "stripe",
    "webhook",
    "websocket",
    "api gateway",
    "queue",
    "kafka",
    "distributed",
    "real-time analytics",
    "full-stack",
    "fullstack",
    "express",
    "rest api",
    "frontend/",
    "backend/",
    "/frontend",
    "/backend",
    "do not build a single",
    "no single index.html",
    "db.json",
    "drag-and-drop",
    "kanban",
)


_SAFE_REL_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*\.[A-Za-z0-9]{1,12}$")

StackType = Literal["auto", "html", "react_vite", "fullstack_react_express", "python_fastapi"]
_MULTIFILE_STACKS = frozenset({"react_vite", "fullstack_react_express", "python_fastapi"})


class RouteDecision(BaseModel):
    complexity: Literal["small", "complex"]
    stack: StackType = "auto"
    coder_model: str
    router_model: str
    num_ctx: int
    reason: str
    model_warning: str | None = None
    available_models: list[str] = []
    handoff_commands: list[str] = []


class ExecutionPlan(BaseModel):
    project_name: str
    complexity: Literal["SIMPLE", "COMPLEX"]
    stack: StackType = "auto"
    complexity_score: int = Field(ge=0, le=100)
    execution_mode: Literal["single_agent", "worktree_multi_agent_stub"]
    coder_model: str
    router_model: str
    num_ctx: int
    phases: list[str]
    target_files: list[str]
    manifest: list[str] = []
    verification_command: Literal["npm run build", "pytest", "py_compile", "static_check"]
    openhands_hook: dict[str, Any]
    model_warning: str | None = None
    worktree_branch: str | None = None
    worktree_path: str | None = None


def validate_ollama_url(url: str) -> str:
    """Validate Ollama base URL (http/https only, no embedded credentials)."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid Ollama URL: {url!r}")
    if parsed.username or parsed.password:
        raise ValueError("Ollama URL must not include embedded credentials.")
    return url.strip().rstrip("/")


def classify_complexity(
    research_text: str,
    complexity_hint: str | None = None,
    *,
    stack: StackType = "auto",
) -> Literal["small", "complex"]:
    """Classify project scope as small or complex using explicit stack or heuristics."""
    if stack in _MULTIFILE_STACKS:
        return "complex"
    if stack == "html" and complexity_hint is None:
        return "small"
    if complexity_hint is not None:
        normalized = complexity_hint.strip().lower()
        if normalized in {"small", "complex"}:
            return normalized  # type: ignore[return-value]
        raise ValueError("complexity_hint must be 'small' or 'complex'.")

    lowered = research_text.lower()
    hits = sum(1 for kw in _COMPLEX_KEYWORDS if kw in lowered)
    has_split_dirs = ("frontend" in lowered and "backend" in lowered)
    if hits >= 2 or has_split_dirs or len(research_text) >= 6000:
        return "complex"
    return "small"


def list_ollama_models(
    base_url: str = DEFAULT_OLLAMA_URL,
    timeout_s: float = 2.0,
    transport: httpx.BaseTransport | None = None,
) -> list[str]:
    """Query local Ollama /api/tags; return [] if server is unreachable."""
    safe_url = validate_ollama_url(base_url)
    try:
        with httpx.Client(timeout=timeout_s, transport=transport) as client:
            resp = client.get(f"{safe_url}/api/tags")
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    models = payload.get("models", []) if isinstance(payload, dict) else []
    names = [str(m["name"]) for m in models if isinstance(m, dict) and m.get("name")]
    return names


def _pick_model(preferred: str, fallback: str, available: list[str]) -> str:
    if not available:
        return fallback
    if preferred in available:
        return preferred
    if fallback in available:
        return fallback
    return preferred


def select_route(
    research_text: str,
    *,
    complexity_hint: str | None = None,
    stack: StackType = "auto",
    available_models: list[str] | None = None,
    base_url: str | None = None,
    coder_override: str | None = None,
    router_override: str | None = None,
    workspace_dir: Path | None = None,
) -> RouteDecision:
    """Choose project complexity tier and CPU-safe local Ollama model pair."""
    complexity = classify_complexity(research_text, complexity_hint=complexity_hint, stack=stack)
    resolved_url = validate_ollama_url(base_url or os.getenv("OLLAMA_BASE_URL", DEFAULT_OLLAMA_URL))
    models = list_ollama_models(resolved_url) if available_models is None else list(available_models)

    env_coder = (coder_override or os.getenv("MIMIR_CODER_MODEL") or "").strip()
    env_router = (router_override or os.getenv("MIMIR_ROUTER_MODEL") or "").strip()

    if env_coder:
        coder_model = env_coder
        reason = "Using explicit coder model override."
    elif complexity == "complex" and COMPLEX_CANDIDATE_CODER in models:
        coder_model = COMPLEX_CANDIDATE_CODER
        reason = f"Complex scope and {COMPLEX_CANDIDATE_CODER} is locally available."
    else:
        coder_model = _pick_model(DEFAULT_CODER_MODEL, DEFAULT_CODER_MODEL, models)
        reason = (
            "Defaulted to Option A CPU-friendly coding model."
            if complexity == "small"
            else f"Complex scope detected; staying on {coder_model} until larger model is pulled."
        )

    if env_router:
        router_model = env_router
    elif complexity == "complex" and COMPLEX_CANDIDATE_ROUTER in models:
        router_model = COMPLEX_CANDIDATE_ROUTER
    else:
        router_model = _pick_model(DEFAULT_ROUTER_MODEL, DEFAULT_ROUTER_MODEL, models)

    num_ctx = 8192 if complexity == "small" else 16384
    model_warning = (
        f"COMPLEX full-stack scope assigned to small CPU model '{coder_model}'. "
        "3B models frequently fail multi-directory builds; consider qwen2.5-coder:7b+ or manual Studio edits."
        if complexity == "complex" and ("3b" in coder_model.lower() or "1b" in coder_model.lower())
        else None
    )
    handoff = build_handoff_commands(workspace_dir) if workspace_dir is not None else []
    return RouteDecision(
        complexity=complexity,
        stack=stack,
        coder_model=coder_model,
        router_model=router_model,
        num_ctx=num_ctx,
        reason=reason,
        model_warning=model_warning,
        available_models=models,
        handoff_commands=handoff,
    )


def _extract_target_files(spec: SpecDocument) -> list[str]:
    joined = "\n".join([spec.summary, *spec.goals, *spec.requirements, *spec.architecture])
    found: list[str] = []
    for raw in re.findall(r"`([^`\r\n]{1,120})`", joined):
        candidate = raw.strip().replace("\\", "/")
        if ".." in candidate or candidate.startswith("/") or ":" in candidate:
            continue
        if _SAFE_REL_FILE_RE.fullmatch(candidate) and candidate not in found:
            found.append(candidate)
    return found or ["index.html", "app.js"]


def _choose_verification_command(
    spec: SpecDocument,
    *,
    stack: StackType = "auto",
) -> Literal["npm run build", "pytest", "py_compile", "static_check"]:
    if stack in {"react_vite", "fullstack_react_express"}:
        return "npm run build"
    if stack == "python_fastapi":
        return "py_compile"
    if stack == "html":
        return "static_check"
    text = " ".join([spec.summary, *spec.requirements, *spec.architecture]).lower()
    if any(k in text for k in ("package.json", "vite", "next.js", "nextjs", "npm run build", "react")):
        return "npm run build"
    if any(k in text for k in ("pytest", "fastapi", "python")):
        return "pytest"
    return "static_check"


def build_plan_from_spec(
    spec: SpecDocument,
    route: RouteDecision,
    *,
    worktree_branch: str | None = None,
    worktree_path: str | None = None,
) -> ExecutionPlan:
    """Build a validated PLAN.json model from SPEC.md and routing decision."""
    corpus = " ".join([spec.summary, *spec.goals, *spec.requirements, *spec.architecture]).lower()
    hits = sum(1 for kw in _COMPLEX_KEYWORDS if kw in corpus)
    has_split_dirs = ("frontend" in corpus and "backend" in corpus)
    score = 15 + hits * 15 + (20 if len(corpus) >= 6000 else 0) + (10 if len(spec.requirements) >= 5 else 0)
    is_complex = route.complexity == "complex" or route.stack in _MULTIFILE_STACKS or hits >= 2 or has_split_dirs
    if route.stack == "html" and route.complexity != "complex":
        is_complex = False
    if is_complex:
        score = max(score, 60)
    score = min(100, max(0, score))

    model_warning = route.model_warning or (
        f"COMPLEX full-stack scope assigned to small CPU model '{route.coder_model}'. "
        "3B models frequently fail multi-directory builds; consider qwen2.5-coder:7b+ or manual Studio edits."
        if is_complex and ("3b" in route.coder_model.lower() or "1b" in route.coder_model.lower())
        else None
    )

    complexity_label: Literal["SIMPLE", "COMPLEX"] = "COMPLEX" if is_complex else "SIMPLE"
    mode: Literal["single_agent", "worktree_multi_agent_stub"] = (
        "worktree_multi_agent_stub" if is_complex else "single_agent"
    )
    openhands_hook: dict[str, Any] = (
        {
            "enabled": False,
            "status": "stubbed_no_docker",
            "reason": "Docker unavailable locally; multi-agent OpenHands hook deferred to Phase 2+.",
        }
        if is_complex
        else {
            "enabled": False,
            "status": "not_needed_simple_run",
            "reason": "Routed to single-agent OpenCode loop.",
        }
    )
    target_files = _extract_target_files(spec)
    manifest: list[str] = []
    if is_complex:
        from orchestrator.phased_coder import build_file_manifest

        manifest = build_file_manifest(corpus, spec.title, target_files=target_files, stack=route.stack)
    return ExecutionPlan(
        project_name=spec.title,
        complexity=complexity_label,
        stack=route.stack,
        complexity_score=score,
        execution_mode=mode,
        coder_model=route.coder_model,
        router_model=route.router_model,
        num_ctx=route.num_ctx,
        phases=[
            "SPEC_REVIEW",
            "CODING",
            "BUILD_CHECK",
            "SECURITY_SCAN",
            "SECURITY_REVIEW",
            "PR_REVIEW",
            "DEPLOY_REVIEW",
            "DEPLOYING",
            "DEPLOYED",
        ],
        target_files=target_files,
        manifest=manifest,
        verification_command=_choose_verification_command(spec, stack=route.stack),
        openhands_hook=openhands_hook,
        model_warning=model_warning,
        worktree_branch=worktree_branch,
        worktree_path=worktree_path,
    )


def write_plan_file(run_dir: Path, plan: ExecutionPlan) -> Path:
    """Atomically write validated PLAN.json inside run_dir."""
    plan_path = run_dir / "PLAN.json"
    atomic_write_text(plan_path, plan.model_dump_json(indent=2))
    return plan_path


def prepare_complex_worktree(
    run_dir: Path,
    run_id: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, str | None]:
    """Create an isolated git worktree branch strictly inside run_dir for COMPLEX runs."""
    safe_id = validate_run_id(run_id)
    branch = f"mimir/{safe_id}"
    resolved_run = run_dir.resolve()
    ws_dir = (resolved_run / "workspace").resolve()
    wt_root = (resolved_run / "worktrees").resolve()
    wt_path = (wt_root / f"complex-{safe_id}").resolve()
    if not ws_dir.is_relative_to(resolved_run) or not wt_path.is_relative_to(resolved_run):
        raise ValueError("Worktree path escapes run directory.")

    ws_dir.mkdir(parents=True, exist_ok=True)
    wt_root.mkdir(parents=True, exist_ok=True)
    git_exe = shutil.which("git.exe") or shutil.which("git")
    if not git_exe:
        return {"worktree_branch": branch, "worktree_path": None, "status": "git_not_found"}

    def _git(args: list[str]) -> subprocess.CompletedProcess[str]:
        return runner(
            [git_exe, *args],
            cwd=str(ws_dir),
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )

    try:
        if not (ws_dir / ".git").exists():
            init_res = _git(["init", "-b", "main"])
            if init_res.returncode != 0:
                return {"worktree_branch": branch, "worktree_path": None, "status": "git_init_failed"}
            _git(["add", "."])
            commit_res = _git(
                ["-c", "user.name=Mimir", "-c", "user.email=mimir@localhost", "commit", "--allow-empty", "-m", f"chore: init run {safe_id}"]
            )
            if commit_res.returncode != 0:
                return {"worktree_branch": branch, "worktree_path": None, "status": "git_commit_failed"}
        if wt_path.exists():
            return {"worktree_branch": branch, "worktree_path": str(wt_path), "status": "worktree_exists"}
        wt_res = _git(["worktree", "add", "-b", branch, str(wt_path), "HEAD"])
        if wt_res.returncode != 0:
            return {"worktree_branch": branch, "worktree_path": None, "status": "worktree_add_failed"}
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {"worktree_branch": branch, "worktree_path": None, "status": "worktree_unavailable"}

    return {"worktree_branch": branch, "worktree_path": str(wt_path), "status": "worktree_ready"}


def estimate_dev_seconds(
    complexity_score: int,
    coder_model: str,
    historical_avg_s: float | None = None,
) -> tuple[int, int]:
    """Estimate CPU-only local generation duration range (min_s, max_s)."""
    score = max(0, min(100, int(complexity_score)))
    model_lower = (coder_model or "").lower()
    if "32b" in model_lower:
        model_factor = 3.2
    elif "14b" in model_lower:
        model_factor = 2.2
    elif "7b" in model_lower:
        model_factor = 1.6
    else:
        model_factor = 1.0

    baseline_s = (35.0 + score * 2.1) * model_factor
    if historical_avg_s is not None and historical_avg_s > 0:
        blended = (baseline_s * 0.5) + (float(historical_avg_s) * 0.5)
    else:
        blended = baseline_s

    min_s = max(15, int(round(blended * 0.75)))
    max_s = max(min_s + 20, int(round(blended * 1.35)))
    return min_s, max_s
