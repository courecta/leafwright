from leafwright.check import run_checks

from conftest import write_claims, write_paper

GOOD_CLAIMS = """\
- id: warmup-steps
  text: The base model uses 4000 warmup steps.
  source:
    key: vaswani2017attention
    page: 7
    quote: "warmup_steps = 4000"
"""


def rules(findings, level=None):
    return [f.rule for f in findings if level is None or f.level == level]


def test_clean_project_passes(project, store):
    write_paper(project, "We use 4000 warmup steps~\\cite[p.~7]{vaswani2017attention}. % claim: warmup-steps")
    write_claims(project, GOOD_CLAIMS)
    assert run_checks(project, store) == []


def test_fresh_init_passes(project):
    assert run_checks(project) == []


def test_unknown_cite_key_is_an_error(project, store):
    write_paper(project, "As shown~\\cite{devlin2019bert}.")
    f = run_checks(project, store)
    assert rules(f, "error") == ["cite-resolves"]
    assert f[0].file == "paper/main.tex" and f[0].line == 3


def test_missing_pdf_is_an_error(project, store):
    write_paper(project, "\\cite{vaswani2017attention}")
    store.pdf_path("vaswani2017attention").unlink()
    assert rules(run_checks(project, store), "error") == ["cite-resolves"]


def test_misremembered_number_fails(project, store):
    write_paper(project, "% claim: bleu-fr")
    write_claims(project, """\
- id: bleu-fr
  source: {key: vaswani2017attention, page: 8, quote: "big model achieves a BLEU score of 41.8"}
""")
    f = run_checks(project, store)
    assert rules(f, "error") == ["quote-on-page"]
    assert "a number in the quote is not" in f[0].message


def test_quote_not_on_page_at_all(project, store):
    write_paper(project, "% claim: x")
    write_claims(project, "- id: x\n  source: {key: vaswani2017attention, page: 7, quote: 'we pretrain on a large web corpus'}\n")
    f = run_checks(project, store)
    assert rules(f, "error") == ["quote-on-page"]
    assert "quote not found on page 7" in f[0].message


def test_right_quote_wrong_page_is_a_warning_with_the_page(project, store):
    write_paper(project, "% claim: warmup-steps")
    write_claims(project, GOOD_CLAIMS.replace("page: 7", "page: 3"))
    f = run_checks(project, store)
    assert rules(f) == ["quote-nearby"]
    assert "page 7" in f[0].message


def test_too_short_quote_is_rejected(project, store):
    write_paper(project, "% claim: n")
    write_claims(project, "- id: n\n  source: {key: vaswani2017attention, page: 7, quote: '4000'}\n")
    assert rules(run_checks(project, store), "error") == ["quote-on-page"]


def test_claim_citing_unknown_source(project, store):
    write_paper(project, "% claim: x")
    write_claims(project, "- id: x\n  source: {key: nobody2020, page: 1, quote: 'a long enough quote here'}\n")
    assert rules(run_checks(project, store), "error") == ["quote-on-page"]


def test_hand_edited_bib_is_an_error(project, store):
    project.bib_path.write_text(project.bib_path.read_text() + "\n@misc{extra, title={x}}\n")
    assert rules(run_checks(project, store), "error") == ["bib-generated"]


def test_markers_and_claims_must_match(project, store):
    write_paper(project, "Text. % claim: undocumented")
    write_claims(project, GOOD_CLAIMS)
    f = run_checks(project, store)
    assert sorted(rules(f, "warning")) == ["claim-marked", "claim-marked"]
    assert rules(f, "error") == []


def test_duplicate_claim_ids_are_an_error(project, store):
    write_paper(project, "% claim: warmup-steps")
    write_claims(project, GOOD_CLAIMS + GOOD_CLAIMS)
    assert rules(run_checks(project, store), "error") == ["claim-marked"]


def test_invalid_yaml_is_reported_not_raised(project, store):
    write_claims(project, "- id: [unclosed\n")
    assert rules(run_checks(project, store), "error") == ["claim-marked"]
