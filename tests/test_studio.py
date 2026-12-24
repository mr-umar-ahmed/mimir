from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from adapters.opencode_runner import OpenCodeResult
from adapters.pr_agent_runner import PRReviewReport
from adapters.security_runner import SecurityFinding, SecurityReport
from adapters.vercel_runner import DeployReport
from orchestrator.main import create_app
from orchestrator.pipeline import BuildCheckResult
from orchestrator.router import estimate_dev_seconds
from orchestrator.studio import (
    MAX_WORKSPACE_FILE_BYTES,
    list_workspace_files,
    read_workspace_file,
    write_workspace_file,
)


def test_estimate_dev_seconds_scales_with_complexity_and_history() -> None:
    low_min, low_max = estimate_dev_seconds(15, "qwen2.5-coder:3b", historical_avg_s=None)
    hi_min, hi_max = estimate_dev_seconds(75, "qwen2.5-coder:7b", historical_avg_s=None)
    assert 15 <= low_min < low_max
    assert hi_max > low_max

    cal_min, cal_max = estimate_dev_seconds(15, "qwen2.5-coder:3b", historical_avg_s=200.0)
    assert cal_min > low_min
    assert cal_max > cal_min


def test_workspace_file_helpers_enforce_containment_and_size_cap(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("x", encoding="utf-8")
    (ws / ".netlify").mkdir()
    (ws / ".netlify" / "state.json").write_text("{}", encoding="utf-8")
    (ws / "node_modules").mkdir()
    (ws / "node_modules" / "pkg.js").write_text("x", encoding="utf-8")
    (ws / "src").mkdir()
    (ws / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    (ws / "src" / "app.js").write_text("console.log(1);", encoding="utf-8")

    assert list_workspace_files(ws) == ["index.html", "src/app.js"]
    rel, content = read_workspace_file(ws, "src/app.js")
    assert rel == "src/app.js"
    assert "console.log" in content

    saved_rel, size = write_workspace_file(ws, "src/new.css", "body { color: white; }")
    assert saved_rel == "src/new.css"
    assert size > 0

    for bad in ("../outside.txt", r"..\outside.txt", "/etc/passwd", r"C:\Windows\win.ini", ".git/config", ".netlify/state.json", "node_modules/a.js", "CON.txt"):
        with pytest.raises(ValueError):
            read_workspace_file(ws, bad)
        with pytest.raises(ValueError):
            write_workspace_file(ws, bad, "bad")

    with pytest.raises(ValueError):
        write_workspace_file(ws, "huge.txt", "a" * (MAX_WORKSPACE_FILE_BYTES + 1))


def _make_studio_app(tmp_path: Path, *, bad_security: bool = False):
    calls: list[str] = []

    def fake_opencode(ws: Path, model: str, prompt: str, **kwargs):
        calls.append(f"opencode:{prompt[:30]}")
        (ws / "index.html").write_text("<h1>Updated</h1>", encoding="utf-8")
        return OpenCodeResult(
            succeeded=True,
            status="ok",
            command=["opencode.exe"],
            exit_code=0,
            model=model,
            changed_files=["index.html"],
        )

    def fake_build(ws: Path, report_path: Path, **kwargs):
        calls.append("build")
        rep = BuildCheckResult(passed=True, kind="static_html_check", command=[], exit_code=0)
        report_path.write_text(rep.model_dump_json(), encoding="utf-8")
        return rep

    def fake_sec(ws: Path, report_path: Path, **kwargs):
        calls.append("security")
        findings = [SecurityFinding(check_id="js.xss", path="index.html", line=1, severity="ERROR", message="XSS")] if bad_security else []
        rep = SecurityReport(passed=not findings, config="auto", findings=findings)
        report_path.write_text(rep.model_dump_json(), encoding="utf-8")
        return rep

    def fake_pr(ws: Path, report_path: Path, **kwargs):
        rep = PRReviewReport(
            status="skipped_no_git_repo",
            repo_present=True,
            has_git_diff=False,
            recommended_command="stub",
            summary="stub",
        )
        report_path.write_text(rep.model_dump_json(), encoding="utf-8")
        return rep

    def fake_deploy(ws: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
        assert deploy_approved is True
        calls.append("deploy")
        rep = DeployReport(
            succeeded=True,
            provider="netlify",
            exit_code=0,
            live_url="https://studio-updated.netlify.app",
            command=["netlify.cmd"],
        )
        report_path.write_text(rep.model_dump_json(), encoding="utf-8")
        return rep

    app = create_app(
        db_path=tmp_path / "mimir.db",
        runs_root=tmp_path / "runs",
        tools_dir=tmp_path / "tools",
        opencode_fn=fake_opencode,
        build_fn=fake_build,
        security_fn=fake_sec,
        pr_review_fn=fake_pr,
        deploy_fn=fake_deploy,
        netlify_deploy_fn=fake_deploy,
        netlify_available_fn=lambda: True,
        helper_chat_fn=lambda msg, **k: f"Local helper reply: {msg}",
        model_list_fn=lambda: ["qwen2.5-coder:3b", "llama3.2:1b"],
    )
    return app, calls


def test_studio_file_endpoints_and_put_cors(tmp_path: Path) -> None:
    app, _ = _make_studio_app(tmp_path)
    with TestClient(app) as client:
        cors = client.options(
            "/runs/st-001/files/index.html",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert cors.status_code == 200
        assert "PUT" in (cors.headers.get("access-control-allow-methods") or "")

        created = client.post(
            "/runs",
            json={
                "run_id": "st-001",
                "project_name": "Studio Demo",
                "research_input": "Build a static todo app.",
                "deploy_provider": "netlify",
            },
        )
        assert created.status_code == 201
        assert created.json()["estimated_dev_seconds_min"] >= 15
        assert created.json()["estimated_dev_seconds_max"] > created.json()["estimated_dev_seconds_min"]

        saved = client.put("/runs/st-001/files/index.html", json={"content": "<h1>Manual</h1>"})
        assert saved.status_code == 200
        listing = client.get("/runs/st-001/files").json()
        assert "index.html" in listing["files"]
        fetched = client.get("/runs/st-001/files/index.html").json()
        assert fetched["content"] == "<h1>Manual</h1>"

        bad = client.put("/runs/st-001/files/..%2Fevil.txt", json={"content": "x"})
        assert bad.status_code in (400, 404)

        helper = client.post("/runs/st-001/helper/chat", json={"message": "How do I center a div?"})
        assert helper.status_code == 200
        assert "Local helper reply" in helper.json()["reply"]


def test_iterate_manual_proceed_skips_opencode_and_redeploys(tmp_path: Path) -> None:
    app, calls = _make_studio_app(tmp_path)
    with TestClient(app) as client:
        client.post(
            "/runs",
            json={"run_id": "it-001", "project_name": "Iterate", "research_input": "Static page.", "deploy_provider": "netlify"},
        )
        client.post("/runs/it-001/approve", json={"gate": "SPEC_REVIEW", "approved": True})
        client.post("/runs/it-001/approve", json={"gate": "SECURITY_REVIEW", "approved": True})
        client.post("/runs/it-001/approve", json={"gate": "DEPLOY_REVIEW", "approved": True})
        calls.clear()

        res = client.post("/runs/it-001/iterate", json={"preset": "manual_proceed"})
        assert res.status_code == 200
        body = res.json()
        assert body["phase"] == "DEPLOYED"
        assert body["deploy_url"] == "https://studio-updated.netlify.app"
        assert body["iteration_count"] == 1
        assert all(not c.startswith("opencode:") for c in calls)
        assert calls == ["build", "security", "deploy"]

        sat = client.post("/runs/it-001/satisfy", json={"satisfied": True})
        assert sat.status_code == 200
        assert sat.json()["satisfied"] is True


def test_iterate_ai_preset_runs_opencode_build_security_deploy(tmp_path: Path) -> None:
    app, calls = _make_studio_app(tmp_path)
    with TestClient(app) as client:
        client.post(
            "/runs",
            json={"run_id": "it-002", "project_name": "Iterate AI", "research_input": "Static page.", "deploy_provider": "netlify"},
        )
        client.post("/runs/it-002/approve", json={"gate": "SPEC_REVIEW", "approved": True})
        client.post("/runs/it-002/approve", json={"gate": "SECURITY_REVIEW", "approved": True})
        client.post("/runs/it-002/approve", json={"gate": "DEPLOY_REVIEW", "approved": True})
        calls.clear()

        bad_custom = client.post("/runs/it-002/iterate", json={"preset": "custom", "instructions": "  "})
        assert bad_custom.status_code == 400

        res = client.post(
            "/runs/it-002/iterate",
            json={"preset": "improve_ui", "instructions": "Increase spacing and contrast."},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["phase"] == "DEPLOYED"
        assert body["iteration_count"] == 1
        assert body["coding_duration_s"] is not None and body["coding_duration_s"] >= 0
        assert any(c.startswith("opencode:") for c in calls)
        assert "build" in calls and "security" in calls and "deploy" in calls
