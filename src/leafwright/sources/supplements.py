"""Finding a paper's supplementary material: appendices, extra results, proofs.

Where the misremembered details live, and the part web search can't reach. Each venue
publishes it differently:
- NeurIPS: <hash>-Supplemental.pdf (or .zip, or -Supplemental-Conference.*) next to the
  paper; the landing page builds its links in JavaScript, so names are probed.
- PMLR, CVF, ACL Anthology, JMLR: a link on the landing page ("Supplementary PDF", "supp").
- OpenReview: an attachment named supplementary_material (usually a zip).
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from urllib.parse import urljoin

from .errors import SourceError
from .http import HttpClient

_SUPP_TEXT_RE = re.compile(r"supp|supplement|appendix|appendices", re.IGNORECASE)
_SUPP_FILE_RE = re.compile(r"\.(?:pdf|zip)(?:$|\?)", re.IGNORECASE)
MAX_SUPP_BYTES = 200 * 1024 * 1024


def neurips_candidates(paper_pdf_url: str) -> list[str]:
    for suffix in ("-Paper-Conference.pdf", "-Paper.pdf"):
        if paper_pdf_url.endswith(suffix):
            base = paper_pdf_url[: -len(suffix)]
            names = (["-Supplemental-Conference.pdf", "-Supplemental-Conference.zip"]
                     if "Conference" in suffix else [])
            return [base + n for n in names + ["-Supplemental.pdf", "-Supplemental.zip"]]
    return []


def links_on_page(html_text: str, base_url: str) -> list[str]:
    """Links to supplementary files on a landing page, in page order."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html_text, "html.parser")
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        href, text = str(a["href"]), a.get_text(" ", strip=True)
        if _SUPP_FILE_RE.search(href) and (_SUPP_TEXT_RE.search(text) or _SUPP_TEXT_RE.search(href)):
            url = urljoin(base_url, href)
            if url not in out:
                out.append(url)
    return out


def find_candidates(client: HttpClient, kind: str, landing_url: str | None, pdf_url: str | None,
                    metadata: dict | None = None) -> list[str]:
    """Where this paper's supplement might be, most likely first. No downloads."""
    metadata = metadata or {}
    if metadata.get("supplement_url"):
        return [metadata["supplement_url"]]
    if kind == "neurips" or (pdf_url and "proceedings.neurips.cc" in pdf_url):
        return neurips_candidates(pdf_url or "")
    if landing_url and kind in {"pmlr", "cvf", "acl", "jmlr", "url"}:
        try:
            return links_on_page(client.get_text(landing_url, retries=1), landing_url)
        except SourceError:
            return []
    return []


def largest_pdf_in_zip(data: bytes) -> tuple[str, bytes] | None:
    """(member name, bytes) of the biggest PDF in a zip, or None. Guards against
    oversized members instead of trusting the archive."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            pdfs = [i for i in zf.infolist() if i.filename.lower().endswith(".pdf")
                    and not i.filename.startswith("__MACOSX") and 0 < i.file_size <= MAX_SUPP_BYTES]
            if not pdfs:
                return None
            best = max(pdfs, key=lambda i: i.file_size)
            with zf.open(best) as f:
                content = f.read(MAX_SUPP_BYTES + 1)
            return (best.filename, content) if content.startswith(b"%PDF") and len(content) <= MAX_SUPP_BYTES else None
    except zipfile.BadZipFile:
        return None


def fetch(client: HttpClient, candidates: list[str], out_pdf: Path) -> dict:
    """Try each candidate; save the first PDF found (from a zip if need be) to out_pdf.

    Returns a record for meta.json: {status, url, member?, tried}. status is "ok",
    "none" (nothing published), "not-pdf" (a zip without PDFs: code or data), or
    "failed" (it exists but couldn't be fetched).
    """
    tmp = out_pdf.with_suffix(".download")
    tried: list[str] = []
    failed = False
    for url in candidates:
        tried.append(url)
        try:
            client.download(url, tmp, expect_pdf=False, max_bytes=MAX_SUPP_BYTES, retries=1)
        except SourceError as e:
            if getattr(e, "status_code", None) not in (404, 410):
                failed = True
            continue
        data = tmp.read_bytes()
        tmp.unlink(missing_ok=True)
        if data.startswith(b"%PDF"):
            out_pdf.write_bytes(data)
            return {"status": "ok", "url": url}
        if data.startswith(b"PK"):
            found = largest_pdf_in_zip(data)
            if found:
                out_pdf.write_bytes(found[1])
                return {"status": "ok", "url": url, "member": found[0]}
            return {"status": "not-pdf", "url": url}
    tmp.unlink(missing_ok=True)
    return {"status": "failed" if failed else "none", "tried": tried}
