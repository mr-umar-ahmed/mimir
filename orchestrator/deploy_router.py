"""Deploy target resolution, Vercel/Netlify routing, and local-backend guard."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from adapters.netlify_runner import deploy_to_netlify, is_netlify_available
from adapters.vercel_runner import DeployReport
from orchestrator.state import atomic_write_text


def resolve_deploy_target(workspace_dir: Path) -> tuple[Path, str, str | None, list[str], str | None]:
    """Return (publish_path, publish_rel, backend_hosting, local_commands, warning)."""
    ws_root = workspace_dir.resolve()
    has_backend = (ws_root / "backend" / "package.json").is_file()
    has_python_api = (ws_root / "main.py").is_file() and (ws_root / "requirements.txt").is_file()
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
    elif has_python_api:
        backend_hosting = "local_only"
        local_cmds.extend(
            [
                "pip install -r requirements.txt",
                "uvicorn main:app --host 127.0.0.1 --port 8000",
            ]
        )
        warning = (
            "Python FastAPI backend detected: static hosting cannot execute FastAPI. "
            "Run locally using the listed uvicorn commands."
        )
    return publish_path, publish_rel, backend_hosting, local_cmds, warning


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
    deps: Any,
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

    netlify_fn: Callable[..., Any] = deps.netlify_deploy_fn or deploy_to_netlify
    netlify_ready: Callable[[], bool] = deps.netlify_available_fn or is_netlify_available
    attempts: list[dict[str, Any]] = []

    def _call_deploy(fn: Callable[..., Any]) -> DeployReport:
        try:
            return fn(ws_dir, report_path, deploy_approved=deploy_approved, **meta_kwargs)
        except TypeError:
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
