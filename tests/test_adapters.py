import json
import subprocess
from pathlib import Path
import pytest

from adapters.opencode_runner import (
    build_opencode_command,
    load_prompt_template,
    parse_opencode_ndjson,
    run_opencode,
)
from adapters.pr_agent_runner import run_pr_agent_review
from adapters.security_runner import run_semgrep, validate_semgrep_config
from adapters.vercel_runner import deploy_to_vercel, extract_deployment_url


def test_build_opencode_command_uses_v2_flags_and_blocks_escape(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "SPEC.md").write_text("# Spec", encoding="utf-8")

    cmd = build_opencode_command(
        "opencode.cmd",
        "qwen2.5-coder:3b",
        "Implement app",
        ws,
        files=["SPEC.md"],
        auto_approve=True,
        standalone=True,
    )
    assert cmd[:6] == ["opencode.cmd", "run", "--model", "ollama/qwen2.5-coder:3b", "--format", "json"]
    assert "--archived" in cmd
    assert "--standalone" in cmd
    assert "--auto" in cmd
    assert "--file" in cmd

    with pytest.raises(ValueError):
        build_opencode_command("opencode.cmd", "qwen2.5-coder:3b", "x", ws, files=["../secret.env"])


def test_load_prompt_template_rejects_traversal() -> None:
    with pytest.raises(ValueError):
        load_prompt_template("../secrets")


def test_parse_opencode_ndjson_handles_mixed_lines() -> None:
    out = '{"type":"text","text":"ok"}\nnot-json-warning\n{"type":"done","exit":0}\n'
    events = parse_opencode_ndjson(out)
    assert len(events) == 2
    assert events[0]["type"] == "text"
    assert events[1]["type"] == "done"


def test_run_opencode_uses_shell_false_and_handles_missing_binary(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    seen: dict = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0, stdout='{"type":"text","text":"done"}\n', stderr="")

    res = run_opencode(
        ws,
        "qwen2.5-coder:3b",
        "Build MVP",
        executable="opencode.cmd",
        require_mutation=False,
        runner=fake_run,
    )
    assert res.succeeded is True
    assert res.status == "ok"
    assert seen["kwargs"]["shell"] is False
    assert seen["kwargs"]["cwd"] == str(ws.resolve())

    def missing_run(args, **kwargs):
        raise FileNotFoundError("opencode missing")

    missing = run_opencode(ws, "qwen2.5-coder:3b", "Build MVP", executable="opencode.cmd", runner=missing_run)
    assert missing.succeeded is False
    assert missing.status == "NOT_FOUND"
    assert "not found" in (missing.error or "").lower()


def test_run_opencode_fails_with_no_workspace_mutation_on_text_only_output(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "SPEC.md").write_text("# Spec", encoding="utf-8")
    fenced = json.dumps(
        {
            "type": "text",
            "part": {
                "text": '```json\n{"name":"write","arguments":{"path":"hello.py","content":"print(\\"hi\\")\\n"}}\n```'
            },
        }
    )

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=f"{fenced}\n", stderr="")

    res = run_opencode(ws, "qwen2.5-coder:3b", "Create hello.py", executable="opencode.cmd", runner=fake_run)
    assert res.succeeded is False
    assert res.status == "NO_WORKSPACE_MUTATION"
    assert res.changed_files == []
    assert not (ws / "hello.py").exists()
    assert "NO_WORKSPACE_MUTATION" in (res.error or "")
    assert "allow_fallback_writes" in (res.error or "")


def test_run_opencode_tracks_created_and_modified_files_via_sha256(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "SPEC.md").write_text("# Unchanged", encoding="utf-8")
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

    def fake_run(args, **kwargs):
        (ws / "app.py").write_text("x = 2\n", encoding="utf-8")
        (ws / "sub").mkdir()
        (ws / "sub" / "new.py").write_text("y = 3\n", encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, stdout='{"type":"step_finish"}\n', stderr="")

    res = run_opencode(ws, "qwen2.5-coder:3b", "Update app", executable="opencode.cmd", runner=fake_run)
    assert res.succeeded is True
    assert res.status == "ok"
    assert res.changed_files == ["app.py", "sub/new.py"]


def test_run_opencode_applies_fallback_write_only_when_explicitly_enabled(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    fenced = json.dumps(
        {
            "type": "text",
            "part": {
                "text": '```json\n{"name":"write","arguments":{"path":"src/hello.py","content":"print(\\"ok\\")\\n"}}\n```'
            },
        }
    )

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=f"{fenced}\n", stderr="")

    res = run_opencode(
        ws,
        "qwen2.5-coder:3b",
        "Create hello.py",
        executable="opencode.cmd",
        allow_fallback_writes=True,
        runner=fake_run,
    )
    assert res.succeeded is True
    assert res.status == "ok"
    assert res.changed_files == ["src/hello.py"]
    assert res.fallback_writes_applied == ["src/hello.py"]
    assert (ws / "src" / "hello.py").read_text(encoding="utf-8") == 'print("ok")\n'


@pytest.mark.parametrize(
    "unsafe_path",
    ["../escape.py", r"..\escape.py", r"C:\Windows\Temp\bad.py", "/etc/passwd", ".git/config", "CON.py", "a\x00b.py"],
)
def test_run_opencode_rejects_unsafe_fallback_write_paths(tmp_path: Path, unsafe_path: str) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    payload = json.dumps({"name": "write", "arguments": {"path": unsafe_path, "content": "pwned"}})
    fenced = json.dumps({"type": "text", "part": {"text": f"```json\n{payload}\n```"}})

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout=f"{fenced}\n", stderr="")

    res = run_opencode(
        ws,
        "qwen2.5-coder:3b",
        "Write bad path",
        executable="opencode.cmd",
        allow_fallback_writes=True,
        runner=fake_run,
    )
    assert res.succeeded is False
    assert res.status == "NO_WORKSPACE_MUTATION"
    assert res.changed_files == []
    assert res.fallback_writes_applied == []
    assert len(res.fallback_writes_rejected) == 1
    assert not (tmp_path / "escape.py").exists()


def test_build_opencode_command_sanitizes_newlines_for_cmd_shims(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    cmd_args = build_opencode_command(
        r"C:\npm\opencode.cmd",
        "qwen2.5-coder:3b",
        "# Title\nLine two\r\nLine three",
        ws,
    )
    assert "\n" not in cmd_args[-1]
    assert "\r" not in cmd_args[-1]
    assert "# Title Line two Line three" == cmd_args[-1]

    exe_args = build_opencode_command(
        r"C:\npm\node_modules\@opencode\cli\bin\opencode.exe",
        "qwen2.5-coder:3b",
        "# Title\nLine two",
        ws,
    )
    assert "\n" in exe_args[-1]


def test_resolve_opencode_executable_prefers_native_exe_over_cmd_shim(tmp_path: Path, monkeypatch) -> None:
    cmd_shim = tmp_path / "opencode.cmd"
    cmd_shim.write_text("@echo off\n", encoding="utf-8")
    native_exe = tmp_path / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
    native_exe.parent.mkdir(parents=True)
    native_exe.write_bytes(b"MZ")

    def fake_which(name: str):
        if name == "opencode.cmd":
            return str(cmd_shim)
        return None

    monkeypatch.setattr("adapters.opencode_runner.shutil.which", fake_which)
    from adapters.opencode_runner import resolve_opencode_executable

    assert resolve_opencode_executable() == str(native_exe)


def test_netlify_runner_refuses_unapproved_deploy_and_parses_json_url(tmp_path: Path) -> None:
    from adapters.netlify_runner import deploy_to_netlify, extract_netlify_url

    ws = tmp_path / "workspace"
    ws.mkdir()
    report_path = tmp_path / "DEPLOY.json"

    with pytest.raises(PermissionError):
        deploy_to_netlify(ws, report_path, deploy_approved=False, executable="netlify.cmd")

    assert extract_netlify_url('{"deploy":{"ssl_url":"https://mimir-notes.netlify.app"}}') == "https://mimir-notes.netlify.app"
    assert extract_netlify_url('{"url":"http://insecure.netlify.app"}') is None

    def fake_run(args, **kwargs):
        assert kwargs["shell"] is False
        assert args == ["netlify.cmd", "deploy", "--prod", "--json", "--dir", str(ws.resolve())]
        return subprocess.CompletedProcess(
            args,
            0,
            stdout=json.dumps({"ssl_url": "https://mimir-notes.netlify.app", "deploy_url": "http://abc--mimir-notes.netlify.app"}),
            stderr="",
        )

    rep = deploy_to_netlify(ws, report_path, deploy_approved=True, executable="netlify.cmd", runner=fake_run)
    assert rep.succeeded is True
    assert rep.provider == "netlify"
    assert rep.live_url == "https://mimir-notes.netlify.app"
    saved = json.loads(report_path.read_text(encoding="utf-8"))
    assert saved["provider"] == "netlify"
    assert saved["live_url"] == "https://mimir-notes.netlify.app"


def test_netlify_runner_rejects_unsafe_site_id(tmp_path: Path) -> None:
    from adapters.netlify_runner import deploy_to_netlify

    ws = tmp_path / "workspace"
    ws.mkdir()
    with pytest.raises(ValueError):
        deploy_to_netlify(
            ws,
            tmp_path / "DEPLOY.json",
            deploy_approved=True,
            site_id="bad;whoami",
            executable="netlify.cmd",
        )


def test_netlify_runner_uses_custom_publish_dir_and_metadata(tmp_path: Path) -> None:
    from adapters.netlify_runner import deploy_to_netlify

    ws = tmp_path / "workspace"
    dist = ws / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<h1>Built</h1>", encoding="utf-8")

    def fake_run(args, **kwargs):
        assert kwargs["shell"] is False
        assert args == ["netlify.cmd", "deploy", "--prod", "--json", "--dir", str(dist.resolve())]
        return subprocess.CompletedProcess(
            args,
            0,
            stdout=json.dumps({"ssl_url": "https://fs-preview.netlify.app"}),
            stderr="",
        )

    rep = deploy_to_netlify(
        ws,
        tmp_path / "DEPLOY.json",
        deploy_approved=True,
        publish_dir=dist,
        backend_hosting="local_only",
        local_commands=["cd backend && npm install && npm start"],
        warning="Backend is local only.",
        executable="netlify.cmd",
        runner=fake_run,
    )
    assert rep.succeeded is True
    assert rep.backend_hosting == "local_only"
    assert rep.publish_dir == str(dist.resolve())
    assert rep.warning == "Backend is local only."


def test_validate_semgrep_config_blocks_urls_and_injection(tmp_path: Path) -> None:
    assert validate_semgrep_config("auto", tmp_path) == "auto"
    assert validate_semgrep_config("p/python", tmp_path) == "p/python"
    with pytest.raises(ValueError):
        validate_semgrep_config("https://evil.example/rules.yml", tmp_path)
    with pytest.raises(ValueError):
        validate_semgrep_config("auto && whoami", tmp_path)
    with pytest.raises(ValueError):
        validate_semgrep_config("../outside.yml", tmp_path)


def test_run_semgrep_normalizes_json_report(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    report_path = tmp_path / "SECURITY_REPORT.json"
    payload = {
        "version": "1.190.0",
        "results": [
            {
                "check_id": "python.lang.security.audit.eval",
                "path": "app.py",
                "start": {"line": 12},
                "extra": {"severity": "ERROR", "message": "Avoid eval()"},
            }
        ],
        "errors": [],
    }

    def fake_run(args, **kwargs):
        assert kwargs["shell"] is False
        assert "--json" in args
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(payload), stderr="")

    report = run_semgrep(ws, report_path, config="p/python", executable="semgrep.exe", runner=fake_run)
    assert report.passed is False
    assert report.severity_counts["ERROR"] == 1
    saved = json.loads(report_path.read_text(encoding="utf-8"))
    assert saved["findings"][0]["check_id"] == "python.lang.security.audit.eval"


def test_pr_agent_stub_writes_report_without_network(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    tools = tmp_path / "tools"
    (tools / "pr-agent").mkdir(parents=True)
    report_path = tmp_path / "PR_REVIEW.json"

    def fail_if_called(args, **kwargs):
        raise AssertionError("No git/network call expected without .git directory")

    report = run_pr_agent_review(ws, report_path, tools_dir=tools, runner=fail_if_called)
    assert report.status == "skipped_no_git_repo"
    assert report.repo_present is True
    assert report.repo_url == "https://github.com/mr-umar-ahmed/mimir.git"
    assert "https://github.com/mr-umar-ahmed/mimir/pull/" in report.recommended_command
    assert report_path.exists()


def test_vercel_runner_refuses_unapproved_deploy_and_extracts_https_url(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    report_path = tmp_path / "DEPLOY.json"

    with pytest.raises(PermissionError):
        deploy_to_vercel(ws, report_path, deploy_approved=False, executable="vercel.cmd")

    assert extract_deployment_url("http://insecure.vercel.app\n") is None
    assert extract_deployment_url("Production: https://mimir-demo-123.vercel.app\n") == "https://mimir-demo-123.vercel.app"

    def fake_run(args, **kwargs):
        assert kwargs["shell"] is False
        assert args == ["vercel.cmd", "--prod", "--yes"]
        return subprocess.CompletedProcess(
            args,
            0,
            stdout="Aliased: https://mimir-demo-123.vercel.app\n",
            stderr="",
        )

    report = deploy_to_vercel(ws, report_path, deploy_approved=True, executable="vercel.cmd", runner=fake_run)
    assert report.succeeded is True
    assert report.live_url == "https://mimir-demo-123.vercel.app"
    saved = json.loads(report_path.read_text(encoding="utf-8"))
    assert saved["live_url"] == "https://mimir-demo-123.vercel.app"
