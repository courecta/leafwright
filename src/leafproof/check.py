"""`leafproof check`: the rules that tie the paper to its evidence.

Every rule is a file lookup or string match: deterministic, fast, no model involved.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from . import LeafproofError
from .claims import Claim, load_claims
from .latex import scan
from .pages import MIN_QUOTE_CHARS, QUOTE_THRESHOLD, locate, quote_length, quote_score
from .project import Project
from .refs import RefStore

ERROR, WARNING = "error", "warning"


@dataclass
class Finding:
    rule: str
    level: str
    message: str
    file: str | None = None
    line: int | None = None
    fix: str | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    def format(self) -> str:
        where = f"{self.file}:{self.line}: " if self.file and self.line else (f"{self.file}: " if self.file else "")
        out = f"{where}{self.level} [{self.rule}] {self.message}"
        if self.fix:
            out += f"\n    fix: {self.fix}"
        return out


@dataclass
class QuoteVerdict:
    ok: bool
    score: float  # on the stated page
    best_page: int | None = None
    best_score: float = 0.0
    problem: str | None = None
    numbers_differ: bool = False  # the words are on the page, but a number isn't

    def explain(self, key: str, page: int) -> str:
        """Why the quote failed, for people and agents."""
        if self.problem:
            return self.problem
        if self.numbers_differ:
            return (f"the words are on page {page} of {key}, but a number in the quote is not; "
                    f"check it with `leafproof ref page {key} {page}`")
        if self.best_score >= QUOTE_THRESHOLD:
            return f"the quote is on page {self.best_page} of {key}, not page {page}"
        elsewhere = f"; {self.best_score:.0%} on page {self.best_page}" if self.best_page != page else ""
        return f"quote not found on page {page} of {key} (best match {self.score:.0%} there{elsewhere})"


def verify_quote(store: RefStore, key: str, page: int, quote: str) -> QuoteVerdict:
    """Is quote on page of source key? Used by `check` and by `claim add`."""
    if quote_length(quote) < MIN_QUOTE_CHARS:
        return QuoteVerdict(False, 0.0, problem=f"quote is too short to prove anything "
                            f"(need {MIN_QUOTE_CHARS}+ characters, ignoring spaces)")
    pages = store.pages(key)
    if page not in pages:
        return QuoteVerdict(False, 0.0, problem=f"{key} has pages 1-{max(pages, default=0)}, not page {page}")
    score = quote_score(quote, pages[page])
    if score >= QUOTE_THRESHOLD:
        return QuoteVerdict(True, score)
    best_page, best_score = locate(quote, pages)[0]
    if best_score >= QUOTE_THRESHOLD:
        return QuoteVerdict(False, score, best_page, best_score)
    numbers_differ = quote_score(quote, pages[page], check_numbers=False) >= QUOTE_THRESHOLD
    return QuoteVerdict(False, score, best_page, best_score, numbers_differ=numbers_differ)


def _rel(project: Project, path: Path) -> str:
    return project.rel(path)


def check_cites(project: Project, store: RefStore, cites) -> list[Finding]:
    keys = store.keys()
    out = []
    for c in cites:
        if c.value not in keys:
            out.append(Finding("cite-resolves", ERROR, f"\\cite key `{c.value}` is not in refs/refs.txt",
                               _rel(project, c.file), c.line,
                               "leafproof ref add <arxiv id or url> (or fix the key)"))
        elif not store.pdf_path(c.value).exists():
            out.append(Finding("cite-resolves", ERROR, f"`{c.value}` is listed but its PDF is missing",
                               _rel(project, c.file), c.line, "leafproof ref sync"))
    return out


def check_quotes(project: Project, store: RefStore, claims: list[Claim]) -> list[Finding]:
    keys = store.keys()
    where = _rel(project, project.claims_path)
    out = []
    for claim in claims:
        s = claim.source
        if s is None:
            continue
        label = f"claim `{claim.id}`"
        if s.key not in keys:
            out.append(Finding("quote-on-page", ERROR, f"{label} cites `{s.key}`, which is not in refs/refs.txt",
                               where, fix="leafproof ref add <arxiv id or url>"))
            continue
        try:
            v = verify_quote(store, s.key, s.page, s.quote)
        except LeafproofError as e:
            out.append(Finding("quote-on-page", ERROR, f"{label}: {e}", where, fix="leafproof ref sync"))
            continue
        if v.ok:
            continue
        message = f"{label}: {v.explain(s.key, s.page)}"
        if v.problem:
            out.append(Finding("quote-on-page", ERROR, message, where))
        elif v.best_score >= QUOTE_THRESHOLD:
            out.append(Finding("quote-nearby", WARNING, message, where,
                               fix=f"set page: {v.best_page} (and the \\cite page, if any)"))
        elif v.numbers_differ:
            out.append(Finding("quote-on-page", ERROR, message, where,
                               fix="correct the number in the quote and in the paper sentence it supports"))
        else:
            out.append(Finding("quote-on-page", ERROR, message, where,
                               fix=f"leafproof ref find \"<words from the quote>\" --key {s.key}, "
                                   "then copy the quote from that page"))
    return out


def check_bib(project: Project, store: RefStore) -> list[Finding]:
    out = []
    for ref in store.refs():
        if store.meta(ref.key) is None:
            out.append(Finding("bib-generated", ERROR, f"`{ref.key}` has no metadata, so it is missing from refs.bib",
                               _rel(project, store.list_path), fix="leafproof ref sync"))
    bib = project.bib_path
    current = bib.read_text(encoding="utf-8") if bib.exists() else None
    if current != store.render_bib():
        what = "is missing" if current is None else "is out of date or was edited by hand"
        out.append(Finding("bib-generated", ERROR, f"{_rel(project, bib)} {what}",
                           _rel(project, bib), fix="leafproof ref sync"))
    return out


def check_markers(project: Project, claims: list[Claim], markers) -> list[Finding]:
    out = []
    where = _rel(project, project.claims_path)
    seen: dict[str, int] = {}
    for c in claims:
        if c.id in seen:
            out.append(Finding("claim-marked", ERROR, f"claim id `{c.id}` is used by entries {seen[c.id]} and {c.index}", where))
        seen.setdefault(c.id, c.index)
    marked = {m.value for m in markers}
    for m in markers:
        if m.value not in seen:
            out.append(Finding("claim-marked", WARNING, f"`% claim: {m.value}` has no entry in claims.yaml",
                               _rel(project, m.file), m.line, "leafproof claim add " + m.value + " ..."))
    for cid in seen:
        if cid not in marked:
            out.append(Finding("claim-marked", WARNING, f"claim `{cid}` is not marked anywhere in the paper",
                               where, fix=f"add `% claim: {cid}` after the sentence it supports"))
    return out


def run_checks(project: Project, store: RefStore | None = None) -> list[Finding]:
    store = store or RefStore(project)
    cites, markers = scan(project.paper_dir)
    findings: list[Finding] = []
    findings += check_cites(project, store, cites)
    try:
        claims = load_claims(project.claims_path)
    except LeafproofError as e:
        findings.append(Finding("claim-marked", ERROR, str(e), _rel(project, project.claims_path)))
        claims = []
    findings += check_quotes(project, store, claims)
    findings += check_bib(project, store)
    findings += check_markers(project, claims, markers)
    return sorted(findings, key=lambda f: (f.level != ERROR, f.file or "", f.line or 0))
