"""Print the GitHub Release notes for one version: its CHANGELOG.md section plus a PyPI link line.

Used by .github/workflows/release.yml (job github-release); the output has the same shape as the v0.1.1 / v0.1.2
releases made by hand. Exits non-zero when the version has no section or its section is empty.

    python scripts/release_notes.py 0.1.2 [--changelog CHANGELOG.md]   # "v0.1.2" works too
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

PYPI_URL = "https://pypi.org/project/fleetdeck-mcp/{version}/"
_HEADING = re.compile(r"^## \[(?P<name>[^\]]+)\]")


def section(changelog: str, version: str) -> str:
    """The body of `## [version] …` in `changelog`, up to the next `## [` heading, without surrounding blank lines.
    Raises ValueError when there is no such section or it is empty."""
    version = version.strip().removeprefix("v")
    lines, body, found = changelog.splitlines(), [], False
    for line in lines:
        m = _HEADING.match(line)
        if m:
            if found:
                break
            found = m.group("name").strip() == version
            continue
        if found:
            body.append(line)
    if not found:
        raise ValueError(f"CHANGELOG has no section for {version}")
    text = "\n".join(body).strip("\n")
    if not text.strip():
        raise ValueError(f"CHANGELOG section for {version} is empty")
    return text


def notes(changelog: str, version: str) -> str:
    """The release body: the version's section, a blank line, and the PyPI link line."""
    version = version.strip().removeprefix("v")
    return f"{section(changelog, version)}\n\nPyPI: {PYPI_URL.format(version=version)}\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("version", help="release version, e.g. 0.1.2 or v0.1.2")
    p.add_argument("--changelog", default=str(Path(__file__).resolve().parents[1] / "CHANGELOG.md"))
    a = p.parse_args(argv)
    try:
        text = Path(a.changelog).read_text(encoding="utf-8")
        sys.stdout.write(notes(text, a.version))
    except (OSError, ValueError) as e:
        print(f"release_notes: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
