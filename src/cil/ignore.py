"""Project-level ignore rules for CIL indexing.

CIL reads `.cilignore` from the indexed project root before walking files.
This is deliberately simple and dependency-free: one pattern per line, `#`
starts a comment, blank lines are ignored, and a trailing `/` marks a
directory pattern. Patterns are matched against paths relative to the project
root and against the final path component, so both `tools/.venv-chart/` and
`*.log` work.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

IGNORE_FILENAME = ".cilignore"


def _clean_pattern(raw: str) -> str:
    pattern = raw.strip().replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return pattern.strip("/")


def load_cilignore(project_path: str) -> tuple[list[str], list[str]]:
    """Return (directory_patterns, file_patterns) from a project `.cilignore`."""
    ignore_path = Path(project_path).expanduser().resolve(strict=False) / IGNORE_FILENAME
    dir_patterns: list[str] = []
    file_patterns: list[str] = []
    if not ignore_path.is_file():
        return dir_patterns, file_patterns

    for raw_line in ignore_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        dir_only = line.endswith("/")
        pattern = _clean_pattern(line)
        if not pattern:
            continue
        if dir_only:
            dir_patterns.append(pattern)
        else:
            file_patterns.append(pattern)
    return dir_patterns, file_patterns


def matches_ignore_path(relative_path: str, patterns: list[str] | tuple[str, ...]) -> bool:
    """Match a slash-normalized relative path against simple ignore patterns."""
    rel = relative_path.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    basename = rel.rsplit("/", 1)[-1]
    for raw in patterns:
        pattern = _clean_pattern(raw)
        if not pattern:
            continue
        if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(basename, pattern):
            return True
        if rel.startswith(pattern + "/"):
            return True
    return False
