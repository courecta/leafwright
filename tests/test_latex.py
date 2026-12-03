from leafwright.latex import scan_file


def scan_text(tmp_path, text):
    f = tmp_path / "main.tex"
    f.write_text(text, encoding="utf-8")
    cites, claims = scan_file(f)
    return [(c.value, c.line) for c in cites], [(c.value, c.line) for c in claims]


def test_cite_variants_and_optional_args(tmp_path):
    cites, _ = scan_text(tmp_path, "\\cite{a}\n\\citep[see][p.~7]{b, c}\n\\citet*{d}\\parencite{e}\n\\nocite{*}")
    assert cites == [("a", 1), ("b", 2), ("c", 2), ("d", 3), ("e", 3)]


def test_commented_cites_are_ignored_but_escaped_percent_is_not_a_comment(tmp_path):
    cites, _ = scan_text(tmp_path, "% \\cite{gone}\n50\\% of runs \\cite{kept}")
    assert cites == [("kept", 2)]


def test_multiline_cite(tmp_path):
    cites, _ = scan_text(tmp_path, "text \\cite{a,\n  b}")
    assert [c[0] for c in cites] == ["a", "b"]


def test_claim_markers(tmp_path):
    _, claims = scan_text(tmp_path, "A sentence. % claim: warmup-steps\nTwo. %claims: x, y\n100\\% claim: no")
    assert claims == [("warmup-steps", 1), ("x", 2), ("y", 2)]
