"""Layer 1: values Freshdesk already knows about a ticket.

The requester, the agents, the client company and its other contacts come from Freshdesk, so they
are masked wherever they appear: exact, case-insensitive, whole words, any white space inside a
value, curly and straight apostrophes alike. Exceptions that keep everyday words readable:
* a person's single-word value is matched as written, plus its capitalised and upper-case spelling
  ("May" masks "May" and "MAY", not "may");
* each word of a person's multi-word value (3 letters or more, not a title or a particle such as
  "Dr", "bin" or "dela") is known on its own, by the same rule, because tickets say "Thanks
  Nimal" far more often than "Thanks Nimal Perera";
* a company is also known without its legal suffix ("Acme Lanka (Pvt) Ltd" is also "Acme Lanka"),
  when what is left is two words or six letters.
A phone number is also found by its digits, however the text writes it (see `_digit_spans`). The
allow-list is not applied here (the masker skips a one-word person or company it covers). This
module only produces `Span`s; the values are not kept, cached or logged.
"""

import re
import string
from collections.abc import Iterable
from dataclasses import dataclass

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns._text import normalise

LAYER = 1

_MIN_LENGTH = 2  # a shorter value ("A") would match everywhere
_MIN_PHONE_DIGITS = 7  # a phone with fewer digits is matched as written only
_PHONE_TAIL = 9  # a number is told by its last 9 digits: country code and trunk 0 are ignored

_MIN_ALIAS_LETTERS = 6  # a company's short name needs two words or this many letters
_LEGAL_SUFFIX = re.compile(
    r"[\s,]+(?:\(?(?:pvt|private)\.?\)?[\s,]*)?(?:ltd|limited|plc|inc)\.?$", re.IGNORECASE
)

_MIN_NAME_PART_LETTERS = 3  # a shorter word of a name ("Ng", "Mr") would match too much
# Titles and particles are part of a name but are also everyday words or tokens ("bin", "van").
_NOT_NAME_PARTS = frozenset(
    {
        "mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam", "rev", "eng",
        "bin", "binti", "bint", "ibn", "abu", "van", "von", "der", "den", "del",
        "dela", "della", "dos", "das", "the", "and",
    }
)  # fmt: skip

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
    """Lookarounds that keep a value from matching inside a longer word or address.

    A hyphen is a boundary: "Hi-Kamal Fernando" and "Kamal Fernando-HR" are the name, and a
    hyphenated surname is masked up to the hyphen rather than left in clear whole.
    """
    if kind == "EMAIL":
        return r"(?<![\w.%+-])", r"(?![\w-]|\.\w)"
    before = r"(?<!\w)" if re.match(r"\w", value) else ""
    after = r"(?!\w)" if re.search(r"\w$", value) else ""
    return before, after


def _without_legal_suffix(company: str) -> str | None:
    """The company without its legal suffix (Pvt Ltd, Limited, PLC, Inc), if that is worth using."""
    suffix = _LEGAL_SUFFIX.search(company)
    if suffix is None:
        return None
    name = company[: suffix.start()]
    letters = sum(c.isalpha() for c in name)
    return name if len(name.split()) >= 2 or letters >= _MIN_ALIAS_LETTERS else None


def _is_single_word_person(value: str, kind: Kind) -> bool:
    return kind == "PERSON" and len(value.split()) == 1


def _name_parts(person: str) -> list[str]:
    """The words of a multi-word person that can stand for the person on their own."""
    words = [word.strip(string.punctuation) for word in person.split()]
    if len(words) < 2:
        return []
    return [
        word
        for word in words
        if sum(c.isalpha() for c in word) >= _MIN_NAME_PART_LETTERS
        and word.casefold() not in _NOT_NAME_PARTS
    ]


def _pattern_for(value: str, kind: Kind) -> str:
    before, after = _edges(value, kind)
    if _is_single_word_person(value, kind):
        spellings = dict.fromkeys((value, value.upper(), value[:1].upper() + value[1:]))
        body = "(?-i:" + "|".join(re.escape(s) for s in spellings) + ")"
    else:
        body = r"\s+".join(re.escape(word) for word in value.split())
    return f"{before}{body}{after}"


def _text_spans(text: str, values: Iterable[str], kind: Kind) -> list[Span]:
    """Every value as written; at one position the longest value wins."""
    flat = normalise(text)  # curly apostrophes, odd spaces and dashes folded; same length
    tidy = [_tidy(normalise(v)) for v in values]
    tidy = [v for v in tidy if len(v) >= _MIN_LENGTH]
    if kind == "COMPANY":
        tidy += [alias for v in tidy if (alias := _without_legal_suffix(v))]
    if kind == "PERSON":
        tidy += [part for v in tidy for part in _name_parts(v)]
    unique = {v if _is_single_word_person(v, kind) else v.casefold(): v for v in tidy}
    haystack = " ".join(flat.split()).casefold()
    # Trying only the values the text holds keeps a company with hundreds of contacts fast.
    present = [v for v in unique.values() if not v.isascii() or v.casefold() in haystack]
    alternatives = [_pattern_for(v, kind) for v in sorted(present, key=len, reverse=True)]
    if not alternatives:
        return []
    pattern = re.compile("|".join(alternatives), re.IGNORECASE)
    return [Span(m.start(), m.end(), kind, LAYER) for m in pattern.finditer(flat)]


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
