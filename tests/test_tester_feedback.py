"""Fixes from the first real user's feedback: withdrawn arXiv papers, local PDFs of
papers no index has, ids typed into search, IJCAI links."""

import json

import pytest

from leafwright import LeafwrightError, api
from leafwright.arxiv import ArxivMeta, parse_entries
from leafwright.bib import bibtex
from leafwright.check import run_checks
from leafwright.refs import RefStore
from leafwright.sources import lookup

from conftest import write_paper

pymupdf = pytest.importorskip("pymupdf")

WITHDRAWN_XML = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/2503.22743v2</id><title>Adaptive State Space Model</title>
<published>2025-03-26T21:37:48Z</published><summary>Anomaly detection ...</summary>
<author><name>A Zhang</name></author>
<arxiv:comment>arXiv admin note: This paper has been withdrawn by arXiv due to disputed and unverifiable authorship</arxiv:comment>
</entry></feed>"""


def meta(version: str, comment: str = "") -> ArxivMeta:
    return ArxivMeta(arxiv_id="2503.22743", title="Adaptive State Space Model", authors=["A Zhang"],
                     year="2025", version=version, comment=comment)


def test_withdrawal_is_read_from_the_comment():
    m = parse_entries(WITHDRAWN_XML)[0]
    assert m.version == "v2" and "unverifiable authorship" in m.withdrawal
    assert meta("v1", "12 pages, 3 figures").withdrawal == ""
    assert meta("v1", "").withdrawal == ""
    # Old-style: the abstract is the notice. A paper *about* withdrawal is not one.
    assert ArxivMeta("x", "t", [], "2010", abstract="This paper has been withdrawn by the author.").withdrawal
    assert not ArxivMeta("x", "t", [], "2010", abstract="We study opioid withdrawal symptoms.").withdrawal


@pytest.fixture
def arxiv_versions(monkeypatch):
    versions = {"2503.22743": meta("v2", "withdrawn by arXiv due to disputed authorship"),
                "2503.22743v2": meta("v2", "withdrawn by arXiv due to disputed authorship"),
                "2503.22743v1": meta("v1")}
    monkeypatch.setattr(lookup, "arxiv_metadata", lambda http, i: versions[i])
    monkeypatch.setattr(lookup.openalex, "by_arxiv", lambda client, i: None)


def test_withdrawn_paper_is_refused_with_the_reason(arxiv_versions):
    for ref in ("2503.22743", "2503.22743v2"):
        with pytest.raises(LeafwrightError, match=r"withdrawn.*disputed authorship.*2503\.22743v1"):
            lookup.find_source(ref, None, None)


def test_earlier_version_of_withdrawn_paper_is_marked(arxiv_versions):
    found = lookup.find_source("2503.22743v1", None, None)
    assert found.meta["withdrawn"] == {"version": "v2", "reason": "withdrawn by arXiv due to disputed authorship"}
    assert found.pdf_urls == ["https://arxiv.org/pdf/2503.22743v1"]
    assert any(n.startswith("WITHDRAWN") for n in found.notes)


def test_citing_a_withdrawn_source_warns(project, store):
    m = json.loads(store.meta_path("vaswani2017attention").read_text())
    m["withdrawn"] = {"version": "v8", "reason": "authors found an error"}
    store.meta_path("vaswani2017attention").write_text(json.dumps(m))
    write_paper(project, r"\cite{vaswani2017attention}")
    f = [x for x in run_checks(project, store) if x.rule == "source-withdrawn"]
    assert len(f) == 1 and f[0].level == "warning" and "authors found an error" in f[0].message
    assert api.ref_list(project)[0]["withdrawn"]["version"] == "v8"


def _pdf(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Long-context anomalies in industrial control systems")
    path = tmp_path / "ws.pdf"
    path.write_bytes(doc.tobytes())
    return path


def _no_index(ref):
    raise LeafwrightError(f"no paper titled exactly \"{ref}\"")


def test_unindexed_paper_is_added_from_a_local_pdf(project, tmp_path, monkeypatch):
    store = RefStore(project)
    monkeypatch.setattr(store, "lookup", _no_index)
    title = "On the Application of Time-Series Foundation Models"
    with pytest.raises(LeafwrightError, match="no paper titled"):
        store.add(title)  # without --pdf, still an error
    r = store.add(title, pdf=_pdf(tmp_path),
                  manual={"authors": ["Ann Lowe", "B Fung"], "year": "2026", "venue": "ICML 2026 Workshop"})
    assert r.status == "added" and r.key == "lowe2026application" and r.pages == 1
    assert store.refs()[0].url == "local:lowe2026application"
    bib = bibtex(r.key, store.meta(r.key))
    assert "howpublished = {ICML 2026 Workshop}" in bib and "Ann Lowe and B Fung" in bib
    # Nothing to look up again: sync, even --refresh/--force, keeps it.
    assert [x.status for x in store.sync(refresh=True)] == ["ok"]
    assert [x.status for x in store.sync(force=True)] == ["ok"]
    assert store.add(title).status == "exists"


def test_unindexed_url_needs_a_title(project, tmp_path, monkeypatch):
    store = RefStore(project)
    monkeypatch.setattr(store, "lookup", lambda ref: (_ for _ in ()).throw(LeafwrightError("no PDF link found")))
    url = "https://icml.cc/virtual/2026/71439"
    with pytest.raises(LeafwrightError, match="--title"):
        store.add(url, pdf=_pdf(tmp_path), key="lowe2026application")
    r = store.add(url, pdf=_pdf(tmp_path), key="lowe2026application", manual={"title": "On the Application"})
    assert r.status == "added" and store.refs()[0].url == url


def test_ijcai_links_become_dois():
    assert lookup.ijcai_doi("https://www.ijcai.org/proceedings/2026/0276.pdf") == "10.24963/ijcai.2026/276"
    assert lookup.ijcai_doi("https://www.ijcai.org/proceedings/2024/12") == "10.24963/ijcai.2024/12"
    assert lookup.ijcai_doi("https://www.ijcai.org/") is None


def test_search_looks_up_ids(monkeypatch):
    import leafwright.arxiv as arxiv_mod

    monkeypatch.setattr(arxiv_mod, "arxiv_metadata", lambda http, i: meta("v2", "withdrawn: flaw in proof"))
    rows = api.ref_search("2503.22743")
    assert len(rows) == 1 and rows[0]["ref"] == "2503.22743" and "flaw" in rows[0]["withdrawn"]
    assert api._search_by_id("robust filtering for anomaly detection") is None
