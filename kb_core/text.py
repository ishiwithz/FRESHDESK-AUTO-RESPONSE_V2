"""Small text helpers shared by the guide ingestor and the search (kb_core imports no service)."""

_TYPOGRAPHY = {
    0x2018: "'",  # curly single quotes
    0x2019: "'",
    0x201C: '"',  # curly double quotes
    0x201D: '"',
    0x2010: "-",  # hyphen, non-breaking hyphen, en dash, em dash, minus sign
    0x2011: "-",
    0x2013: "-",
    0x2014: "-",
    0x2212: "-",
    0x00A0: " ",  # no-break space
    0x2026: "...",  # ellipsis
}
_MARKUP = str.maketrans("", "", "#*_`|")


def normalise_typography(text: str) -> str:
    """Curly quotes, dashes, no-break space and ellipsis become their plain ASCII forms."""
    return text.translate(_TYPOGRAPHY)


def normalise_heading_text(text: str) -> str:
    """Comparison form: typography straightened, markup removed, lower case, one space."""
    straight = normalise_typography(text).translate(_MARKUP)
    return " ".join(straight.casefold().split())
