"""Every leafwright operation as a function returning plain data.

The CLI formats these for people; the MCP server hands them to agents. Errors are
LeafwrightError with a message meant to be read and acted on. Nothing here prints.
"""

from __future__ import annotations

import re

from pathlib import Path

from . import LeafwrightError
from .arxiv import Http, arxiv_search, make_key
from .check import ERROR, run_checks, verify_quote
from .claims import Claim, Source, append_claim, load_claims
from .pages import QUOTE_THRESHOLD, describe_pages, is_supp, page_number, parse_page, search
from .project import Project, init_project
from .refs import RefStore
from .runs import LOG_FILE, current_runs, execute, list_runs, macro_name, write_results_tex


def init(root: Path, overleaf: str = "") -> dict:
    project, created = init_project(root, overleaf=overleaf)
    return {"root": str(project.root), "created": created}


# -- sources -------------------------------------------------------------------------


SEARCH_SOURCES = ("openalex", "arxiv", "semanticscholar")


def ref_search(query: str, limit: int = 8, source: str = "openalex", abstract_chars: int = 400) -> list[dict]:
    """Search for papers. Each row's `ref` is what to pass to ref_add.

    openalex (default): all fields and venues, with citation counts; arxiv: preprints,
    with abstracts; semanticscholar: needs LEAFWRIGHT_S2_API_KEY to avoid rate limits.
    """
    from .sources.errors import SourceError
    from .sources.http import HttpClient

    by_id = _search_by_id(query)
    if by_id is not None:
        return by_id
    try:
        if source == "openalex":
            from .sources import openalex

            return [{"ref": openalex.suggested_ref(s), "title": s["title"], "year": s["year"],
                     "venue": s.get("venue"), "authors": s["authors"][:5], "cited_by": s.get("cited_by"),
                     "arxiv_id": s.get("arxiv_id"), "doi": s.get("doi")}
                    for s in openalex.search(HttpClient(), query, limit=limit) if openalex.suggested_ref(s)]
        if source == "arxiv":
            return [{"ref": m.arxiv_id, "key": make_key(m), "title": m.title, "year": m.year,
                     "authors": m.authors[:5], "abstract": m.abstract[:abstract_chars]}
                    for m in arxiv_search(Http(), query, limit=limit)]
        if source == "semanticscholar":
            from .sources.discover import search_semantic_scholar

            return [{"ref": p.arxiv_id or p.doi or p.url, "title": p.title, "year": p.year, "venue": p.venue,
                     "authors": p.authors[:5], "cited_by": p.citation_count,
                     "abstract": (p.abstract or "")[:abstract_chars]}
                    for p in search_semantic_scholar(query, limit=limit, client=HttpClient())
                    if p.arxiv_id or p.doi or p.url]
    except SourceError as e:
        hint = ""
        if "429" in str(e):
            hint = (" (rate-limited: wait a minute and retry, or use --source openalex or arxiv" +
                    ("; set LEAFWRIGHT_S2_API_KEY for higher limits)" if source == "semanticscholar" else ")"))
        raise LeafwrightError(f"{source} search failed: {e}{hint}") from e
    raise LeafwrightError(f"unknown search source {source!r}; use one of {', '.join(SEARCH_SOURCES)}")


def _search_by_id(query: str) -> list[dict] | None:
    """An arXiv id or DOI (or a URL with one) is a lookup, not a word search: the word
    search finds nothing for "2405.19823". None if query is not an id."""
    from .arxiv import arxiv_metadata, parse_arxiv_id
    from .sources.identity import DOI_RE
    from .sources.lookup import find_source, ijcai_doi

    q = query.strip()
    arxiv_id = parse_arxiv_id(q)
    if arxiv_id:
        try:
            m = arxiv_metadata(Http(), arxiv_id)
        except LeafwrightError:
            return []
        row = {"ref": m.arxiv_id, "key": make_key(m), "title": m.title, "year": m.year, "authors": m.authors[:5]}
        if m.withdrawal:
            row["withdrawn"] = m.withdrawal
        return [row]
    doi = ijcai_doi(q) or (q.split("doi.org/", 1)[1] if "doi.org/" in q else q)
    if DOI_RE.match(doi):
        from .sources.http import HttpClient

        try:
            found = find_source(doi, HttpClient(), Http())
        except LeafwrightError:
            return []
        m = found.meta
        return [{"ref": doi, "title": m.get("title", ""), "year": m.get("year", ""), "venue": m.get("venue"),
                 "authors": (m.get("authors") or [])[:5], "doi": m.get("doi") or doi}]
    return None


def ref_add(project: Project, ref: str, key: str | None = None, pdf: str | None = None,
            title: str | None = None, authors: str | list[str] | None = None, year: str | int | None = None,
            venue: str | None = None) -> dict:
    """Add by arXiv id/URL, DOI, OpenReview or proceedings URL, or exact title. With pdf,
    a paper no index has can be added from its title/authors/year/venue."""
    if isinstance(authors, str):
        authors = [a.strip() for a in authors.split(";") if a.strip()]
    manual = {k: v for k, v in {"title": title, "authors": authors, "year": str(year) if year else None,
                                "venue": venue}.items() if v}
    return RefStore(project).add(ref, key=key, pdf=Path(pdf) if pdf else None, manual=manual).to_dict()


def ref_list(project: Project) -> list[dict]:
    from .code import CodeStore

    store = RefStore(project)
    code = CodeStore(project)
    rows = []
    for ref in store.refs():
        meta = store.meta(ref.key) or {}
        supp = store.supp_pdf_path(ref.key)
        rows.append({
            "key": ref.key, "url": ref.url, "title": meta.get("title", ""), "year": meta.get("year", ""),
            "venue": meta.get("venue"),
            "pdf": project.rel(store.pdf_path(ref.key)) if store.pdf_path(ref.key).exists() else None,
            "supplement": project.rel(supp) if supp.exists() else (meta.get("supplement") or {}).get("status"),
            "pages_txt": store.pages_path(ref.key).exists(),
            **({"withdrawn": meta["withdrawn"]} if meta.get("withdrawn") else {}),
            **({"bib_only": True} if store.is_bib_only(ref.key) else {}),
            **({"aliases": al} if (al := sorted(a for a, k in store.aliases().items() if k == ref.key)) else {}),
            **({"code": project.rel(code.path(ref.key))} if code.path(ref.key).is_dir() else {}),
        })
    return rows


def ref_import(project: Project, bib: list[str] | None = None, dry_run: bool = False, retry: bool = True,
               progress=None) -> dict:
    """Import the authors' .bib files (default: those the main paper uses) into refs/."""
    from .bibimport import import_bib
    from .latex import bib_files, paper_tree

    notes = []
    if bib:
        paths = [(project.root / b) if not Path(b).is_absolute() else Path(b) for b in bib]
        paths = [p if p.exists() else project.paper_dir / b for p, b in zip(paths, bib)]
    else:
        main = project.require_main()
        paths, missing = bib_files(paper_tree(main, project.paper_dir), main.parent)
        if missing:
            notes.append(f"not found, skipped: {', '.join(missing)}")
        if not paths:
            raise LeafwrightError(f"{project.rel(main)} uses no .bib file that exists; pass the file to import")
    store = RefStore(project)
    rows = import_bib(store, paths, dry_run=dry_run, retry=retry, progress=progress)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.status] = counts.get(r.status, 0) + 1
    return {"files": [project.rel(p) for p in paths], "dry_run": dry_run, "counts": counts,
            "notes": notes, "entries": [r.to_dict() for r in rows]}


def ref_remove(project: Project, ref: str, keep_files: bool = False) -> dict:
    from .code import CodeStore

    r = RefStore(project).remove(ref, keep_files=keep_files)
    if not keep_files and CodeStore(project).remove(r.key):
        r.notes.append("removed its code too")
    return r.to_dict()


def ref_sync(project: Project, force: bool = False, refresh: bool = False) -> list[dict]:
    from .code import CodeStore

    rows = [r.to_dict() for r in RefStore(project).sync(force=force, refresh=refresh)]
    return rows + [{**c, "key": f"{c['key']} (code)"} for c in CodeStore(project).sync()]


def ref_code(project: Project, key: str, repo: str | None = None, update: bool = False,
             candidates: bool = False, max_mb: float | None = None) -> dict:
    """Clone a source's own code into refs/code/<key>/, pinned to a commit in refs/code.txt.
    The repo is found from the paper's links and Hugging Face Papers unless given.
    candidates: only list the repos the paper links to, with why each scored as it did."""
    from .code import CodeStore

    store = CodeStore(project)
    if candidates:
        if RefStore(project).find(key) is None:
            raise LeafwrightError(f"`{key}` is not in refs/refs.txt")
        return {"key": key, "candidates": [c.to_dict() for c in store.candidates(key)]}
    return store.fetch(key, repo=repo, update=update, max_mb=max_mb)


def ref_find(project: Project, text: str, key: str | None = None, limit: int = 20,
             code: bool = False) -> list[dict]:
    """Where text is in the sources: key and page for each hit; with code, key, file and
    line in the sources' cloned code (`ref code`)."""
    store = RefStore(project)
    if key and store.find(key) is None:
        raise LeafwrightError(f"`{key}` is not in refs/refs.txt")
    if code:
        from .code import CodeStore, search_code

        cs = CodeStore(project)
        if key and cs.get(key) is None:
            raise LeafwrightError(f"{key} has no code yet; fetch it with `ref code {key}`")
        if not cs.rows():
            raise LeafwrightError("no source has code yet; fetch it with `ref code <key>`")
        return search_code(cs, text, key=key, limit=limit)
    keys = [key] if key else [r.key for r in store.refs()]
    rows: list[dict] = []
    for k in keys:
        if not store.pages_path(k).exists():
            continue
        for page, snippet in search(text, store.pages(k)):
            rows.append({"key": k, "page": page, "snippet": snippet})
            if len(rows) >= limit:
                return rows
    return rows


def _page(page) -> int | str:
    try:
        return parse_page(page)
    except ValueError as e:
        raise LeafwrightError(str(e)) from None


def ref_page(project: Project, key: str, page) -> dict:
    """One page's text; page is 7 for the paper or "S3" for its supplement."""
    store = RefStore(project)
    page = _page(page)
    pages = store.pages(key)
    if page not in pages:
        raise LeafwrightError(f"{key} has {describe_pages(pages)}, not page {page}")
    return {"key": key, "page": page, "pages": describe_pages(pages),
            "pdf": project.rel(store.pdf_for(key, page)), "pdf_page": page_number(page), "text": pages[page]}


def ref_page_image(project: Project, key: str, page: int, region: str | None = None) -> str:
    """Render one page, or a region of it zoomed in, to .build/pages/; return its path."""
    from .build import build_dir
    from .fsutil import atomic_write
    from .pages import parse_region, render_page

    data = ref_page(project, key, page)
    page = data["page"]
    if region:
        try:
            parse_region(region)
        except ValueError as e:
            raise LeafwrightError(str(e)) from None
    png = render_page(project.root / data["pdf"], data["pdf_page"], region=region)
    if png is None:
        raise LeafwrightError("can't render pages here: install PyMuPDF (pip install pymupdf) or poppler's "
                              f"pdftoppm, or open {data['pdf']} at page {page} yourself")
    suffix = "-" + re.sub(r"[^a-z0-9]+", "_", region.lower()).strip("_") if region else ""
    out = build_dir(project) / "pages" / f"{key}-p{page}{suffix}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out, png)
    return project.rel(out)


# -- claims ----------------------------------------------------------------------------


def claim_add(project: Project, id: str, text: str = "", key: str | None = None,
              page: int | None = None, quote: str | None = None, run: str | None = None,
              metric: str | None = None, force: bool = False, file: str | None = None,
              line: int | None = None) -> dict:
    """A source claim (key, page, quote), a claim about a source's code (key, file, line,
    quote) or a result claim (run, metric), verified first."""
    is_source = any(v is not None for v in (key, page, quote, file, line))
    is_result = any(v is not None for v in (run, metric))
    if is_source == is_result:
        raise LeafwrightError("give either key, page and quote (a claim about a source) "
                              "or run and metric (a claim about our results)")
    if any(c.id == id for c in load_claims(project.claims_path)):
        raise LeafwrightError(f"claim `{id}` already exists in {project.rel(project.claims_path)}")
    out: dict = {"id": id}

    if is_source and (file is not None or line is not None):
        from .code import CodeStore, permalink, verify_code_quote

        if key is None or not file or line is None or not quote or page is not None:
            raise LeafwrightError("a claim about code needs key, file, line and quote (and no page)")
        try:
            line = int(line)
        except (TypeError, ValueError):
            raise LeafwrightError(f"line must be a number, not {line!r}") from None
        if RefStore(project).find(key) is None:
            raise LeafwrightError(f"`{key}` is not in refs/refs.txt; add it first (ref add)")
        cs = CodeStore(project)
        v = verify_code_quote(cs, key, file, line, quote)
        if not v.ok and not force:
            raise LeafwrightError(v.explain(key, file, line) +
                                  ("" if v.problem or v.found_line else
                                   f". Copy the line from the file (ref find \"<words>\" --code --key {key})"))
        row = cs.get(key)
        claim = Claim(id=id, text=text, source=Source(key, None, quote, file=file, line=line))
        out.update(key=key, file=file, line=line, forced=not v.ok,
                   commit=row.commit if row else None,
                   permalink=permalink(row.url, row.commit, file, line) if row else None,
                   latex=f"\\cite{{{key}}} % claim: {id}")
    elif is_source:
        if key is None or page is None or not quote:
            raise LeafwrightError("a source claim needs key, page and quote")
        page = _page(page)
        store = RefStore(project)
        if store.find(key) is None:
            raise LeafwrightError(f"`{key}` is not in refs/refs.txt; add it first (ref add)")
        v = verify_quote(store, key, page, quote)
        if not v.ok and not force:
            hint = "" if (v.problem or v.numbers_differ or v.best_score >= QUOTE_THRESHOLD) else \
                f". Copy the quote from the page text (ref page {key} <n>)"
            raise LeafwrightError(v.explain(key, page) + hint)
        claim = Claim(id=id, text=text, source=Source(key, page, quote))
        cite_page = f"Supp.~p.~{page_number(page)}" if is_supp(page) else f"p.~{page}"
        out.update(key=key, page=page, match=round(v.score, 3), forced=not v.ok,
                   latex=f"\\cite[{cite_page}]{{{key}}} % claim: {id}")
    else:
        if not run or not metric:
            raise LeafwrightError("a result claim needs run and metric")
        current = current_runs(project)
        if run not in current:
            raise LeafwrightError(f"no successful run named `{run}` (runs: {', '.join(sorted(current)) or 'none yet'})")
        if metric not in current[run].metrics:
            raise LeafwrightError(f"run `{run}` has no metric `{metric}` "
                                  f"(it has: {', '.join(sorted(current[run].metrics))})")
        claim = Claim(id=id, text=text, result={"run": run, "metric": metric})
        out.update(run=run, metric=metric, value=current[run].display(metric),
                   latex=f"\\{macro_name(project)}{{{run}}}{{{metric}}} % claim: {id}")
    append_claim(project.claims_path, claim)
    return out


def claim_list(project: Project) -> list[dict]:
    rows = []
    for c in load_claims(project.claims_path):
        row: dict = {"id": c.id, "text": c.text}
        if c.source and c.source.is_code:
            row.update(key=c.source.key, file=c.source.file, line=c.source.line, quote=c.source.quote)
        elif c.source:
            row.update(key=c.source.key, page=c.source.page, quote=c.source.quote)
        if c.result:
            row.update(result=c.result)
        rows.append(row)
    return rows


# -- results ---------------------------------------------------------------------------


def run(project: Project, command: list[str], name: str | None = None, echo: bool = False,
        timeout: float | None = None, log_lines: int = 40) -> dict:
    r = execute(project, command, name=name, echo=echo, timeout=timeout)
    path = write_results_tex(project)
    macro = macro_name(project)
    log = (r.dir / LOG_FILE).read_text(encoding="utf-8", errors="replace").splitlines()
    out = {
        "id": r.id, "name": r.name, "exit_code": r.exit_code, "timed_out": r.exit_code == -9 and bool(timeout),
        "metrics": {m: r.display(m) for m in sorted(r.metrics)},
        "latex": {m: f"\\{macro}{{{r.name}}}{{{m}}}" for m in sorted(r.metrics)},
        "log_tail": "\n".join(log[-log_lines:]), "log": project.rel(r.dir / LOG_FILE),
        "results_tex": project.rel(path),
    }
    if r.exit_code == 0 and not r.metrics:
        out["note"] = ("no metrics were logged, so the paper can't cite this run; "
                       "call leafwright.log_metric(name, value) in the script")
    return out


def results(project: Project, all_runs: bool = False) -> list[dict]:
    write_results_tex(project)
    current = current_runs(project)
    if all_runs:
        return [{"id": r.id, "name": r.name, "exit_code": r.exit_code, "metrics": len(r.metrics),
                 "current": getattr(current.get(r.name), "id", None) == r.id} for r in list_runs(project)]
    return [{"name": n, "run": r.id, "metrics": {m: r.display(m) for m in sorted(r.metrics)}}
            for n, r in sorted(current.items())]


# -- paper ------------------------------------------------------------------------------


def build(project: Project) -> dict:
    from .build import build as _build

    r = _build(project)
    return {"ok": r.ok, "pdf": project.rel(r.pdf) if r.pdf else None, "pages": r.pages,
            "main_pages": r.main_pages, "page_limit": r.page_limit, "over_limit": r.over_limit,
            "warnings": r.warnings, **({} if r.ok else {"log_tail": r.log_tail})}


# -- sync (Overleaf) -------------------------------------------------------------------


def sync_status(project: Project) -> dict:
    from . import sync

    return sync.status(project)


def sync_setup(project: Project, overleaf_project: str = "") -> dict:
    from . import sync

    return sync.setup(project, overleaf_project)


def sync_login(project: Project) -> dict:
    from . import sync

    return sync.login(project)


def sync_start(project: Project) -> dict:
    from . import sync

    return sync.start(project)


def sync_stop(project: Project) -> dict:
    from . import sync

    return sync.stop(project)


def review_comments(project: Project, include_resolved: bool = False) -> list[dict]:
    from . import sync

    return sync.comments(project, include_resolved=include_resolved)


def check(project: Project, all: bool = False) -> dict:
    """all: also report findings recorded in notes/baseline.yaml (already in the paper
    when it was adopted)."""
    from . import baseline

    findings = run_checks(project)
    hidden = 0
    if not all:
        findings, hidden = baseline.apply(project, findings)
    errors = sum(f.level == ERROR for f in findings)
    return {"ok": errors == 0, "errors": errors, "warnings": len(findings) - errors,
            "baselined": hidden, "findings": [f.to_dict() for f in findings]}


def check_baseline(project: Project) -> dict:
    """Record the paper's current findings as already there (people only: not an MCP tool)."""
    from . import baseline

    n = baseline.write(project, run_checks(project))
    return {"recorded": n, "file": project.rel(baseline.path(project))}
