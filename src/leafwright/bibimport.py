"""`leafwright ref import`: bring the authors' own .bib into refs/, under their keys.

Each entry is looked up (DOI, arXiv id, URL, then title) and fetched like `ref add`, so
claims about it can be checked against the PDF. The lookup must find the same title the
entry has, or it doesn't count. An entry that can't be fetched (a book, a website, a
paywalled paper) is kept "bib only": citing it passes `check`, but a claim about it needs
the PDF first (`ref add <key> --pdf <file>`). Keys that aren't file-safe (`em:86`), or
papers already in refs/ under another key, are recorded as aliases.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import LeafwrightError
from .arxiv import parse_arxiv_id
from .bib import safe_key
from .fsutil import atomic_write
from .refs import Ref, RefStore, _append_row, _remove_row
from .sources.openalex import normalize_title

# -- reading .bib ----------------------------------------------------------------------


@dataclass
class BibEntry:
    type: str
    key: str
    fields: dict[str, str]

    def get(self, name: str) -> str:
        return self.fields.get(name, "")


def _read_braced(text: str, i: int) -> tuple[str, int]:
    """text[i] is '{': return the inside and the index after the matching '}'."""
    depth, start = 0, i
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
        i += 1
    raise ValueError("unbalanced braces")


def _read_quoted(text: str, i: int) -> tuple[str, int]:
    depth, start = 0, i
    i += 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == '"' and depth == 0:
            return text[start + 1:i], i + 1
        i += 1
    raise ValueError("unterminated string")


def _read_value(text: str, i: int, strings: dict[str, str]) -> tuple[str, int]:
    parts = []
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        if text[i] == "{":
            v, i = _read_braced(text, i)
        elif text[i] == '"':
            v, i = _read_quoted(text, i)
        else:
            m = re.match(r"[^,}#\s)]+", text[i:])
            if not m:
                break
            tok = m.group(0)
            i += len(tok)
            v = strings.get(tok.lower(), tok)
        parts.append(v)
        while i < len(text) and text[i].isspace():
            i += 1
        if i < len(text) and text[i] == "#":
            i += 1
            continue
        break
    return "".join(parts), i


def _clean(value: str) -> str:
    """LaTeX to plain text, enough to compare titles and show names."""
    v = re.sub(r"\\[`'^\"~=.uvHcdbrk]\s*\{?\s*([A-Za-z])\s*\}?", r"\1", value)  # accents
    v = re.sub(r"\\(?:textit|textbf|emph|textrm|textsc|texttt|mathrm|mbox|url)\s*", "", v)
    v = v.replace("\\&", "&").replace("~", " ").replace("--", "-")
    v = re.sub(r"\\[a-zA-Z]+\s*", "", v)
    v = v.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", v).strip()


def parse_bib(text: str) -> list[BibEntry]:
    entries: list[BibEntry] = []
    strings: dict[str, str] = {}
    i = 0
    while (at := text.find("@", i)) != -1:
        m = re.match(r"@\s*([A-Za-z]+)\s*([{(])", text[at:])
        if not m:
            i = at + 1
            continue
        etype = m.group(1).lower()
        i = at + m.end()
        close = "}" if m.group(2) == "{" else ")"
        if etype in ("comment", "preamble"):
            try:
                _, i = _read_braced(text, at + m.end() - 1) if close == "}" else (None, text.find(")", i) + 1)
            except ValueError:
                break
            continue
        try:
            if etype == "string":
                n = re.match(r"\s*([^=\s]+)\s*=", text[i:])
                if n:
                    v, i = _read_value(text, i + n.end(), strings)
                    strings[n.group(1).lower()] = v
                i = text.find(close, i) + 1
                continue
            k = re.match(r"\s*([^,\s]+)\s*,", text[i:])
            if not k:
                continue
            key = k.group(1)
            i += k.end()
            fields: dict[str, str] = {}
            while True:
                f = re.match(r"\s*([A-Za-z][\w:-]*)\s*=", text[i:])
                if not f:
                    break
                v, i = _read_value(text, i + f.end(), strings)
                fields[f.group(1).lower()] = v.strip()
                c = re.match(r"\s*,", text[i:])
                if not c:
                    break
                i += c.end()
            end = re.match(r"\s*[})]", text[i:])
            if end:
                i += end.end()
            entries.append(BibEntry(etype, key, fields))
        except ValueError:
            break
    return entries


def authors_of(entry: BibEntry) -> list[str]:
    out = []
    for name in re.split(r"\s+and\s+", _clean(entry.get("author"))):
        name = name.strip()
        if not name or name.lower() == "others":
            continue
        if "," in name:  # "Last, First"
            last, first = (p.strip() for p in name.split(",", 1))
            name = f"{first} {last}".strip()
        out.append(name)
    return out


_ARXIV_IN_TEXT = re.compile(r"(?:arxiv[:\s/]*|arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5}(?:v\d+)?)", re.IGNORECASE)


def identifiers(entry: BibEntry) -> list[tuple[str, str]]:
    """(how, ref) to try, best first: DOI, arXiv id, URL, title."""
    out: list[tuple[str, str]] = []
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", entry.get("doi").strip(), flags=re.IGNORECASE)
    if doi.startswith("10."):
        out.append(("DOI", doi))
    arxiv = None
    if entry.get("archiveprefix").lower() == "arxiv" or entry.get("eprinttype").lower() == "arxiv":
        arxiv = parse_arxiv_id(entry.get("eprint"))
    if not arxiv:
        blob = " ".join(entry.get(f) for f in ("journal", "note", "url", "howpublished", "volume", "eprint", "booktitle"))
        if m := _ARXIV_IN_TEXT.search(blob):
            arxiv = m.group(1)
    if arxiv:
        out.append(("arXiv", arxiv))
    url = entry.get("url").strip()
    if url.startswith(("http://", "https://")) and "arxiv.org" not in url and "doi.org" not in url:
        out.append(("URL", url))
    title = _clean(entry.get("title"))
    if len(title) > 15:
        out.append(("title", title))
    return out


def same_title(a: str, b: str) -> bool:
    a, b = normalize_title(_clean(a)), normalize_title(b)
    if not a or not b:
        return False
    if a == b or (len(a) > 20 and (b.startswith(a) or a.startswith(b))):  # a subtitle dropped
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.9


# -- importing ---------------------------------------------------------------------------


@dataclass
class ImportRow:
    key: str
    status: str  # added | exists | bib-only | would-add | error
    stored_as: str | None = None
    via: str | None = None
    title: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], "")}


def _bib_meta(entry: BibEntry, why: str) -> dict:
    venue = _clean(entry.get("journal") or entry.get("booktitle") or entry.get("publisher")
                   or entry.get("howpublished") or entry.get("school") or entry.get("institution"))
    meta = {"source": "bib", "title": _clean(entry.get("title")), "authors": authors_of(entry),
            "year": entry.get("year").strip() or None, "venue": venue or None, "bib_type": entry.type,
            "doi": entry.get("doi").strip() or None, "url": entry.get("url").strip() or None,
            "bib_only_reason": why}
    return {k: v for k, v in meta.items() if v not in (None, "", [])}


class Importer:
    def __init__(self, store: RefStore, dry_run: bool = False, retry: bool = True,
                 progress: Callable[[ImportRow], None] | None = None) -> None:
        self.store = store
        self.dry_run = dry_run
        self.retry = retry
        self.progress = progress or (lambda row: None)

    def run(self, entries: list[BibEntry]) -> list[ImportRow]:
        rows = []
        for e in entries:
            try:
                row = self.one(e)
            except LeafwrightError as err:
                row = ImportRow(e.key, "error", notes=[str(err)])
            rows.append(row)
            self.progress(row)
        if not self.dry_run:
            self.store.write_bib()
        return rows

    def _storage_key(self, key: str) -> str:
        safe = safe_key(key)
        return safe if safe not in {r.key for r in self.store.refs()} else self.store._unique_key(safe)

    def one(self, e: BibEntry) -> ImportRow:
        store = self.store
        title = _clean(e.get("title"))
        known = e.key in store.keys()
        if known:
            stored = store.canonical(e.key)
            if not (self.retry and store.is_bib_only(stored)):
                return ImportRow(e.key, "exists", stored_as=stored, title=title)
        # Already in refs/ under another key (found by DOI or arXiv id, no network)?
        for how, ref in identifiers(e):
            if how in ("DOI", "arXiv") and (hit := store.find(ref)) and hit.key != e.key and not known:
                if not self.dry_run:
                    store.add_alias(e.key, hit.key)
                return ImportRow(e.key, "exists", stored_as=hit.key, via=how, title=title,
                                 notes=[f"already in refs/ as {hit.key}; `{e.key}` now names it too"])
        tried = []
        for how, ref in identifiers(e):
            try:
                found = store.lookup(ref)
            except LeafwrightError as err:
                tried.append(f"{how}: {err}")
                continue
            got = found.meta.get("title") or ""
            if title and not same_title(title, got):
                tried.append(f"{how} found a different paper (\"{got}\")")
                continue
            if self.dry_run:
                return ImportRow(e.key, "would-add", via=how, title=got,
                                 notes=[] if found.pdf_urls else ["no open PDF link known; may end up bib only"])
            again = store.find(found.url) or (store.find(found.meta["arxiv_id"]) if found.meta.get("arxiv_id") else None)
            if again and again.key != store.canonical(e.key):
                if known:  # a bib-only stand-in for a paper we have: point the key at it
                    self._drop(store.canonical(e.key))
                    self._drop_alias(e.key)
                store.add_alias(e.key, again.key)
                return ImportRow(e.key, "exists", stored_as=again.key, via=how, title=got,
                                 notes=[f"already in refs/ as {again.key}; `{e.key}` now names it too"])
            if known:  # upgrade the bib-only stand-in in place; on failure it stays as it was
                key = store.canonical(e.key)
                try:
                    result = store._materialize(Ref(key=key, url=found.url or f"local:{key}"), found=found)
                except LeafwrightError as err:
                    tried.append(f"{how}: {err}")
                    continue
                _remove_row(store.list_path, key)
                _append_row(store.list_path, Ref(key=key, url=found.url or f"local:{key}"))
                return ImportRow(e.key, "added", stored_as=key, via=how, title=got,
                                 notes=["was bib only; now fetched"] + result.notes)
            key = self._storage_key(e.key)
            try:
                result = store.add_found(ref, found, key=key)
            except LeafwrightError as err:
                tried.append(f"{how}: {err}")
                continue
            if result.key != e.key:
                store.add_alias(e.key, result.key)
            return ImportRow(e.key, "added", stored_as=result.key, via=how, title=got, notes=result.notes)
        why = "; ".join(tried) or "no DOI, arXiv id, URL or title to look up"
        if self.dry_run:
            return ImportRow(e.key, "bib-only", title=title, notes=[why])
        if known:
            return ImportRow(e.key, "bib-only", stored_as=store.canonical(e.key), title=title, notes=[why])
        key = self._storage_key(e.key)
        meta = _bib_meta(e, why)
        atomic_write(store.meta_path(key), json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
        url = (f"https://doi.org/{meta['doi']}" if meta.get("doi") else None) or meta.get("url") or f"bib:{key}"
        _append_row(store.list_path, Ref(key=key, url=url))
        if key != e.key:
            store.add_alias(e.key, key)
        return ImportRow(e.key, "bib-only", stored_as=key, title=title, notes=[why])

    def _drop_alias(self, alias: str) -> None:
        _remove_row(self.store.dir / "aliases.txt", alias)

    def _drop(self, key: str) -> None:
        _remove_row(self.store.list_path, key)
        for p in self.store._files(key):
            p.unlink(missing_ok=True)


def import_bib(store: RefStore, paths: list[Path], dry_run: bool = False, retry: bool = True,
               progress: Callable[[ImportRow], None] | None = None) -> list[ImportRow]:
    entries: list[BibEntry] = []
    seen: set[str] = set()
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise LeafwrightError(f"can't read {path}: {e}") from None
        for e in parse_bib(text):
            if e.key not in seen:
                seen.add(e.key)
                entries.append(e)
    return Importer(store, dry_run=dry_run, retry=retry, progress=progress).run(entries)
