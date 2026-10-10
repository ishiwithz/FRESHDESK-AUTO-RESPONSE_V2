from kb_core.text import normalise_heading_text, normalise_typography

APOS = "\N{RIGHT SINGLE QUOTATION MARK}"
LSQ = "\N{LEFT SINGLE QUOTATION MARK}"
LDQ = "\N{LEFT DOUBLE QUOTATION MARK}"
RDQ = "\N{RIGHT DOUBLE QUOTATION MARK}"
EN = "\N{EN DASH}"
EM = "\N{EM DASH}"


def test_typography_straightened() -> None:
    text = f"can{APOS}t {LSQ}x{APOS} {LDQ}y{RDQ} a{EN}b{EM}c"
    assert normalise_typography(text) == "can't 'x' \"y\" a-b-c"


def test_typography_also_covers_hyphen_variants_nbsp_and_ellipsis() -> None:
    text = (
        "a\N{HYPHEN}b\N{NON-BREAKING HYPHEN}c\N{MINUS SIGN}d"
        "\N{NO-BREAK SPACE}e\N{HORIZONTAL ELLIPSIS}"
    )
    assert normalise_typography(text) == "a-b-c-d e..."


def test_plain_text_is_unchanged() -> None:
    assert normalise_typography("Plain text - it's fine.") == "Plain text - it's fine."


def test_heading_text_is_comparison_form() -> None:
    assert normalise_heading_text(f"## **2.1 Leave{EN}Types**  `x` |") == "2.1 leave-types x"
