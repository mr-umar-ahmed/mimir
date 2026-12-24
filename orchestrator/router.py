"""Small vs. complex project router and local Ollama model selector."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from orchestrator.gates import build_handoff_commands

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
)


class RouteDecision(BaseModel):
    complexity: Literal["small", "complex"]
    coder_model: str
    router_model: str
    num_ctx: int
    reason: str
    available_models: list[str] = []
    handoff_commands: list[str] = []


def validate_ollama_url(url: str) -> str:
    """Validate Ollama base URL (http/https only, no embedded credentials)."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid Ollama URL: {url!r}")
    if parsed.username or parsed.password:
        raise ValueError("Ollama URL must not include embedded credentials.")
    return url.strip().rstrip("/")


def classify_complexity(research_text: str, complexity_hint: str | None = None) -> Literal["small", "complex"]:
    """Classify project scope as small or complex using keyword and size heuristics."""
    if complexity_hint is not None:
        normalized = complexity_hint.strip().lower()
        if normalized in {"small", "complex"}:
            return normalized  # type: ignore[return-value]
        raise ValueError("complexity_hint must be 'small' or 'complex'.")

    lowered = research_text.lower()
    hits = sum(1 for kw in _COMPLEX_KEYWORDS if kw in lowered)
    if hits >= 2 or len(research_text) >= 6000:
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
    available_models: list[str] | None = None,
    base_url: str | None = None,
    coder_override: str | None = None,
    router_override: str | None = None,
    workspace_dir: Path | None = None,
) -> RouteDecision:
    """Choose project complexity tier and CPU-safe local Ollama model pair."""
    complexity = classify_complexity(research_text, complexity_hint=complexity_hint)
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
    handoff = build_handoff_commands(workspace_dir) if workspace_dir is not None else []
    return RouteDecision(
        complexity=complexity,
        coder_model=coder_model,
        router_model=router_model,
        num_ctx=num_ctx,
        reason=reason,
        available_models=models,
        handoff_commands=handoff,
    )
