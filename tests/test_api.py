from pathlib import Path
from fastapi.testclient import TestClient

from adapters.opencode_runner import OpenCodeResult
from adapters.pr_agent_runner import PRReviewReport
from adapters.security_runner import SecurityFinding, SecurityReport
from adapters.vercel_runner import DeployReport
from orchestrator.main import create_app
from orchestrator.pipeline import BuildCheckResult


def _make_stub_app(tmp_path: Path, *, api_token: str | None = None, findings: list[SecurityFinding] | None = None, coding_ok: bool = True):
    def fake_opencode(workspace_dir: Path, model: str, prompt: str, **kwargs):
        (workspace_dir / "index.html").write_text("<h1>Hello</h1>", encoding="utf-8")
        return OpenCodeResult(
            succeeded=coding_ok,
            status="ok" if coding_ok else "NO_WORKSPACE_MUTATION",
            command=["opencode.cmd", "run"],
            exit_code=0 if coding_ok else 0,
            model=model,
            changed_files=["index.html"] if coding_ok else [],
            events=[],
            error=None if coding_ok else "NO_WORKSPACE_MUTATION",
        )

    def fake_build(workspace_dir: Path, report_path: Path, **kwargs):
        rep = BuildCheckResult(passed=True, kind="static_html_check", command=[], exit_code=0)
        report_path.write_text(rep.model_dump_json(indent=2), encoding="utf-8")
        return rep

    call_count = {"sec": 0}

    def fake_security(workspace_dir: Path, report_path: Path, **kwargs):
        call_count["sec"] += 1
        active_findings = (findings or []) if call_count["sec"] == 1 else []
        rep = SecurityReport(
            passed=len(active_findings) == 0,
            config="auto",
            findings=active_findings,
            severity_counts={"ERROR": len(active_findings)} if active_findings else {},
            errors=[],
        )
        report_path.write_text(rep.model_dump_json(indent=2), encoding="utf-8")
        return rep

    def fake_pr(workspace_dir: Path, report_path: Path, **kwargs):
        rep = PRReviewReport(
            status="stubbed_phase2_ready",
            repo_present=True,
            has_git_diff=False,
            recommended_command="python -m pr_agent.cli",
            summary="Phase 2 PR-Agent stub",
        )
        report_path.write_text(rep.model_dump_json(indent=2), encoding="utf-8")
        return rep

    def fake_deploy(workspace_dir: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
        assert deploy_approved is True
        rep = DeployReport(
            succeeded=True,
            exit_code=0,
            live_url="https://mimir-test.vercel.app",
            command=["vercel.cmd", "--prod", "--yes"],
        )
        report_path.write_text(rep.model_dump_json(indent=2), encoding="utf-8")
        return rep

    return create_app(
        db_path=tmp_path / "mimir.db",
        runs_root=tmp_path / "runs",
        tools_dir=tmp_path / "tools",
        api_token=api_token,
        opencode_fn=fake_opencode,
        build_fn=fake_build,
        security_fn=fake_security,
        pr_review_fn=fake_pr,
        deploy_fn=fake_deploy,
        model_list_fn=lambda: ["qwen2.5-coder:3b", "llama3.2:1b"],
    )


def test_full_happy_path_auto_resumes_through_all_three_gates(tmp_path: Path) -> None:
    app = _make_stub_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

        created = client.post(
            "/runs",
            json={
                "run_id": "happy-001",
                "project_name": "Static Notes",
                "research_input": "Build a static markdown notes app using vanilla JS and localStorage.",
                "allow_fallback_writes": True,
            },
        )
        assert created.status_code == 201
        body = created.json()
        assert body["phase"] == "SPEC_REVIEW"
        assert body["allow_fallback_writes"] is True
        assert body["execution_mode"] == "single_agent"
        assert "plan" in body["artifacts"]
        assert any("zed " in c for c in body["handoff_commands"])

        # Wrong gate rejected with 409
        bad_gate = client.post(
            "/runs/happy-001/approve",
            json={"gate": "DEPLOY_REVIEW", "approved": True},
        )
        assert bad_gate.status_code == 409

        # Cannot advance while waiting on SPEC_REVIEW
        assert client.post("/runs/happy-001/advance").status_code == 409

        # Gate 1: SPEC_REVIEW -> auto-runs CODING -> BUILD_CHECK -> SECURITY_SCAN -> SECURITY_REVIEW
        after_g1 = client.post("/runs/happy-001/approve", json={"gate": "SPEC_REVIEW", "approved": True})
        assert after_g1.status_code == 200
        assert after_g1.json()["phase"] == "SECURITY_REVIEW"
        assert "build_report" in after_g1.json()["artifacts"]
        assert "security_report" in after_g1.json()["artifacts"]

        # Gate 2: SECURITY_REVIEW -> auto-runs PR_REVIEW -> DEPLOY_REVIEW
        after_g2 = client.post("/runs/happy-001/approve", json={"gate": "SECURITY_REVIEW", "approved": True})
        assert after_g2.status_code == 200
        assert after_g2.json()["phase"] == "DEPLOY_REVIEW"

        # Must NOT deploy while waiting on DEPLOY_REVIEW
        assert client.post("/runs/happy-001/advance").status_code == 409

        # Gate 3: DEPLOY_REVIEW -> auto-runs DEPLOYING -> DEPLOYED
        final = client.post("/runs/happy-001/approve", json={"gate": "DEPLOY_REVIEW", "approved": True})
        assert final.status_code == 200
        assert final.json()["phase"] == "DEPLOYED"
        assert final.json()["deploy_url"] == "https://mimir-test.vercel.app"

        logs = client.get("/runs/happy-001/logs")
        assert logs.status_code == 200
        assert len(logs.json()) >= 6


def test_security_findings_trigger_fix_retry_then_review_manual_step(tmp_path: Path) -> None:
    finding = SecurityFinding(
        check_id="js.xss.innerhtml",
        path="index.html",
        line=1,
        severity="ERROR",
        message="Avoid innerHTML",
    )
    app = _make_stub_app(tmp_path, findings=[finding])
    with TestClient(app) as client:
        client.post(
            "/runs",
            json={"run_id": "sec-001", "project_name": "XSS Check", "research_input": "Small web app."},
        )
        client.post(
            "/runs/sec-001/approve",
            json={"gate": "SPEC_REVIEW", "approved": True, "auto_resume": False},
        )
        assert client.post("/runs/sec-001/advance").json()["phase"] == "BUILD_CHECK"
        assert client.post("/runs/sec-001/advance").json()["phase"] == "SECURITY_SCAN"
        after_scan = client.post("/runs/sec-001/advance")  # SECURITY_SCAN -> SECURITY_FIX
        assert after_scan.json()["phase"] == "SECURITY_FIX"
        after_fix = client.post("/runs/sec-001/advance")  # SECURITY_FIX -> BUILD_CHECK
        assert after_fix.json()["phase"] == "BUILD_CHECK"
        assert after_fix.json()["security_retries"] == 1
        assert client.post("/runs/sec-001/advance").json()["phase"] == "SECURITY_SCAN"
        after_rescan = client.post("/runs/sec-001/advance")  # clean -> SECURITY_REVIEW
        assert after_rescan.json()["phase"] == "SECURITY_REVIEW"


def test_coding_failure_transitions_to_needs_human_review_at_max_retries(tmp_path: Path) -> None:
    app = _make_stub_app(tmp_path, coding_ok=False)
    with TestClient(app) as client:
        client.post(
            "/runs",
            json={"run_id": "fail-001", "project_name": "Fails", "research_input": "Small app.", "max_retries": 3},
        )
        final = client.post("/runs/fail-001/approve", json={"gate": "SPEC_REVIEW", "approved": True})
        assert final.json()["phase"] == "NEEDS_HUMAN_REVIEW"
        assert final.json()["code_retries"] == 3


def test_optional_api_token_and_invalid_run_id(tmp_path: Path) -> None:
    app = _make_stub_app(tmp_path, api_token="test-token-value")
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/runs").status_code == 401
        headers = {"Authorization": "Bearer test-token-value"}
        assert client.get("/runs", headers=headers).status_code == 200
        bad = client.post(
            "/runs",
            headers=headers,
            json={"run_id": "CON", "project_name": "Bad", "research_input": "hello"},
        )
        assert bad.status_code in (400, 422)


def test_cors_scoped_to_local_vite_origins_and_artifact_reader(tmp_path: Path) -> None:
    app = _make_stub_app(tmp_path)
    with TestClient(app) as client:
        allowed = client.options(
            "/runs",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, Authorization",
            },
        )
        assert allowed.status_code == 200
        assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"

        disallowed = client.options(
            "/runs",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert disallowed.headers.get("access-control-allow-origin") is None

        client.post(
            "/runs",
            json={
                "run_id": "art-001",
                "project_name": "Artifact View",
                "research_input": "Build a static landing page.",
            },
        )
        spec_res = client.get("/runs/art-001/artifacts/spec")
        assert spec_res.status_code == 200
        assert spec_res.json()["filename"] == "SPEC.md"
        assert "# Artifact View" in spec_res.json()["content"]

        plan_res = client.get("/runs/art-001/artifacts/plan")
        assert plan_res.status_code == 200
        assert plan_res.json()["filename"] == "PLAN.json"

        bad_name = client.get("/runs/art-001/artifacts/..%2Fsecret")
        assert bad_name.status_code in (400, 404)
        unknown = client.get("/runs/art-001/artifacts/env")
        assert unknown.status_code == 404


def test_create_run_persists_deploy_provider_and_rejects_invalid_value(tmp_path: Path) -> None:
    app = _make_stub_app(tmp_path)
    with TestClient(app) as client:
        res = client.post(
            "/runs",
            json={
                "run_id": "nl-001",
                "project_name": "Netlify Run",
                "research_input": "Build a static landing page.",
                "deploy_provider": "netlify",
            },
        )
        assert res.status_code == 201
        assert res.json()["deploy_provider"] == "netlify"
        health = client.get("/health").json()
        assert "netlify_available" in health

        bad = client.post(
            "/runs",
            json={
                "run_id": "nl-002",
                "project_name": "Bad Provider",
                "research_input": "Static page.",
                "deploy_provider": "heroku",
            },
        )
        assert bad.status_code == 422
