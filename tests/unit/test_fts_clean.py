from kb_core.search import clean_fts_text


def test_hyphens_inside_words_are_kept() -> None:
    assert clean_fts_text("check-in on 2026-10-06") == "check-in on 2026-10-06"


def test_loose_dashes_and_quotes_are_removed() -> None:
    assert "-" not in clean_fts_text("team - leave (-2) a -b")
    assert '"' not in clean_fts_text('24" wide')
