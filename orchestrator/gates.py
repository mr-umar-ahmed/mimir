"""Human-in-the-loop approval gates and manual editor handoff helpers."""

from __future__ import annotations

from enum import Enum
from pathlib import Path

from orchestrator.state import InvalidTransitionError, RunPhase


class Gate(str, Enum):
    SPEC_REVIEW = "SPEC_REVIEW"
    SECURITY_REVIEW = "SECURITY_REVIEW"
    DEPLOY_REVIEW = "DEPLOY_REVIEW"


APPROVAL_GATES: dict[Gate, RunPhase] = {
    Gate.SPEC_REVIEW: RunPhase.SPEC_REVIEW,
    Gate.SECURITY_REVIEW: RunPhase.SECURITY_REVIEW,
    Gate.DEPLOY_REVIEW: RunPhase.DEPLOY_REVIEW,
}

_APPROVED_NEXT_PHASE: dict[Gate, RunPhase] = {
    Gate.SPEC_REVIEW: RunPhase.CODING,
    Gate.SECURITY_REVIEW: RunPhase.PR_REVIEW,
    Gate.DEPLOY_REVIEW: RunPhase.DEPLOYING,
}


def next_phase_after_gate(current_phase: RunPhase, requested_gate: Gate, approved: bool) -> RunPhase:
    """Validate that the run is paused at requested_gate and return the next phase."""
    expected_phase = APPROVAL_GATES[requested_gate]
    if current_phase != expected_phase:
        raise InvalidTransitionError(
            f"Gate '{requested_gate.value}' cannot be decided while run is in phase '{current_phase.value}'."
        )
    return _APPROVED_NEXT_PHASE[requested_gate] if approved else RunPhase.REJECTED


def build_handoff_commands(workspace_dir: Path) -> list[str]:
    """Return informational commands so users can polish UI visually without GUI automation."""
    quoted = str(workspace_dir).replace('"', "")
    return [
        f'zed "{quoted}"',
        f'code "{quoted}"',
        f'explorer "{quoted}"',
    ]
