"""notes/baseline.yaml: findings that were already in the paper when it was adopted.

A paper written before leafwright cites the authors' own bibliography and states facts
with no recorded claims. `leafwright check --baseline` (run by a person, in a terminal)
records the paper's current findings; afterwards `check` reports only new ones, plus a
count of the recorded ones (`check --all` shows them). A finding is recorded by its rule,
file and the text of its line, not the line number, so edits elsewhere don't disturb it,
and editing that line makes it new again: whoever changes a sentence answers for it.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import yaml

from . import LeafwrightError
from .fsutil import atomic_write
from .project import Project

BASELINE = "baseline.yaml"


def path(project: Project) -> Path:
    return project.notes_dir / BASELINE


class _Lines:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.cache: dict[str, list[str]] = {}

    def text(self, file: str, line: int) -> str | None:
        if file not in self.cache:
            try:
                self.cache[file] = (self.project.root / file).read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                self.cache[file] = []
        lines = self.cache[file]
        return re.sub(r"\s+", " ", lines[line - 1]).strip() if 0 < line <= len(lines) else None


def _id(rule: str, file: str, text: str) -> str:
    return hashlib.sha1(f"{rule}\0{file}\0{text}".encode()).hexdigest()[:16]


def _fingerprint(f, lines: _Lines) -> tuple[str, str] | None:
    """(id, line text) for a finding about a line of the paper's LaTeX; None otherwise
    (sources, claims, sync state and the like are never baselined)."""
    if not (f.file and f.line and f.file.endswith(".tex")):
        return None
    if not (lines.project.root / f.file).resolve().is_relative_to(lines.project.paper_dir.resolve()):
        return None
    text = lines.text(f.file, f.line)
    return (_id(f.rule, f.file, text), text) if text else None


def load(project: Project) -> set[str]:
    p = path(project)
    if not p.exists():
        return set()
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise LeafwrightError(f"{p}: invalid YAML: {e}") from e
    return {str(e["id"]) for e in data.get("findings") or [] if isinstance(e, dict) and e.get("id")}


def write(project: Project, findings: list) -> int:
    """Record every finding that can be baselined; returns how many."""
    lines = _Lines(project)
    entries, seen = [], set()
    for f in findings:
        fp = _fingerprint(f, lines)
        if fp and fp[0] not in seen:
            seen.add(fp[0])
            entries.append({"id": fp[0], "rule": f.rule, "file": f.file, "line": f.line,
                            "text": fp[1][:200], "message": f.message})
    header = ("# Findings already in the paper when leafwright adopted it (`leafwright check --baseline`).\n"
              "# `check` doesn't report these; `check --all` does. Editing a line makes its findings new.\n")
    atomic_write(path(project), header + yaml.safe_dump({"findings": entries}, sort_keys=False,
                                                         allow_unicode=True, width=100))
    return len(entries)


def apply(project: Project, findings: list) -> tuple[list, int]:
    """(findings not in the baseline, how many were)."""
    known = load(project)
    if not known:
        return findings, 0
    lines = _Lines(project)
    kept, hidden = [], 0
    for f in findings:
        fp = _fingerprint(f, lines)
        if fp and fp[0] in known:
            hidden += 1
        else:
            kept.append(f)
    return kept, hidden
