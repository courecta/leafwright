"""From whatever the user typed (arXiv id, DOI, OpenReview/proceedings URL, or a title)
to what `ref add` needs: metadata, PDF links to try, and supplement candidates."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .. import LeafwrightError
from ..arxiv import Http, arxiv_metadata, parse_arxiv_id, strip_version
from . import openalex, supplements
from .errors import SourceError
from .http import HttpClient
from .identity import DOI_RE, build_identity
from .resolve import resolve

# IJCAI proceedings pages and PDFs carry their DOI in the path: /proceedings/2026/0276.pdf
# is 10.24963/ijcai.2026/276. The DOI route has the metadata the PDF link lacks.
_IJCAI_RE = re.compile(r"ijcai\.org/proceedings/(\d{4})/0*(\d+)(?:\.pdf)?/?$", re.IGNORECASE)
_URLISH_RE = re.compile(r"^(?:https?://|www\.)|^10\.\d{4,9}/", re.IGNORECASE)


@dataclass
class Found:
    url: str                     # what refs.txt records; resolving it again finds the same paper
    meta: dict                   # becomes refs/<key>.meta.json
    pdf_urls: list[str]          # tried in order
    supp_candidates: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def ijcai_doi(ref: str) -> str | None:
    m = _IJCAI_RE.search(ref.strip())
    return f"10.24963/ijcai.{m.group(1)}/{int(m.group(2))}" if m else None


def find_source(ref: str, client: HttpClient, arxiv_http: Http) -> Found:
    ref = ijcai_doi(ref) or ref.strip()
    arxiv_id = parse_arxiv_id(ref)
    if arxiv_id:
        return from_arxiv(arxiv_id, client, arxiv_http)
    if _URLISH_RE.search(ref) or DOI_RE.match(ref):
        return from_identity(ref, client, arxiv_http)
    return from_title(ref, client, arxiv_http)


def from_arxiv(arxiv_id: str, client: HttpClient, arxiv_http: Http) -> Found:
    am = arxiv_metadata(arxiv_http, arxiv_id)
    # A withdrawn paper's latest version is a notice with no PDF. Say so, instead of
    # failing on the download or, worse, quietly using an earlier version.
    latest = am if strip_version(arxiv_id) == arxiv_id else arxiv_metadata(arxiv_http, strip_version(arxiv_id))
    reason = latest.withdrawal
    if reason and latest.version == am.version:
        n = int(latest.version[1:] or 1)
        earlier = (f" Its earlier version is still on arXiv: if you have to read it, add `{am.arxiv_id}v{n - 1}`, "
                   "and it will be marked withdrawn." if n > 1 else "")
        raise LeafwrightError(f"arXiv {am.arxiv_id} was withdrawn ({latest.version}: \"{reason}\"). "
                              f"Don't rely on it as a source.{earlier}")
    meta = {**am.to_dict(), "url": am.abs_url}
    found = Found(url=am.abs_url, meta=meta, pdf_urls=[am.pdf_url])
    if reason:
        meta["withdrawn"] = {"version": latest.version, "reason": reason}
        found.notes.append(f"WITHDRAWN: arXiv {am.arxiv_id} was withdrawn in {latest.version} (\"{reason}\"); "
                           f"{am.version} was added, marked withdrawn. Don't rely on it as a source.")
    # The PDF stays the arXiv one (page numbers are stable across sync); the published
    # version supplies the venue for agent.bib and, often, the supplementary material.
    work = openalex.by_arxiv(client, am.arxiv_id)
    if work and work.get("type") != "preprint" and work.get("venue_type") in {"conference", "journal"}:
        meta.update(venue=work["venue"], venue_year=work["year"], type=work["type"],
                    venue_type=work["venue_type"])
        if work.get("doi"):
            meta["doi"] = work["doi"]
        if work.get("proceedings_url"):
            _add_venue_page(found, work["proceedings_url"], client)
    return found


def _add_venue_page(found: Found, landing: str, client: HttpClient) -> None:
    """Use the proceedings page for a proper venue name and the supplement."""
    try:
        identity = build_identity(landing)
        res = resolve(identity, client)
    except SourceError as e:
        found.notes.append(f"venue page {landing} unavailable: {e}")
        return
    if res.venue:
        found.meta["venue"] = res.venue
    if res.doi and not found.meta.get("doi"):
        found.meta["doi"] = res.doi
    found.meta["venue_url"] = res.landing_url or landing
    first_pdf = next((c.url for c in res.ordered_candidates()), None)
    found.supp_candidates = supplements.find_candidates(client, identity.kind, res.landing_url, first_pdf,
                                                        res.metadata)


def from_identity(ref: str, client: HttpClient, arxiv_http: Http) -> Found:
    identity = build_identity(ref)
    if identity.kind == "arxiv":
        return from_arxiv(identity.value, client, arxiv_http)
    try:
        res = resolve(identity, client)
    except SourceError as e:
        raise LeafwrightError(f"couldn't look up {ref}: {e}") from e
    if not res.title:
        raise LeafwrightError(f"found no paper at {ref}" + (f" ({'; '.join(res.notes)})" if res.notes else ""))
    meta = {
        "source": identity.kind, "title": res.title, "authors": res.authors,
        "year": res.year or res.metadata.get("year"), "abstract": res.abstract or res.metadata.get("abstract", ""),
        "venue": res.venue or res.metadata.get("venue"), "doi": res.doi,
        "type": res.metadata.get("type"), "arxiv_id": res.metadata.get("arxiv_id"),
        "url": res.landing_url or identity.normalized_url,
    }
    meta = {k: v for k, v in meta.items() if v not in (None, "", [])}
    if identity.kind == "doi":
        url = f"https://doi.org/{identity.value}"
    elif identity.kind == "openreview":
        url = f"https://openreview.net/forum?id={identity.value}"
    else:
        url = res.landing_url or identity.normalized_url
    pdf_urls = [c.url for c in res.ordered_candidates() if c.kind == "pdf"]
    first_pdf = pdf_urls[0] if pdf_urls else None
    found = Found(url=url, meta=meta, pdf_urls=pdf_urls, notes=list(res.notes))
    found.supp_candidates = supplements.find_candidates(client, identity.kind, res.landing_url, first_pdf,
                                                        res.metadata)
    return found


def from_title(title: str, client: HttpClient, arxiv_http: Http) -> Found:
    try:
        exact, others = openalex.by_title(client, title)
    except SourceError as e:
        raise LeafwrightError(f"title search failed: {e}") from e
    if exact:
        best = exact[0]
        ref = openalex.suggested_ref(best)
        if not ref:
            raise LeafwrightError(f"found \"{best['title']}\" ({best['year']}) but no arXiv id, DOI or "
                                  "proceedings page to fetch it from; add it by URL")
        found = find_source(ref, client, arxiv_http)
        found.notes.insert(0, f"matched the title to {ref}")
        return found
    listing = "; ".join(f"\"{s['title']}\" ({s['year']}, {s.get('venue') or 'no venue'}) -> {openalex.suggested_ref(s)}"
                        for s in others[:5] if openalex.suggested_ref(s))
    raise LeafwrightError(f"no paper titled exactly \"{title}\"." +
                          (f" Closest: {listing}. Add one by its id." if listing else " Try `ref search`."))
