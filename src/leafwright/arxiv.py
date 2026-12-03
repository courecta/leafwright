"""arXiv: ids, metadata, search, keys and BibTeX. Ported from fetch.py."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import LeafwrightError, __version__
from .fsutil import tmp_sibling

ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_MIN_INTERVAL = 3.0  # seconds between arXiv requests, per arXiv's API terms
ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
USER_AGENT = f"leafwright/{__version__} (+https://arxiv.org/help/api)"

# New-style (2007+) and old-style arXiv identifiers, with optional version.
_NEW_ID = r"\d{4}\.\d{4,5}(?:v\d+)?"
_OLD_ID = r"[a-z][a-z.-]*/\d{7}(?:v\d+)?"
_ID_RE = re.compile(rf"^(?:{_NEW_ID}|{_OLD_ID})$", re.IGNORECASE)
_URL_ID_RE = re.compile(rf"arxiv\.org/(?:abs|pdf|html)/({_NEW_ID}|{_OLD_ID})", re.IGNORECASE)

_STOPWORDS = {
    "a", "an", "the", "on", "of", "for", "to", "in", "and", "with", "is",
    "are", "via", "from", "by", "at", "towards", "toward", "how", "what",
    "why", "when", "do", "does", "can", "we",
}


@dataclass
class ArxivMeta:
    arxiv_id: str  # without version
    title: str
    authors: list[str]
    year: str
    abstract: str = ""
    primary_category: str = ""
    doi: str = ""
    journal_ref: str = ""

    @property
    def pdf_url(self) -> str:
        return f"https://arxiv.org/pdf/{self.arxiv_id}"

    @property
    def abs_url(self) -> str:
        return f"https://arxiv.org/abs/{self.arxiv_id}"

    def to_dict(self) -> dict:
        return {"source": "arxiv", **asdict(self)}

    @classmethod
    def from_dict(cls, d: dict) -> "ArxivMeta":
        fields = {k: d.get(k, "") for k in cls.__dataclass_fields__}
        fields["authors"] = list(d.get("authors") or [])
        return cls(**fields)


def parse_arxiv_id(ref: str) -> str | None:
    """Return the arXiv id (keeping any version) in ref, or None."""
    ref = ref.strip()
    if ref.lower().startswith("arxiv:"):
        ref = ref[6:].strip()
    if _ID_RE.match(ref):
        return ref
    m = _URL_ID_RE.search(ref)
    if m:
        return m.group(1).removesuffix(".pdf")
    return None


def strip_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id)


class Http:
    """requests session with retries, plus arXiv request spacing."""

    def __init__(self) -> None:
        retry = Retry(
            total=4,
            backoff_factor=2,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            raise_on_status=False,
        )
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self._last_arxiv = 0.0

    def _pace(self, url: str) -> None:
        host = urlparse(url).hostname or ""
        if host == "arxiv.org" or host.endswith(".arxiv.org"):
            wait = self._last_arxiv + ARXIV_MIN_INTERVAL - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_arxiv = time.monotonic()

    def get(self, url: str, **kwargs) -> requests.Response:
        self._pace(url)
        kwargs.setdefault("timeout", (15, 120))
        try:
            return self.session.get(url, **kwargs)
        except requests.RequestException as e:
            raise LeafwrightError(f"request to {url} failed: {e}") from e


def parse_entries(xml_text: str) -> list[ArxivMeta]:
    root = ET.fromstring(xml_text)
    out: list[ArxivMeta] = []
    for entry in root.findall("a:entry", ATOM):
        id_url = (entry.findtext("a:id", "", ATOM) or "").strip()
        title = " ".join((entry.findtext("a:title", "", ATOM) or "").split())
        # The API reports unknown ids as an entry titled "Error".
        if not id_url or "/abs/" not in id_url or title == "Error":
            continue
        authors = [
            " ".join((a.findtext("a:name", "", ATOM) or "").split())
            for a in entry.findall("a:author", ATOM)
        ]
        published = entry.findtext("a:published", "", ATOM) or ""
        primary = entry.find("arxiv:primary_category", ATOM)
        out.append(
            ArxivMeta(
                arxiv_id=strip_version(id_url.split("/abs/", 1)[1]),
                title=title,
                authors=[a for a in authors if a],
                year=published[:4],
                abstract=" ".join((entry.findtext("a:summary", "", ATOM) or "").split()),
                primary_category=primary.get("term", "") if primary is not None else "",
                doi=(entry.findtext("arxiv:doi", "", ATOM) or "").strip(),
                journal_ref=(entry.findtext("arxiv:journal_ref", "", ATOM) or "").strip(),
            )
        )
    return out


def _hint(resp: requests.Response) -> str:
    if resp.status_code == 429:
        return " (arXiv is rate-limiting this machine; wait a minute or two and retry)"
    return ""


def arxiv_metadata(http: Http, arxiv_id: str) -> ArxivMeta:
    resp = http.get(ARXIV_API, params={"id_list": strip_version(arxiv_id)})
    if resp.status_code != 200:
        raise LeafwrightError(f"arXiv API returned HTTP {resp.status_code} for {arxiv_id}{_hint(resp)}")
    entries = parse_entries(resp.text)
    if not entries:
        raise LeafwrightError(f"arXiv has no paper with id {arxiv_id}")
    return entries[0]


def arxiv_search(http: Http, query: str, limit: int = 10) -> list[ArxivMeta]:
    # Plain words search all fields; arXiv field syntax (ti:, au:, cat:) passes through.
    q = query if re.search(r"\b(ti|au|abs|cat|all|co|jr):", query) else f"all:{query}"
    resp = http.get(
        ARXIV_API,
        params={"search_query": q, "start": 0, "max_results": max(1, min(limit, 50)),
                "sortBy": "relevance"},
    )
    if resp.status_code != 200:
        raise LeafwrightError(f"arXiv search returned HTTP {resp.status_code}{_hint(resp)}")
    return parse_entries(resp.text)


def safe_key(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip())
    value = re.sub(r"-+", "-", value)
    return value.strip("-") or "paper"


def make_key(meta: ArxivMeta) -> str:
    """BibTeX-style key: <first author surname><year><first title word>."""
    surname = meta.authors[0].split()[-1] if meta.authors else "anon"
    words = re.findall(r"[A-Za-z0-9]+", meta.title)
    word = next((w for w in words if w.lower() not in _STOPWORDS), "paper")
    surname = re.sub(r"[^a-z]", "", surname.lower()) or "anon"
    return safe_key(f"{surname}{meta.year}{word.lower()}")


def _bib_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def bibtex_entry(key: str, meta: ArxivMeta) -> str:
    fields = [
        ("title", "{" + _bib_escape(meta.title) + "}"),
        ("author", " and ".join(_bib_escape(a) for a in meta.authors)),
        ("year", meta.year),
        ("eprint", meta.arxiv_id),
        ("archivePrefix", "arXiv"),
        ("primaryClass", meta.primary_category),
        ("url", meta.abs_url),
    ]
    if meta.doi:
        fields.append(("doi", meta.doi))
    if meta.journal_ref:
        fields.append(("note", _bib_escape(meta.journal_ref)))
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields if value)
    return f"@misc{{{key},\n{body}\n}}\n"


def download_pdf(http: Http, url: str, out_path: Path) -> None:
    """Download to out_path atomically; refuse anything that is not a PDF."""
    tmp = tmp_sibling(out_path)
    try:
        with http.get(url, stream=True) as resp:
            if resp.status_code != 200:
                raise LeafwrightError(f"download failed: HTTP {resp.status_code} for {url}{_hint(resp)}")
            with tmp.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
        with tmp.open("rb") as f:
            if f.read(4) != b"%PDF":
                raise LeafwrightError(f"{url} did not return a PDF")
        tmp.replace(out_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
