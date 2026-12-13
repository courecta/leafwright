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


_DOCCLASS_RE = re.compile(r"\\documentclass\b")
# \input{f}, \include{f}, \subfile{f}; \import{dir}{f}, \subimport{dir}{f} (and *from variants)
_INCLUDE_RE = re.compile(r"\\(?:input|include|subfile)\s*\{([^{}]+)\}")
_IMPORT_RE = re.compile(r"\\(?:sub)?(?:import|inputfrom|includefrom)\*?\s*\{([^{}]*)\}\s*\{([^{}]+)\}")


def documents(paper_dir: Path) -> list[Path]:
    """The .tex files that are whole documents (have \\documentclass outside comments)."""
    return [p for p in tex_files(paper_dir)
            if _DOCCLASS_RE.search(_blank_comments(p.read_text(encoding="utf-8", errors="replace")))]


def _resolve_tex(name: str, bases: list[Path], paper_dir: Path) -> Path | None:
    name = name.strip()
    if not name:
        return None
    for base in bases:
        cand = (base / name).resolve()
        for c in (cand, cand.with_name(cand.name + ".tex")):
            if c.is_file() and c.suffix == ".tex" and c.is_relative_to(paper_dir.resolve()):
                return c
    return None


def paper_tree(main: Path, paper_dir: Path) -> list[Path]:
    """main and every .tex file it brings in through \\input, \\include, \\subfile or
    \\import, recursively: the paper, whether one file or split into sections."""
    main = main.resolve()
    seen: list[Path] = []
    stack = [main]
    while stack:
        f = stack.pop()
        if f in seen or not f.is_file():
            continue
        seen.append(f)
        code = _blank_comments(f.read_text(encoding="utf-8", errors="replace"))
        for m in _INCLUDE_RE.finditer(code):
            if hit := _resolve_tex(m.group(1), [main.parent, f.parent], paper_dir):
                stack.append(hit)
        for m in _IMPORT_RE.finditer(code):
            d = m.group(1).strip()
            if hit := _resolve_tex(m.group(2), [f.parent / d, main.parent / d], paper_dir):
                stack.append(hit)
    root = paper_dir.resolve()
    return sorted(paper_dir / p.relative_to(root) for p in seen)


_BIBLIOGRAPHY_RE = re.compile(r"\\(?:bibliography|addbibresource|addglobalbib)\s*(?:\[[^\]]*\])?\s*\{([^{}]+)\}")


def bib_files(files: list[Path], main_dir: Path) -> tuple[list[Path], list[str]]:
    """The .bib files the paper uses (\\bibliography, \\addbibresource), and names that
    don't exist on disk."""
    found: list[Path] = []
    missing: list[str] = []
    for f in files:
        code = _blank_comments(f.read_text(encoding="utf-8", errors="replace"))
        for m in _BIBLIOGRAPHY_RE.finditer(code):
            for name in (n.strip() for n in m.group(1).split(",")):
                if not name:
                    continue
                cands = [base / (name if name.endswith(".bib") else name + ".bib") for base in (main_dir, f.parent)]
                hit = next((c for c in cands if c.is_file()), None)
                if hit and hit.resolve() not in [p.resolve() for p in found]:
                    found.append(hit)
                elif not hit and name not in missing:
                    missing.append(name)
    return found, missing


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


def scan(files: list[Path], exclude: set[Path] = frozenset()) -> tuple[list[Located], list[Located]]:
    cites, claims = [], []
    for f in files:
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


def load_sources(files: list[Path], exclude: set[Path] = frozenset()) -> list[TexSource]:
    out = []
    for f in files:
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


# -- sentences and the claims that back them --------------------------------------------

_CITE_FULL_RE = re.compile(r"\\[a-zA-Z]*cite[a-zA-Z]*\*?\s*((?:\[[^\]]*\]\s*){0,2})\{([^}]*)\}")
_CITE_PAGE_RE = re.compile(r"\bpp?\.?\s*~?\s*(S?\d+)")
_CITE_SUPP_RE = re.compile(r"supp\w*\.?[\s~]*(?:pp?\.?[\s~]*)?S?(\d+)", re.IGNORECASE)
# A new sentence span starts after these (a heading, an environment edge, a list item,
# a finished table row).
_SPAN_BREAK_RE = re.compile(r"^\s*\\(?:(?:sub)*section|paragraph|chapter|begin|end|item|caption|hline|toprule|midrule|bottomrule)\b"
                            r"|\\\\\s*$")
# Arguments that are names, not facts: labels, references, files, lengths, code.
_NON_FACT_ARGS_RE = re.compile(
    r"\\(?:label|ref|eqref|autoref|cref|Cref|pageref|url|input|include|includegraphics|texttt|"
    r"vspace|hspace|setlength|href|bibliography|bibliographystyle)\*?\s*(?:\[[^\]]*\]\s*)*\{[^{}]*\}")
_XREF_NUMBER_RE = re.compile(
    r"\b(?:Table|Tab\.|Tables|Figure|Fig\.|Figures|Section|Sec\.|Sections|Eq\.|Eqs\.|Equation|Appendix|"
    r"Chapter|Algorithm|Line|Step|Theorem|Lemma|Definition)\s*~?\s*\d+(?:\.\d+)*")
# A number that a reader takes as a fact. Skips model names (GPT-2, T5) and signs.
_FACT_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.\-])\d+(?:[.,]\d+)*")
_COMMAND_RE = re.compile(r"\\[A-Za-z]+\*?")
# PDF text layers flatten exponents, 10^{4} -> "104" and 10^{-9} -> "10-9"; do the same,
# so the sentence's number can be compared with the quote's.
_EXPONENT_RE = re.compile(r"\^\s*\{\s*(-?\d+)\s*\}|\^\s*(-?\d+)")


def _flatten_exponents(text: str) -> str:
    return _EXPONENT_RE.sub(lambda m: m.group(1) or m.group(2), text)


@dataclass
class ClaimSpan:
    """The text a `% claim:` marker vouches for: its line, plus the lines of the same
    sentence above it (back to a blank line, another marker, or a heading)."""

    file: Path
    start: int  # 1-based, inclusive
    end: int    # the marker's line
    ids: list[str]
    code: str   # comments blanked


def claim_spans(src: TexSource) -> list[ClaimSpan]:
    raw_lines, code_lines = src.raw_lines, src.code.split("\n")
    spans = []
    for i, raw in enumerate(raw_lines):
        m = _CLAIM_RE.search(raw)
        if not m:
            continue
        start = i
        while start > 0:
            prev_raw, prev_code = raw_lines[start - 1], code_lines[start - 1]
            if not prev_code.strip() or _CLAIM_RE.search(prev_raw) or _SPAN_BREAK_RE.search(prev_code):
                break
            start -= 1
        ids = [c.strip() for c in m.group(1).split(",")]
        spans.append(ClaimSpan(src.path, start + 1, i + 1, ids, "\n".join(code_lines[start : i + 1])))
    return spans


def cites_in(code: str) -> list[tuple[str, int | str | None]]:
    """(key, page or None) for every citation in code: [p.~7] -> 7; [Supp.~p.~3] or
    [p.~S3] -> "S3" (a page of the supplementary material)."""
    from .pages import parse_page

    out = []
    for m in _CITE_FULL_RE.finditer(code):
        sm = _CITE_SUPP_RE.search(m.group(1))
        pm = _CITE_PAGE_RE.search(m.group(1))
        page = f"S{int(sm.group(1))}" if sm else (parse_page(pm.group(1)) if pm else None)
        for key in m.group(2).split(","):
            if key.strip() and key.strip() != "*":
                out.append((key.strip(), page))
    return out


def fact_numbers(code: str, macro: str) -> list[str]:
    """Numbers stated as facts: not citation pages, cross-references, labels or macros."""
    text = without_results(code, macro)
    text = _CITE_FULL_RE.sub(" ", text)
    text = _NON_FACT_ARGS_RE.sub(" ", text)
    text = _XREF_NUMBER_RE.sub(" ", text)
    text = _COMMAND_RE.sub(" ", text)  # \times10 is "times" then 10, not a name
    text = re.sub(r"(\d)\s+\^", r"\1^", text)
    return _FACT_NUMBER_RE.findall(_flatten_exponents(text))


# -- constants in experiment code ---------------------------------------------------------

CODE_SUFFIXES = {".py", ".sh", ".R", ".r", ".jl", ".m", ".js", ".ts", ".yaml", ".yml", ".toml", ".json", ".cfg"}
_CODE_CLAIM_RE = re.compile(r"(?:#|//|%|--)\s*claims?:\s*([A-Za-z0-9_.:/-]+(?:\s*,\s*[A-Za-z0-9_.:/-]+)*)")
_CODE_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?")


@dataclass(frozen=True)
class CodeClaim:
    file: Path
    line: int
    ids: list[str]
    numbers: list[str]


def code_numbers(code: str) -> list[str]:
    """Numbers as a paper would print them: 60 * 10**4 -> 60, 104 (like "60 × 104");
    1.28e6 -> 1.28 (like "1.28 million"); 1_281_167 -> 1281167."""
    code = re.sub(r"(?<=\d)_(?=\d)", "", code)
    code = re.sub(r"(\d)\s*(?:\*\*|\^)\s*\(?\s*(-?\d+)\s*\)?", r"\1\2", code)
    code = re.sub(r"(?<=\d)[eE][+-]?\d+", "", code)
    return _CODE_NUMBER_RE.findall(code)


def code_claims(code_dir: Path) -> list[CodeClaim]:
    """Lines in code/ ending in `# claim: <id>`: constants taken from a paper."""
    out = []
    if not code_dir.is_dir():
        return out
    for path in sorted(code_dir.rglob("*")):
        if path.suffix not in CODE_SUFFIXES or not path.is_file() or any(
                part.startswith(".") or part == "__pycache__" for part in path.relative_to(code_dir).parts):
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            m = _CODE_CLAIM_RE.search(line)
            if m:
                # Only the code counts, not comments before the marker ("# p.4, 60 x 10^4").
                token = next(tok for tok in ("#", "//", "%", "--") if m.group(0).startswith(tok))
                code = line[: line.find(token)] if token in line else line[: m.start()]
                out.append(CodeClaim(path, n, [i.strip() for i in m.group(1).split(",")], code_numbers(code)))
    return out


def unclaimed_cited_facts(src: TexSource, spans: list[ClaimSpan], macro: str) -> list[tuple[int, list[str]]]:
    """Lines outside any claim span that cite a source and state numbers: facts about a
    paper with no quote behind them. Returns (line, numbers)."""
    covered = {n for s in spans if s.file == src.path for n in range(s.start, s.end + 1)}
    out = []
    raw_lines = src.raw_lines
    for n, code in enumerate(src.code.split("\n"), start=1):
        if n in covered or LITERAL_OK in raw_lines[n - 1] or not _CITE_FULL_RE.search(code):
            continue
        nums = fact_numbers(code, macro)
        if nums:
            out.append((n, nums))
    return out
