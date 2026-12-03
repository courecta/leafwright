"""OpenAlex: search, exact-title lookup, and the published version of a preprint.

OpenAlex merges a paper's versions into one work, so an arXiv id leads to the NeurIPS
or ICML record (its venue, its proceedings page) when one exists. No API key needed;
LEAFWRIGHT_MAILTO puts requests in the polite pool.
"""

from __future__ import annotations

import re
from typing import Any

from .config import get_mailto
from .errors import SourceError
from .http import HttpClient

API = "https://api.openalex.org/works"
FIELDS = "id,doi,title,publication_year,type,primary_location,locations,authorships,cited_by_count,ids"

_ARXIV_LANDING_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/([^\s/?#]+?)(?:v\d+)?(?:\.pdf)?$", re.IGNORECASE)
# Hosts whose landing pages leafwright can resolve (and find supplements on).
PROCEEDINGS_HOSTS = ("proceedings.neurips.cc", "papers.nips.cc", "proceedings.mlr.press", "aclanthology.org",
                     "openaccess.thecvf.com", "jmlr.org", "openreview.net")


def _params(**extra: Any) -> dict[str, Any]:
    params = {"select": FIELDS, **extra}
    if mailto := get_mailto():
        params["mailto"] = mailto
    return params


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def work_summary(w: dict) -> dict:
    """The parts of an OpenAlex work leafwright uses."""
    primary = w.get("primary_location") or {}
    source = primary.get("source") or {}
    landings = [loc.get("landing_page_url") for loc in w.get("locations") or [] if loc.get("landing_page_url")]
    arxiv_id = next((m.group(1) for u in landings if (m := _ARXIV_LANDING_RE.search(u))), None)
    doi = (w.get("doi") or "").removeprefix("https://doi.org/") or None
    if doi and doi.lower().startswith("10.48550/arxiv."):
        arxiv_id = arxiv_id or doi.split("arxiv.", 1)[1]
        doi = None  # an arXiv DOI says nothing a reader can't get from the eprint
    proceedings = next((u for u in landings if any(h in u for h in PROCEEDINGS_HOSTS)), None)
    return {
        "title": w.get("title") or "",
        "year": w.get("publication_year"),
        "type": w.get("type"),  # conference-paper, article, preprint, ...
        "venue": source.get("display_name"),
        "venue_type": source.get("type"),  # conference, journal, repository
        "doi": doi,
        "arxiv_id": arxiv_id,
        "proceedings_url": proceedings,
        "authors": [(a.get("author") or {}).get("display_name", "") for a in w.get("authorships") or []],
        "cited_by": w.get("cited_by_count"),
    }


def suggested_ref(s: dict) -> str | None:
    """What to pass to `ref add` for this work: arXiv is the most reliably fetchable."""
    return s.get("arxiv_id") or s.get("doi") or s.get("proceedings_url")


def search(client: HttpClient, query: str, limit: int = 8) -> list[dict]:
    data = client.get_json(API, params=_params(search=query, **{"per-page": max(1, min(limit, 50))}))
    return [work_summary(w) for w in (data.get("results") or [])] if isinstance(data, dict) else []


def by_arxiv(client: HttpClient, arxiv_id: str) -> dict | None:
    """The merged work for an arXiv paper, including its published version if linked."""
    try:
        data = client.get_json(f"{API}/doi:10.48550/arxiv.{arxiv_id}", params=_params(), retries=1)
    except SourceError:
        return None
    return work_summary(data) if isinstance(data, dict) and data.get("title") else None


def by_title(client: HttpClient, title: str, limit: int = 10) -> tuple[list[dict], list[dict]]:
    """(exact title matches, other candidates), each best-cited first."""
    data = client.get_json(API, params=_params(filter=f"title.search:{title.replace(',', ' ')}",
                                               **{"per-page": limit}))
    works = [work_summary(w) for w in (data.get("results") or [])] if isinstance(data, dict) else []
    works.sort(key=lambda s: -(s.get("cited_by") or 0))
    want = normalize_title(title)
    exact = [s for s in works if normalize_title(s["title"]) == want]
    return exact, [s for s in works if s not in exact]
