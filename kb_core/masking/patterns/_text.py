"""Text helper shared by the pattern modules.

Mail clients write "Rs.<no-break space>85,000", "077<en dash>123 4567" and "D<curly quote>Silva".
`normalise` swaps those look-alikes for the ASCII character one for one, so a regex written for
ASCII also fits them and the offsets it finds are valid in the original text.
"""

_SPACES = (
    "\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u202f\u205f\u3000"
    "\u200b\u200c\u200d\u2060\ufeff"  # zero-width characters: invisible, but they split numbers
)
# Direction marks and embeddings (LRM, RLM, ...): common in Dhivehi and Arabic-script copy-paste.
_DIRECTION_MARKS = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
_DASHES = "\u00ad\u2010\u2011\u2012\u2013\u2014\u2015\u2212\uff0d"  # soft and fullwidth hyphens too

# Curly and modifier apostrophes (Word and Outlook "smart quotes"): O'Neil, D'Silva.
_APOSTROPHES = "\u2019\u2018\u02bc"

_TABLE = (
    {ord(c): " " for c in _SPACES + _DIRECTION_MARKS}
    | {ord(c): "-" for c in _DASHES}
    | {ord(c): "'" for c in _APOSTROPHES}
)


def normalise(text: str) -> str:
    """`text` with Unicode spaces as " ", dashes as "-", curly apostrophes as "'"; same length.

    Line breaks stay as they are: the patterns match white space with the regex class for it,
    which already includes CR and LF, so CRLF needs no change.
    """
    return text.translate(_TABLE)
