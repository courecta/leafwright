from leafwright.pages import (
    format_pages,
    locate,
    normalize,
    quote_score,
    read_pages,
    search,
)

from conftest import PAGE_7, PAGE_8


def test_normalize_ignores_ligatures_dashes_case_and_spaces():
    assert normalize("Eﬃcient  Long−Range") == normalize("efficient long-range")
    assert normalize("“quoted”") == normalize('"quoted"')


def test_exact_quote_scores_one_despite_line_breaks():
    assert quote_score("varied the learning rate over the course", PAGE_7) == 1.0


def test_hyphenated_line_break_still_matches():
    assert quote_score("three types of regularization during training", PAGE_7) == 1.0


def test_small_extraction_noise_in_words_passes_threshold():
    # A letter off (as text layers often are) is still found.
    assert quote_score("We used warmup_stepz = 4000.", PAGE_7) >= 0.9


def test_wrong_number_fails_even_when_the_rest_matches():
    # The misremembered-detail case: right sentence, one wrong digit.
    assert quote_score("our big model achieves a BLEU score of 41.8", PAGE_8) < 0.9
    assert quote_score("our big model achieves a BLEU score of 41.0", PAGE_8) == 1.0
    assert quote_score("We used warmup_steps = 400.", PAGE_7) < 0.9
    assert quote_score("We used warmup_steps = 40000.", PAGE_7) < 0.9
    assert quote_score("with β1 = 0.9, β2 = 0.99 and", PAGE_7) < 0.9


def test_unrelated_quote_fails():
    assert quote_score("we train with a batch size of 4096 sequences", PAGE_7) < 0.9


def test_locate_ranks_the_right_page_first():
    pages = {1: "intro text", 7: PAGE_7, 8: PAGE_8}
    assert locate("warmup_steps = 4000", pages)[0] == (7, 1.0)


def test_pages_roundtrip_and_marker_in_text_is_defused(tmp_path):
    texts = ["first page", "second\n=== page 9 ===\nstill second", "third"]
    path = tmp_path / "x.pages.txt"
    path.write_text(format_pages(texts), encoding="utf-8")
    pages = read_pages(path)
    assert sorted(pages) == [1, 2, 3]
    assert "still second" in pages[2]
    assert pages[3] == "third"


def test_search_returns_page_and_snippet():
    hits = search("warmup_steps = 4000", {7: PAGE_7, 8: PAGE_8})
    assert [h[0] for h in hits] == [7]
    assert "4000" in hits[0][1]
