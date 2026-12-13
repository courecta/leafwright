"""refs/: the project's sources. refs.txt is the source of truth; PDFs, page text,
metadata and paper/agent.bib are all derived from it."""

from __future__ import annotations

import csv
import io
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from . import LeafwrightError
from .arxiv import Http, parse_arxiv_id, strip_version
from .bib import bibtex, make_key, safe_key
from .fsutil import atomic_write
from .pages import Page, is_supp, read_pages, write_pages
from .project import BIB_HEADER, Project
from .sources import supplements
from .sources.errors import SourceError
from .sources.http import HttpClient
from .sources.lookup import Found, find_source
from .sources.openalex import normalize_title

log = logging.getLogger("leafwright")

REFS_TXT = "refs.txt"
# Other names for sources, `alias,key`: the authors' own bib keys (`em:86`) for papers
# stored under a file-safe or existing key. A \cite of an alias counts as the source.
ALIASES_TXT = "aliases.txt"
_ALIAS_RE = __import__("re").compile(r"^[^\s,{}%#\\]+$")


def load_aliases(refs_dir: Path) -> dict[str, str]:
    path = refs_dir / ALIASES_TXT
    if not path.exists():
        return {}
    out = {}
    with path.open("r", encoding="utf-8", newline="") as f:
        for n, row in enumerate(csv.reader(f), start=1):
            if not row or all(not c.strip() for c in row) or row[0].lstrip().startswith("#"):
                continue
            if len(row) != 2 or not all(c.strip() for c in row):
                raise LeafwrightError(f"{path}:{n}: expected `alias,key`")
            out[row[0].strip()] = row[1].strip()
    return out


@dataclass(frozen=True)
class Ref:
    key: str
    url: str

    @property
    def arxiv_id(self) -> str | None:
        return parse_arxiv_id(self.url)


@dataclass
class Result:
    """What one add/sync step did, for CLI output and MCP responses."""

    key: str
    url: str
    status: str = ""
    pdf: str | None = None
    pages: int | None = None
    supp_pages: int | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], "")}


def _fingerprint(ref: str) -> str | None:
    """A stable identity for a DOI or paper URL, so two spellings match."""
    from .sources.identity import build_identity

    ref = ref.strip()
    if not ref or not (ref.startswith(("http://", "https://", "10."))):
        return None
    try:
        return build_identity(ref).fingerprint
    except Exception:
        return None


def load_refs(path: Path) -> list[Ref]:
    """Every source in refs.txt, in file order (missing file = none)."""
    if not path.exists():
        return []
    refs: list[Ref] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        for n, row in enumerate(csv.reader(f), start=1):
            if not row or all(not c.strip() for c in row) or row[0].lstrip().startswith("#"):
                continue
            if len(row) != 2:
                raise LeafwrightError(f"{path}:{n}: expected `key,url`, got {len(row)} fields")
            key, url = (c.strip() for c in row)
            if not key or not url:
                raise LeafwrightError(f"{path}:{n}: key and url must not be empty")
            if safe_key(key) != key:
                raise LeafwrightError(f"{path}:{n}: key must be a valid filename: {key!r}")
            refs.append(Ref(key=key, url=url))
    return refs


def _append_row(path: Path, ref: Ref) -> None:
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerow([ref.key, ref.url])
    atomic_write(path, existing + buf.getvalue())


def _remove_row(path: Path, key: str) -> bool:
    """Drop the row(s) for key, keeping comments and blank lines."""
    if not path.exists():
        return False
    kept, removed = [], False
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        s = line.strip()
        if s and not s.startswith("#") and next(csv.reader([s]))[0].strip() == key:
            removed = True
            continue
        kept.append(line)
    if removed:
        atomic_write(path, "".join(kept))
    return removed


class RefStore:
    def __init__(self, project: Project, http: Http | None = None) -> None:
        self.project = project
        self.dir = project.refs_dir
        self._http = http
        self._client: HttpClient | None = None

    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http()
        return self._http

    # -- paths --------------------------------------------------------------

    @property
    def list_path(self) -> Path:
        return self.dir / REFS_TXT

    def aliases(self) -> dict[str, str]:
        return load_aliases(self.dir)

    def canonical(self, key: str) -> str:
        """The key a source is stored under, for an alias; else key itself."""
        return self.aliases().get(key, key)

    def add_alias(self, alias: str, key: str) -> None:
        if not _ALIAS_RE.match(alias):
            raise LeafwrightError(f"{alias!r} can't be a cite key")
        current = self.aliases()
        if current.get(alias) == key:
            return
        if alias in current or alias in {r.key for r in self.refs()}:
            raise LeafwrightError(f"`{alias}` already names another source")
        _append_row(self.dir / ALIASES_TXT, Ref(key=alias, url=key))

    def pdf_path(self, key: str) -> Path:
        return self.dir / f"{self.canonical(key)}.pdf"

    def pages_path(self, key: str) -> Path:
        return self.dir / f"{self.canonical(key)}.pages.txt"

    def meta_path(self, key: str) -> Path:
        return self.dir / f"{self.canonical(key)}.meta.json"

    def supp_pdf_path(self, key: str) -> Path:
        return self.dir / f"{self.canonical(key)}.supp.pdf"

    def supp_pages_path(self, key: str) -> Path:
        return self.dir / f"{self.canonical(key)}.supp.pages.txt"

    def is_bib_only(self, key: str) -> bool:
        """Imported from the authors' .bib with no PDF yet: citable, but no claims."""
        return (self.meta(key) or {}).get("source") == "bib" and not self.pdf_path(key).exists()

    def pdf_for(self, key: str, page: Page) -> Path:
        """The PDF a page label lives in: 7 -> <key>.pdf, "S3" -> <key>.supp.pdf."""
        return self.supp_pdf_path(key) if is_supp(page) else self.pdf_path(key)

    # -- reading ------------------------------------------------------------

    def refs(self) -> list[Ref]:
        return load_refs(self.list_path)

    def keys(self) -> set[str]:
        """Every key a \\cite may use: stored keys and their aliases."""
        return {r.key for r in self.refs()} | set(self.aliases())

    def find(self, ref: str) -> Ref | None:
        """Match by key; by arXiv id ignoring version; by DOI or URL; or by exact title."""
        ref = ref.strip()
        ref = self.aliases().get(ref, ref)
        wanted = parse_arxiv_id(ref)
        fingerprint = _fingerprint(ref)
        title = normalize_title(ref)
        for r in self.refs():
            if r.key == ref:
                return r
            if wanted and r.arxiv_id and strip_version(r.arxiv_id) == strip_version(wanted):
                return r
            if fingerprint and fingerprint == _fingerprint(r.url):
                return r
            meta = self.meta(r.key) or {}
            if wanted and meta.get("arxiv_id") and strip_version(meta["arxiv_id"]) == strip_version(wanted):
                return r
            doi = (meta.get("doi") or "").lower()
            if doi and doi in ref.lower():
                return r
            if len(title) > 15 and normalize_title(meta.get("title") or "") == title:
                return r
        return None

    def meta(self, key: str) -> dict | None:
        path = self.meta_path(key)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise LeafwrightError(f"{path}: invalid JSON: {e}") from e

    def pages(self, key: str) -> dict:
        """Page label -> text: 1, 2, ... for the paper, "S1", "S2", ... for its supplement."""
        path = self.pages_path(key)
        if not path.exists():
            raise LeafwrightError(
                f"no page text for {key}; run `leafwright ref sync` to rebuild it"
            )
        pages: dict = dict(read_pages(path))
        supp = self.supp_pages_path(key)
        if supp.exists():
            pages.update({f"S{n}": text for n, text in read_pages(supp).items()})
        return pages

    # -- writing ------------------------------------------------------------

    @property
    def client(self) -> HttpClient:
        if self._client is None:
            self._client = HttpClient()
        return self._client

    def lookup(self, ref: str) -> Found:
        return find_source(ref, self.client, self.http)

    def add(self, ref: str, key: str | None = None, pdf: Path | None = None,
            manual: dict | None = None) -> Result:
        """Add a source: arXiv id or URL, DOI, OpenReview or proceedings URL, or an exact
        title. Idempotent. With pdf, use that local file (a paywalled paper you have); if
        no index knows the paper, manual (title, authors, year, venue) describes it."""
        manual = manual or {}
        existing = self.find(key or ref) or (self.find(ref) if key else None)
        if existing:
            if pdf:
                self._use_local_pdf(existing.key, pdf)
            result = self._materialize(existing)
            result.status = "exists" if result.status == "ok" else result.status
            return result

        try:
            found = self.lookup(ref)
        except LeafwrightError as e:
            if not pdf:
                raise
            found = self._local_source(ref, manual, e)
        return self.add_found(ref, found, key=key, pdf=pdf, manual=manual)

    def add_found(self, ref: str, found: Found, key: str | None = None, pdf: Path | None = None,
                  manual: dict | None = None) -> Result:
        """Add a source already looked up (add() and `ref import` share this)."""
        if manual:
            found.meta.update(manual)
        meta = found.meta
        # The same paper under another name (a title, the DOI of an arXiv paper...)?
        again = self.find(found.url) or (self.find(meta["arxiv_id"]) if meta.get("arxiv_id") else None)
        if again:
            result = self._materialize(again)
            result.status = "exists"
            result.notes.append(f"{ref} is {again.key}, already in refs.txt")
            return result
        key = self._unique_key(safe_key(key) if key else make_key(meta.get("title", ""), meta.get("authors", []),
                                                                     meta.get("year")))
        new = Ref(key=key, url=found.url or f"local:{key}")
        if pdf:
            self._use_local_pdf(key, pdf)
        # Download before recording, so refs.txt never lists a paper we failed to get.
        try:
            result = self._materialize(new, found=found)
        except LeafwrightError:
            for p in self._files(key):
                p.unlink(missing_ok=True)
            raise
        _append_row(self.list_path, new)
        self.write_bib()
        result.status = "added"
        result.notes = found.notes + result.notes
        return result

    @staticmethod
    def _local_source(ref: str, manual: dict, why: LeafwrightError) -> Found:
        """A paper no index has (a workshop paper, a thesis), described by the user."""
        from .sources.lookup import _URLISH_RE

        urlish = bool(_URLISH_RE.search(ref.strip()))
        title = manual.get("title") or ("" if urlish else ref.strip())
        if not title:
            raise LeafwrightError(f"{why}. To add it from your PDF anyway, also give its --title "
                                  "(and --authors 'A; B', --year, --venue)") from why
        meta = {"source": "local", "title": title, **({"url": ref.strip()} if urlish else {})}
        return Found(url=ref.strip() if urlish else "", meta=meta, pdf_urls=[],
                     notes=[f"no index has this paper ({why}); added from your PDF and the details you gave"])

    def _use_local_pdf(self, key: str, pdf: Path) -> None:
        data = Path(pdf).expanduser().read_bytes()
        if not data.startswith(b"%PDF"):
            raise LeafwrightError(f"{pdf} is not a PDF")
        atomic_write(self.pdf_path(key), data)

    def _unique_key(self, key: str) -> str:
        taken = self.keys()
        if key not in taken:
            return key
        for suffix in "bcdefghijklmnopqrstuvwxyz":
            if key + suffix not in taken:
                return key + suffix
        raise LeafwrightError(f"too many sources share the key {key}")

    def _download_pdf(self, urls: list[str], out: Path) -> str:
        """Try each URL; return the one that gave a PDF."""
        errors = []
        for url in urls:
            log.info("downloading %s", url)
            tmp = out.with_suffix(".download")
            try:
                self.client.download(url, tmp, expect_pdf=True, retries=1)
                tmp.replace(out)
                return url
            except SourceError as e:
                tmp.unlink(missing_ok=True)
                errors.append(f"{url}: {e}")
        tried = "; ".join(errors) or "no open-access PDF link was found"
        raise LeafwrightError(f"couldn't download a PDF ({tried}). If you have the paper, add it with "
                              f"`ref add <ref> --pdf <file>`")

    def _materialize(self, ref: Ref, found: Found | None = None, force: bool = False,
                     refresh: bool = False) -> Result:
        """Make sure the PDF, metadata, page text and supplement exist for ref.

        force: download everything again. refresh: look the paper up again (venue,
        supplement) but keep the PDF, so page numbers don't move.
        """
        result = Result(key=ref.key, url=ref.url, status="ok")
        pdf = self.pdf_path(ref.key)
        old = self.meta(ref.key) or {}

        if old.get("source") == "bib" and found is None and not pdf.exists():
            # From the authors' .bib, no PDF yet: nothing to fetch until one is given.
            result.status = "bib-only"
            return result
        local = old.get("source") in ("local", "bib") or (found is not None and found.meta.get("source") == "local")
        if local and found is None:
            # Nothing to look up: the PDF came from the user.
            if not pdf.exists():
                raise LeafwrightError(f"{ref.key} was added from a local PDF that is gone; put it back at "
                                      f"{self.project.rel(pdf)} or add it again with `ref add {ref.key} --pdf <file>`")
        elif found is None and (force or refresh or not old or not pdf.exists()):
            found = self.lookup(ref.url)
        if found is not None:
            meta = {**found.meta}
            for keep in ("pdf_url", "supplement"):  # facts about our files, not the paper
                if keep in old and not force:
                    meta.setdefault(keep, old[keep])
            if force:
                meta.pop("supplement", None)
            if meta != old:
                result.status = "updated"
        else:
            meta = old

        if (force and not local) or not pdf.exists():
            meta["pdf_url"] = self._download_pdf(found.pdf_urls if found else [], pdf)
            result.status = "updated"
        result.pdf = self.project.rel(pdf)
        result.pages = self._index(pdf, self.pages_path(ref.key), force, result)

        # The supplement: looked for once per lookup; a missing one isn't an error.
        supp_pdf = self.supp_pdf_path(ref.key)
        record = meta.get("supplement")
        if found is not None and (force or record is None or record.get("status") == "failed"
                                  or (record.get("status") == "ok" and not supp_pdf.exists())):
            record = supplements.fetch(self.client, found.supp_candidates, supp_pdf) if found.supp_candidates \
                else {"status": "none"}
            meta["supplement"] = record
            if record["status"] == "ok":
                result.status = "updated"
            elif record["status"] in ("failed", "not-pdf"):
                result.notes.append(f"supplement {record['status']}: {record.get('url') or ', '.join(record.get('tried', []))}")
        if supp_pdf.exists():
            result.supp_pages = self._index(supp_pdf, self.supp_pages_path(ref.key), force, result)

        if meta != old:
            atomic_write(self.meta_path(ref.key), json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
        return result

    def _index(self, pdf: Path, out: Path, force: bool, result: Result) -> int | None:
        if force or not out.exists() or out.stat().st_mtime < pdf.stat().st_mtime:
            try:
                return write_pages(pdf, out)
            except Exception as e:  # a bad text layer must not lose the download
                result.notes.append(f"page text failed for {pdf.name}: {e}")
                return None
        return len(read_pages(out))

    def sync(self, force: bool = False, refresh: bool = False) -> list[Result]:
        results = []
        for ref in self.refs():
            try:
                results.append(self._materialize(ref, force=force, refresh=refresh))
            except LeafwrightError as e:
                results.append(Result(key=ref.key, url=ref.url, status="error", notes=[str(e)]))
        self.write_bib()
        return results

    def _files(self, key: str) -> list[Path]:
        return [self.pdf_path(key), self.pages_path(key), self.meta_path(key),
                self.supp_pdf_path(key), self.supp_pages_path(key)]

    def remove(self, ref: str, keep_files: bool = False) -> Result:
        found = self.find(ref)
        if not found:
            raise LeafwrightError(f"no source matches {ref!r}")
        _remove_row(self.list_path, found.key)
        for alias, key in self.aliases().items():
            if key == found.key:
                _remove_row(self.dir / ALIASES_TXT, alias)
        if not keep_files:
            for p in self._files(found.key):
                p.unlink(missing_ok=True)
        self.write_bib()
        return Result(key=found.key, url=found.url, status="removed")

    # -- bibliography ---------------------------------------------------------

    def render_bib(self) -> str:
        """paper/agent.bib as refs.txt and the metadata say it should be."""
        entries = []
        for ref in self.refs():
            meta = self.meta(ref.key)
            if meta is None:
                continue  # reported by check; sync fetches it
            entries.append(bibtex(ref.key, meta))
        return BIB_HEADER + "\n".join(entries)

    def write_bib(self) -> None:
        atomic_write(self.project.bib_path, self.render_bib())
