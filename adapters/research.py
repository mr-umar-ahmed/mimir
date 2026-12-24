"""Ingest Gemini Deep Research output and emit a validated SPEC.md artifact."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from orchestrator.state import atomic_write_text

MAX_RESEARCH_BYTES = 512 * 1024
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SECTION_MAP: dict[str, str] = {
    "summary": "summary",
    "overview": "summary",
    "goal": "goals",
    "goals": "goals",
    "requirement": "requirements",
    "requirements": "requirements",
    "architecture": "architecture",
    "architecture notes": "architecture",
    "non-goal": "non_goals",
    "non-goals": "non_goals",
    "out of scope": "non_goals",
    "acceptance criteria": "acceptance_criteria",
    "security": "security_considerations",
    "security considerations": "security_considerations",
}


class SpecDocument(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    summary: str = Field(min_length=1)
    goals: list[str] = Field(min_length=1)
    requirements: list[str] = Field(min_length=1)
    architecture: list[str] = Field(default_factory=list)
    non_goals: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(min_length=1)
    security_considerations: list[str] = Field(min_length=1)


def _sanitize_text(raw: str) -> str:
    cleaned = _CONTROL_CHARS_RE.sub("", raw or "")
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not cleaned:
        raise ValueError("Research input must not be empty.")
    if len(cleaned.encode("utf-8")) > MAX_RESEARCH_BYTES:
        raise ValueError(f"Research input exceeds maximum size of {MAX_RESEARCH_BYTES} bytes.")
    return cleaned


def _strip_bullet(line: str) -> str:
    return re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", line.strip()).strip()


def parse_research_to_spec(project_name: str, raw_research: str) -> SpecDocument:
    """Convert raw Gemini Deep Research markdown/text into a validated SpecDocument."""
    title = _sanitize_text(project_name).splitlines()[0][:160].lstrip("#").strip() or "Untitled Project"
    text = _sanitize_text(raw_research)

    buckets: dict[str, list[str]] = {
        "summary": [],
        "goals": [],
        "requirements": [],
        "architecture": [],
        "non_goals": [],
        "acceptance_criteria": [],
        "security_considerations": [],
    }
    current = "summary"
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        heading_match = re.match(r"^#{1,3}\s+(.+)$", line)
        if heading_match:
            heading = heading_match.group(1).strip().lower().rstrip(":")
            if heading in _SECTION_MAP:
                current = _SECTION_MAP[heading]
                continue
            # Ignore top-level document title line
            if line.startswith("# ") and not buckets["summary"]:
                continue
        if line.lower().startswith("summary:"):
            buckets["summary"].append(line.split(":", 1)[1].strip())
            continue
        buckets[current].append(_strip_bullet(line) if current != "summary" else line)

    summary = " ".join(buckets["summary"]).strip() or text[:400].strip()
    goals = buckets["goals"] or [f"Deliver a working local-first MVP for {title}."]
    requirements = buckets["requirements"] or [summary[:240]]
    acceptance = buckets["acceptance_criteria"] or [
        "Core user flows run cleanly without runtime or console errors.",
        "Automated checks or smoke tests pass locally.",
    ]
    security = buckets["security_considerations"] or [
        "Validate and sanitize all external inputs.",
        "Do not hardcode secrets, tokens, or API keys.",
    ]
    return SpecDocument(
        title=title,
        summary=summary,
        goals=goals,
        requirements=requirements,
        architecture=buckets["architecture"],
        non_goals=buckets["non_goals"],
        acceptance_criteria=acceptance,
        security_considerations=security,
    )


def _render_bullets(items: list[str], fallback: str) -> str:
    rows = items if items else [fallback]
    return "\n".join(f"- {item}" for item in rows)


def render_spec_markdown(spec: SpecDocument) -> str:
    """Render a validated SpecDocument into canonical SPEC.md markdown."""
    sections = [
        f"# {spec.title}",
        "",
        "## Summary",
        spec.summary,
        "",
        "## Goals",
        _render_bullets(spec.goals, "Deliver working MVP."),
        "",
        "## Requirements",
        _render_bullets(spec.requirements, spec.summary),
    ]
    if spec.architecture:
        sections.extend(["", "## Architecture Notes", _render_bullets(spec.architecture, "")])
    sections.extend(
        [
            "",
            "## Non-Goals",
            _render_bullets(spec.non_goals, "No out-of-scope automation in v1."),
            "",
            "## Acceptance Criteria",
            _render_bullets(spec.acceptance_criteria, "Smoke tests pass locally."),
            "",
            "## Security Considerations",
            _render_bullets(spec.security_considerations, "No hardcoded secrets; validate inputs."),
            "",
        ]
    )
    return "\n".join(sections)


def write_spec_file(run_dir: Path, project_name: str, raw_research: str) -> tuple[SpecDocument, Path]:
    """Validate research input and atomically write SPEC.md inside run_dir."""
    spec = parse_research_to_spec(project_name, raw_research)
    spec_path = run_dir / "SPEC.md"
    atomic_write_text(spec_path, render_spec_markdown(spec))
    return spec, spec_path
