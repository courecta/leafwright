"""`leafwright mcp`: the same operations as the CLI, served to agents over MCP (stdio).

Register with Claude Code (or let `leafwright init` write .mcp.json):

    claude mcp add leafwright -- leafwright mcp

Differences from the CLI, on purpose:
- claim_add has no `force`: an agent cannot record a quote leafwright couldn't verify.
- ref_page also returns the page as an image when PyMuPDF or pdftoppm is available,
  because figures and tables only survive as pictures.
"""

from __future__ import annotations

import functools
import json
import os
from pathlib import Path

from . import LeafwrightError, __version__, api
from .pages import parse_region, render_page
from .project import find_project

INSTRUCTIONS = """\
leafwright keeps a research paper tied to its evidence. Work in a leafwright project
(leafwright.toml at its root; call `init` if there is none).

Rules:
- Cite only sources in the project: find them with ref_search, add them with ref_add
  (arXiv id, DOI, OpenReview/proceedings URL, or exact title). Supplement pages are S1,
  S2, ...; cite them as \\cite[Supp.~p.~3]{key}.
- Never state a fact about a paper from memory. Find it with ref_find, read the page with
  ref_page (look at the image for figures and tables; pass region, e.g. "top-right", to
  zoom in when small digits or labels are hard to read), then record it with claim_add,
  copying the quote exactly from that page, enough to contain every number you will
  state. Write the sentence with \\cite[p.~N]{key} and end its line with
  `% claim: <id>` (several: `% claim: a, b`). check rejects a claimed sentence whose
  numbers aren't in its quotes, and a cited sentence with numbers but no claim.
- Run every experiment through `run`, logging numbers with leafwright.log_metric in the
  script. In the paper write numbers only as \\result{<run>}{<metric>}; never type them.
- Never edit generated files: paper/agent.bib, paper/results.tex, results/*/run.json.
- You are done only when `check` reports no errors. Read each finding's `fix`.
- If paper/ syncs with Overleaf, review_comments lists co-authors' comments (file, line,
  thread): address each in the files and say what you changed; people resolve threads.
"""


def _wrap(fn):
    """Turn LeafwrightError into a ToolError, whose message the model gets to read."""
    from mcp.server.mcpserver.exceptions import ToolError

    @functools.wraps(fn)
    def inner(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except LeafwrightError as e:
            raise ToolError(str(e)) from e

    return inner


def create_server(root: str | Path | None = None):
    """An MCPServer bound to the project at (or above) root, default the cwd."""
    from mcp.server.mcpserver import Image, MCPServer
    from mcp_types import ToolAnnotations

    base = Path(root or os.environ.get("LEAFWRIGHT_PROJECT") or os.getcwd()).expanduser().resolve()
    server = MCPServer("leafwright", instructions=INSTRUCTIONS, version=__version__)
    read_only = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    def project():
        # Looked up on every call, so `init` mid-session and config edits take effect.
        return find_project(base)

    def tool(annotations=None, structured=None):
        def register(fn):
            server.tool(annotations=annotations, structured_output=structured)(_wrap(fn))
            return fn
        return register

    @tool()
    def init(overleaf_project_id: str = "") -> dict:
        """Create the leafwright project layout in the server's folder (safe to repeat)."""
        return api.init(base, overleaf=overleaf_project_id)

    @tool(ToolAnnotations(read_only_hint=True, open_world_hint=True))
    def ref_search(query: str, limit: int = 8, source: str = "openalex") -> list[dict]:
        """Search for papers. source: openalex (default; every venue, with citation counts),
        arxiv (preprints, with abstracts; arXiv syntax like ti: au: works), or
        semanticscholar (needs an API key). Each result's `ref` is what to pass to ref_add."""
        return api.ref_search(query, limit=limit, source=source)

    @tool()
    def ref_add(ref: str, key: str = "", pdf: str = "", title: str = "", authors: str = "",
                year: str = "", venue: str = "") -> dict:
        """Add a source: an arXiv id or URL, a DOI, an OpenReview or proceedings URL
        (NeurIPS, ICML/PMLR, ACL, CVF, JMLR, IJCAI), or an exact title. Downloads the PDF and,
        when published, the supplementary material (pages S1, S2, ...); indexes the pages;
        updates agent.bib with the published venue. Idempotent. Cite it as \\cite{key}.
        pdf: a local PDF of a paper you have but can't download. If no index knows the
        paper, also give title (and authors separated by ';', year, venue)."""
        return api.ref_add(project(), ref, key=key or None, pdf=pdf or None, title=title or None,
                           authors=authors or None, year=year or None, venue=venue or None)

    @tool(ToolAnnotations(destructive_hint=False, open_world_hint=True))
    def ref_code(key: str, repo: str = "", candidates: bool = False, update: bool = False) -> dict:
        """Clone a source's own code (read-only, never run) into refs/code/<key>/, pinned to a
        commit recorded in refs/code.txt. The repo is found from the paper's links and
        Hugging Face Papers; if that is ambiguous you get the candidates: pass one as repo.
        candidates: just list them. update: move the pin to the latest commit."""
        return api.ref_code(project(), key, repo=repo or None, update=update, candidates=candidates)

    @tool(ToolAnnotations(destructive_hint=False, open_world_hint=True))
    def ref_import(bib: list[str] | None = None, dry_run: bool = False) -> dict:
        """Import the authors' own .bib (default: the files the main paper uses) into refs/,
        keeping their keys. Each entry is looked up and fetched like ref_add; one that
        can't be fetched is kept bib_only: citable, but claims about it need its PDF.
        Takes a while for a long bibliography. dry_run: look up only, change nothing."""
        return api.ref_import(project(), bib or None, dry_run=dry_run)

    @tool(read_only)
    def ref_list() -> list[dict]:
        """List the project's sources with their keys and titles."""
        return api.ref_list(project())

    @tool(ToolAnnotations(destructive_hint=True, open_world_hint=False))
    def ref_remove(ref: str, keep_files: bool = False) -> dict:
        """Remove a source by key or arXiv id."""
        return api.ref_remove(project(), ref, keep_files=keep_files)

    @tool()
    def ref_sync(force: bool = False, refresh: bool = False) -> list[dict]:
        """Fetch any missing PDFs, supplements or page text and regenerate agent.bib.
        refresh: look every paper up again (venue, supplement) without re-downloading it."""
        return api.ref_sync(project(), force=force, refresh=refresh)

    @tool(read_only)
    def ref_find(text: str, key: str = "", limit: int = 20, code: bool = False) -> list[dict]:
        """Find exact words in the sources' page text (case and spacing don't matter).
        Returns key, page and a snippet for each hit. Use it before ref_page.
        code: search the sources' cloned code (ref_code) instead; returns key, file, line,
        the line's text and a permalink."""
        return api.ref_find(project(), text, key=key or None, limit=limit, code=code)

    @tool(read_only, structured=False)
    def ref_page(key: str, page: int | str, image: bool = True, region: str = "") -> list:
        """One page of a source: its text (copy quotes from here) and, when available, an
        image of the page (read figures, tables and equations from the image).
        page is a PDF page counting from 1, or "S3" for page 3 of the supplementary
        material, as ref_find reports them.
        region zooms in: only that part of the page, as an image at 2-4x the resolution,
        for dense tables, small figure labels and subscripts. A name (top, bottom, middle,
        left, right, top-left, top-right, bottom-left, bottom-right) or "x0,y0,x1,y1" as
        fractions of the page, 0,0 the top left. With a region the page text is left out
        (you have it from the first call)."""
        proj = project()
        data = api.ref_page(proj, key, page)
        if region:
            try:
                parse_region(region)
            except ValueError as e:
                raise LeafwrightError(str(e)) from None
            png = render_page(proj.root / data["pdf"], data["pdf_page"], region=region)
            if not png:
                raise LeafwrightError(f"can't render pages here: install PyMuPDF; or open {data['pdf']} at page {page}")
            meta = {k: data[k] for k in ("key", "page", "pdf", "pdf_page")}
            return [json.dumps({**meta, "region": region}), Image(data=png, format="png")]
        out: list = [json.dumps(data, ensure_ascii=False)]
        if image:
            png = render_page(proj.root / data["pdf"], data["pdf_page"])
            if png:
                out.append(Image(data=png, format="png"))
            else:
                out.append(f"(no page image: install PyMuPDF; or open {data['pdf']} at page {page})")
        return out

    @tool()
    def claim_add(id: str, text: str = "", key: str = "", page: int | str = 0, quote: str = "",
                  run: str = "", metric: str = "", file: str = "", line: int = 0) -> dict:
        """Record a claim and its evidence, verified on the spot.

        About a paper: key, page (7, or "S3" for the supplement) and quote (copied
        exactly from ref_page; numbers must match). About a paper's code (ref_code): key,
        file, line and quote (copied from that line). About our results: run and metric.
        Returns the LaTeX to write; end the sentence's line with `% claim: <id>`."""
        return api.claim_add(project(), id, text=text, key=key or None, page=page or None,
                             quote=quote or None, run=run or None, metric=metric or None,
                             file=file or None, line=line or None)

    @tool(read_only)
    def claim_list() -> list[dict]:
        """List recorded claims and their evidence."""
        return api.claim_list(project())

    @tool()
    def run(command: list[str], name: str = "", timeout_s: float = 600) -> dict:
        """Run an experiment from the project root, e.g. ["python", "code/train.py"].
        The script logs numbers with leafwright.log_metric(name, value). Returns metrics
        and the \\result macros to cite them. Killed after timeout_s; start longer runs
        from a shell with `leafwright run --name NAME -- <command>`."""
        return api.run(project(), command, name=name or None, timeout=timeout_s or None)

    @tool(read_only)
    def results(all_runs: bool = False) -> list[dict]:
        """Current results by run name (what \\result prints), or every run with all_runs."""
        return api.results(project(), all_runs=all_runs)

    @tool()
    def build() -> dict:
        """Compile the paper (latexmk or tectonic) and count main-text pages against the limit."""
        return api.build(project())

    @tool(read_only)
    def sync_status() -> dict:
        """Is paper/ synced with Overleaf: daemon running or not, connection (anything but
        "connected" means edits aren't crossing: tell the user, and for "signed_out" ask
        them to run `leafwright sync login` in a terminal), per-file sync state,
        conflicts (Overleaf's version saved as <file>.remote: merge it, then delete it)."""
        return api.sync_status(project())

    @tool(ToolAnnotations(read_only_hint=True, open_world_hint=True))
    def review_comments(include_resolved: bool = False) -> list[dict]:
        """Co-authors' review comments from Overleaf, each with file, line, the commented
        text, that line as it reads locally, and the thread's messages. Address each one in
        the files (edits reach Overleaf through the sync); leave resolving to the people."""
        return api.review_comments(project(), include_resolved=include_resolved)

    @tool(read_only)
    def check(all: bool = False) -> dict:
        """Check the paper against its evidence: citations, quotes, results, page budget.
        ok is true when there are no errors; each finding says where and how to fix it.
        Findings already in the paper when it was adopted (notes/baseline.yaml) are only
        counted, as baselined; all: list them too. Only people change the baseline."""
        return api.check(project(), all=all)

    return server


def serve(root: str | Path | None = None) -> None:
    try:
        create_server(root)
    except ImportError as e:  # pragma: no cover
        raise LeafwrightError(f"the MCP server needs the `mcp` package: pip install 'mcp>=2' ({e})") from e
    create_server(root).run("stdio")
