"""scripts/release_notes.py: the GitHub Release body made from one CHANGELOG section (release.yml, job github-release).

    uv run pytest tests/test_release_notes.py
"""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("release_notes", ROOT / "scripts/release_notes.py")
rn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rn)

CHANGELOG = """# Changelog

Intro text.

## [Unreleased]

## [0.2.0] - 2027-01-05

### Added

- New thing.
  Second line.

### Fixed

- A bug.

## [0.1.0] - 2026-12-20

### Added

- First release.
"""


def test_section_body_and_pypi_line():
    assert rn.notes(CHANGELOG, "0.2.0") == (
        "### Added\n\n- New thing.\n  Second line.\n\n### Fixed\n\n- A bug.\n\n"
        "PyPI: https://pypi.org/project/fleetdeck-mcp/0.2.0/\n")


def test_stops_at_the_next_section():
    body = rn.section(CHANGELOG, "0.2.0")
    assert "First release" not in body and "## [" not in body and body.endswith("- A bug.")


def test_last_section_runs_to_the_end():
    assert rn.notes(CHANGELOG, "v0.1.0") == "### Added\n\n- First release.\n\nPyPI: https://pypi.org/project/fleetdeck-mcp/0.1.0/\n"


@pytest.mark.parametrize("version, msg", [("0.3.0", "no section"), ("0.2", "no section"), ("Unreleased", "empty")])
def test_missing_or_empty_section_fails(version, msg):
    with pytest.raises(ValueError, match=msg):
        rn.notes(CHANGELOG, version)


def test_cli_exit_codes(tmp_path, capsys):
    cl = tmp_path / "CHANGELOG.md"
    cl.write_text(CHANGELOG, encoding="utf-8")
    assert rn.main(["v0.2.0", "--changelog", str(cl)]) == 0
    assert capsys.readouterr().out.endswith("PyPI: https://pypi.org/project/fleetdeck-mcp/0.2.0/\n")
    assert rn.main(["0.3.0", "--changelog", str(cl)]) == 1
    assert "no section for 0.3.0" in capsys.readouterr().err
    assert rn.main(["0.2.0", "--changelog", str(tmp_path / "missing.md")]) == 1


def test_real_changelog_matches_the_hand_made_release_shape():
    """The repository's CHANGELOG gives every released version a body ending in its PyPI line."""
    out = rn.notes((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), "0.1.2")
    assert out.startswith("### Added\n") and out.endswith("\n\nPyPI: https://pypi.org/project/fleetdeck-mcp/0.1.2/\n")
    assert "## [" not in out


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
