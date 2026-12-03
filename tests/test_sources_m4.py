"""Milestone 4: sources beyond arXiv, published venues, supplementary material."""

import io
import json
import zipfile
from pathlib import Path

import pytest

from leafwright.bib import bibtex, entry_type, make_key
from leafwright.check import run_checks
from leafwright.pages import describe_pages, parse_page
from leafwright.refs import RefStore
from leafwright.sources import openalex, supplements
from leafwright.sources.errors import DownloadError
from leafwright.sources.lookup import Found

from conftest import write_claims, write_paper

pymupdf = pytest.importorskip("pymupdf")


def make_pdf(*pages: str) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_text((72, 72), text)
    return doc.tobytes()


class FakeClient:
    """Serves bytes by URL; anything else is a 404."""

    def __init__(self, files: dict[str, bytes] | None = None, pages: dict[str, str] | None = None):
        self.files, self.pages, self.requested = files or {}, pages or {}, []

    def download(self, url, out_path, *, expect_pdf=True, **kw):
        self.requested.append(url)
        if url not in self.files:
            raise DownloadError(f"GET {url} failed with HTTP 404", url=url, status_code=404)
        data = self.files[url]
        if expect_pdf and not data.startswith(b"%PDF"):
            raise DownloadError("not a PDF", url=url)
        Path(out_path).write_bytes(data)

    def get_text(self, url, **kw):
        if url not in self.pages:
            raise DownloadError("404", url=url, status_code=404)
        return self.pages[url]


# -- pages and bibliography -------------------------------------------------------------


def test_page_labels():
    assert [parse_page(v) for v in (7, "7", "S3", "Supp.~p.~12")] == [7, 7, "S3", "S12"]
    with pytest.raises(ValueError):
        parse_page(0)
    assert describe_pages({1: "", 2: "", "S1": ""}) == "pages 1-2 and supplement S1-S1"


ARXIV_META = {"source": "arxiv", "arxiv_id": "1706.03762", "title": "Attention Is All You Need",
              "authors": ["Ashish Vaswani", "Noam Shazeer"], "year": "2017", "primary_category": "cs.CL",
              "url": "https://arxiv.org/abs/1706.03762"}


def test_bibtex_preprint_and_published():
    assert bibtex("k", ARXIV_META).startswith("@misc{k,")
    published = {**ARXIV_META, "venue": "Advances in Neural Information Processing Systems", "venue_year": 2017,
                 "type": "conference-paper", "venue_url": "https://proceedings.neurips.cc/x-Abstract.html"}
    bib = bibtex("k", published)
    assert bib.startswith("@inproceedings{k,")
    assert "booktitle = {Advances in Neural Information Processing Systems}" in bib
    assert "eprint = {1706.03762}" in bib and "url = {https://proceedings.neurips.cc/x-Abstract.html}" in bib
    journal = {"source": "doi", "title": "T", "authors": ["A B"], "year": 2020, "venue": "Nature",
               "type": "journal-article", "doi": "10.1/x"}
    assert entry_type(journal) == "article" and "journal = {Nature}" in bibtex("k", journal)


def test_keys_from_any_metadata():
    assert make_key("Attention Is All You Need", ["Ashish Vaswani"], 2017) == "vaswani2017attention"
    assert make_key("On the Óptimal Thing", ["José Pérez"], 2020) == "perez2020optimal"
    assert make_key("Language Models are Few-Shot Learners", ["Brown, Tom"], 2020) == "brown2020language"
    assert make_key("Some Title", ["Herbert-Voss, Ariel"], 2020) == "herbertvoss2020some"


# -- OpenAlex --------------------------------------------------------------------------


WORK = {
    "title": "Attention Is All You Need", "publication_year": 2017, "type": "conference-paper",
    "doi": "https://doi.org/10.48550/arxiv.1706.03762", "cited_by_count": 100000,
    "primary_location": {"source": {"display_name": "neural information processing systems", "type": "conference"}},
    "locations": [
        {"landing_page_url": "https://proceedings.neurips.cc/paper_files/paper/2017/hash/3f5e-Abstract.html"},
        {"landing_page_url": "http://arxiv.org/abs/1706.03762"},
    ],
    "authorships": [{"author": {"display_name": "Ashish Vaswani"}}],
}


def test_openalex_summary_finds_the_published_version():
    s = openalex.work_summary(WORK)
    assert s["arxiv_id"] == "1706.03762" and s["doi"] is None  # an arXiv DOI isn't a venue DOI
    assert s["proceedings_url"].startswith("https://proceedings.neurips.cc/")
    assert s["venue_type"] == "conference" and openalex.suggested_ref(s) == "1706.03762"


# -- supplements -------------------------------------------------------------------------

PMLR_PAGE = """<html><body>
<a href="http://proceedings.mlr.press/v139/radford21a/radford21a.pdf">Download PDF</a>
<a href="http://proceedings.mlr.press/v139/radford21a/radford21a-supp.pdf">Supplementary PDF</a>
</body></html>"""
CVF_PAGE = '<a href="../../content_cvpr_2016/supplemental/He_2016_CVPR_supplemental.pdf">supp</a>'


def test_supplement_links_on_landing_pages():
    assert supplements.links_on_page(PMLR_PAGE, "https://proceedings.mlr.press/v139/radford21a.html") == [
        "http://proceedings.mlr.press/v139/radford21a/radford21a-supp.pdf"]
    assert supplements.links_on_page(CVF_PAGE, "https://openaccess.thecvf.com/content_cvpr_2016/html/He.html") == [
        "https://openaccess.thecvf.com/content_cvpr_2016/supplemental/He_2016_CVPR_supplemental.pdf"]


def test_neurips_supplement_names_are_probed():
    base = "https://proceedings.neurips.cc/paper_files/paper/2020/file/1457"
    assert supplements.neurips_candidates(base + "-Paper.pdf") == [base + "-Supplemental.pdf",
                                                                   base + "-Supplemental.zip"]
    assert supplements.neurips_candidates(base + "-Paper-Conference.pdf")[0] == base + "-Supplemental-Conference.pdf"


def _zip(**members: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_supplement_fetch_takes_the_largest_pdf_from_a_zip(tmp_path):
    small, big = make_pdf("a"), make_pdf("appendix", "more", "proofs")
    client = FakeClient({"https://x/supp.zip": _zip(**{"code/readme.pdf": small, "appendix.pdf": big,
                                                       "__MACOSX/._appendix.pdf": b"junk"})})
    out = tmp_path / "k.supp.pdf"
    rec = supplements.fetch(client, ["https://x/missing.pdf", "https://x/supp.zip"], out)
    assert rec == {"status": "ok", "url": "https://x/supp.zip", "member": "appendix.pdf"}
    assert out.read_bytes() == big


def test_supplement_fetch_reports_code_only_zips_and_absence(tmp_path):
    client = FakeClient({"https://x/code.zip": _zip(**{"train.py": b"print(1)"})})
    assert supplements.fetch(client, ["https://x/code.zip"], tmp_path / "a.pdf")["status"] == "not-pdf"
    assert supplements.fetch(client, ["https://x/none.pdf"], tmp_path / "b.pdf")["status"] == "none"


# -- ref add with a supplement, end to end (no network) ----------------------------------

PAPER = make_pdf("Abstract. We propose a model.", "We train for 300 epochs on ImageNet.")
SUPP = make_pdf("Appendix A. Hyperparameters", "The learning rate is 3e-4 with batch size 4096.")
PMLR_URL = "https://proceedings.mlr.press/v139/radford21a.html"


@pytest.fixture
def pmlr_store(project, monkeypatch):
    store = RefStore(project)
    store._client = FakeClient({"https://pmlr/radford21a.pdf": PAPER, "https://pmlr/radford21a-supp.pdf": SUPP})

    def lookup(ref):
        return Found(url=PMLR_URL, meta={"source": "pmlr", "title": "Learning Transferable Visual Models",
                                         "authors": ["Alec Radford"], "year": 2021,
                                         "venue": "International Conference on Machine Learning", "url": PMLR_URL},
                     pdf_urls=["https://pmlr/missing.pdf", "https://pmlr/radford21a.pdf"],
                     supp_candidates=["https://pmlr/radford21a-supp.pdf"])

    monkeypatch.setattr(store, "lookup", lookup)
    return store


def test_add_fetches_paper_and_supplement(pmlr_store, project):
    r = pmlr_store.add(PMLR_URL)
    assert r.status == "added" and r.key == "radford2021learning" and (r.pages, r.supp_pages) == (2, 2)
    meta = json.loads(pmlr_store.meta_path(r.key).read_text())
    assert meta["pdf_url"] == "https://pmlr/radford21a.pdf"
    assert meta["supplement"] == {"status": "ok", "url": "https://pmlr/radford21a-supp.pdf"}
    pages = pmlr_store.pages(r.key)
    assert "batch size 4096" in pages["S2"] and "300 epochs" in pages[2]
    assert "@inproceedings{radford2021learning," in project.bib_path.read_text()
    # Adding it again by URL is recognised, without fetching anything.
    before = len(pmlr_store._client.requested)
    assert pmlr_store.add(PMLR_URL).status == "exists" and len(pmlr_store._client.requested) == before


def test_claims_and_citations_on_supplement_pages(pmlr_store, project):
    pmlr_store.add(PMLR_URL)
    write_claims(project, "- id: clip-bs\n  source: {key: radford2021learning, page: S2, "
                          "quote: 'The learning rate is 3e-4 with batch size 4096.'}\n")
    write_paper(project, r"CLIP uses a batch size of 4096~\cite[Supp.~p.~2]{radford2021learning}. % claim: clip-bs")
    assert run_checks(project, pmlr_store) == []
    # Citing the main paper's page 2 instead is caught.
    write_paper(project, r"CLIP uses a batch size of 4096~\cite[p.~2]{radford2021learning}. % claim: clip-bs")
    f = run_checks(project, pmlr_store)
    assert [x.rule for x in f] == ["cite-matches-claim"] and "Supp.~p.~2" in f[0].fix


def test_wrong_page_suggests_the_supplement_page(pmlr_store, project):
    pmlr_store.add(PMLR_URL)
    write_claims(project, "- id: c\n  source: {key: radford2021learning, page: 1, quote: 'batch size 4096'}\n")
    write_paper(project, r"\cite[p.~1]{radford2021learning} % claim: c")
    f = [x for x in run_checks(project, pmlr_store) if x.rule == "quote-nearby"]
    assert f and "page S2" in f[0].message


def test_paywalled_paper_needs_a_local_pdf(project, monkeypatch, tmp_path):
    store = RefStore(project)
    store._client = FakeClient()
    monkeypatch.setattr(store, "lookup", lambda ref: Found(
        url="https://doi.org/10.1/x", meta={"source": "doi", "title": "Closed Paper", "authors": ["A Smith"],
                                            "year": 2019, "doi": "10.1/x"}, pdf_urls=[]))
    from leafwright import LeafwrightError

    with pytest.raises(LeafwrightError, match="--pdf"):
        store.add("10.1/x")
    assert store.refs() == [] and not list(store.dir.glob("smith2019closed*"))
    local = tmp_path / "mine.pdf"
    local.write_bytes(PAPER)
    r = store.add("10.1/x", pdf=local)
    assert r.status == "added" and r.pages == 2


def test_missing_supplement_is_a_warning(pmlr_store, project):
    r = pmlr_store.add(PMLR_URL)
    pmlr_store.supp_pdf_path(r.key).unlink()
    write_paper(project, r"\cite{radford2021learning}")
    f = run_checks(project, pmlr_store)
    assert [x.rule for x in f] == ["supp-fetched"] and f[0].level == "warning"
