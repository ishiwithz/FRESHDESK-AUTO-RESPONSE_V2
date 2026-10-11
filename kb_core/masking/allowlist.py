"""Allow-list: product terms that must never be masked (module names, headings, UI labels).

Terms come from the guides (built from the database by the caller) and from the hand-kept
`allowlist.txt` that ships next to this file. A detected span is covered when it lies wholly
inside an occurrence of a term in the text, so "Grace" inside "Grace Period" is left alone but
a lone "Grace" is still masked.
"""

import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from kb_core.masking.engine import Span

ALLOWLIST_FILE = Path(__file__).parent / "allowlist.txt"

_WORD = re.compile(r"\w+")
_EDGE_PUNCTUATION = re.compile(r"^\W+|\W+$")


def _is_word_char(char: str) -> bool:
    return char.isalnum() or char == "_"  # the same characters as regex \w


def _clean_term(term: str) -> str:
    """Collapse whitespace and drop punctuation around the term ("Pay Slip:" -> "Pay Slip")."""
    return _EDGE_PUNCTUATION.sub("", " ".join(term.split()))


def _run_starts_back(text: str, pos: int, limit: int) -> Iterator[int]:
    """Offsets where a word starts at or before `pos`, nearest first, at most `limit` of them."""
    found = 0
    i = min(pos, len(text) - 1)
    while i >= 0 and found < limit:
        if _is_word_char(text[i]) and (i == 0 or not _is_word_char(text[i - 1])):
            yield i
            found += 1
        i -= 1


def _term_pattern(term: str) -> re.Pattern[str]:
    body = r"\s+".join(re.escape(word) for word in term.split(" "))
    return re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE)


class Allowlist:
    """Terms indexed by their casefolded first word, so a lookup touches only a few of them."""

    def __init__(self, index: dict[str, list[str]], max_words: int) -> None:
        self._index = index
        self._max_words = max_words
        self._count = sum(len(terms) for terms in index.values())
        self._patterns: dict[str, re.Pattern[str]] = {}

    @classmethod
    def from_terms(cls, terms: Iterable[str]) -> "Allowlist":
        seen: set[str] = set()
        index: dict[str, list[str]] = {}
        max_words = 0
        for raw in terms:
            term = _clean_term(raw)
            first = _WORD.search(term)
            if first is None or term.casefold() in seen:
                continue
            seen.add(term.casefold())
            index.setdefault(first.group().casefold(), []).append(term)
            max_words = max(max_words, len(_WORD.findall(term)))
        return cls(index, max_words)

    def __len__(self) -> int:
        return self._count

    def covers(self, text: str, span: Span) -> bool:
        """True if text[span.start:span.end] lies inside one occurrence of an allow-list term."""
        if span.end <= span.start or not self._index:
            return False
        for start in _run_starts_back(text, span.start, self._max_words):
            word = _WORD.match(text, start)
            if word is None:
                continue
            for term in self._index.get(word.group().casefold(), ()):
                found = self._pattern(term).match(text, start)
                if found is not None and found.end() >= span.end:
                    return True
        return False

    def _pattern(self, term: str) -> re.Pattern[str]:
        pattern = self._patterns.get(term)
        if pattern is None:
            pattern = self._patterns[term] = _term_pattern(term)
        return pattern


def file_terms(path: Path = ALLOWLIST_FILE) -> list[str]:
    """One term per line; blank lines and lines starting with `#` are ignored."""
    terms = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        term = line.strip()
        if term and not term.startswith("#"):
            terms.append(term)
    return terms
