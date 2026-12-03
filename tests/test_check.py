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
    write_paper(project, "\\cite[p.~8]{vaswani2017attention} % claim: bleu-fr")
    write_claims(project, """\
- id: bleu-fr
  source: {key: vaswani2017attention, page: 8, quote: "big model achieves a BLEU score of 41.8"}
""")
    f = run_checks(project, store)
    assert rules(f, "error") == ["quote-on-page"]
    assert "a number in the quote is not" in f[0].message


def test_quote_not_on_page_at_all(project, store):
    write_paper(project, "\\cite[p.~7]{vaswani2017attention} % claim: x")
    write_claims(project, "- id: x\n  source: {key: vaswani2017attention, page: 7, quote: 'we pretrain on a large web corpus'}\n")
    f = run_checks(project, store)
    assert rules(f, "error") == ["quote-on-page"]
    assert "quote not found on page 7" in f[0].message


def test_right_quote_wrong_page_is_a_warning_with_the_page(project, store):
    write_paper(project, "\\cite[p.~3]{vaswani2017attention} % claim: warmup-steps")
    write_claims(project, GOOD_CLAIMS.replace("page: 7", "page: 3"))
    f = run_checks(project, store)
    assert rules(f) == ["quote-nearby"]
    assert "page 7" in f[0].message


def test_too_short_quote_is_rejected(project, store):
    write_paper(project, "\\cite[p.~7]{vaswani2017attention} % claim: n")
    write_claims(project, "- id: n\n  source: {key: vaswani2017attention, page: 7, quote: '4000'}\n")
    assert rules(run_checks(project, store), "error") == ["quote-on-page"]


def test_claim_citing_unknown_source(project, store):
    write_paper(project, "% claim: x")
    write_claims(project, "- id: x\n  source: {key: nobody2020, page: 1, quote: 'a long enough quote here'}\n")
    assert "quote-on-page" in rules(run_checks(project, store), "error")


def test_hand_edited_bib_is_an_error(project, store):
    project.bib_path.write_text(project.bib_path.read_text() + "\n@misc{extra, title={x}}\n")
    assert rules(run_checks(project, store), "error") == ["bib-generated"]


def test_markers_and_claims_must_match(project, store):
    write_paper(project, "Text. % claim: undocumented")
    write_claims(project, GOOD_CLAIMS)
    f = run_checks(project, store)
    # A marker with no entry is an error (the sentence claims evidence that doesn't exist);
    # an entry the paper never uses is only a warning.
    assert rules(f, "error") == ["claim-marked"] and rules(f, "warning") == ["claim-marked"]


def test_duplicate_claim_ids_are_an_error(project, store):
    write_paper(project, "\\cite[p.~7]{vaswani2017attention} % claim: warmup-steps")
    write_claims(project, GOOD_CLAIMS + GOOD_CLAIMS)
    assert rules(run_checks(project, store), "error") == ["claim-marked"]


def test_invalid_yaml_is_reported_not_raised(project, store):
    write_claims(project, "- id: [unclosed\n")
    assert rules(run_checks(project, store), "error") == ["claim-marked"]


# -- sentences against their claims ------------------------------------------------------

BLEU_CLAIM = """\
- id: bleu-fr
  source: {key: vaswani2017attention, page: 8, quote: "our big model achieves a BLEU score of 41.0"}
"""


def test_number_in_sentence_must_be_in_the_quote(project, store):
    write_claims(project, BLEU_CLAIM)
    write_paper(project, r"The big model scores 41.0 BLEU~\cite[p.~8]{vaswani2017attention}. % claim: bleu-fr")
    assert run_checks(project, store) == []
    # The misremembered detail, one step downstream: the quote is right, the sentence isn't.
    write_paper(project, r"The big model scores 41.8 BLEU~\cite[p.~8]{vaswani2017attention}. % claim: bleu-fr")
    f = run_checks(project, store)
    assert rules(f) == ["sentence-matches-claim"] and "`41.8`" in f[0].message and f[0].line == 3


def test_numbers_across_a_multiline_sentence(project, store):
    write_claims(project, BLEU_CLAIM)
    write_paper(project, "On English-to-French, the big model\nscores 44.1 BLEU~\\cite[p.~8]{vaswani2017attention}.\n"
                         "Its score is 41.0. % claim: bleu-fr")
    f = run_checks(project, store)
    assert rules(f) == ["sentence-matches-claim"] and "`44.1`" in f[0].message


def test_sentence_must_cite_the_claim_on_its_page(project, store):
    write_claims(project, BLEU_CLAIM)
    write_paper(project, "The big model scores 41.0 BLEU. % claim: bleu-fr")
    f = run_checks(project, store)
    assert rules(f) == ["cite-matches-claim"] and "doesn't cite it" in f[0].message
    write_paper(project, r"The big model scores 41.0 BLEU~\cite[p.~2]{vaswani2017attention}. % claim: bleu-fr")
    f = run_checks(project, store)
    assert rules(f) == ["cite-matches-claim"] and "p.2" in f[0].message and "p.8" in f[0].message


def test_cited_numbers_without_a_claim_are_flagged(project, store):
    write_paper(project, r"The model was trained on 16 TPUs~\cite{vaswani2017attention}.")
    f = run_checks(project, store)
    assert rules(f) == ["fact-unmarked"] and "16" in f[0].message
    write_paper(project, r"Released in 2017~\cite{vaswani2017attention}. % leafwright: literal")
    assert run_checks(project, store) == []


def test_references_and_model_names_are_not_facts(project, store):
    write_paper(project, r"As Table~3 and Section~5.2 show, GPT-2 differs from the model of~\cite[p.~9]{vaswani2017attention}.")
    assert run_checks(project, store) == []


def test_literal_marker_allows_a_number_the_quote_lacks(project, store):
    write_claims(project, BLEU_CLAIM)
    write_paper(project, r"On WMT 2014, the big model scores 41.0~\cite[p.~8]{vaswani2017attention}. % claim: bleu-fr % leafwright: literal")
    assert run_checks(project, store) == []


ITERS_CLAIM = """\
- id: r-iters
  source: {key: vaswani2017attention, page: 7, quote: "We train for 60 \\u00d7 104 iterations"}
"""


def test_exponents_compare_the_way_pdf_text_flattens_them(project, store):
    from conftest import PAGE_7, add_fake_ref  # noqa: F401
    pages = store.pages("vaswani2017attention")
    pages[7] += "\nWe train for 60 × 104 iterations."
    from leafwright.pages import format_pages
    store.pages_path("vaswani2017attention").write_text(format_pages([pages[i] for i in sorted(pages)]))
    write_claims(project, ITERS_CLAIM)
    for written in (r"$60\times10^4$", r"$60 \times 10^{4}$"):
        write_paper(project, rf"We train for {written} iterations~\cite[p.~7]{{vaswani2017attention}}. % claim: r-iters")
        assert run_checks(project, store) == [], written
    write_paper(project, r"We train for $60\times10^5$ iterations~\cite[p.~7]{vaswani2017attention}. % claim: r-iters")
    assert rules(run_checks(project, store)) == ["sentence-matches-claim"]


def test_constants_in_code_must_match_their_claim(project, store):
    write_claims(project, GOOD_CLAIMS)
    write_paper(project, "We use 4000 warmup steps~\\cite[p.~7]{vaswani2017attention}. % claim: warmup-steps")
    code = project.root / "code" / "train.py"
    code.write_text("WARMUP = 4000  # claim: warmup-steps\nLR = 0.001\n")
    assert run_checks(project, store) == []
    code.write_text("WARMUP = 4000  # p.7 says 4000 (not 3999)  # claim: warmup-steps\n")
    assert run_checks(project, store) == []  # numbers in comments don't count
    code.write_text("WARMUP = 4e3  # claim: warmup-steps\n")  # 4e3 prints as "4", not on the page
    assert rules(run_checks(project, store)) == ["code-matches-claim"]
    code.write_text("WARMUP = 8000  # claim: warmup-steps\n")
    f = run_checks(project, store)
    assert rules(f) == ["code-matches-claim"] and f[0].file == "code/train.py" and f[0].line == 1
    code.write_text("WARMUP = 4000  # claim: no-such-claim\n")
    assert rules(run_checks(project, store), "error") == ["claim-marked"]


def test_a_claim_used_only_in_code_counts_as_used(project, store):
    write_claims(project, GOOD_CLAIMS)
    (project.root / "code" / "train.py").write_text("WARMUP = 4000  # claim: warmup-steps\n")
    assert run_checks(project, store) == []
