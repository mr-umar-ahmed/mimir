"""Mimir Studio API router: safe workspace file editor, iterate loop, and local Ollama helper."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from orchestrator.gates import Gate
from orchestrator.pipeline import PipelineDeps, run_build_security_deploy
from orchestrator.router import DEFAULT_OLLAMA_URL, DEFAULT_ROUTER_MODEL, validate_ollama_url
from orchestrator.state import (
    InvalidTransitionError,
    RunPhase,
    RunRecord,
    RunStore,
    atomic_write_text,
    resolve_run_dir,
)

MAX_WORKSPACE_FILE_BYTES = 512 * 1024
_SKIP_DIRS = frozenset({".git", ".netlify", "node_modules", "__pycache__"})
_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

IteratePreset = Literal["improve_ui", "improve_features", "fix_bug", "manual_proceed", "custom"]

_PRESET_PROMPTS: dict[str, str] = {
    "improve_ui": (
        "Improve the UI/UX, visual hierarchy, spacing, typography, accessibility, and responsive layout "
        "of the existing project files without breaking existing features or adding unnecessary dependencies."
    ),
    "improve_features": (
        "Enhance existing functionality and add thoughtful, practical improvements matching SPEC.md "
        "while keeping the app clean, local-first, and free of hardcoded secrets or unsafe innerHTML."
    ),
    "fix_bug": (
        "Audit the existing workspace files for broken interactions, missing local asset references, "
        "console errors, or edge-case bugs, and apply minimal targeted fixes."
    ),
    "custom": "Apply the requested revision cleanly inside the existing workspace.",
}


class SaveFileRequest(BaseModel):
    content: str


class IterateRequest(BaseModel):
    preset: IteratePreset
    instructions: str | None = Field(default=None, max_length=4000)


class SatisfyRequest(BaseModel):
    satisfied: bool = True


class HelperChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    model: str | None = Field(default=None, max_length=128)


def resolve_workspace_file(workspace_dir: Path, raw_path: str) -> Path:
    """Resolve a strictly contained relative POSIX file path inside workspace_dir."""
    if not raw_path or "\x00" in raw_path:
        raise ValueError("Invalid workspace file path.")
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise ValueError("Absolute paths are not allowed.")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts or ".." in parts:
        raise ValueError("Path traversal is not allowed.")
    for seg in parts:
        if seg.lower() in _SKIP_DIRS or seg.split(".", 1)[0].upper() in _WIN_RESERVED:
            raise ValueError(f"Path segment is forbidden: {seg}")

    ws_root = workspace_dir.resolve()
    current = ws_root
    for seg in parts:
        current = current / seg
        if current.is_symlink():
            raise ValueError("Symlinks are not allowed.")
    resolved = current.resolve()
    if not resolved.is_relative_to(ws_root) or resolved == ws_root:
        raise ValueError("Resolved path escapes workspace directory.")
    return resolved


def list_workspace_files(workspace_dir: Path) -> list[str]:
    """List sorted relative POSIX file paths inside workspace_dir, skipping internal dirs."""
    ws_root = workspace_dir.resolve()
    if not ws_root.exists():
        return []
    found: list[str] = []
    for root, dirs, files in os.walk(ws_root, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs if d.lower() not in _SKIP_DIRS and not (Path(root) / d).is_symlink()
        )
        root_path = Path(root)
        for fname in sorted(files):
            candidate = root_path / fname
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if resolved.is_relative_to(ws_root) and resolved.is_file():
                found.append(resolved.relative_to(ws_root).as_posix())
    return sorted(found)


def read_workspace_file(workspace_dir: Path, raw_path: str) -> tuple[str, str]:
    target = resolve_workspace_file(workspace_dir, raw_path)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Workspace file not found: {raw_path}")
    if target.stat().st_size > MAX_WORKSPACE_FILE_BYTES:
        raise ValueError("File exceeds 512 KB editor limit.")
    rel = target.relative_to(workspace_dir.resolve()).as_posix()
    return rel, target.read_text(encoding="utf-8", errors="replace")


def write_workspace_file(workspace_dir: Path, raw_path: str, content: str) -> tuple[str, int]:
    encoded_len = len(content.encode("utf-8"))
    if encoded_len > MAX_WORKSPACE_FILE_BYTES:
        raise ValueError("File exceeds 512 KB editor limit.")
    target = resolve_workspace_file(workspace_dir, raw_path)
    atomic_write_text(target, content)
    rel = target.relative_to(workspace_dir.resolve()).as_posix()
    return rel, encoded_len


def chat_local_helper(
    message: str,
    *,
    model: str = DEFAULT_ROUTER_MODEL,
    context_summary: str = "",
    base_url: str | None = None,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Send a quick helper prompt to local Ollama /api/chat without external network calls."""
    safe_url = validate_ollama_url(base_url or os.getenv("OLLAMA_BASE_URL", DEFAULT_OLLAMA_URL))
    system_prompt = (
        "You are Mimir's concise local coding assistant. Help improve HTML/CSS/JS/Python code safely."
        + (f"\nActive run context:\n{context_summary[:1000]}" if context_summary else "")
    )
    try:
        with httpx.Client(timeout=120.0, transport=transport) as client:
            resp = client.post(
                f"{safe_url}/api/chat",
                json={
                    "model": model,
                    "stream": False,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": message},
                    ],
                },
            )
            resp.raise_for_status()
            payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError(f"Local Ollama helper unavailable: {exc}") from exc
    msg = payload.get("message") if isinstance(payload, dict) else None
    content = msg.get("content") if isinstance(msg, dict) else None
    return str(content or "").strip() or "No response returned from local Ollama."


def build_studio_router(
    *,
    get_store: Callable[[], RunStore],
    deps: PipelineDeps,
    require_auth: Callable[..., Any],
    build_response: Callable[[RunStore, RunRecord], Any],
    helper_chat_fn: Callable[..., str] | None = None,
) -> APIRouter:
    router = APIRouter()
    chat_impl = helper_chat_fn or chat_local_helper

    def _get_run_and_ws(run_id: str) -> tuple[RunStore, RunRecord, Path]:
        store = get_store()
        try:
            rec = store.get_run(run_id)
            if rec is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found.")
            run_dir = resolve_run_dir(store.runs_root, rec.run_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        ws_dir = run_dir / "workspace"
        ws_dir.mkdir(parents=True, exist_ok=True)
        return store, rec, ws_dir

    @router.get("/runs/{run_id}/files", dependencies=[Depends(require_auth)])
    def list_files(run_id: str) -> dict[str, Any]:
        _, rec, ws_dir = _get_run_and_ws(run_id)
        return {"run_id": rec.run_id, "files": list_workspace_files(ws_dir)}

    @router.get("/runs/{run_id}/files/{file_path:path}", dependencies=[Depends(require_auth)])
    def get_file(run_id: str, file_path: str) -> dict[str, str]:
        _, _, ws_dir = _get_run_and_ws(run_id)
        try:
            rel, content = read_workspace_file(ws_dir, file_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        return {"path": rel, "content": content}

    @router.put("/runs/{run_id}/files/{file_path:path}", dependencies=[Depends(require_auth)])
    def put_file(run_id: str, file_path: str, body: SaveFileRequest) -> dict[str, Any]:
        store, rec, ws_dir = _get_run_and_ws(run_id)
        try:
            rel, size = write_workspace_file(ws_dir, file_path, body.content)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        store.add_log(rec.run_id, "INFO", rec.phase, f"Studio saved workspace file: {rel} ({size} bytes).")
        return {"path": rel, "bytes": size}

    @router.post("/runs/{run_id}/satisfy", dependencies=[Depends(require_auth)])
    def mark_satisfied(run_id: str, body: SatisfyRequest) -> Any:
        store, rec, _ = _get_run_and_ws(run_id)
        updated = store.update_fields(rec.run_id, satisfied=int(body.satisfied))
        store.add_log(rec.run_id, "INFO", updated.phase, f"Operator satisfaction set to {body.satisfied}.")
        return build_response(store, updated)

    @router.post("/runs/{run_id}/iterate", dependencies=[Depends(require_auth)])
    def iterate_run(run_id: str, body: IterateRequest) -> Any:
        store, rec, ws_dir = _get_run_and_ws(run_id)
        extra = (body.instructions or "").strip()
        if body.preset == "custom" and not extra:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Custom preset requires instructions.")

        target_phase = RunPhase.BUILD_CHECK if body.preset == "manual_proceed" else RunPhase.CODING
        try:
            updated = store.transition(
                rec.run_id,
                target_phase,
                note=f"Studio iteration started ({body.preset}).",
                updates={
                    "iteration_count": rec.iteration_count + 1,
                    "satisfied": 0,
                    "last_error": None,
                },
            )
        except InvalidTransitionError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

        if body.preset != "manual_proceed":
            store.update_fields(rec.run_id, coding_started_at=datetime.now(timezone.utc).isoformat())
            prompt_base = _PRESET_PROMPTS[body.preset]
            revision_prompt = (
                f"Revise the existing workspace project '{rec.project_name}' carefully.\n"
                f"Goal: {prompt_base}\n"
                + (f"Operator instructions: {extra}\n" if extra else "")
                + "Keep all local asset references valid and avoid unsafe innerHTML or hardcoded secrets."
            )
            files = [f for f in ("SPEC.md", "PLAN.json") if (ws_dir / f).exists()]
            t0 = time.perf_counter()
            res = deps.opencode_fn(
                ws_dir,
                rec.coder_model,
                revision_prompt,
                files=files,
                auto_approve=True,
                allow_fallback_writes=rec.allow_fallback_writes,
            )
            total_dur = round((updated.coding_duration_s or 0.0) + (time.perf_counter() - t0), 2)
            if not res.succeeded:
                failed = store.transition(
                    rec.run_id,
                    RunPhase.NEEDS_HUMAN_REVIEW,
                    note=f"Studio AI iteration ({body.preset}) failed.",
                    updates={"last_error": res.error or "OpenCode revision failed.", "coding_duration_s": total_dur},
                )
                return build_response(store, failed)
            store.transition(
                rec.run_id,
                RunPhase.BUILD_CHECK,
                note=f"Studio AI revision applied ({len(getattr(res, 'changed_files', []))} file(s) changed).",
                updates={"coding_duration_s": total_dur, "last_error": None},
            )

        store.record_gate_decision(rec.run_id, Gate.DEPLOY_REVIEW.value, True, notes=f"Studio iterate: {body.preset}")
        final = run_build_security_deploy(
            store,
            rec.run_id,
            deps,
            allow_code_retries=(body.preset != "manual_proceed"),
        )
        return build_response(store, final)

    @router.post("/runs/{run_id}/helper/chat", dependencies=[Depends(require_auth)])
    def helper_chat(run_id: str, body: HelperChatRequest) -> dict[str, str]:
        _, rec, ws_dir = _get_run_and_ws(run_id)
        model = body.model or rec.router_model
        files_summary = ", ".join(list_workspace_files(ws_dir)[:20])
        ctx = f"Run: {rec.run_id} ({rec.project_name}), phase={rec.phase.value}, files=[{files_summary}]"
        try:
            reply = chat_impl(body.message, model=model, context_summary=ctx)
        except RuntimeError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
        return {"model": model, "reply": reply}

    return router
