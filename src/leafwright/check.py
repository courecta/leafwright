"""`leafwright check`: the rules that tie the paper to its evidence.

Every rule is a file lookup or string match: deterministic, fast, no model involved.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

from . import LeafwrightError
from .build import measure, output_pdf, page_limit, stale_sources
from .claims import Claim, load_claims
from .latex import (
    LITERAL_OK,
    Located,
    code_claims,
    cites_in,
    claim_spans,
    documents,
    fact_numbers,
    find_value,
    hand_typed_table_numbers,
    load_sources,
    paper_tree,
    result_refs,
    scan,
    tex_files,
    unclaimed_cited_facts,
)
from .pages import (
    MIN_QUOTE_CHARS,
    QUOTE_THRESHOLD,
    describe_pages,
    is_supp,
    locate,
    page_number,
    quote_has_number,
    quote_length,
    quote_score,
)
from .project import CONFIG_NAME, Project
from .refs import RefStore
from .runs import (
    code_fingerprint,
    current_runs,
    macro_name,
    pins,
    render_results_tex,
    results_tex_path,
)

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
                    f"check it with `leafwright ref page {key} {page}`")
        if self.best_score >= QUOTE_THRESHOLD:
            return f"the quote is on page {self.best_page} of {key}, not page {page}"
        elsewhere = f"; {self.best_score:.0%} on page {self.best_page}" if self.best_page != page else ""
        return f"quote not found on page {page} of {key} (best match {self.score:.0%} there{elsewhere})"


def verify_quote(store: RefStore, key: str, page, quote: str) -> QuoteVerdict:
    """Is quote on page of source key? Used by `check` and by `claim add`."""
    if quote_length(quote) < MIN_QUOTE_CHARS:
        return QuoteVerdict(False, 0.0, problem=f"quote is too short to prove anything "
                            f"(need {MIN_QUOTE_CHARS}+ characters, ignoring spaces)")
    if store.is_bib_only(key):
        return QuoteVerdict(False, 0.0, problem=(
            f"{key} came from the authors' .bib without a PDF, so a quote from it can't be checked: "
            f"get the paper and `leafwright ref add {key} --pdf <file>`"))
    pages = store.pages(key)
    if page not in pages:
        return QuoteVerdict(False, 0.0, problem=f"{key} has {describe_pages(pages)}, not page {page}")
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
                               "leafwright ref add <arxiv id or url> (or fix the key)"))
        elif not store.pdf_path(c.value).exists() and not store.is_bib_only(c.value):
            out.append(Finding("cite-resolves", ERROR, f"`{c.value}` is listed but its PDF is missing",
                               _rel(project, c.file), c.line, "leafwright ref sync"))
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
                               where, fix="leafwright ref add <arxiv id or url>"))
            continue
        if s.is_code:
            out += _check_code_quote(project, claim, where)
            continue
        try:
            v = verify_quote(store, s.key, s.page, s.quote)
        except LeafwrightError as e:
            out.append(Finding("quote-on-page", ERROR, f"{label}: {e}", where, fix="leafwright ref sync"))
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
                               fix=f"leafwright ref find \"<words from the quote>\" --key {s.key}, "
                                   "then copy the quote from that page"))
    return out


def _check_code_quote(project: Project, claim: Claim, where: str) -> list[Finding]:
    from .code import CodeStore, verify_code_quote

    s = claim.source
    v = verify_code_quote(CodeStore(project), s.key, s.file, s.line, s.quote)
    if v.ok:
        return []
    message = f"claim `{claim.id}`: {v.explain(s.key, s.file, s.line)}"
    if v.found_line:
        return [Finding("code-quote-nearby", WARNING, message, where, fix=f"set line: {v.found_line}")]
    fix = (f"leafwright ref sync" if "not on disk" in message else
           f"leafwright ref find \"<words from the quote>\" --code --key {s.key}, then copy the line")
    return [Finding("code-quote-on-line", ERROR, message, where, fix=fix)]


def check_bib(project: Project, store: RefStore) -> list[Finding]:
    out = []
    for ref in store.refs():
        if store.meta(ref.key) is None:
            out.append(Finding("bib-generated", ERROR, f"`{ref.key}` has no metadata, so it is missing from agent.bib",
                               _rel(project, store.list_path), fix="leafwright ref sync"))
    bib = project.bib_path
    current = bib.read_text(encoding="utf-8") if bib.exists() else None
    if current != store.render_bib():
        what = "is missing" if current is None else "is out of date or was edited by hand"
        out.append(Finding("bib-generated", ERROR, f"{_rel(project, bib)} {what}",
                           _rel(project, bib), fix="leafwright ref sync"))
    return out


def check_supplements(project: Project, store: RefStore, cites) -> list[Finding]:
    """A cited paper whose supplement exists but couldn't be fetched: the details that
    get misremembered are often there."""
    out = []
    for key in sorted({c.value for c in cites} & store.keys()):
        record = (store.meta(key) or {}).get("supplement") or {}
        status = record.get("status")
        if status == "failed" or (status == "ok" and not store.supp_pdf_path(key).exists()):
            out.append(Finding("supp-fetched", WARNING,
                               f"`{key}` has supplementary material that isn't on disk",
                               _rel(project, store.meta_path(key)),
                               fix="leafwright ref sync (or download it to refs/" + key + ".supp.pdf)"))
    return out


def check_withdrawn(project: Project, store: RefStore, cites, claims: list[Claim]) -> list[Finding]:
    """A source its authors or arXiv withdrew: citing it as evidence needs a reason."""
    used = {c.value for c in cites} | {c.source.key for c in claims if c.source}
    out = []
    for key in sorted(used & store.keys()):
        w = (store.meta(key) or {}).get("withdrawn")
        if w:
            out.append(Finding("source-withdrawn", WARNING,
                               f"`{key}` was withdrawn from arXiv in {w.get('version', '?')}: \"{w.get('reason', '')}\"",
                               _rel(project, store.meta_path(key)),
                               fix="drop it, or say in the text that it was withdrawn"))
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
            out.append(Finding("claim-marked", ERROR, f"`% claim: {m.value}` has no entry in claims.yaml",
                               _rel(project, m.file), m.line, "leafwright claim add " + m.value + " ..."))
    for cid in seen:
        if cid not in marked:
            out.append(Finding("claim-marked", WARNING, f"claim `{cid}` is not marked anywhere in the paper",
                               where, fix=f"add `% claim: {cid}` after the sentence it supports"))
    return out


def check_results(project: Project, claims: list[Claim], markers, sources) -> list[Finding]:
    """results-generated, result-exists, number-from-macro, results-fresh."""
    out: list[Finding] = []
    try:
        macro = macro_name(project)
        current = current_runs(project)
    except LeafwrightError as e:
        return [Finding("result-exists", ERROR, str(e), CONFIG_NAME)]

    tex_path = results_tex_path(project)
    existing = tex_path.read_text(encoding="utf-8") if tex_path.exists() else None
    if existing != render_results_tex(project, current):
        what = "is missing" if existing is None else "is out of date or was edited by hand"
        out.append(Finding("results-generated", ERROR, f"{_rel(project, tex_path)} {what}",
                           _rel(project, tex_path), fix="leafwright results"))

    def resolve(run: str, metric: str) -> str | None:
        """Why \\result{run}{metric} can't be printed, or None if it can."""
        if run not in current:
            names = ", ".join(sorted(current)) or "none yet"
            return f"no successful run named `{run}` (runs: {names})"
        if metric not in current[run].metrics:
            have = ", ".join(sorted(current[run].metrics))
            return f"run `{run}` ({current[run].id}) has no metric `{metric}` (it has: {have})"
        return None

    used: set[str] = set()
    for src in sources:
        for ref in result_refs(src, macro):
            used.add(ref.run)
            if problem := resolve(ref.run, ref.metric):
                out.append(Finding("result-exists", ERROR, f"\\{macro}{{{ref.run}}}{{{ref.metric}}}: {problem}",
                                   _rel(project, ref.file), ref.line,
                                   f"leafwright run --name {ref.run} -- <command>"))
        for lit in hand_typed_table_numbers(src, macro):
            out.append(Finding("number-from-macro", ERROR,
                               f"`{lit.text}` is typed by hand in a results table",
                               _rel(project, lit.file), lit.line,
                               f"use \\{macro}{{<run>}}{{<metric>}}; if the number is from another paper, "
                               "record it with claim add and mark the row `% claim:`"))

    # A number copied out of a run instead of using the macro goes stale silently.
    for name, run in current.items():
        for metric in run.metrics:
            value = run.display(metric) or ""
            if "." not in value or sum(c.isdigit() for c in value) < 3:
                continue  # too common to mean anything
            for src in sources:
                for line in find_value(src, macro, value):
                    out.append(Finding("number-from-macro", ERROR,
                                       f"`{value}` looks copied from run `{name}`; it won't update if the run does",
                                       _rel(project, src.path), line, f"use \\{macro}{{{name}}}{{{metric}}}"))

    lines_by_file = {src.path: src.code.split("\n") for src in sources}
    marked_at = {}
    for m in markers:
        marked_at.setdefault(m.value, []).append(m)
    where = _rel(project, project.claims_path)
    for claim in claims:
        r = claim.result
        if r is None:
            continue
        if not isinstance(r, dict) or not r.get("run") or not r.get("metric"):
            out.append(Finding("result-exists", ERROR, f"claim `{claim.id}`: result needs `run` and `metric`", where))
            continue
        run, metric = str(r["run"]), str(r["metric"])
        used.add(run)
        if problem := resolve(run, metric):
            out.append(Finding("result-exists", ERROR, f"claim `{claim.id}`: {problem}", where))
        call = re.compile(r"\\" + re.escape(macro) + r"\s*\{\s*" + re.escape(run) + r"\s*\}\s*\{\s*"
                          + re.escape(metric) + r"\s*\}")
        for m in marked_at.get(claim.id, []):
            code_line = lines_by_file.get(m.file, [""])[m.line - 1] if m.file in lines_by_file else ""
            if not call.search(code_line):
                out.append(Finding("number-from-macro", ERROR,
                                   f"the sentence marked `{claim.id}` doesn't use \\{macro}{{{run}}}{{{metric}}}",
                                   _rel(project, m.file), m.line,
                                   f"write the number as \\{macro}{{{run}}}{{{metric}}}"))

    pinned = set(pins(project))
    now = code_fingerprint(project.root / "code")
    for name in sorted(used & set(current) - pinned):
        run = current[name]
        if run.code_fingerprint and run.code_fingerprint != now:
            out.append(Finding("results-fresh", ERROR,
                               f"run `{name}` ({run.id}) was made with different code than code/ holds now",
                               _rel(project, run.dir / "run.json"),
                               fix=f"rerun it: leafwright run --name {name} -- {' '.join(run.command)}"
                                   f" (or pin it in {CONFIG_NAME} if the old result is intended)"))
    return out


def check_sentences(project: Project, claims: list[Claim], sources) -> list[Finding]:
    """Each claimed sentence says what its evidence says: it cites the claim's source on
    the claim's page, and every number in it appears in one of its claims' quotes.
    A cited sentence stating numbers with no claim at all is flagged too."""
    try:
        macro = macro_name(project)
    except LeafwrightError:
        return []  # reported by check_results
    by_id = {c.id: c for c in claims}
    from .refs import load_aliases

    aliases = load_aliases(project.refs_dir)
    canon = lambda k: aliases.get(k, k)  # noqa: E731  (\cite{em:86} is the source stored as em-86)
    out: list[Finding] = []
    for src in sources:
        spans = claim_spans(src)
        for span in spans:
            where = _rel(project, span.file)
            known = [by_id[i] for i in span.ids if i in by_id]
            if not known:
                continue  # unknown ids: reported by check_markers
            source_claims = [c for c in known if c.source]
            if LITERAL_OK not in src.raw_lines[span.end - 1]:
                quotes = [c.source.quote for c in source_claims]
                for num in dict.fromkeys(fact_numbers(span.code, macro)):
                    if not any(quote_has_number(num, q) for q in quotes):
                        ids = ", ".join(c.id for c in source_claims) or "none about a source"
                        out.append(Finding(
                            "sentence-matches-claim", ERROR,
                            f"`{num}` in this sentence isn't in the quote of its claims ({ids})",
                            where, span.end,
                            "quote the words that contain the number (claim add), or correct the number; "
                            "if it isn't from a source, end the line with `% leafwright: literal`"))
            cites = cites_in(span.code)
            for c in source_claims:
                pages = [p for k, p in cites if canon(k) == canon(c.source.key)]
                if c.source.is_code:
                    if not pages:
                        out.append(Finding("cite-matches-claim", ERROR,
                                           f"claim `{c.id}` quotes {c.source.key}'s code, but this sentence "
                                           "doesn't cite it", where, span.end, f"add \\cite{{{c.source.key}}}"))
                    continue
                cite_arg = (f"Supp.~p.~{page_number(c.source.page)}" if is_supp(c.source.page)
                            else f"p.~{c.source.page}")
                if not pages:
                    out.append(Finding("cite-matches-claim", ERROR,
                                       f"claim `{c.id}` quotes {c.source.key}, but this sentence doesn't cite it",
                                       where, span.end, f"add \\cite[{cite_arg}]{{{c.source.key}}}"))
                elif all(p is not None and p != c.source.page for p in pages):
                    out.append(Finding("cite-matches-claim", ERROR,
                                       f"the sentence cites {c.source.key} at p.{pages[0]}, but claim `{c.id}`'s "
                                       f"quote is on p.{c.source.page}",
                                       where, span.end, f"cite it as \\cite[{cite_arg}]{{{c.source.key}}}"))
        for line, nums in unclaimed_cited_facts(src, spans, macro):
            out.append(Finding("fact-unmarked", ERROR,
                               f"this line cites a source and states {', '.join(nums)}, but has no `% claim:`",
                               _rel(project, src.path), line,
                               "find the words in the source (ref find), claim add with the quote, and end the "
                               "line with `% claim: <id>`; a number that isn't from the source: `% leafwright: literal`"))
    return out


def check_code_claims(project: Project, claims: list[Claim], code_claims) -> list[Finding]:
    """A constant in code/ taken from a paper (`# claim: <id>` on its line) must match the
    claim's quote, like a sentence does."""
    by_id = {c.id: c for c in claims}
    out = []
    for cc in code_claims:
        where = _rel(project, cc.file)
        if not any(i in by_id for i in cc.ids):
            continue  # unknown ids: reported by check_markers
        source_claims = [by_id[i] for i in cc.ids if i in by_id and by_id[i].source]
        quotes = [c.source.quote for c in source_claims]
        for num in dict.fromkeys(cc.numbers):
            if not any(quote_has_number(num, q) for q in quotes):
                ids = ", ".join(c.id for c in source_claims) or "none about a source"
                out.append(Finding("code-matches-claim", ERROR,
                                   f"`{num}` on this line isn't in the quote of its claims ({ids})",
                                   where, cc.line,
                                   "write the constant as the paper prints it (60 * 10**4 for 60x10^4, "
                                   "1.28e6 for 1.28 million), or correct it"))
    return out


def check_pages(project: Project) -> list[Finding]:
    try:
        limit = page_limit(project)
    except LeafwrightError as e:
        return [Finding("page-budget", ERROR, str(e), CONFIG_NAME)]
    if not limit:
        return []
    try:
        pdf = output_pdf(project)
    except LeafwrightError:
        return []  # no main file yet: paper-main says so
    if not pdf.exists():
        return [Finding("page-budget", WARNING, f"page limit is {limit}, but the paper hasn't been built",
                        fix="leafwright build")]
    out = []
    if stale := stale_sources(project, pdf):
        out.append(Finding("page-budget", WARNING,
                           f"the build is older than {len(stale)} changed file(s), e.g. {_rel(project, stale[0])}; "
                           "page count may be out of date", fix="leafwright build"))
    total, main = measure(pdf)
    if main > limit:
        out.append(Finding("page-budget", ERROR,
                           f"main text runs {main} pages; the limit is {limit} ({total} pages in all)",
                           _rel(project, pdf), fix="cut text, shrink figures, or move material to the appendix"))
    return out


def check_sync(project: Project) -> list[Finding]:
    """What the sync daemon couldn't reconcile with Overleaf on its own. Until it is
    resolved, someone's edit exists only in a sidecar file."""
    from .sync import CONFLICT_SUFFIX, conflicts

    out = []
    for side in conflicts(project):
        suffix = CONFLICT_SUFFIX if side.name.endswith(CONFLICT_SUFFIX) else side.suffix
        local = side.with_name(side.name[: -len(suffix)])
        if suffix == CONFLICT_SUFFIX:
            msg = (f"Overleaf and local edits to {_rel(project, local)} overlapped; "
                   f"Overleaf's version is in {_rel(project, side)}")
            fix = f"merge what's needed from {side.name} into {local.name}, then delete {side.name}"
        else:
            msg = (f"{_rel(project, local)} was deleted on Overleaf while it had local edits that never "
                   f"synced; they are in {_rel(project, side)}")
            fix = (f"if the file should exist, rename {side.name} back to {local.name}; otherwise "
                   f"move what's needed elsewhere and delete {side.name}")
        out.append(Finding("sync-conflict", ERROR, msg, _rel(project, side), fix=fix))
    return out


def paper_scope(project: Project) -> tuple[list[Path], list[Finding]]:
    """The .tex files that make up the paper: the main file and what it brings in. When
    the main file is unknown (several documents in paper/), every .tex file, with a
    warning to ask the user which one is the paper."""
    every = tex_files(project.paper_dir)
    main = project.main_tex
    if main is not None and main.is_file():
        return paper_tree(main, project.paper_dir), []
    if main is not None:
        return every, [Finding("paper-main", ERROR, f"{_rel(project, main)} ([paper] main) does not exist; "
                               "checking every .tex file in paper/", CONFIG_NAME,
                               fix="ask the user which file is the paper, then set [paper] main")]
    docs = documents(project.paper_dir)
    if len(docs) < 2:
        return every, []
    names = ", ".join(str(d.relative_to(project.paper_dir)) for d in docs[:6]) + (", ..." if len(docs) > 6 else "")
    return every, [Finding("paper-main", WARNING,
                           f"paper/ holds {len(docs)} documents ({names}); checking all of them. Ask the user "
                           "which one is the paper you're working on (one file, or split into \\input files)",
                           CONFIG_NAME, fix='set [paper] main = "<that file>.tex" in leafwright.toml')]


def run_checks(project: Project, store: RefStore | None = None) -> list[Finding]:
    store = store or RefStore(project)
    generated = {results_tex_path(project)}
    files, scope_findings = paper_scope(project)
    sources = load_sources(files, exclude=generated)
    cites, markers = scan(files, exclude=generated)
    in_code = code_claims(project.root / "code")
    code_markers = [Located(i, cc.file, cc.line) for cc in in_code for i in cc.ids]
    findings: list[Finding] = list(scope_findings)
    findings += check_cites(project, store, cites)
    try:
        claims = load_claims(project.claims_path)
    except LeafwrightError as e:
        findings.append(Finding("claim-marked", ERROR, str(e), _rel(project, project.claims_path)))
        claims = []
    findings += check_quotes(project, store, claims)
    findings += check_bib(project, store)
    findings += check_supplements(project, store, cites)
    findings += check_withdrawn(project, store, cites, claims)
    findings += check_markers(project, claims, markers + code_markers)
    findings += check_results(project, claims, markers, sources)
    findings += check_sentences(project, claims, sources)
    findings += check_code_claims(project, claims, in_code)
    findings += check_pages(project)
    findings += check_sync(project)
    return sorted(findings, key=lambda f: (f.level != ERROR, f.file or "", f.line or 0))
