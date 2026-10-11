"""Span engine: resolve overlapping detections, number placeholders, apply them to text.

The layers that find personal data (known values, patterns, names, catch-all) only produce
`Span`s. This module decides which spans win, gives every distinct value a stable
`<KIND_N>` placeholder and writes the placeholders into the text. It never logs or stores
the original values; the mapping lives only in a `Numbering` object.
"""

import re
from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, get_args

type Kind = Literal[
    "PERSON",
    "EMAIL",
    "PHONE",
    "NATIONAL_ID",
    "EMPLOYEE_ID",
    "AMOUNT",
    "COMPANY",
    "DOB",
    "NUMBER",
]

_KINDS: tuple[Kind, ...] = get_args(Kind.__value__)

# Numbers are capped at 6 digits so a hostile "<PERSON_9999...>" is never read as a placeholder.
PLACEHOLDER_RE = re.compile(rf"<(?P<kind>{'|'.join(_KINDS)})_(?P<n>\d{{1,6}})>")

_WORD = re.compile(r"\w+")
_NOT_DIGIT = re.compile(r"\D")


@dataclass(frozen=True)
class Span:
    """A detected piece of personal data: text[start:end], found by `layer` (1 = strongest)."""

    start: int
    end: int
    kind: Kind
    layer: int


def _check_bounds(span: Span, text: str) -> None:
    if span.start < 0 or span.end > len(text):
        raise ValueError(f"span {span.start}:{span.end} is outside the text (length {len(text)})")


def _overlaps(starts: list[int], ends: list[int], start: int, end: int) -> bool:
    """True if [start, end) overlaps any of the sorted, non-overlapping ranges."""
    i = bisect_left(starts, start)
    if i > 0 and ends[i - 1] > start:
        return True
    return i < len(starts) and starts[i] < end


def resolve(spans: Iterable[Span], text: str) -> list[Span]:
    """Keep non-overlapping spans, sorted by start.

    A span that overlaps an existing `<KIND_N>` placeholder in `text` at all is dropped. When
    spans overlap each other the lower layer wins, then the longer span, then the earlier start.
    """
    ph_starts: list[int] = []
    ph_ends: list[int] = []
    for m in PLACEHOLDER_RE.finditer(text):
        ph_starts.append(m.start())
        ph_ends.append(m.end())

    candidates = []
    for span in spans:
        _check_bounds(span, text)
        if span.start < span.end and not _overlaps(ph_starts, ph_ends, span.start, span.end):
            candidates.append(span)
    candidates.sort(key=lambda s: (s.layer, s.start - s.end, s.start, s.kind))

    kept: list[Span] = []
    starts: list[int] = []
    ends: list[int] = []
    for span in candidates:
        if _overlaps(starts, ends, span.start, span.end):
            continue
        i = bisect_left(starts, span.start)
        kept.insert(i, span)
        starts.insert(i, span.start)
        ends.insert(i, span.end)
    return kept


def _normalise(kind: Kind, value: str) -> str:
    collapsed = " ".join(value.split()).casefold()
    if kind == "PHONE":
        return _NOT_DIGIT.sub("", collapsed) or collapsed
    return collapsed


def _words(value: str) -> frozenset[str]:
    return frozenset(_WORD.findall(value))


class Numbering:
    """Gives every distinct value of a kind one placeholder, consistent across texts.

    Values are compared case-insensitively with whitespace collapsed; phone numbers by their
    digits only; a person's value whose words all appear in an already numbered person's value
    ("nimal" after "Nimal Perera") reuses that person's number.
    """

    def __init__(self) -> None:
        self._last: dict[str, int] = {}
        self._by_key: dict[tuple[str, str], str] = {}
        self._people: list[tuple[frozenset[str], str]] = []
        self._mapping: dict[str, str] = {}
        self._view: Mapping[str, str] = MappingProxyType(self._mapping)

    @property
    def mapping(self) -> Mapping[str, str]:
        """Read-only view: placeholder -> the first surface form that received it."""
        return self._view

    def reserve(self, text: str) -> None:
        """Mark the placeholders already present in `text` as used, so new ones skip them."""
        for m in PLACEHOLDER_RE.finditer(text):
            kind = m["kind"]
            self._last[kind] = max(self._last.get(kind, 0), int(m["n"]))

    def placeholder(self, kind: Kind, value: str, *, exact: bool = False) -> str:
        """The placeholder of `value`, new if it has none yet.

        `exact` is for a name word that more than one person has ("Nimal" for "Nimal Perera" and
        "Nimal Silva"): it never takes a fuller name's placeholder, and no later name takes its.
        """
        key = _normalise(kind, value)
        known = self._by_key.get((kind, key))
        if known is not None:
            return known
        words = _words(key) if kind == "PERSON" and not exact else frozenset()
        if words:
            for person_words, existing in self._people:
                if words <= person_words:
                    self._by_key[(kind, key)] = existing
                    return existing
        number = self._last.get(kind, 0) + 1
        self._last[kind] = number
        placeholder = f"<{kind}_{number}>"
        self._by_key[(kind, key)] = placeholder
        self._mapping[placeholder] = value
        if words:
            self._people.append((words, placeholder))
        return placeholder


def apply(text: str, spans: Sequence[Span], numbering: Numbering) -> str:
    """Replace each span with its placeholder. `spans` must come from `resolve()`."""
    parts: list[str] = []
    cursor = 0
    for span in spans:
        _check_bounds(span, text)
        if span.start < cursor or span.end <= span.start:
            raise ValueError("spans must be non-empty, sorted and apart; use resolve() first")
        parts.append(text[cursor : span.start])
        parts.append(numbering.placeholder(span.kind, text[span.start : span.end]))
        cursor = span.end
    parts.append(text[cursor:])
    return "".join(parts)
