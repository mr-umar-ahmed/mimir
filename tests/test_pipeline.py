import json
import subprocess
from pathlib import Path

from adapters.opencode_runner import OpenCodeResult
from adapters.pr_agent_runner import PRReviewReport
from adapters.security_runner import SecurityFinding, SecurityReport
from adapters.vercel_runner import DeployReport
from orchestrator.gates import Gate
from orchestrator.pipeline import (
    BuildCheckResult,
    PipelineDeps,
    detect_build_command,
    run_build_check,
    run_until_gate,
)
from orchestrator.state import RunPhase, RunStore


def _make_store(tmp_path: Path) -> RunStore:
    store = RunStore(db_path=tmp_path / "mimir.db", runs_root=tmp_path / "runs")
    store.create_run(
        run_id="pipe-001",
        project_name="Demo Pipe",
        complexity="small",
        coder_model="qwen2.5-coder:3b",
        router_model="llama3.2:1b",
        max_retries=3,
        allow_fallback_writes=True,
    )
    store.transition("pipe-001", RunPhase.SPEC_REVIEW)
    store.record_gate_decision("pipe-001", Gate.SPEC_REVIEW.value, True)
    store.transition("pipe-001", RunPhase.CODING)
    return store


def test_detect_build_command_allowlist(tmp_path: Path) -> None:
    ws_node = tmp_path / "node_ws"
    ws_node.mkdir()
    (ws_node / "package.json").write_text(json.dumps({"scripts": {"build": "vite build"}}), encoding="utf-8")
    kind, cmd = detect_build_command(ws_node)
    assert kind == "npm_build"
    assert cmd is not None and cmd[-2:] == ["run", "build"]

    ws_py = tmp_path / "py_ws"
    ws_py.mkdir()
    (ws_py / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    kind_py, cmd_py = detect_build_command(ws_py)
    assert kind_py == "pytest"
    assert cmd_py is not None and cmd_py[-3:] == ["-m", "pytest", "-q"]

    ws_html = tmp_path / "html_ws"
    ws_html.mkdir()
    (ws_html / "index.html").write_text("<h1>Hi</h1>", encoding="utf-8")
    kind_html, cmd_html = detect_build_command(ws_html)
    assert kind_html == "static_html_check"
    assert cmd_html is None


def test_run_build_check_executes_shell_false_and_writes_report(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    report_path = tmp_path / "BUILD_REPORT.json"

    def fake_run(args, **kwargs):
        assert kwargs["shell"] is False
        return subprocess.CompletedProcess(args, 0, stdout="3 passed\n", stderr="")

    res = run_build_check(ws, report_path, runner=fake_run)
    assert res.passed is True
    assert res.kind == "pytest"
    assert report_path.exists()


def test_run_until_gate_forwards_allow_fallback_writes_and_pauses_at_security_review(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    seen_flags: list[bool] = []
    try:
        def fake_opencode(ws: Path, model: str, prompt: str, **kwargs):
            seen_flags.append(bool(kwargs.get("allow_fallback_writes")))
            (ws / "index.html").write_text("<h1>Ok</h1>", encoding="utf-8")
            return OpenCodeResult(
                succeeded=True,
                status="ok",
                command=["opencode.cmd"],
                exit_code=0,
                model=model,
                changed_files=["index.html"],
            )

        def fake_build(ws: Path, report_path: Path, **kwargs):
            rep = BuildCheckResult(passed=True, kind="static_html_check", command=[], exit_code=0)
            report_path.write_text(rep.model_dump_json(), encoding="utf-8")
            return rep

        def fake_sec(ws: Path, report_path: Path, **kwargs):
            rep = SecurityReport(passed=True, config="auto")
            report_path.write_text(rep.model_dump_json(), encoding="utf-8")
            return rep

        def fake_pr(ws: Path, report_path: Path, **kwargs):
            rep = PRReviewReport(
                status="skipped_no_git_repo",
                repo_present=True,
                has_git_diff=False,
                recommended_command="echo stub",
                summary="stub",
            )
            report_path.write_text(rep.model_dump_json(), encoding="utf-8")
            return rep

        def fake_deploy(ws: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
            raise AssertionError("Deploy must not run before DEPLOY_REVIEW approval")

        deps = PipelineDeps(
            tools_dir=tmp_path / "tools",
            opencode_fn=fake_opencode,
            build_fn=fake_build,
            security_fn=fake_sec,
            pr_review_fn=fake_pr,
            deploy_fn=fake_deploy,
        )
        paused = run_until_gate(store, "pipe-001", deps)
        assert paused.phase == RunPhase.SECURITY_REVIEW
        assert seen_flags == [True]
    finally:
        store.close()


def test_retry_exhaustion_transitions_to_needs_human_review(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    try:
        def failing_opencode(ws: Path, model: str, prompt: str, **kwargs):
            return OpenCodeResult(
                succeeded=False,
                status="NO_WORKSPACE_MUTATION",
                command=["opencode.cmd"],
                exit_code=0,
                model=model,
                error="NO_WORKSPACE_MUTATION",
            )

        deps = PipelineDeps(
            tools_dir=tmp_path / "tools",
            opencode_fn=failing_opencode,
            build_fn=lambda *a, **k: BuildCheckResult(passed=True, kind="no_build_step", command=[], exit_code=0),
            security_fn=lambda *a, **k: SecurityReport(passed=True, config="auto"),
            pr_review_fn=lambda *a, **k: None,
            deploy_fn=lambda *a, **k: DeployReport(succeeded=False, exit_code=1, command=[]),
        )
        final = run_until_gate(store, "pipe-001", deps)
        assert final.phase == RunPhase.NEEDS_HUMAN_REVIEW
        assert final.code_retries == 3
    finally:
        store.close()


def test_security_retry_exhaustion_transitions_to_needs_human_review(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    try:
        finding = SecurityFinding(check_id="js.xss", path="index.html", line=1, severity="ERROR", message="XSS")

        def ok_opencode(ws: Path, model: str, prompt: str, **kwargs):
            (ws / "index.html").write_text("<h1>x</h1>", encoding="utf-8")
            return OpenCodeResult(
                succeeded=True,
                status="ok",
                command=["opencode.cmd"],
                exit_code=0,
                model=model,
                changed_files=["index.html"],
            )

        def ok_build(ws: Path, report_path: Path, **kwargs):
            return BuildCheckResult(passed=True, kind="static_html_check", command=[], exit_code=0)

        def bad_sec(ws: Path, report_path: Path, **kwargs):
            rep = SecurityReport(passed=False, config="auto", findings=[finding], severity_counts={"ERROR": 1})
            report_path.write_text(rep.model_dump_json(), encoding="utf-8")
            return rep

        deps = PipelineDeps(
            tools_dir=tmp_path / "tools",
            opencode_fn=ok_opencode,
            build_fn=ok_build,
            security_fn=bad_sec,
            pr_review_fn=lambda *a, **k: None,
            deploy_fn=lambda *a, **k: DeployReport(succeeded=False, exit_code=1, command=[]),
        )
        final = run_until_gate(store, "pipe-001", deps)
        assert final.phase == RunPhase.NEEDS_HUMAN_REVIEW
        assert final.security_retries == 3
    finally:
        store.close()


def _make_deploy_ready_store(tmp_path: Path, deploy_provider: str = "auto") -> RunStore:
    store = RunStore(db_path=tmp_path / "mimir.db", runs_root=tmp_path / "runs")
    store.create_run(
        run_id="dep-001",
        project_name="Deploy Test",
        complexity="small",
        coder_model="qwen2.5-coder:3b",
        router_model="llama3.2:1b",
        deploy_provider=deploy_provider,
    )
    store.transition("dep-001", RunPhase.SPEC_REVIEW)
    store.record_gate_decision("dep-001", Gate.SPEC_REVIEW.value, True)
    store.transition("dep-001", RunPhase.CODING)
    store.transition("dep-001", RunPhase.BUILD_CHECK)
    store.transition("dep-001", RunPhase.SECURITY_SCAN)
    store.transition("dep-001", RunPhase.SECURITY_REVIEW)
    store.record_gate_decision("dep-001", Gate.SECURITY_REVIEW.value, True)
    store.transition("dep-001", RunPhase.PR_REVIEW)
    store.transition("dep-001", RunPhase.DEPLOY_REVIEW)
    store.record_gate_decision("dep-001", Gate.DEPLOY_REVIEW.value, True)
    store.transition("dep-001", RunPhase.DEPLOYING)
    ws = tmp_path / "runs" / "dep-001" / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "index.html").write_text("<h1>Deployable</h1>", encoding="utf-8")
    return store


def test_auto_deploy_falls_back_from_vercel_to_netlify_and_records_both_attempts(tmp_path: Path) -> None:
    store = _make_deploy_ready_store(tmp_path, deploy_provider="auto")
    try:
        def fail_vercel(ws: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
            assert deploy_approved is True
            return DeployReport(
                succeeded=False,
                provider="vercel",
                exit_code=1,
                command=["vercel.cmd", "--prod", "--yes"],
                error="Loading teams...",
            )

        def ok_netlify(ws: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
            assert deploy_approved is True
            return DeployReport(
                succeeded=True,
                provider="netlify",
                exit_code=0,
                live_url="https://notes-fallback.netlify.app",
                command=["netlify.cmd", "deploy", "--prod", "--json"],
            )

        deps = PipelineDeps(
            tools_dir=tmp_path / "tools",
            opencode_fn=lambda *a, **k: None,
            build_fn=lambda *a, **k: BuildCheckResult(passed=True, kind="no_build_step", command=[], exit_code=0),
            security_fn=lambda *a, **k: SecurityReport(passed=True, config="auto"),
            pr_review_fn=lambda *a, **k: None,
            deploy_fn=fail_vercel,
            netlify_deploy_fn=ok_netlify,
            netlify_available_fn=lambda: True,
        )
        final = run_until_gate(store, "dep-001", deps)
        assert final.phase == RunPhase.DEPLOYED
        assert final.deploy_url == "https://notes-fallback.netlify.app"

        saved = json.loads((tmp_path / "runs" / "dep-001" / "DEPLOY.json").read_text(encoding="utf-8"))
        assert saved["provider"] == "netlify"
        assert [a["provider"] for a in saved["attempts"]] == ["vercel", "netlify"]
        assert saved["attempts"][0]["succeeded"] is False
        assert saved["attempts"][1]["succeeded"] is True
    finally:
        store.close()


def test_netlify_only_provider_skips_vercel(tmp_path: Path) -> None:
    store = _make_deploy_ready_store(tmp_path, deploy_provider="netlify")
    try:
        def fail_if_vercel(*args, **kwargs):
            raise AssertionError("Vercel must not be called when deploy_provider=netlify")

        def ok_netlify(ws: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
            return DeployReport(
                succeeded=True,
                provider="netlify",
                exit_code=0,
                live_url="https://notes-direct.netlify.app",
                command=["netlify.cmd", "deploy", "--prod", "--json"],
            )

        deps = PipelineDeps(
            tools_dir=tmp_path / "tools",
            opencode_fn=lambda *a, **k: None,
            build_fn=lambda *a, **k: BuildCheckResult(passed=True, kind="no_build_step", command=[], exit_code=0),
            security_fn=lambda *a, **k: SecurityReport(passed=True, config="auto"),
            pr_review_fn=lambda *a, **k: None,
            deploy_fn=fail_if_vercel,
            netlify_deploy_fn=ok_netlify,
            netlify_available_fn=lambda: True,
        )
        final = run_until_gate(store, "dep-001", deps)
        assert final.phase == RunPhase.DEPLOYED
        assert final.deploy_url == "https://notes-direct.netlify.app"
    finally:
        store.close()


def test_auto_deploy_records_skipped_netlify_when_unavailable(tmp_path: Path) -> None:
    store = _make_deploy_ready_store(tmp_path, deploy_provider="auto")
    try:
        def fail_vercel(ws: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
            return DeployReport(
                succeeded=False,
                provider="vercel",
                exit_code=1,
                command=["vercel.cmd", "--prod", "--yes"],
                error="Loading teams...",
            )

        deps = PipelineDeps(
            tools_dir=tmp_path / "tools",
            opencode_fn=lambda *a, **k: None,
            build_fn=lambda *a, **k: BuildCheckResult(passed=True, kind="no_build_step", command=[], exit_code=0),
            security_fn=lambda *a, **k: SecurityReport(passed=True, config="auto"),
            pr_review_fn=lambda *a, **k: None,
            deploy_fn=fail_vercel,
            netlify_available_fn=lambda: False,
        )
        final = run_until_gate(store, "dep-001", deps)
        assert final.phase == RunPhase.FAILED
        saved = json.loads((tmp_path / "runs" / "dep-001" / "DEPLOY.json").read_text(encoding="utf-8"))
        assert len(saved["attempts"]) == 2
        assert saved["attempts"][1]["provider"] == "netlify"
        assert saved["attempts"][1]["skipped"] is True
    finally:
        store.close()


def test_static_html_check_rejects_missing_local_assets_and_traversal(tmp_path: Path) -> None:
    ws = tmp_path / "broken_ws"
    ws.mkdir()
    (ws / "index.html").write_text(
        '<html><head><link rel="stylesheet" href="app.css"></head>'
        '<body><div id="app"></div><script src="app.js"></script></body></html>',
        encoding="utf-8",
    )
    res = run_build_check(ws, tmp_path / "BUILD_REPORT.json")
    assert res.passed is False
    assert res.kind == "static_html_check"
    assert "app.css" in (res.error or "")
    assert "app.js" in (res.error or "")

    ws_trav = tmp_path / "trav_ws"
    ws_trav.mkdir()
    (ws_trav / "index.html").write_text(
        '<html><body><h1>Hi</h1><script src="../secret.js"></script></body></html>',
        encoding="utf-8",
    )
    res_trav = run_build_check(ws_trav, tmp_path / "BUILD_TRAV.json")
    assert res_trav.passed is False
    assert "../secret.js" in (res_trav.error or "")


def test_static_html_check_passes_self_contained_and_external_links(tmp_path: Path) -> None:
    ws = tmp_path / "ok_ws"
    ws.mkdir()
    (ws / "index.html").write_text(
        '<html><head><link rel="stylesheet" href="https://cdn.example/style.css"></head>'
        '<body><h1>Todo</h1><script>console.log("ok")</script></body></html>',
        encoding="utf-8",
    )
    res = run_build_check(ws, tmp_path / "BUILD_OK.json")
    assert res.passed is True
    assert res.kind == "static_html_check"


def test_no_build_step_fails_closed_with_no_build_target(tmp_path: Path) -> None:
    ws = tmp_path / "empty_ws"
    ws.mkdir()
    (ws / "SPEC.md").write_text("# Spec", encoding="utf-8")
    (ws / "PLAN.json").write_text("{}", encoding="utf-8")

    res = run_build_check(ws, tmp_path / "BUILD_EMPTY.json")
    assert res.passed is False
    assert res.kind == "no_build_step"
    assert "NO_BUILD_TARGET" in (res.error or "")


def test_fullstack_detection_build_and_publish_dir_resolution(tmp_path: Path) -> None:
    from orchestrator.pipeline import resolve_deploy_target

    ws = tmp_path / "fs_ws"
    (ws / "backend").mkdir(parents=True)
    (ws / "backend" / "package.json").write_text(
        json.dumps({"name": "api", "main": "server.js", "scripts": {"start": "node server.js"}, "dependencies": {"express": "^4.19.0"}}),
        encoding="utf-8",
    )
    (ws / "backend" / "server.js").write_text("const http = require('http');\n", encoding="utf-8")
    (ws / "frontend").mkdir(parents=True)
    (ws / "frontend" / "package.json").write_text(
        json.dumps({"name": "web", "scripts": {"dev": "vite", "build": "vite build"}}),
        encoding="utf-8",
    )

    kind, _ = detect_build_command(ws)
    assert kind == "fullstack_check"

    calls: list[tuple[list[str], str]] = []

    def fake_run(args, **kwargs):
        assert kwargs["shell"] is False
        calls.append((list(args), kwargs["cwd"]))
        if "build" in args:
            dist = ws / "frontend" / "dist"
            dist.mkdir(parents=True, exist_ok=True)
            (dist / "index.html").write_text("<html><body><h1>Kanban</h1></body></html>", encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")

    res = run_build_check(ws, tmp_path / "BUILD_FS.json", runner=fake_run)
    assert res.passed is True
    assert res.kind == "fullstack_check"
    assert res.publish_dir == "frontend/dist"
    assert res.backend_hosting == "local_only"
    assert any("--check" in cmd for cmd, _ in calls)
    assert any("build" in cmd and cwd.endswith("frontend") for cmd, cwd in calls)

    pub_path, pub_rel, backend_hosting, local_cmds, warning = resolve_deploy_target(ws)
    assert pub_path == (ws / "frontend" / "dist").resolve()
    assert pub_rel == "frontend/dist"
    assert backend_hosting == "local_only"
    assert "cd backend && npm install && npm start" in local_cmds
    assert "cd frontend && npm install && npm run dev" in local_cmds
    assert warning is not None and "local" in warning.lower()


def test_manual_proceed_fails_to_needs_human_review_when_no_build_target(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from orchestrator.main import create_app

    deploy_called = {"count": 0}

    def forbid_deploy(*args, **kwargs):
        deploy_called["count"] += 1
        raise AssertionError("Must NEVER deploy when BUILD_CHECK fails!")

    app = create_app(
        db_path=tmp_path / "mimir.db",
        runs_root=tmp_path / "runs",
        tools_dir=tmp_path / "tools",
        opencode_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("manual_proceed must not invoke OpenCode")),
        deploy_fn=forbid_deploy,
        netlify_deploy_fn=forbid_deploy,
        netlify_available_fn=lambda: True,
        model_list_fn=lambda: ["qwen2.5-coder:3b", "llama3.2:1b"],
    )
    with TestClient(app) as client:
        client.post(
            "/runs",
            json={"run_id": "empty-001", "project_name": "Empty", "research_input": "Make a todo app."},
        )
        res = client.post("/runs/empty-001/iterate", json={"preset": "manual_proceed"})
        # SPEC_REVIEW cannot jump directly to BUILD_CHECK -> 409; test from NEEDS_HUMAN_REVIEW
        assert res.status_code == 409

    # Put run into NEEDS_HUMAN_REVIEW directly like kanban-fullstack-001
    store = RunStore(db_path=tmp_path / "mimir.db", runs_root=tmp_path / "runs")
    try:
        store.transition("empty-001", RunPhase.FAILED, note="simulated retries exhausted")
    finally:
        store.close()

    with TestClient(app) as client:
        res2 = client.post("/runs/empty-001/iterate", json={"preset": "manual_proceed"})
        assert res2.status_code == 200
        assert res2.json()["phase"] == "NEEDS_HUMAN_REVIEW"
        assert "NO_BUILD_TARGET" in (res2.json()["last_error"] or "")
        assert deploy_called["count"] == 0


def test_static_html_check_validates_inline_script_syntax(tmp_path: Path) -> None:
    ws = tmp_path / "ws_ok"
    ws.mkdir()
    (ws / "index.html").write_text(
        '<!doctype html><html><body><h1>Notes</h1>'
        '<script type="application/json">{"key": "value"}</script>'
        '<script>const items = [1, 2]; console.log(items.length);</script>'
        '</body></html>',
        encoding="utf-8",
    )
    ok_res = run_build_check(ws, tmp_path / "BUILD_OK.json")
    assert ok_res.passed is True
    assert ok_res.kind == "static_html_check"

    ws_bad = tmp_path / "ws_bad"
    ws_bad.mkdir()
    (ws_bad / "index.html").write_text(
        '<!doctype html><html><body><h1>Broken</h1>'
        '<script>\nconst ok = 1;\nfunction broken( {\n</script>'
        '</body></html>',
        encoding="utf-8",
    )
    bad_res = run_build_check(ws_bad, tmp_path / "BUILD_BAD.json")
    assert bad_res.passed is False
    assert bad_res.kind == "static_html_check"
    assert bad_res.error is not None and "syntax" in bad_res.error.lower()

    ws_mod = tmp_path / "ws_mod"
    ws_mod.mkdir()
    seen_suffixes: list[str] = []

    def spy_node(args, **kwargs):
        assert kwargs["shell"] is False
        seen_suffixes.append(Path(args[2]).suffix)
        assert Path(args[2]).exists()
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    (ws_mod / "index.html").write_text(
        '<!doctype html><html><body><h1>Mod</h1>'
        '<script type="module">export const x = 1;</script>'
        '<script src="https://example.com/skip.js"></script>'
        '</body></html>',
        encoding="utf-8",
    )
    mod_res = run_build_check(ws_mod, tmp_path / "BUILD_MOD.json", runner=spy_node)
    assert mod_res.passed is True
    assert seen_suffixes == [".mjs"]
