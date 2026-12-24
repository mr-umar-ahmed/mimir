from pathlib import Path
import pytest

from orchestrator.state import (
    InvalidTransitionError,
    RunPhase,
    RunStore,
    atomic_write_text,
    resolve_run_dir,
    validate_run_id,
)


@pytest.mark.parametrize("bad_id", ["", "ab", "../escape", "a/b", r"a\b", "CON", "nul.txt", "prn", "lpt1", "has space", "-leading", "a" * 65])
def test_validate_run_id_rejects_unsafe_values(bad_id: str) -> None:
    with pytest.raises(ValueError):
        validate_run_id(bad_id)


@pytest.mark.parametrize("good_id", ["run_001", "todo-app-1", "A1_valid-run"])
def test_validate_run_id_accepts_safe_values(good_id: str) -> None:
    assert validate_run_id(good_id) == good_id


def test_resolve_run_dir_stays_inside_runs_root(tmp_path: Path) -> None:
    runs_root = tmp_path / "mimir_runs"
    run_dir = resolve_run_dir(runs_root, "demo-run-1")
    assert run_dir.resolve().is_relative_to(runs_root.resolve())
    with pytest.raises(ValueError):
        resolve_run_dir(runs_root, "../outside")


def test_atomic_write_text_replaces_file_cleanly(tmp_path: Path) -> None:
    target = tmp_path / "SPEC.md"
    atomic_write_text(target, "v1")
    atomic_write_text(target, "v2")
    assert target.read_text(encoding="utf-8") == "v2"
    assert list(tmp_path.glob("*.tmp")) == []


def test_store_lifecycle_persists_across_reopen(tmp_path: Path) -> None:
    db_path = tmp_path / "mimir.db"
    runs_root = tmp_path / "runs"
    store = RunStore(db_path=db_path, runs_root=runs_root)
    try:
        rec = store.create_run(
            run_id="demo-001",
            project_name="Demo App",
            complexity="small",
            coder_model="qwen2.5-coder:3b",
            router_model="llama3.2:1b",
            max_retries=2,
        )
        assert rec.phase == RunPhase.CREATED
        store.transition("demo-001", RunPhase.SPEC_REVIEW, note="spec created")
        store.record_gate_decision("demo-001", "SPEC_REVIEW", True, notes="looks good")
        store.add_log("demo-001", "INFO", RunPhase.SPEC_REVIEW, "ready for coding")
        assert store.increment_retry("demo-001", "code_retries") == 1
        assert store.increment_retry("demo-001", "code_retries") == 2
    finally:
        store.close()

    reopened = RunStore(db_path=db_path, runs_root=runs_root)
    try:
        fetched = reopened.get_run("demo-001")
        assert fetched is not None
        assert fetched.phase == RunPhase.SPEC_REVIEW
        assert fetched.code_retries == 2
        assert len(reopened.get_logs("demo-001")) >= 2
        decisions = reopened.list_gate_decisions("demo-001")
        assert len(decisions) == 1
        assert decisions[0]["gate"] == "SPEC_REVIEW"
        assert decisions[0]["approved"] is True
    finally:
        reopened.close()


def test_store_rejects_invalid_phase_transition(tmp_path: Path) -> None:
    store = RunStore(db_path=tmp_path / "mimir.db", runs_root=tmp_path / "runs")
    try:
        store.create_run(
            run_id="demo-002",
            project_name="Demo",
            complexity="small",
            coder_model="qwen2.5-coder:3b",
            router_model="llama3.2:1b",
        )
        with pytest.raises(InvalidTransitionError):
            store.transition("demo-002", RunPhase.DEPLOYED)
    finally:
        store.close()


def test_store_sql_parameterization_with_quote_payload(tmp_path: Path) -> None:
    store = RunStore(db_path=tmp_path / "mimir.db", runs_root=tmp_path / "runs")
    try:
        payload = "O'Reilly'; DROP TABLE runs; --"
        store.create_run(
            run_id="demo-003",
            project_name=payload,
            complexity="small",
            coder_model="qwen2.5-coder:3b",
            router_model="llama3.2:1b",
        )
        fetched = store.get_run("demo-003")
        assert fetched is not None
        assert fetched.project_name == payload
        assert len(store.list_runs()) == 1
    finally:
        store.close()
