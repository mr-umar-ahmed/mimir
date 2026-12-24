from pathlib import Path
import httpx
import pytest

from adapters.research import parse_research_to_spec
from orchestrator.router import (
    build_plan_from_spec,
    classify_complexity,
    list_ollama_models,
    prepare_complex_worktree,
    select_route,
    validate_ollama_url,
    write_plan_file,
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


def test_build_and_write_plan_json_simple_vs_complex(tmp_path: Path) -> None:
    simple_spec = parse_research_to_spec(
        "Static Counter",
        "Build a simple static HTML counter app using `index.html` and `app.js`.",
    )
    simple_route = select_route("simple static html", available_models=["qwen2.5-coder:3b", "llama3.2:1b"])
    simple_plan = build_plan_from_spec(simple_spec, simple_route)
    assert simple_plan.complexity == "SIMPLE"
    assert simple_plan.execution_mode == "single_agent"
    assert simple_plan.verification_command == "static_check"
    assert "index.html" in simple_plan.target_files
    assert simple_plan.openhands_hook["enabled"] is False

    plan_path = write_plan_file(tmp_path, simple_plan)
    assert plan_path == tmp_path / "PLAN.json"
    assert plan_path.exists()

    complex_spec = parse_research_to_spec(
        "SaaS Hub",
        "Multi-tenant platform with PostgreSQL, Redis, OAuth RBAC, Stripe webhooks, and pytest suite.",
    )
    complex_route = select_route(complex_spec.summary, available_models=["qwen2.5-coder:3b", "llama3.2:1b"])
    complex_plan = build_plan_from_spec(complex_spec, complex_route)
    assert complex_plan.complexity == "COMPLEX"
    assert complex_plan.execution_mode == "worktree_multi_agent_stub"
    assert complex_plan.complexity_score >= 50
    assert complex_plan.openhands_hook["status"] == "stubbed_no_docker"


def test_prepare_complex_worktree_stays_isolated_inside_run_dir(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-cx-1"
    (run_dir / "workspace").mkdir(parents=True)
    result = prepare_complex_worktree(run_dir, "run-cx-1")
    assert result["worktree_branch"] == "mimir/run-cx-1"
    if result["worktree_path"] is not None:
        wt_path = Path(result["worktree_path"]).resolve()
        assert wt_path.is_relative_to(run_dir.resolve())
        assert wt_path.exists()


def test_kanban_fullstack_spec_classified_complex_with_3b_warning() -> None:
    kanban_text = (
        "TaskFlow Full-Stack Kanban Board. DO NOT build a single index.html file. "
        "Backend (/backend): Node.js + Express REST API persisting to backend/data/db.json. "
        "Frontend (/frontend): React (Vite) + Tailwind CSS communicating via fetch."
    )
    assert classify_complexity(kanban_text) == "complex"
    route = select_route(kanban_text, available_models=["qwen2.5-coder:3b", "llama3.2:1b"])
    assert route.complexity == "complex"
    spec = parse_research_to_spec("TaskFlow Full-Stack Kanban Board", kanban_text)
    plan = build_plan_from_spec(spec, route)
    assert plan.complexity == "COMPLEX"
    assert plan.complexity_score >= 60
    assert plan.model_warning is not None
    assert "3b" in plan.model_warning.lower()


def test_explicit_stack_routes_multifile_stacks_to_phased_and_keeps_html_simple() -> None:
    html_spec = parse_research_to_spec("Simple Notes", "Build a notes app.")
    html_route = select_route("Build a notes app.", stack="html", available_models=["qwen2.5-coder:3b", "llama3.2:1b"])
    html_plan = build_plan_from_spec(html_spec, html_route)
    assert html_route.stack == "html"
    assert html_plan.complexity == "SIMPLE"
    assert html_plan.execution_mode == "single_agent"
    assert html_plan.verification_command == "static_check"

    vite_spec = parse_research_to_spec("React Notes", "Build a notes app.")
    vite_route = select_route("Build a notes app.", stack="react_vite", available_models=["qwen2.5-coder:3b", "llama3.2:1b"])
    vite_plan = build_plan_from_spec(vite_spec, vite_route)
    assert vite_route.stack == "react_vite"
    assert vite_plan.complexity == "COMPLEX"
    assert vite_plan.verification_command == "npm run build"
    assert vite_plan.manifest == [
        "package.json",
        "vite.config.js",
        "index.html",
        "src/main.jsx",
        "src/index.css",
        "src/App.jsx",
        "README.md",
    ]
    assert vite_plan.model_warning is not None

    fa_spec = parse_research_to_spec("Notes API", "Build a notes service.")
    fa_route = select_route("Build a notes service.", stack="python_fastapi", available_models=["qwen2.5-coder:3b", "llama3.2:1b"])
    fa_plan = build_plan_from_spec(fa_spec, fa_route)
    assert fa_route.stack == "python_fastapi"
    assert fa_plan.complexity == "COMPLEX"
    assert fa_plan.verification_command == "py_compile"
    assert fa_plan.manifest == ["requirements.txt", "main.py", "static/index.html", "README.md"]
