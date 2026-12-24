import json
import subprocess
from pathlib import Path
import pytest

from orchestrator.build_checks import detect_build_command, run_build_check
from orchestrator.gates import Gate
from orchestrator.phased_coder import (
    build_file_manifest,
    extract_single_file_content,
    run_phased_codegen,
    validate_generated_file,
)
from orchestrator.pipeline import PipelineDeps, run_until_gate
from orchestrator.state import RunPhase, RunStore
from adapters.security_runner import SecurityReport


def test_build_file_manifest_orders_fullstack_and_caps_count() -> None:
    spec = (
        "TaskFlow Full-Stack Kanban Board. Separate backend/ (Express on 5000) "
        "and frontend/ (React Vite Tailwind on 5173)."
    )
    manifest = build_file_manifest(spec, "TaskFlow", target_files=["../evil.js", "backend/data/db.json"])
    assert manifest[0] == "backend/package.json"
    assert manifest[1] == "backend/server.js"
    assert "frontend/package.json" in manifest
    assert "frontend/src/App.jsx" in manifest
    assert manifest[-1] == "README.md"
    assert "../evil.js" not in manifest
    assert len(manifest) <= 12


def test_extract_single_file_content_strips_single_fence_and_rejects_prose_dumps() -> None:
    wrapped = '```json\n{"name":"api"}\n```'
    assert extract_single_file_content(wrapped, "backend/package.json") == '{"name":"api"}'

    plain = "const x = 1;\nmodule.exports = { x };"
    assert extract_single_file_content(plain, "backend/server.js") == plain

    with pytest.raises(ValueError):
        extract_single_file_content("   \n  ", "backend/server.js")

    multi_file = (
        "Here are the files:\n"
        "### backend/server.js\n```js\nconst a = 1;\n```\n"
        "### frontend/index.html\n```html\n<h1>Hi</h1>\n```"
    )
    with pytest.raises(ValueError):
        extract_single_file_content(multi_file, "backend/server.js")


def test_validate_generated_file_checks_json_js_and_path_traversal(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()

    ok_json, err_json = validate_generated_file(ws, "backend/package.json", '{"name":"ok"}')
    assert ok_json is True and err_json is None

    bad_json, err_bad_json = validate_generated_file(ws, "backend/package.json", "{broken")
    assert bad_json is False and "json" in (err_bad_json or "").lower()

    def fake_bad_node(args, **kwargs):
        assert kwargs["shell"] is False
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="SyntaxError: Unexpected token")

    bad_js, err_bad_js = validate_generated_file(ws, "backend/server.js", "const = ;", runner=fake_bad_node)
    assert bad_js is False and "syntax" in (err_bad_js or "").lower()

    bad_path, err_path = validate_generated_file(ws, "../outside.js", "const x = 1;")
    assert bad_path is False and err_path is not None


def test_phased_codegen_retries_per_file_and_resumes_from_checkpoint(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-fs"
    ws = run_dir / "workspace"
    ws.mkdir(parents=True)
    manifest = ["backend/package.json", "backend/server.js"]
    progress_msgs: list[str] = []
    attempts: dict[str, int] = {}

    def flaky_gen(rel_path: str, prompt: str, *, model: str, **kwargs) -> str:
        attempts[rel_path] = attempts.get(rel_path, 0) + 1
        if rel_path == "backend/package.json" and attempts[rel_path] == 1:
            return "{not valid json"
        if rel_path == "backend/package.json":
            return '```json\n{"name":"api","main":"server.js","scripts":{"start":"node server.js"}}\n```'
        return "const http = require('http');\nmodule.exports = http;\n"

    def ok_node(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    res = run_phased_codegen(
        ws,
        run_dir,
        project_name="Kanban",
        spec_text="Full-stack kanban board",
        coder_model="qwen2.5-coder:3b",
        manifest=manifest,
        max_retries_per_file=2,
        generate_file_fn=flaky_gen,
        progress_cb=progress_msgs.append,
        runner=ok_node,
    )
    assert res.succeeded is True
    assert attempts["backend/package.json"] == 2
    assert attempts["backend/server.js"] == 1
    assert any("Generating 1/2: backend/package.json" in m for m in progress_msgs)
    assert any("Generating 2/2: backend/server.js" in m for m in progress_msgs)
    assert (ws / "backend" / "package.json").is_file()
    assert (ws / "backend" / "server.js").is_file()

    saved_progress = json.loads((run_dir / "PHASED_PROGRESS.json").read_text(encoding="utf-8"))
    assert set(saved_progress["completed_files"]) == set(manifest)

    # Re-run: must skip already completed files without calling generator again!
    def fail_if_called(*args, **kwargs):
        raise AssertionError("Resume must skip completed valid files!")

    resumed = run_phased_codegen(
        ws,
        run_dir,
        project_name="Kanban",
        spec_text="Full-stack kanban board",
        coder_model="qwen2.5-coder:7b",
        manifest=manifest,
        generate_file_fn=fail_if_called,
        runner=ok_node,
    )
    assert resumed.succeeded is True
    assert resumed.status == "ok"


def test_complex_pipeline_uses_phased_coder_and_hands_off_to_fullstack_check(tmp_path: Path) -> None:
    store = RunStore(db_path=tmp_path / "mimir.db", runs_root=tmp_path / "runs")
    try:
        store.create_run(
            run_id="cx-001",
            project_name="Kanban",
            complexity="complex",
            coder_model="qwen2.5-coder:3b",
            router_model="llama3.2:1b",
        )
        store.transition("cx-001", RunPhase.SPEC_REVIEW)
        store.record_gate_decision("cx-001", Gate.SPEC_REVIEW.value, True)
        store.transition("cx-001", RunPhase.CODING)

        def fake_phased(ws_dir: Path, run_dir: Path, *, progress_cb=None, **kwargs):
            if progress_cb:
                progress_cb("Generating 1/2: backend/package.json")
            (ws_dir / "backend").mkdir(parents=True, exist_ok=True)
            (ws_dir / "backend" / "package.json").write_text('{"name":"api","main":"server.js"}', encoding="utf-8")
            (ws_dir / "backend" / "server.js").write_text("console.log('ok');", encoding="utf-8")
            (ws_dir / "frontend").mkdir(parents=True, exist_ok=True)
            (ws_dir / "frontend" / "package.json").write_text('{"name":"web","scripts":{"build":"vite build"}}', encoding="utf-8")
            assert detect_build_command(ws_dir)[0] == "fullstack_check"
            from adapters.opencode_runner import OpenCodeResult
            return OpenCodeResult(
                succeeded=True,
                status="ok",
                command=["phased_coder"],
                exit_code=0,
                model=kwargs["coder_model"],
                changed_files=["backend/package.json", "backend/server.js", "frontend/package.json"],
            )

        def fake_build(ws_dir: Path, report_path: Path, **kwargs):
            assert detect_build_command(ws_dir)[0] == "fullstack_check"
            from orchestrator.build_checks import BuildCheckResult
            rep = BuildCheckResult(passed=True, kind="fullstack_check", command=[], exit_code=0, publish_dir="frontend/dist", backend_hosting="local_only")
            report_path.write_text(rep.model_dump_json(), encoding="utf-8")
            return rep

        deps = PipelineDeps(
            tools_dir=tmp_path / "tools",
            opencode_fn=lambda *a, **k: (_ for _ in ()).throw(AssertionError("COMPLEX run should use phased_fn")),
            build_fn=fake_build,
            security_fn=lambda *a, **k: SecurityReport(passed=True, config="auto"),
            pr_review_fn=lambda *a, **k: None,
            deploy_fn=lambda *a, **k: None,
            phased_fn=fake_phased,
        )
        paused = run_until_gate(store, "cx-001", deps)
        assert paused.phase == RunPhase.SECURITY_REVIEW
        logs = [r["message"] for r in store.get_logs("cx-001")]
        assert any("Generating 1/2: backend/package.json" in m for m in logs)
    finally:
        store.close()


def test_build_file_manifest_supports_explicit_stack_templates() -> None:
    vite_manifest = build_file_manifest("Notes app", "Notes", stack="react_vite")
    assert vite_manifest == [
        "package.json",
        "vite.config.js",
        "index.html",
        "src/main.jsx",
        "src/index.css",
        "src/App.jsx",
        "README.md",
    ]

    fa_manifest = build_file_manifest("API app", "Notes API", stack="python_fastapi")
    assert fa_manifest == ["requirements.txt", "main.py", "static/index.html", "README.md"]

    fs_manifest = build_file_manifest("Fullstack", "TaskFlow", stack="fullstack_react_express")
    assert fs_manifest[0] == "backend/package.json"
    assert "frontend/src/App.jsx" in fs_manifest
    assert fs_manifest[-1] == "README.md"


def test_detect_and_run_python_fastapi_py_compile_check(tmp_path: Path) -> None:
    ws = tmp_path / "fastapi_ws"
    ws.mkdir()
    (ws / "requirements.txt").write_text("fastapi\nuvicorn\n", encoding="utf-8")
    (ws / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n", encoding="utf-8")

    kind, cmd = detect_build_command(ws)
    assert kind == "python_py_compile"
    assert cmd is not None and "py_compile" in cmd

    res = run_build_check(ws, tmp_path / "BUILD_REPORT.json")
    assert res.passed is True
    assert res.kind == "python_py_compile"
    assert res.backend_hosting == "local_only"

    (ws / "main.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
    bad_res = run_build_check(ws, tmp_path / "BUILD_REPORT_BAD.json")
    assert bad_res.passed is False
    assert bad_res.kind == "python_py_compile"
