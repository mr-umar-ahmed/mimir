from pathlib import Path
import pytest

from adapters.research import (
    MAX_RESEARCH_BYTES,
    parse_research_to_spec,
    render_spec_markdown,
    write_spec_file,
)


def test_parse_and_render_spec_with_required_sections() -> None:
    raw = """# Focus Timer Web App
Summary: Build a minimalist Pomodoro timer with keyboard shortcuts.

## Goals
- Start, pause, and reset timer cleanly
- Persist session history in localStorage

## Requirements
- 25/5 configurable intervals
- Accessible keyboard controls

## Non-Goals
- No cloud accounts in v1

## Acceptance Criteria
- Keyboard shortcuts work reliably
- Zero console errors

## Security Considerations
- Validate numeric timer inputs
"""
    spec = parse_research_to_spec("Focus Timer", raw)
    md = render_spec_markdown(spec)
    assert "# Focus Timer" in md
    assert "## Goals" in md
    assert "## Requirements" in md
    assert "## Acceptance Criteria" in md
    assert "## Security Considerations" in md


def test_write_spec_file_rejects_empty_and_oversize_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_spec_file(tmp_path, "Empty", "   \n\t  ")
    with pytest.raises(ValueError):
        write_spec_file(tmp_path, "Huge", "x" * (MAX_RESEARCH_BYTES + 1))


def test_write_spec_file_writes_spec_md_and_handles_plain_text(tmp_path: Path) -> None:
    spec, path = write_spec_file(tmp_path, "Habit Tracker", "Simple offline habit tracker using HTML and JS.\x00")
    assert path == tmp_path / "SPEC.md"
    content = path.read_text(encoding="utf-8")
    assert "\x00" not in content
    assert spec.title == "Habit Tracker"
    assert "## Acceptance Criteria" in content
