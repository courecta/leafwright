"""Reading the paper: citation keys and `% claim:` markers, with file and line."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# \cite, \citep, \citet*, \parencite, \textcite, \autocite, \nocite, \citeauthor, ...
# with up to two optional arguments: \citep[see][p.~7]{a,b}
_CITE_RE = re.compile(
    r"\\(?:[a-zA-Z]*cite[a-zA-Z]*)\*?\s*(?:\[[^\]]*\]\s*){0,2}\{([^}]*)\}"
)
# An unescaped % starts a comment.
_COMMENT_RE = re.compile(r"(?<!\\)%.*")
_CLAIM_RE = re.compile(r"(?<!\\)%\s*claims?:\s*([A-Za-z0-9_.:/-]+(?:\s*,\s*[A-Za-z0-9_.:/-]+)*)")


@dataclass(frozen=True)
class Located:
    value: str
    file: Path
    line: int


def tex_files(paper_dir: Path) -> list[Path]:
    if not paper_dir.is_dir():
        return []
    return sorted(p for p in paper_dir.rglob("*.tex") if not any(part.startswith(".") for part in p.parts))


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _blank_comments(text: str) -> str:
    # Keep offsets and line numbers; drop what is inside comments.
    return _COMMENT_RE.sub(lambda m: " " * len(m.group(0)), text)


def scan_file(path: Path) -> tuple[list[Located], list[Located]]:
    """(citation keys, claim ids) in one .tex file."""
    raw = path.read_text(encoding="utf-8", errors="replace")
    code = _blank_comments(raw)
    cites = []
    for m in _CITE_RE.finditer(code):
        line = _line_of(code, m.start())
        for key in m.group(1).split(","):
            key = key.strip()
            if key and key != "*":
                cites.append(Located(key, path, line))
    claims = []
    for m in _CLAIM_RE.finditer(raw):
        line = _line_of(raw, m.start())
        for cid in m.group(1).split(","):
            claims.append(Located(cid.strip(), path, line))
    return cites, claims


def scan(paper_dir: Path) -> tuple[list[Located], list[Located]]:
    cites, claims = [], []
    for f in tex_files(paper_dir):
        c, k = scan_file(f)
        cites += c
        claims += k
    return cites, claims
