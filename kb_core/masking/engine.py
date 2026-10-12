"""Span engine: the kinds of personal data, the `Span` the layers produce, and the numbering.

The layers that find personal data (known values, patterns, names, catch-all) only produce
`Span`s; the masker (`masker.py`) decides which spans win and writes the placeholders. This
module gives every distinct value a stable `<KIND_N>` placeholder. It never logs or stores the
original values; the mapping lives only in a `Numbering` object.
"""

import re
from collections.abc import Mapping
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

KINDS: tuple[Kind, ...] = get_args(Kind.__value__)

# Numbers are capped at 6 digits so a hostile "<PERSON_9999...>" is never read as a placeholder.
PLACEHOLDER_RE = re.compile(rf"<(?P<kind>{'|'.join(KINDS)})_(?P<n>\d{{1,6}})>")

_WORD = re.compile(r"\w+")
_NOT_DIGIT = re.compile(r"\D")


@dataclass(frozen=True)
class Span:
    """A detected piece of personal data: text[start:end], found by `layer` (1 = strongest)."""

    start: int
    end: int
    kind: Kind
    layer: int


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
