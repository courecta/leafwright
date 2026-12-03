"""refs/: the project's sources. refs.txt is the source of truth; PDFs, page text,
metadata and paper/refs.bib are all derived from it."""

from __future__ import annotations

import csv
import io
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from . import LeafwrightError
from .arxiv import (
    ArxivMeta,
    Http,
    arxiv_metadata,
    bibtex_entry,
    download_pdf,
    make_key,
    parse_arxiv_id,
    safe_key,
    strip_version,
)
from .fsutil import atomic_write
from .pages import read_pages, write_pages
from .project import BIB_HEADER, Project

log = logging.getLogger("leafwright")

REFS_TXT = "refs.txt"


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
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], "")}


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

    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http()
        return self._http

    # -- paths --------------------------------------------------------------

    @property
    def list_path(self) -> Path:
        return self.dir / REFS_TXT

    def pdf_path(self, key: str) -> Path:
        return self.dir / f"{key}.pdf"

    def pages_path(self, key: str) -> Path:
        return self.dir / f"{key}.pages.txt"

    def meta_path(self, key: str) -> Path:
        return self.dir / f"{key}.meta.json"

    # -- reading ------------------------------------------------------------

    def refs(self) -> list[Ref]:
        return load_refs(self.list_path)

    def keys(self) -> set[str]:
        return {r.key for r in self.refs()}

    def find(self, ref: str) -> Ref | None:
        """Match by key, or by arXiv id ignoring version."""
        ref = ref.strip()
        wanted = parse_arxiv_id(ref)
        for r in self.refs():
            if r.key == ref:
                return r
            if wanted and r.arxiv_id and strip_version(r.arxiv_id) == strip_version(wanted):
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

    def pages(self, key: str) -> dict[int, str]:
        path = self.pages_path(key)
        if not path.exists():
            raise LeafwrightError(
                f"no page text for {key}; run `leafwright ref sync` to rebuild it"
            )
        return read_pages(path)

    # -- writing ------------------------------------------------------------

    def add(self, ref: str, key: str | None = None) -> Result:
        """Add a source. Idempotent: an existing key or arXiv id is re-materialized."""
        existing = self.find(key or ref) or (self.find(ref) if key else None)
        if existing:
            result = self._materialize(existing)
            result.status = "exists" if result.status == "ok" else result.status
            return result

        arxiv_id = parse_arxiv_id(ref)
        if not arxiv_id:
            raise LeafwrightError(
                f"{ref!r} is not an arXiv id or URL. This version supports arXiv only; "
                "try `leafwright ref search` to find the paper's arXiv id."
            )
        meta = arxiv_metadata(self.http, arxiv_id)
        key = self._unique_key(safe_key(key) if key else make_key(meta))
        new = Ref(key=key, url=meta.abs_url)

        # Download before recording, so refs.txt never lists a paper we failed to get.
        result = self._materialize(new, meta=meta)
        _append_row(self.list_path, new)
        self.write_bib()
        result.status = "added"
        return result

    def _unique_key(self, key: str) -> str:
        taken = self.keys()
        if key not in taken:
            return key
        for suffix in "bcdefghijklmnopqrstuvwxyz":
            if key + suffix not in taken:
                return key + suffix
        raise LeafwrightError(f"too many sources share the key {key}")

    def _materialize(self, ref: Ref, meta: ArxivMeta | None = None, force: bool = False) -> Result:
        """Make sure the PDF, metadata and page text exist for ref."""
        result = Result(key=ref.key, url=ref.url, status="ok")
        pdf = self.pdf_path(ref.key)

        if force or not self.meta_path(ref.key).exists():
            if meta is None:
                if not ref.arxiv_id:
                    raise LeafwrightError(f"{ref.key}: no metadata, and {ref.url} is not an arXiv URL")
                meta = arxiv_metadata(self.http, ref.arxiv_id)
            atomic_write(self.meta_path(ref.key), json.dumps(meta.to_dict(), indent=2) + "\n")
            result.status = "updated"

        if force or not pdf.exists():
            if not ref.arxiv_id:
                raise LeafwrightError(f"{ref.key}: PDF missing and {ref.url} is not an arXiv URL")
            log.info("downloading %s", ref.key)
            download_pdf(self.http, f"https://arxiv.org/pdf/{ref.arxiv_id}", pdf)
            result.status = "updated"
        result.pdf = self.project.rel(pdf)

        pages_path = self.pages_path(ref.key)
        if force or not pages_path.exists() or pages_path.stat().st_mtime < pdf.stat().st_mtime:
            try:
                result.pages = write_pages(pdf, pages_path)
            except Exception as e:  # a bad text layer must not lose the download
                result.notes.append(f"page text failed: {e}")
        else:
            result.pages = len(read_pages(pages_path))
        return result

    def sync(self, force: bool = False) -> list[Result]:
        results = []
        for ref in self.refs():
            try:
                results.append(self._materialize(ref, force=force))
            except LeafwrightError as e:
                results.append(Result(key=ref.key, url=ref.url, status="error", notes=[str(e)]))
        self.write_bib()
        return results

    def remove(self, ref: str, keep_files: bool = False) -> Result:
        found = self.find(ref)
        if not found:
            raise LeafwrightError(f"no source matches {ref!r}")
        _remove_row(self.list_path, found.key)
        if not keep_files:
            for p in (self.pdf_path(found.key), self.pages_path(found.key), self.meta_path(found.key)):
                p.unlink(missing_ok=True)
        self.write_bib()
        return Result(key=found.key, url=found.url, status="removed")

    # -- bibliography ---------------------------------------------------------

    def render_bib(self) -> str:
        """paper/refs.bib as refs.txt and the metadata say it should be."""
        entries = []
        for ref in self.refs():
            meta = self.meta(ref.key)
            if meta is None:
                continue  # reported by check; sync fetches it
            entries.append(bibtex_entry(ref.key, ArxivMeta.from_dict(meta)))
        return BIB_HEADER + "\n".join(entries)

    def write_bib(self) -> None:
        atomic_write(self.project.bib_path, self.render_bib())
