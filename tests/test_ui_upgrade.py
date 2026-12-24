"""TDD tests for Phase 4B UI Upgrade Engine, /upgrade-ui API, and Studio retry isolation."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from adapters.pr_agent_runner import PRReviewReport
from adapters.security_runner import SecurityReport
from adapters.vercel_runner import DeployReport
from orchestrator.build_checks import run_build_check
from orchestrator.main import create_app
from orchestrator.state import RunPhase, RunStore
from orchestrator.ui_upgrade import (
    PALETTES,
    extract_dominant_color,
    select_palette,
    upgrade_workspace_ui,
    validate_spline_url,
)

BASE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Focus Timer</title>
  <style>
    body { background: #0f172a; color: #f8fafc; font-family: system-ui, sans-serif; }
    .btn { background: #3b82f6; color: #ffffff; }
    .card { border: 1px solid #3b82f6; }
  </style>
</head>
<body>
  <main>
    <h1>Focus Timer</h1>
    <button class="btn" id="startBtn">Start</button>
    <p id="status">Ready</p>
  </main>
  <script>
    document.getElementById("startBtn").addEventListener("click", function () {
      document.getElementById("status").textContent = "Running";
    });
  </script>
</body>
</html>
"""


def _relative_luminance(hex_color: str) -> float:
    cleaned = hex_color.lstrip("#")
    channels = [int(cleaned[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _relative_luminance(fg)
    l2 = _relative_luminance(bg)
    high, low = max(l1, l2), min(l1, l2)
    return (high + 0.05) / (low + 0.05)


def test_curated_palettes_meet_wcag_aa_contrast() -> None:
    assert len(PALETTES) >= 4
    accent_hexes = set()
    for pal in PALETTES:
        assert _contrast_ratio(pal.text, pal.bg) >= 4.5, pal.id
        assert _contrast_ratio(pal.accent, pal.bg) >= 4.5, pal.id
        accent_hexes.add(pal.accent.lower())
    assert len(accent_hexes) == len(PALETTES)


def test_select_palette_picks_accent_distinct_from_dominant_color() -> None:
    dominant = extract_dominant_color(BASE_HTML)
    assert dominant == "#3b82f6"
    chosen = select_palette(BASE_HTML)
    assert chosen.id != "ink-cobalt"
    assert chosen.accent.lower() != "#3b82f6"

    amber_html = "<style>.a{color:#f59e0b;background:#f59e0b;border-color:#f59e0b;}</style>"
    chosen_amber = select_palette(amber_html)
    assert chosen_amber.id != "obsidian-amber"

    explicit = select_palette(BASE_HTML, palette_id="graphite-emerald")
    assert explicit.id == "graphite-emerald"

    with pytest.raises(ValueError, match="Unknown palette"):
        select_palette(BASE_HTML, palette_id="neon-slop-99")


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://prod.spline.design/abc/scene.splinecode",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://evil.example/scene.splinecode",
        "https://prod.spline.design.evil.com/scene.splinecode",
        "https://user:pass@prod.spline.design/scene.splinecode",
        "https://prod.spline.design:8443/scene.splinecode",
        'https://prod.spline.design/a" onclick="alert(1)',
        "https://prod.spline.design/",
    ],
)
def test_validate_spline_url_rejects_unsafe_inputs(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_spline_url(bad_url)


@pytest.mark.parametrize(
    "good_url",
    [
        "https://prod.spline.design/abc123XYZ/scene.splinecode",
        "https://my.spline.design/demo-scene-01/",
    ],
)
def test_validate_spline_url_accepts_allowlisted_https_hosts(good_url: str) -> None:
    assert validate_spline_url(good_url) == good_url


def test_upgrade_workspace_ui_falls_back_to_coded_3d_when_spline_unset(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-a"
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True)
    (ws_dir / "index.html").write_text(BASE_HTML, encoding="utf-8")

    report = upgrade_workspace_ui(ws_dir, run_dir, style_source="auto", include_hero_3d=True)

    assert report.mode == "coded_3d_fallback"
    assert report.layout_mode == "hero_3d"
    assert report.include_hero_3d is True
    assert report.palette_id != "ink-cobalt"
    assert report.style_source == "auto"
    assert report.timestamp

    html_out = (ws_dir / "index.html").read_text(encoding="utf-8")
    assert "<canvas" in html_out
    assert "<iframe" not in html_out
    assert "innerHTML" not in html_out
    assert "Focus Timer" in html_out

    artifact_path = run_dir / "UI_UPGRADE.json"
    assert artifact_path.exists()
    persisted = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert persisted["mode"] == "coded_3d_fallback"
    assert persisted["palette_id"] == report.palette_id

    build_res = run_build_check(ws_dir, run_dir / "BUILD_REPORT.json")
    assert build_res.passed is True
    assert build_res.kind == "static_html_check"


def test_upgrade_workspace_ui_falls_back_when_spline_invalid_or_unreachable(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-b"
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True)
    (ws_dir / "index.html").write_text(BASE_HTML, encoding="utf-8")

    report_invalid = upgrade_workspace_ui(
        ws_dir,
        run_dir,
        style_source="spline",
        spline_url="http://evil.example/scene",
    )
    assert report_invalid.mode == "coded_3d_fallback"
    assert report_invalid.fallback_reason

    unreachable = httpx.MockTransport(lambda req: httpx.Response(404))
    report_404 = upgrade_workspace_ui(
        ws_dir,
        run_dir,
        style_source="spline",
        spline_url="https://prod.spline.design/missing/scene.splinecode",
        probe_transport=unreachable,
    )
    assert report_404.mode == "coded_3d_fallback"
    assert report_404.fallback_reason and "404" in report_404.fallback_reason
    assert "<iframe" not in (ws_dir / "index.html").read_text(encoding="utf-8")


def test_upgrade_workspace_ui_embeds_spline_when_valid_and_reachable(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-c"
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True)
    (ws_dir / "index.html").write_text(BASE_HTML, encoding="utf-8")

    reachable = httpx.MockTransport(lambda req: httpx.Response(200))
    spline_url = "https://prod.spline.design/hero123/scene.splinecode"
    report = upgrade_workspace_ui(
        ws_dir,
        run_dir,
        style_source="spline",
        spline_url=spline_url,
        palette_id="slate-cyan",
        include_hero_3d=True,
        probe_transport=reachable,
    )

    assert report.mode == "spline_embed"
    assert report.palette_id == "slate-cyan"
    assert report.spline_url == spline_url
    html_out = (ws_dir / "index.html").read_text(encoding="utf-8")
    assert f'src="{spline_url}"' in html_out
    assert 'referrerpolicy="no-referrer"' in html_out
    assert 'sandbox="allow-scripts allow-same-origin"' in html_out
    assert "innerHTML" not in html_out

    build_res = run_build_check(ws_dir, run_dir / "BUILD_REPORT.json")
    assert build_res.passed is True


def test_upgrade_workspace_ui_is_idempotent(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-d"
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True)
    (ws_dir / "index.html").write_text(BASE_HTML, encoding="utf-8")

    upgrade_workspace_ui(ws_dir, run_dir, style_source="21st_dev", palette_id="obsidian-amber")
    upgrade_workspace_ui(ws_dir, run_dir, style_source="react_bits", palette_id="graphite-emerald")

    html_out = (ws_dir / "index.html").read_text(encoding="utf-8")
    assert html_out.count("<!-- mimir-ui-upgrade:start -->") == 1
    assert html_out.count("<!-- mimir-ui-upgrade-style:start -->") == 1
    assert html_out.count("<!-- mimir-ui-upgrade-script:start -->") == 1
    assert "#10B981" in html_out


def test_state_migration_adds_ui_upgrade_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE runs (
            run_id TEXT PRIMARY KEY,
            project_name TEXT NOT NULL,
            phase TEXT NOT NULL,
            complexity TEXT NOT NULL,
            coder_model TEXT NOT NULL,
            router_model TEXT NOT NULL,
            code_retries INTEGER NOT NULL DEFAULT 0,
            security_retries INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 3,
            deploy_url TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        INSERT INTO runs VALUES (
            'legacy-001', 'Legacy', 'DEPLOYED', 'small', 'qwen2.5-coder:3b', 'llama3.2:1b',
            0, 0, 3, 'https://old.example', NULL, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
        );
        """
    )
    conn.commit()
    conn.close()

    store = RunStore(db_path=db_path, runs_root=tmp_path / "runs")
    try:
        rec = store.get_run("legacy-001")
        assert rec is not None
        assert rec.ui_upgraded is False
        assert rec.ui_prompt_dismissed is False
        updated = store.update_fields("legacy-001", ui_upgraded=1, ui_prompt_dismissed=0)
        assert updated.ui_upgraded is True
    finally:
        store.close()


def _create_deployed_app(tmp_path: Path):
    deploy_calls: list[str] = []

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

    def fake_netlify(ws: Path, report_path: Path, *, deploy_approved: bool, **kwargs):
        assert deploy_approved is True
        deploy_calls.append(str(ws))
        url = f"https://upgraded-{len(deploy_calls)}.netlify.app"
        rep = DeployReport(succeeded=True, provider="netlify", live_url=url, exit_code=0, command=["netlify"])
        report_path.write_text(rep.model_dump_json(), encoding="utf-8")
        return rep

    app = create_app(
        db_path=tmp_path / "mimir.db",
        runs_root=tmp_path / "runs",
        tools_dir=tmp_path / "tools",
        security_fn=fake_sec,
        pr_review_fn=fake_pr,
        netlify_deploy_fn=fake_netlify,
        netlify_available_fn=lambda: True,
        model_list_fn=lambda: ["qwen2.5-coder:3b", "llama3.2:1b"],
    )
    return app, deploy_calls


def _seed_deployed_run(app, tmp_path: Path, run_id: str = "ui-demo-001") -> Path:
    store: RunStore = app.state.store
    run_dir = tmp_path / "runs" / run_id
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / "index.html").write_text(BASE_HTML, encoding="utf-8")
    store.create_run(
        run_id=run_id,
        project_name="Focus Timer",
        complexity="small",
        coder_model="qwen2.5-coder:3b",
        router_model="llama3.2:1b",
        deploy_provider="netlify",
    )
    store.transition(run_id, RunPhase.SPEC_REVIEW)
    store.transition(run_id, RunPhase.CODING)
    store.transition(run_id, RunPhase.BUILD_CHECK)
    store.transition(run_id, RunPhase.SECURITY_SCAN)
    store.transition(run_id, RunPhase.SECURITY_REVIEW)
    store.transition(run_id, RunPhase.PR_REVIEW)
    store.transition(run_id, RunPhase.DEPLOY_REVIEW)
    store.transition(run_id, RunPhase.DEPLOYING)
    store.transition(run_id, RunPhase.DEPLOYED, updates={"deploy_url": "https://original.netlify.app"})
    return ws_dir


def test_upgrade_ui_endpoint_accept_runs_pipeline_and_persists_artifact(tmp_path: Path) -> None:
    app, deploy_calls = _create_deployed_app(tmp_path)
    with TestClient(app) as client:
        _seed_deployed_run(app, tmp_path, "ui-accept-001")
        resp = client.post(
            "/runs/ui-accept-001/upgrade-ui",
            json={"accept": True, "style_source": "auto", "palette": "carbon-vermilion"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["phase"] == "DEPLOYED"
        assert data["ui_upgraded"] is True
        assert data["ui_prompt_dismissed"] is False
        assert data["deploy_url"] == "https://upgraded-1.netlify.app"
        assert data["build_retries"] == 0
        assert "ui_upgrade" in data["artifacts"]
        assert len(deploy_calls) == 1

        art = client.get("/runs/ui-accept-001/artifacts/ui_upgrade")
        assert art.status_code == 200
        art_json = json.loads(art.json()["content"])
        assert art_json["mode"] == "coded_3d_fallback"
        assert art_json["palette_id"] == "carbon-vermilion"


def test_upgrade_ui_endpoint_dismiss_leaves_build_untouched(tmp_path: Path) -> None:
    app, deploy_calls = _create_deployed_app(tmp_path)
    with TestClient(app) as client:
        ws_dir = _seed_deployed_run(app, tmp_path, "ui-dismiss-001")
        resp = client.post(
            "/runs/ui-dismiss-001/upgrade-ui",
            json={"accept": False, "style_source": "auto"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["phase"] == "DEPLOYED"
        assert data["ui_upgraded"] is False
        assert data["ui_prompt_dismissed"] is True
        assert data["deploy_url"] == "https://original.netlify.app"
        assert len(deploy_calls) == 0
        assert (ws_dir / "index.html").read_text(encoding="utf-8") == BASE_HTML


def test_manual_proceed_failure_does_not_inflate_build_retries(tmp_path: Path) -> None:
    app, deploy_calls = _create_deployed_app(tmp_path)
    with TestClient(app) as client:
        ws_dir = _seed_deployed_run(app, tmp_path, "manual-retry-001")
        (ws_dir / "index.html").write_text(
            '<!doctype html><html><body><script src="missing.js"></script></body></html>',
            encoding="utf-8",
        )
        for _ in range(5):
            resp = client.post("/runs/manual-retry-001/iterate", json={"preset": "manual_proceed"})
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["phase"] == "NEEDS_HUMAN_REVIEW"
            assert data["build_retries"] == 0
        assert len(deploy_calls) == 0


def test_upgrade_ui_styles_form_controls_and_uses_compact_header_for_utility_apps(tmp_path: Path) -> None:
    notes_html = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Static Notes App</title></head>
<body>
  <div class="header">
    <input type="text" class="search-input" placeholder="Search notes">
    <div class="filters"><button class="filter-chip active">All</button><button class="filter-chip">Work</button></div>
  </div>
  <div class="editor">
    <input type="text" placeholder="Title">
    <textarea placeholder="Note body"></textarea>
    <div class="categories">
      <label><input type="radio" name="category" value="General"> General</label>
      <label><input type="radio" name="category" value="Work"> Work</label>
    </div>
    <button class="save-button">Save</button>
    <button class="cancel-button">Cancel</button>
  </div>
</body>
</html>
"""
    run_dir = tmp_path / "run-notes"
    ws_dir = run_dir / "workspace"
    ws_dir.mkdir(parents=True)
    (ws_dir / "index.html").write_text(notes_html, encoding="utf-8")

    report = upgrade_workspace_ui(ws_dir, run_dir, style_source="auto", include_hero_3d=False)
    assert report.layout_mode == "compact_header"
    assert report.include_hero_3d is False

    html_out = (ws_dir / "index.html").read_text(encoding="utf-8")
    assert "mimir-compact-header" in html_out
    assert "<canvas" not in html_out
    assert "box-sizing:border-box" in html_out
    assert "overflow-x:hidden" in html_out
    assert "textarea" in html_out
    assert "accent-color" in html_out
    assert ".save-button" in html_out
    assert ".cancel-button" in html_out
    assert "flex-wrap:wrap" in html_out
    assert "innerHTML" not in html_out

    build_res = run_build_check(ws_dir, run_dir / "BUILD_REPORT.json")
    assert build_res.passed is True
