from pathlib import Path
import pytest

from orchestrator.gates import (
    APPROVAL_GATES,
    Gate,
    build_handoff_commands,
    next_phase_after_gate,
)
from orchestrator.state import InvalidTransitionError, RunPhase


def test_all_three_gates_defined() -> None:
    assert set(APPROVAL_GATES.keys()) == {
        Gate.SPEC_REVIEW,
        Gate.SECURITY_REVIEW,
        Gate.DEPLOY_REVIEW,
    }


def test_gate_approve_transitions() -> None:
    assert next_phase_after_gate(RunPhase.SPEC_REVIEW, Gate.SPEC_REVIEW, True) == RunPhase.CODING
    assert next_phase_after_gate(RunPhase.SECURITY_REVIEW, Gate.SECURITY_REVIEW, True) == RunPhase.PR_REVIEW
    assert next_phase_after_gate(RunPhase.DEPLOY_REVIEW, Gate.DEPLOY_REVIEW, True) == RunPhase.DEPLOYING


def test_gate_reject_transitions_to_rejected() -> None:
    assert next_phase_after_gate(RunPhase.SPEC_REVIEW, Gate.SPEC_REVIEW, False) == RunPhase.REJECTED
    assert next_phase_after_gate(RunPhase.SECURITY_REVIEW, Gate.SECURITY_REVIEW, False) == RunPhase.REJECTED
    assert next_phase_after_gate(RunPhase.DEPLOY_REVIEW, Gate.DEPLOY_REVIEW, False) == RunPhase.REJECTED


def test_gate_mismatch_and_non_gate_phase_raise() -> None:
    with pytest.raises(InvalidTransitionError):
        next_phase_after_gate(RunPhase.SPEC_REVIEW, Gate.DEPLOY_REVIEW, True)
    with pytest.raises(InvalidTransitionError):
        next_phase_after_gate(RunPhase.CODING, Gate.SPEC_REVIEW, True)


def test_build_handoff_commands_returns_informational_strings_only() -> None:
    ws = Path(r"E:\PROJECTS\MIMIR\mimir\mimir_runs\run-1\workspace")
    cmds = build_handoff_commands(ws)
    assert any("zed " in cmd and "workspace" in cmd for cmd in cmds)
    assert any("code " in cmd and "workspace" in cmd for cmd in cmds)
