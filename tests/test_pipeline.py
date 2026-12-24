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
