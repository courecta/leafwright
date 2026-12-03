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


def scan(paper_dir: Path, exclude: set[Path] = frozenset()) -> tuple[list[Located], list[Located]]:
    cites, claims = [], []
    for f in tex_files(paper_dir):
        if f in exclude:
            continue
        c, k = scan_file(f)
        cites += c
        claims += k
    return cites, claims


# -- numbers -------------------------------------------------------------------------

_TABLE_RE = re.compile(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}(.*?)\\end\{\1\}", re.DOTALL)
_CITE_ANY_RE = re.compile(r"\\[a-zA-Z]*cite[a-zA-Z]*")
# Decimals and percentages: the numbers a results table reports. Integers are left
# alone (column counts, years, citation numbers would drown the signal).
_LITERAL_RE = re.compile(r"(?<![\w.\\])\d+\.\d+(?![\w.])|(?<![\w.\\])\d+(?:\.\d+)?\s*\\%")
LITERAL_OK = "leafwright: literal"


@dataclass(frozen=True)
class ResultRef:
    run: str
    metric: str
    file: Path
    line: int


@dataclass(frozen=True)
class Literal:
    text: str
    file: Path
    line: int


@dataclass
class TexSource:
    path: Path
    raw: str
    code: str  # comments blanked, same offsets

    @property
    def raw_lines(self) -> list[str]:
        return self.raw.split("\n")

    def line_of(self, pos: int) -> int:
        return _line_of(self.code, pos)


def load_sources(paper_dir: Path, exclude: set[Path] = frozenset()) -> list[TexSource]:
    out = []
    for f in tex_files(paper_dir):
        if f in exclude:
            continue
        raw = f.read_text(encoding="utf-8", errors="replace")
        out.append(TexSource(f, raw, _blank_comments(raw)))
    return out


def _result_re(macro: str) -> re.Pattern:
    return re.compile(r"\\" + re.escape(macro) + r"\s*\{\s*([^{}]*?)\s*\}\s*\{\s*([^{}]*?)\s*\}")


def result_refs(src: TexSource, macro: str) -> list[ResultRef]:
    return [ResultRef(m.group(1), m.group(2), src.path, src.line_of(m.start()))
            for m in _result_re(macro).finditer(src.code)]


def without_results(code: str, macro: str) -> str:
    """code with every \\result{..}{..} blanked, keeping offsets."""
    return _result_re(macro).sub(lambda m: " " * len(m.group(0)), code)


def hand_typed_table_numbers(src: TexSource, macro: str) -> list[Literal]:
    """Decimals and percentages typed into tables that also use the results macro.

    A row may keep literal numbers when they are someone else's: it cites a source,
    carries a `% claim:` marker, or says `% leafwright: literal`.
    """
    found = []
    raw_lines = src.raw_lines
    for t in _TABLE_RE.finditer(src.code):
        if not _result_re(macro).search(t.group(0)):
            continue  # not a results table
        body = without_results(src.code, macro)
        for m in _LITERAL_RE.finditer(body, t.start(), t.end()):
            line = src.line_of(m.start())
            raw = raw_lines[line - 1]
            code_line = src.code.split("\n")[line - 1]
            if _CITE_ANY_RE.search(code_line) or _CLAIM_RE.search(raw) or LITERAL_OK in raw:
                continue
            found.append(Literal(m.group(0).strip(), src.path, line))
    return found


def find_value(src: TexSource, macro: str, value: str) -> list[int]:
    """Lines where value appears as a whole number outside the results macro."""
    body = without_results(src.code, macro)
    pat = re.compile(rf"(?<![\d.]){re.escape(value)}(?![\d]|\.\d)")
    return sorted({src.line_of(m.start()) for m in pat.finditer(body)})
