"""Layer 1: values Freshdesk already knows about a ticket.

The requester and the agents (`people`), the client company's other contacts (`contacts`), the
e-mail addresses, phones and the company come from Freshdesk, so they are masked wherever they
appear: whole words, any white space inside a value, curly and straight apostrophes alike, a hyphen
as a boundary. A multi-word value matches ignoring case. Exceptions that keep everyday words
readable:
* a single word (a one-word value, or a word of a person's name) is matched as written, ALL-CAPS
  and Capitalised ("May" masks "May" and "MAY", not "may"; "TISSA" also masks "Tissa"), and in
  lower case too when the language model has no vector for it ("nimesha");
* each word of a person's multi-word name (3 letters or more, not a title or a particle such as
  "Dr", "bin" or "dela") is known on its own, because tickets say "Thanks Nimal" far more often
  than "Thanks Nimal Perera", and so is any run of two or more words of the name on one line
  ("Mark Villanueva" of "Jhun Mark Villanueva"), each word by the single-word rule;
* a word of a name that is an everyday English word ("May", "Mark", "Grace": the masker uses the
  hand-kept `everyday_names.txt`) counts on its own only right after a greeting or a title ("Hi
  Mark", "Ms Grace", "@May"); next to another word of the name it is part of a run;
* other contacts are matched by their whole name only, never by a word of it;
* a one-token name joined by "." or "_" ("kasun.perera", Freshdesk's name for a contact made from
  an e-mail address) is also read as its words;
* a company is also known without its legal suffix ("Acme Lanka (Pvt) Ltd" is also "Acme Lanka"),
  when what is left is two words or six letters.
What the language model knows about a word comes in through `WordRules` (the masker fills them
in from `names`), so this module needs no model. A phone number is also found by its digits,
however the text writes it (see `_digit_spans`). The allow-list is not applied here. This module
only produces `Span`s; the values are not kept, cached or logged.
"""

import re
import string
from collections.abc import Callable, Collection, Iterable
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
_JOINED = re.compile(r"[._]+")  # "kasun.perera", "kasun_perera"
# A greeting or a title right before a word: "Hi Mark", "Thanks, Grace", "Ms May", "@Mark".
_CONTEXT = re.compile(
    r"(?:(?<![\w'])(?:hi|hello|hey|dear|thanks|thank[ \t]+you|attn|mr|mrs|ms|miss|mx|dr|prof"
    r"|sir|madam|ma'am)\.?[ \t]*[,:]?[ \t]*|@)$",
    re.IGNORECASE,
)
_CONTEXT_REACH = 24

_DIGITS = re.compile(r"[0-9]+")
_JOIN = re.compile(r"[ .()-]{1,3}")  # what may sit between two digit groups of one number
_COUNTRY_CODE = re.compile(r"(?:00)?[1-9][0-9]{0,2}")


def _never(word: str) -> bool:
    return False


@dataclass(frozen=True)
class WordRules:
    """What the language model knows about a word (the masker fills these in from `names`)."""

    lower_too: Callable[[str], bool] = _never  # the lower-case spelling is a name too
    everyday: Callable[[str], bool] = _never  # an everyday English word: needs a greeting/title


@dataclass(frozen=True)
class KnownValues:
    people: tuple[str, ...] = ()  # the requester and the agents: names, words and runs of words
    emails: tuple[str, ...] = ()
    phones: tuple[str, ...] = ()
    companies: tuple[str, ...] = ()
    contacts: tuple[str, ...] = ()  # the company's other contacts: whole names only


def _tidy(value: str) -> str:
    return " ".join(value.split())


def person_names(values: Iterable[str]) -> list[str]:
    """The names as matched: tidied, and a one-token name joined by "." or "_" also as words."""
    names = []
    for value in values:
        tidy = _tidy(normalise(value))
        if len(tidy) < _MIN_LENGTH:
            continue
        names.append(tidy)
        words = _JOINED.sub(" ", tidy).strip()
        if " " not in tidy and " " in words:
            names.append(words)
    return list(dict.fromkeys(names))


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


def _is_part(word: str, skip: Collection[str] = ()) -> bool:
    return (
        sum(c.isalpha() for c in word) >= _MIN_NAME_PART_LETTERS
        and word.casefold() not in _NOT_NAME_PARTS
        and word.casefold() not in skip
    )


def _words(person: str) -> list[str]:
    """The words of a name without the punctuation around them ("Ma." is "Ma")."""
    return [w for w in (word.strip(string.punctuation) for word in person.split()) if w]


def _spellings(word: str, rules: WordRules) -> list[str]:
    forms = [word, word.upper(), word.capitalize(), word[:1].upper() + word[1:]]
    if rules.lower_too(word):
        forms.append(word.lower())
    return sorted(dict.fromkeys(forms), key=len, reverse=True)


def _single(word: str, rules: WordRules) -> str:
    """A regex body for one word by the single-word case rule (case-sensitive inside)."""
    return "(?-i:" + "|".join(re.escape(s) for s in _spellings(word, rules)) + ")"


def _whole(value: str, rules: WordRules) -> str:
    """A regex for a whole value: one word by the single-word rule, more words ignoring case."""
    before, after = _edges(value, "PERSON")
    if " " not in value:
        return f"{before}{_single(value, rules)}{after}"
    return before + r"\s+".join(re.escape(word) for word in value.split()) + after


def single_word(word: str, rules: WordRules) -> re.Pattern[str]:
    """One word as the masking matches it (the leak check uses it for one-word forms)."""
    return re.compile(_whole(word, rules), re.IGNORECASE)


def _after_greeting_or_title(flat: str, start: int) -> bool:
    """Whether a greeting or a title stands right before `start` ("Hi ", "Ms ", "@")."""
    return _CONTEXT.search(flat, max(0, start - _CONTEXT_REACH), start) is not None


def _present(word: str, haystack: str) -> bool:
    """Trying only the values the text holds keeps hundreds of contacts fast."""
    return not word.isascii() or word.casefold() in haystack


def _runs(
    flat: str, haystack: str, person: str, rules: WordRules, skip: Collection[str]
) -> list[Span]:
    """Two or more words of one person side by side on a line ("Mark Villanueva")."""
    words = [w for w in dict.fromkeys(_words(person)) if _present(w, haystack)]
    if len(words) < 2:
        return []
    one = "(?:" + "|".join(_single(w, rules) for w in sorted(words, key=len, reverse=True)) + ")"
    pattern = re.compile(rf"(?<!\w){one}(?:[ \t]+{one})+(?!\w)")
    return [
        Span(m.start(), m.end(), "PERSON", LAYER)
        for m in pattern.finditer(flat)
        if any(_is_part(w, skip) for w in m.group().split())
    ]


def _person_spans(
    flat: str,
    people: Iterable[str],
    *,
    parts: bool,
    layer: int,
    rules: WordRules,
    skip: Collection[str] = (),
) -> list[Span]:
    """Every person as written; with `parts`, also their words and runs of words."""
    haystack = " ".join(flat.split()).casefold()
    alternatives: list[str] = []
    everyday: list[str] = []
    spans: list[Span] = []
    for person in people:
        if _present(person, haystack):
            alternatives.append(person)
        if not parts or " " not in person:
            continue
        spans += _runs(flat, haystack, person, rules, skip)
        for word in _words(person):
            if _is_part(word, skip) and _present(word, haystack):
                (everyday if rules.everyday(word) else alternatives).append(word)
    if alternatives:
        unique = sorted(dict.fromkeys(alternatives), key=len, reverse=True)
        pattern = re.compile("|".join(_whole(v, rules) for v in unique), re.IGNORECASE)
        spans += [Span(m.start(), m.end(), "PERSON", LAYER) for m in pattern.finditer(flat)]
    if everyday:
        pattern = re.compile("|".join(_whole(v, rules) for v in dict.fromkeys(everyday)))
        spans += [
            Span(m.start(), m.end(), "PERSON", LAYER)
            for m in pattern.finditer(flat)
            if _after_greeting_or_title(flat, m.start())
        ]
    return [Span(s.start, s.end, s.kind, layer) for s in spans]


def _text_spans(flat: str, values: Iterable[str], kind: Kind) -> list[Span]:
    """E-mail addresses, phones as written and companies; at one position the longest wins."""
    tidy = [_tidy(normalise(v)) for v in values]
    tidy = [v for v in tidy if len(v) >= _MIN_LENGTH]
    if kind == "COMPANY":
        tidy += [alias for v in tidy if (alias := _without_legal_suffix(v))]
    haystack = " ".join(flat.split()).casefold()
    present = {v.casefold(): v for v in tidy if _present(v, haystack)}
    alternatives = []
    for value in sorted(present.values(), key=len, reverse=True):
        before, after = _edges(value, kind)
        alternatives.append(before + r"\s+".join(re.escape(w) for w in value.split()) + after)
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


def _outermost(spans: Iterable[Span]) -> list[Span]:
    """Spans in text order, without those inside an earlier span of the same kind."""
    kept: list[Span] = []
    reach: dict[Kind, int] = {}
    for span in sorted(set(spans), key=lambda s: (s.start, -s.end, s.kind)):
        if reach.get(span.kind, 0) < span.end:
            kept.append(span)
            reach[span.kind] = span.end
    return kept


def find(text: str, known: KnownValues, rules: WordRules | None = None) -> list[Span]:
    """Layer-1 spans in text order; a value found as written and by its digits is one span."""
    rules = rules or WordRules()
    flat = normalise(text)  # curly apostrophes, odd spaces and dashes folded; same length
    spans = (
        _person_spans(flat, person_names(known.people), parts=True, layer=LAYER, rules=rules)
        + _person_spans(flat, person_names(known.contacts), parts=False, layer=LAYER, rules=rules)
        + _text_spans(flat, known.emails, "EMAIL")
        + _text_spans(flat, known.phones, "PHONE")
        + _text_spans(flat, known.companies, "COMPANY")
        + _digit_spans(text, known.phones)
    )
    return _outermost(spans)


def names_of(
    text: str,
    people: Iterable[str],
    *,
    layer: int,
    rules: WordRules | None = None,
    skip: Collection[str] = (),
) -> list[Span]:
    """The people's names, words and runs of words by the rules above, as spans of `layer`.

    The masker uses it for the names it learned in a session (layer 4); `skip` holds words that
    must not stand for a name on their own (stop words).
    """
    flat = normalise(text)
    spans = _person_spans(
        flat, person_names(people), parts=True, layer=layer, rules=rules or WordRules(), skip=skip
    )
    return _outermost(spans)
