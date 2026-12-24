"""TDD tests for optional Phase 2/3 toolchain probes and /health reporting."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from adapters.tooling_hooks import check_optional_tools
from orchestrator.main import create_app


def test_check_optional_tools_reports_missing_without_failing(tmp_path: Path) -> None:
    tools = check_optional_tools(tools_dir=tmp_path / "tools", which_fn=lambda _: None)
    names = [t.name for t in tools]
    assert names == ["docker", "pr-agent", "strix", "openhands"]
    assert all(not t.available for t in tools)
    assert all(t.path is None for t in tools)


def test_check_optional_tools_detects_cli_and_cloned_dirs(tmp_path: Path) -> None:
    tools_dir = tmp_path / "tools"
    (tools_dir / "pr-agent").mkdir(parents=True)
    (tools_dir / "openhands").mkdir(parents=True)

    fake_bins = {
        "docker.exe": r"C:\Program Files\Docker\docker.exe",
        "strix.exe": r"C:\tools\strix.exe",
    }

    tools = check_optional_tools(
        tools_dir=tools_dir,
        which_fn=lambda name: fake_bins.get(name),
    )
    by_name = {t.name: t for t in tools}

    assert by_name["docker"].available is True
    assert by_name["docker"].path == r"C:\Program Files\Docker\docker.exe"
    assert by_name["pr-agent"].available is True
    assert by_name["pr-agent"].mode == "local_repo"
    assert by_name["strix"].available is True
    assert by_name["openhands"].available is True
    assert by_name["openhands"].mode == "local_repo"


def test_health_endpoint_includes_optional_tools_non_fatally(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "mimir.db",
        runs_root=tmp_path / "runs",
        tools_dir=tmp_path / "tools",
        model_list_fn=lambda: ["qwen2.5-coder:3b", "llama3.2:1b"],
    )
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "optional_tools" in data
        tool_names = [t["name"] for t in data["optional_tools"]]
        assert tool_names == ["docker", "pr-agent", "strix", "openhands"]
