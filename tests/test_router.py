from pathlib import Path
import httpx
import pytest

from orchestrator.router import (
    classify_complexity,
    list_ollama_models,
    select_route,
    validate_ollama_url,
)


def test_classify_complexity_small_vs_complex() -> None:
    assert classify_complexity("Build a simple static todo page with localStorage.") == "small"
    complex_spec = (
        "Build a multi-tenant SaaS platform with PostgreSQL, Redis queues, OAuth RBAC auth, "
        "Stripe billing webhooks, microservices API gateway, and real-time analytics."
    )
    assert classify_complexity(complex_spec) == "complex"
    assert classify_complexity("tiny app", complexity_hint="complex") == "complex"
    assert classify_complexity(complex_spec, complexity_hint="small") == "small"


def test_validate_ollama_url_rejects_unsafe_schemes_and_creds() -> None:
    assert validate_ollama_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    with pytest.raises(ValueError):
        validate_ollama_url("file:///etc/passwd")
    with pytest.raises(ValueError):
        validate_ollama_url("http://user:pass@127.0.0.1:11434")


def test_list_ollama_models_parses_tags_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200,
            json={"models": [{"name": "qwen2.5-coder:3b"}, {"name": "llama3.2:1b"}]},
        )

    models = list_ollama_models(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
    )
    assert models == ["qwen2.5-coder:3b", "llama3.2:1b"]


def test_select_route_defaults_to_option_a_when_offline() -> None:
    decision = select_route(
        "Simple landing page",
        available_models=[],
        workspace_dir=Path(r"E:\PROJECTS\MIMIR\mimir\mimir_runs\r1\workspace"),
    )
    assert decision.complexity == "small"
    assert decision.coder_model == "qwen2.5-coder:3b"
    assert decision.router_model == "llama3.2:1b"
    assert decision.num_ctx <= 16384
    assert any(cmd.startswith("zed ") for cmd in decision.handoff_commands)


def test_select_route_respects_explicit_override_and_available_models() -> None:
    decision = select_route(
        "Fullstack SaaS with postgres, auth, billing, websocket, microservices.",
        available_models=["qwen2.5-coder:3b", "qwen2.5-coder:7b", "llama3.2:1b"],
        coder_override="qwen2.5-coder:7b",
    )
    assert decision.complexity == "complex"
    assert decision.coder_model == "qwen2.5-coder:7b"
    assert decision.router_model == "llama3.2:1b"
