"""arXiv: ids, metadata, search, keys and BibTeX. Ported from fetch.py."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import LeafwrightError, __version__

ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_MIN_INTERVAL = 3.0  # seconds between arXiv requests, per arXiv's API terms
ATOM = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
USER_AGENT = f"leafwright/{__version__} (+https://arxiv.org/help/api)"

# New-style (2007+) and old-style arXiv identifiers, with optional version.
_NEW_ID = r"\d{4}\.\d{4,5}(?:v\d+)?"
_OLD_ID = r"[a-z][a-z.-]*/\d{7}(?:v\d+)?"
_ID_RE = re.compile(rf"^(?:{_NEW_ID}|{_OLD_ID})$", re.IGNORECASE)
_URL_ID_RE = re.compile(rf"arxiv\.org/(?:abs|pdf|html)/({_NEW_ID}|{_OLD_ID})", re.IGNORECASE)



_WITHDRAWN_RE = re.compile(r"\bwithdr[ae]w|\bwithdrawn\b|\bwithdrawal\b", re.IGNORECASE)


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
    version: str = ""  # "v7": the version these metadata (and the PDF) are from
    comment: str = ""

    @property
    def withdrawal(self) -> str:
        """Why this version withdraws the paper, or "" if it doesn't. A withdrawal is a
        new version with no PDF; its comment (or abstract) gives the reason."""
        if _WITHDRAWN_RE.search(self.comment):
            return self.comment
        # Old withdrawals replaced the abstract with the notice.
        if re.match(r"\s*(?:this (?:paper|article|submission) (?:has been|is|was) )?withdrawn", self.abstract, re.I):
            return self.abstract[:300].strip()
        return ""

    @property
    def pdf_url(self) -> str:
        # Pinned to a version, so page numbers in claims keep pointing at the same PDF.
        return f"https://arxiv.org/pdf/{self.arxiv_id}{self.version}"

    @property
    def abs_url(self) -> str:
        return f"https://arxiv.org/abs/{self.arxiv_id}{self.version}"

    def to_dict(self) -> dict:
        d = {"source": "arxiv", **asdict(self)}
        if not d["comment"]:
            del d["comment"]
        return d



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


def _version_of(arxiv_id: str) -> str:
    m = re.search(r"v\d+$", arxiv_id)
    return m.group(0) if m else ""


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
                version=_version_of(id_url.split("/abs/", 1)[1]),
                title=title,
                authors=[a for a in authors if a],
                year=published[:4],
                abstract=" ".join((entry.findtext("a:summary", "", ATOM) or "").split()),
                primary_category=primary.get("term", "") if primary is not None else "",
                doi=(entry.findtext("arxiv:doi", "", ATOM) or "").strip(),
                journal_ref=(entry.findtext("arxiv:journal_ref", "", ATOM) or "").strip(),
                comment=" ".join((entry.findtext("arxiv:comment", "", ATOM) or "").split()),
            )
        )
    return out


def _hint(resp: requests.Response) -> str:
    if resp.status_code == 429:
        return " (arXiv is rate-limiting this machine; wait a minute or two and retry)"
    return ""


def arxiv_metadata(http: Http, arxiv_id: str) -> ArxivMeta:
    # With a version ("1706.03762v5") the API describes that version; without, the latest.
    resp = http.get(ARXIV_API, params={"id_list": arxiv_id})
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


def make_key(meta: ArxivMeta) -> str:
    """BibTeX-style key: <first author surname><year><first title word>."""
    from .bib import make_key as _make_key

    return _make_key(meta.title, meta.authors, meta.year)
