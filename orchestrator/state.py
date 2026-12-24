"""SQLite WAL state machine, strict run_id validation, and path containment."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{2,63}$")
_WIN_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_ALLOWED_RETRY_COUNTERS = frozenset({"code_retries", "build_retries", "security_retries"})
_ALLOWED_UPDATES = frozenset(
    {
        "deploy_url",
        "last_error",
        "worktree_path",
        "coding_duration_s",
        "coding_started_at",
        "iteration_count",
        "satisfied",
        "ui_upgraded",
        "ui_prompt_dismissed",
        "stack",
    }
)


class RunPhase(str, Enum):
    CREATED = "CREATED"
    SPEC_REVIEW = "SPEC_REVIEW"
    CODING = "CODING"
    BUILD_CHECK = "BUILD_CHECK"
    SECURITY_SCAN = "SECURITY_SCAN"
    SECURITY_FIX = "SECURITY_FIX"
    SECURITY_REVIEW = "SECURITY_REVIEW"
    PR_REVIEW = "PR_REVIEW"
    DEPLOY_REVIEW = "DEPLOY_REVIEW"
    DEPLOYING = "DEPLOYING"
    DEPLOYED = "DEPLOYED"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    FAILED = "FAILED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[RunPhase, frozenset[RunPhase]] = {
    RunPhase.CREATED: frozenset({RunPhase.SPEC_REVIEW, RunPhase.FAILED}),
    RunPhase.SPEC_REVIEW: frozenset({RunPhase.CODING, RunPhase.REJECTED, RunPhase.FAILED}),
    RunPhase.CODING: frozenset({RunPhase.CODING, RunPhase.BUILD_CHECK, RunPhase.SECURITY_SCAN, RunPhase.NEEDS_HUMAN_REVIEW, RunPhase.FAILED}),
    RunPhase.BUILD_CHECK: frozenset({RunPhase.CODING, RunPhase.SECURITY_SCAN, RunPhase.NEEDS_HUMAN_REVIEW, RunPhase.FAILED}),
    RunPhase.SECURITY_SCAN: frozenset({RunPhase.SECURITY_FIX, RunPhase.SECURITY_REVIEW, RunPhase.NEEDS_HUMAN_REVIEW, RunPhase.FAILED}),
    RunPhase.SECURITY_FIX: frozenset({RunPhase.BUILD_CHECK, RunPhase.SECURITY_SCAN, RunPhase.SECURITY_REVIEW, RunPhase.NEEDS_HUMAN_REVIEW, RunPhase.FAILED}),
    RunPhase.SECURITY_REVIEW: frozenset({RunPhase.PR_REVIEW, RunPhase.REJECTED, RunPhase.FAILED}),
    RunPhase.PR_REVIEW: frozenset({RunPhase.DEPLOY_REVIEW, RunPhase.FAILED}),
    RunPhase.DEPLOY_REVIEW: frozenset({RunPhase.DEPLOYING, RunPhase.REJECTED, RunPhase.FAILED}),
    RunPhase.DEPLOYING: frozenset({RunPhase.DEPLOYED, RunPhase.NEEDS_HUMAN_REVIEW, RunPhase.FAILED}),
    RunPhase.DEPLOYED: frozenset({RunPhase.CODING, RunPhase.BUILD_CHECK}),
    RunPhase.NEEDS_HUMAN_REVIEW: frozenset({RunPhase.CODING, RunPhase.BUILD_CHECK}),
    RunPhase.FAILED: frozenset({RunPhase.CODING, RunPhase.BUILD_CHECK}),
    RunPhase.REJECTED: frozenset({RunPhase.CODING, RunPhase.BUILD_CHECK}),
}


class InvalidTransitionError(ValueError):
    """Raised when a requested phase transition violates the state machine."""


class RunRecord(BaseModel):
    run_id: str
    project_name: str
    phase: RunPhase
    complexity: str
    coder_model: str
    router_model: str
    code_retries: int = 0
    build_retries: int = 0
    security_retries: int = 0
    max_retries: int = 3
    allow_fallback_writes: bool = False
    execution_mode: str = "single_agent"
    deploy_provider: str = "auto"
    stack: str = "auto"
    worktree_path: str | None = None
    deploy_url: str | None = None
    last_error: str | None = None
    coding_duration_s: float | None = None
    coding_started_at: str | None = None
    estimated_dev_seconds_min: int | None = None
    estimated_dev_seconds_max: int | None = None
    iteration_count: int = 0
    satisfied: bool = False
    ui_upgraded: bool = False
    ui_prompt_dismissed: bool = False
    created_at: str
    updated_at: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_run_id(run_id: str) -> str:
    """Validate run_id against safe slug rules and Windows reserved device names."""
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError(
            "Invalid run_id: use 3-64 ASCII letters, digits, '_' or '-', starting with alphanumeric."
        )
    base_name = run_id.split(".", 1)[0].upper()
    if base_name in _WIN_RESERVED:
        raise ValueError(f"Invalid run_id: '{run_id}' uses a reserved Windows device name.")
    return run_id


def resolve_run_dir(runs_root: Path, run_id: str) -> Path:
    """Resolve mimir_runs/<run_id> and guarantee strict containment inside runs_root."""
    safe_id = validate_run_id(run_id)
    root = runs_root.resolve()
    candidate = (root / safe_id).resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        raise ValueError(f"Resolved run directory escapes runs root: {safe_id}")
    return candidate


def atomic_write_text(path: Path, content: str) -> Path:
    """Atomically write UTF-8 text to path via a temp file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".mimir_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return path


class RunStore:
    """Thread-safe SQLite WAL repository for Mimir runs, logs, and gate decisions."""

    def __init__(self, db_path: Path, runs_root: Path) -> None:
        self.db_path = db_path
        self.runs_root = runs_root.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.runs_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    project_name TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    complexity TEXT NOT NULL,
                    coder_model TEXT NOT NULL,
                    router_model TEXT NOT NULL,
                    code_retries INTEGER NOT NULL DEFAULT 0,
                    build_retries INTEGER NOT NULL DEFAULT 0,
                    security_retries INTEGER NOT NULL DEFAULT 0,
                    max_retries INTEGER NOT NULL DEFAULT 3,
                    allow_fallback_writes INTEGER NOT NULL DEFAULT 0,
                    execution_mode TEXT NOT NULL DEFAULT 'single_agent',
                    deploy_provider TEXT NOT NULL DEFAULT 'auto',
                    stack TEXT NOT NULL DEFAULT 'auto',
                    worktree_path TEXT,
                    deploy_url TEXT,
                    last_error TEXT,
                    coding_duration_s REAL,
                    coding_started_at TEXT,
                    estimated_dev_seconds_min INTEGER,
                    estimated_dev_seconds_max INTEGER,
                    iteration_count INTEGER NOT NULL DEFAULT 0,
                    satisfied INTEGER NOT NULL DEFAULT 0,
                    ui_upgraded INTEGER NOT NULL DEFAULT 0,
                    ui_prompt_dismissed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    level TEXT NOT NULL,
                    phase TEXT NOT NULL,
                    message TEXT NOT NULL,
                    metadata_json TEXT,
                    FOREIGN KEY(run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS gate_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    gate TEXT NOT NULL,
                    approved INTEGER NOT NULL,
                    notes TEXT,
                    decided_by TEXT NOT NULL,
                    decided_at TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );
                """
            )
            existing_cols = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(runs)").fetchall()
            }
            for col_name, col_ddl in (
                ("build_retries", "INTEGER NOT NULL DEFAULT 0"),
                ("allow_fallback_writes", "INTEGER NOT NULL DEFAULT 0"),
                ("execution_mode", "TEXT NOT NULL DEFAULT 'single_agent'"),
                ("deploy_provider", "TEXT NOT NULL DEFAULT 'auto'"),
                ("stack", "TEXT NOT NULL DEFAULT 'auto'"),
                ("worktree_path", "TEXT"),
                ("coding_duration_s", "REAL"),
                ("coding_started_at", "TEXT"),
                ("estimated_dev_seconds_min", "INTEGER"),
                ("estimated_dev_seconds_max", "INTEGER"),
                ("iteration_count", "INTEGER NOT NULL DEFAULT 0"),
                ("satisfied", "INTEGER NOT NULL DEFAULT 0"),
                ("ui_upgraded", "INTEGER NOT NULL DEFAULT 0"),
                ("ui_prompt_dismissed", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE runs ADD COLUMN {col_name} {col_ddl}")

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            project_name=row["project_name"],
            phase=RunPhase(row["phase"]),
            complexity=row["complexity"],
            coder_model=row["coder_model"],
            router_model=row["router_model"],
            code_retries=row["code_retries"],
            build_retries=row["build_retries"],
            security_retries=row["security_retries"],
            max_retries=row["max_retries"],
            allow_fallback_writes=bool(row["allow_fallback_writes"]),
            execution_mode=row["execution_mode"],
            deploy_provider=row["deploy_provider"],
            stack=row["stack"] or "auto",
            worktree_path=row["worktree_path"],
            deploy_url=row["deploy_url"],
            last_error=row["last_error"],
            coding_duration_s=row["coding_duration_s"],
            coding_started_at=row["coding_started_at"],
            estimated_dev_seconds_min=row["estimated_dev_seconds_min"],
            estimated_dev_seconds_max=row["estimated_dev_seconds_max"],
            iteration_count=int(row["iteration_count"] or 0),
            satisfied=bool(row["satisfied"]),
            ui_upgraded=bool(row["ui_upgraded"]),
            ui_prompt_dismissed=bool(row["ui_prompt_dismissed"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def create_run(
        self,
        *,
        run_id: str,
        project_name: str,
        complexity: str,
        coder_model: str,
        router_model: str,
        max_retries: int = 3,
        allow_fallback_writes: bool = False,
        execution_mode: str = "single_agent",
        deploy_provider: str = "auto",
        stack: str = "auto",
        worktree_path: str | None = None,
        estimated_dev_seconds_min: int | None = None,
        estimated_dev_seconds_max: int | None = None,
    ) -> RunRecord:
        safe_id = validate_run_id(run_id)
        now = _utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO runs (
                    run_id, project_name, phase, complexity, coder_model, router_model,
                    code_retries, build_retries, security_retries, max_retries,
                    allow_fallback_writes, execution_mode, deploy_provider, stack, worktree_path,
                    estimated_dev_seconds_min, estimated_dev_seconds_max,
                    iteration_count, satisfied, ui_upgraded, ui_prompt_dismissed, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, ?, ?)
                """,
                (
                    safe_id,
                    project_name,
                    RunPhase.CREATED.value,
                    complexity,
                    coder_model,
                    router_model,
                    max_retries,
                    int(allow_fallback_writes),
                    execution_mode,
                    deploy_provider,
                    stack,
                    worktree_path,
                    estimated_dev_seconds_min,
                    estimated_dev_seconds_max,
                    now,
                    now,
                ),
            )
            self._conn.execute(
                "INSERT INTO run_logs (run_id, timestamp, level, phase, message, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
                (safe_id, now, "INFO", RunPhase.CREATED.value, f"Run created for '{project_name}'", None),
            )
        record = self.get_run(safe_id)
        assert record is not None
        return record

    def get_run(self, run_id: str) -> RunRecord | None:
        safe_id = validate_run_id(run_id)
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE run_id = ?", (safe_id,)).fetchone()
        return self._row_to_record(row) if row is not None else None

    def list_runs(self, *, status: RunPhase | None = None, limit: int = 50, offset: int = 0) -> list[RunRecord]:
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        with self._lock:
            if status is not None:
                rows = self._conn.execute(
                    "SELECT * FROM runs WHERE phase = ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (status.value, safe_limit, safe_offset),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM runs ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (safe_limit, safe_offset),
                ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def transition(
        self,
        run_id: str,
        to_phase: RunPhase,
        *,
        note: str | None = None,
        updates: dict[str, Any] | None = None,
    ) -> RunRecord:
        safe_id = validate_run_id(run_id)
        now = _utc_now()
        safe_updates: dict[str, Any] = {}
        for key, value in (updates or {}).items():
            if key not in _ALLOWED_UPDATES:
                raise ValueError(f"Unsupported run update field: {key}")
            safe_updates[key] = value

        with self._lock, self._conn:
            row = self._conn.execute("SELECT phase FROM runs WHERE run_id = ?", (safe_id,)).fetchone()
            if row is None:
                raise KeyError(f"Run not found: {safe_id}")
            current = RunPhase(row["phase"])
            if to_phase not in ALLOWED_TRANSITIONS[current]:
                raise InvalidTransitionError(f"Invalid transition from {current.value} to {to_phase.value}.")
            assignments = ["phase = ?", "updated_at = ?"]
            params: list[Any] = [to_phase.value, now]
            for col, val in safe_updates.items():
                assignments.append(f"{col} = ?")
                params.append(val)
            params.append(safe_id)
            self._conn.execute(f"UPDATE runs SET {', '.join(assignments)} WHERE run_id = ?", tuple(params))
            msg = note or f"Phase transitioned: {current.value} -> {to_phase.value}"
            self._conn.execute(
                "INSERT INTO run_logs (run_id, timestamp, level, phase, message, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
                (safe_id, now, "INFO", to_phase.value, msg, None),
            )
        record = self.get_run(safe_id)
        assert record is not None
        return record

    def increment_retry(self, run_id: str, counter: str) -> int:
        if counter not in _ALLOWED_RETRY_COUNTERS:
            raise ValueError(f"Invalid retry counter: {counter}")
        safe_id = validate_run_id(run_id)
        now = _utc_now()
        with self._lock, self._conn:
            cur = self._conn.execute(
                f"UPDATE runs SET {counter} = {counter} + 1, updated_at = ? WHERE run_id = ?",
                (now, safe_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Run not found: {safe_id}")
            row = self._conn.execute(f"SELECT {counter} FROM runs WHERE run_id = ?", (safe_id,)).fetchone()
        return int(row[0])

    def add_log(
        self,
        run_id: str,
        level: str,
        phase: RunPhase,
        message: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        safe_id = validate_run_id(run_id)
        meta_str = json.dumps(metadata, ensure_ascii=True) if metadata is not None else None
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO run_logs (run_id, timestamp, level, phase, message, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
                (safe_id, _utc_now(), level.upper()[:16], phase.value, message[:4000], meta_str),
            )

    def get_logs(self, run_id: str, limit: int = 200) -> list[dict[str, Any]]:
        safe_id = validate_run_id(run_id)
        safe_limit = max(1, min(limit, 1000))
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, run_id, timestamp, level, phase, message, metadata_json FROM run_logs WHERE run_id = ? ORDER BY id ASC LIMIT ?",
                (safe_id, safe_limit),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "run_id": r["run_id"],
                "timestamp": r["timestamp"],
                "level": r["level"],
                "phase": r["phase"],
                "message": r["message"],
                "metadata": json.loads(r["metadata_json"]) if r["metadata_json"] else None,
            }
            for r in rows
        ]

    def record_gate_decision(
        self,
        run_id: str,
        gate: str,
        approved: bool,
        notes: str | None = None,
        decided_by: str = "local-operator",
    ) -> None:
        safe_id = validate_run_id(run_id)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO gate_decisions (run_id, gate, approved, notes, decided_by, decided_at) VALUES (?, ?, ?, ?, ?, ?)",
                (safe_id, gate, int(approved), notes[:1000] if notes else None, decided_by[:128], _utc_now()),
            )

    def list_gate_decisions(self, run_id: str) -> list[dict[str, Any]]:
        safe_id = validate_run_id(run_id)
        with self._lock:
            rows = self._conn.execute(
                "SELECT gate, approved, notes, decided_by, decided_at FROM gate_decisions WHERE run_id = ? ORDER BY id ASC",
                (safe_id,),
            ).fetchall()
        return [
            {
                "gate": r["gate"],
                "approved": bool(r["approved"]),
                "notes": r["notes"],
                "decided_by": r["decided_by"],
                "decided_at": r["decided_at"],
            }
            for r in rows
        ]

    def update_fields(self, run_id: str, **updates: Any) -> RunRecord:
        safe_id = validate_run_id(run_id)
        for key in updates:
            if key not in _ALLOWED_UPDATES:
                raise ValueError(f"Unsupported run update field: {key}")
        if not updates:
            rec = self.get_run(safe_id)
            if rec is None:
                raise KeyError(f"Run not found: {safe_id}")
            return rec
        assignments = [f"{col} = ?" for col in updates] + ["updated_at = ?"]
        params = list(updates.values()) + [_utc_now(), safe_id]
        with self._lock, self._conn:
            cur = self._conn.execute(f"UPDATE runs SET {', '.join(assignments)} WHERE run_id = ?", tuple(params))
            if cur.rowcount == 0:
                raise KeyError(f"Run not found: {safe_id}")
        rec = self.get_run(safe_id)
        assert rec is not None
        return rec

    def get_avg_coding_duration(self, coder_model: str) -> float | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT AVG(coding_duration_s) FROM runs WHERE coder_model = ? AND coding_duration_s IS NOT NULL AND coding_duration_s > 0",
                (coder_model,),
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()
