"""Layer 1: values Freshdesk already knows about a ticket.

The requester, the agents, the client company and its other contacts come from Freshdesk, so they
are masked wherever they appear: exact, case-insensitive, whole words, any white space inside a
value. A phone number is also found by its digits, however the text writes it (see
`_digit_spans`). The allow-list never applies to this layer. It only produces `Span`s; the values
are not kept, cached or logged.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

LAYER = 1

_MIN_LENGTH = 2  # a shorter value ("A") would match everywhere
_MIN_PHONE_DIGITS = 7  # a phone with fewer digits is matched as written only
_PHONE_TAIL = 9  # a number is told by its last 9 digits: country code and trunk 0 are ignored

_DIGITS = re.compile(r"[0-9]+")
_JOIN = re.compile(r"[ .()-]{1,3}")  # what may sit between two digit groups of one number
_COUNTRY_CODE = re.compile(r"(?:00)?[1-9][0-9]{0,2}")


@dataclass(frozen=True)
class KnownValues:
    people: tuple[str, ...] = ()
    emails: tuple[str, ...] = ()
    phones: tuple[str, ...] = ()
    companies: tuple[str, ...] = ()


def _tidy(value: str) -> str:
    return " ".join(value.split())


def _edges(value: str, kind: Kind) -> tuple[str, str]:
    """Lookarounds that keep a value from matching inside a longer word, name or address."""
    if kind == "EMAIL":
        return r"(?<![\w.%+-])", r"(?![\w-]|\.\w)"
    stop = r"\w" if kind == "PHONE" else r"[\w-]"  # a hyphen joins names: "Perera-Silva"
    before = rf"(?<!{stop})" if re.match(r"\w", value) else ""
    after = rf"(?!{stop})" if re.search(r"\w$", value) else ""
    return before, after


def _text_spans(text: str, values: Iterable[str], kind: Kind) -> list[Span]:
    """Every value as written; at one position the longest value wins."""
    tidy = {_tidy(v).casefold(): _tidy(v) for v in values if len(_tidy(v)) >= _MIN_LENGTH}
    haystack = " ".join(text.split()).casefold()
    # Trying only the values the text holds keeps a company with hundreds of contacts fast.
    present = [v for v in tidy.values() if not v.isascii() or v.casefold() in haystack]
    alternatives = []
    for value in sorted(present, key=len, reverse=True):
        before, after = _edges(value, kind)
        body = r"\s+".join(re.escape(word) for word in value.split())
        alternatives.append(f"{before}{body}{after}")
    if not alternatives:
        return []
    pattern = re.compile("|".join(alternatives), re.IGNORECASE)
    return [Span(m.start(), m.end(), kind, LAYER) for m in pattern.finditer(text)]


class _DigitGroups:
    """The digit groups of a text and which of them are joined into one number."""

    def __init__(self, text: str) -> None:
        self.flat = normalise(text)
        self.spans = [m.span() for m in _DIGITS.finditer(self.flat)]
        self.linked = [False] * len(self.spans)  # linked[i]: groups i-1 and i are one number
        for i in range(1, len(self.spans)):
            gap = _JOIN.fullmatch(self.flat, self.spans[i - 1][1], self.spans[i][0])
            self.linked[i] = gap is not None

    def chain_start(self, last: int, need: int) -> int | None:
        """First group of the shortest chain that ends at `last` and has `need` digits."""
        first = last
        count = self.spans[last][1] - self.spans[last][0]
        while count < need:
            if not self.linked[first]:
                return None
            first -= 1
            count += self.spans[first][1] - self.spans[first][0]
        return first

    def last_digits(self, first: int, last: int, n: int) -> str:
        """The last `n` digits of groups first..last."""
        pieces = []
        for start, stop in reversed(self.spans[first : last + 1]):
            piece = self.flat[max(start, stop - n) : stop]
            pieces.append(piece)
            n -= len(piece)
            if n <= 0:
                break
        return "".join(reversed(pieces))

    def widen(self, first: int, last: int) -> Span:
        """Add a country code in front (if no trunk 0), a "+" and an unmatched bracket."""
        flat = self.flat
        if flat[self.spans[first][0]] != "0" and self.linked[first]:
            before = self.spans[first - 1]
            if _COUNTRY_CODE.fullmatch(flat, before[0], before[1]):
                first -= 1
        start, stop = self.spans[first][0], self.spans[last][1]
        if flat[start - 1 : start] == "+":
            start -= 1
        number = flat[start:stop]
        if number.count(")") > number.count("(") and flat[start - 1 : start] == "(":
            start -= 1
        return Span(start, stop, "PHONE", LAYER)


def _tail(phone: str) -> str | None:
    digits = re.sub(r"[^0-9]", "", phone)
    return digits[-_PHONE_TAIL:] if len(digits) >= _MIN_PHONE_DIGITS else None


def _digit_spans(text: str, phones: Iterable[str]) -> list[Span]:
    """A known phone in any layout: its last 9 digits end a run of digit groups in the text.

    The groups may be joined by spaces, dots, dashes, brackets or no-break spaces, so
    "+94771234567" is found as "0771234567", "077 123 4567" or "94 77 123 4567". A phone with
    fewer than 7 digits is not matched this way, and 7 or 8 digits must all match.
    """
    tails: dict[int, set[str]] = {}  # by length, so each text position is tried 3 times at most
    for tail in map(_tail, phones):
        if tail:
            tails.setdefault(len(tail), set()).add(tail)
    if not tails:
        return []
    groups = _DigitGroups(text)
    spans = []
    for last in range(len(groups.spans)):
        for length, wanted in tails.items():
            first = groups.chain_start(last, length)
            if first is not None and groups.last_digits(first, last, length) in wanted:
                spans.append(groups.widen(first, last))
    return spans


def find(text: str, known: KnownValues) -> list[Span]:
    """Layer-1 spans in text order; a value found as written and by its digits is one span."""
    spans = (
        _text_spans(text, known.people, "PERSON")
        + _text_spans(text, known.emails, "EMAIL")
        + _text_spans(text, known.phones, "PHONE")
        + _text_spans(text, known.companies, "COMPANY")
        + _digit_spans(text, known.phones)
    )
    kept: list[Span] = []
    reach: dict[Kind, int] = {}
    for span in sorted(set(spans), key=lambda s: (s.start, -s.end, s.kind)):
        if reach.get(span.kind, 0) < span.end:  # not inside an earlier span of the same kind
            kept.append(span)
            reach[span.kind] = span.end
    return kept
