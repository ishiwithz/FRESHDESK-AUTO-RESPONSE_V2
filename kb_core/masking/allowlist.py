"""Allow-list: product terms that must never be masked (module names, headings, UI labels).

Terms come from the guides (`guide_terms` reads them from the database) and from the hand-kept
`allowlist.txt` that ships next to this file. A detected span is covered when it lies wholly
inside an occurrence of a term in the text, so "Grace" inside "Grace Period" is left alone but
a lone "Grace" is still masked.

A single-word term that only the guides give ("Mark", "May", "Grace" as bold UI words, but also
product words such as "Nopay") is weaker for a name (a PERSON or COMPANY span), because such
words are also given names (rulings R-c, final re-review NB-1):
* it never exempts a known value (layer 1) and never cuts the middle of a name;
* it covers a whole one-word name of the name layer (layer 4), so "The Nopay deduction" keeps its
  product word, unless the word is in `names`, the words of the names the session knows
  (the masker adds a word that a greeting, a title or a closing introduces: "Hi Mark,");
* it is cut from the edges of a name of the name layer ("Kasun Wickramage" of "Kasun Wickramage
  Nopay"), again unless it is in `names` or, in a name of two or more words, an everyday given
  name of `everyday_names.txt` ("Grace" of "Grace Wickramasinghe" is her name).
Multi-word terms ("Pass Mark", "Grace Period") and the hand-kept terms, which are product
vocabulary by policy, cover and cut names anywhere.
"""

import re
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import psycopg

from kb_core.masking.engine import Kind, Span
from kb_core.masking.names import is_everyday_name

type Conn = psycopg.Connection[dict[str, Any]]

_NAME_KINDS: frozenset[Kind] = frozenset({"PERSON", "COMPANY"})
_NAME_LAYER = 4

ALLOWLIST_FILE = Path(__file__).parent / "allowlist.txt"

_WORD = re.compile(r"\w+")
_TOKEN = re.compile(r"\S+")
_WORD_START = re.compile(r"(?<!\w)\w+")
_EDGE_PUNCTUATION = re.compile(r"^\W+|\W+$")

_ROOT_HEADING = "peopleshr"  # first part of every guide heading path; says nothing about a screen
_PATH_SEPARATOR = " > "
_SECTION_NUMBER = re.compile(r"^\d+(?:\.\d+)*\.?\s+")  # "8.1 ", "3.3.1. ", "12 "
_BOLD = re.compile(r"\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*")  # Markdown bold; not "** this **"
_MAX_BOLD_WORDS = 6  # a longer bold run is a sentence, not a UI label
_MIN_TERM_LENGTH = 3  # a 1-2 letter term would exempt spans inside ordinary words and names

_ACTIVE_GUIDE_CHUNKS = (
    "SELECT c.heading_path, c.content FROM kb_chunks c "
    "JOIN kb_documents d ON d.id = c.document_id "
    "WHERE c.is_active AND d.status = 'active' AND d.source_type = 'guide'"
)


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

    def __init__(
        self,
        index: dict[str, list[str]],
        max_words: int,
        not_for_names: frozenset[str] = frozenset(),
    ) -> None:
        self._index = index
        self._max_words = max_words
        self._count = sum(len(terms) for terms in index.values())
        self._patterns: dict[str, re.Pattern[str]] = {}
        self._not_for_names = not_for_names  # casefolded single-word guide terms

    @classmethod
    def from_terms(cls, terms: Iterable[str], guide_terms: Iterable[str] = ()) -> "Allowlist":
        """`terms` are hand-kept; `guide_terms` come from the guides (see the module doc)."""
        seen: set[str] = set()
        index: dict[str, list[str]] = {}
        max_words = 0
        trusted: set[str] = set()
        single_guide_words: set[str] = set()
        for source, raws in (("file", terms), ("guide", guide_terms)):
            for raw in raws:
                term = _clean_term(raw)
                first = _WORD.search(term)
                if first is None:
                    continue
                key = term.casefold()
                if source == "file":
                    trusted.add(key)
                elif " " not in term:
                    single_guide_words.add(key)
                if key in seen:
                    continue
                seen.add(key)
                index.setdefault(first.group().casefold(), []).append(term)
                max_words = max(max_words, len(_WORD.findall(term)))
        return cls(index, max_words, frozenset(single_guide_words - trusted))

    def __len__(self) -> int:
        return self._count

    def _strong(self, term: str, span: Span) -> bool:
        """Whether a term counts for a span everywhere: a single-word guide term not for a name."""
        return span.kind not in _NAME_KINDS or term.casefold() not in self._not_for_names

    def _is_weak_word(self, token: str, names: frozenset[str], *, longer: bool = False) -> bool:
        """A single-word guide term that is no word of a name of the session; in a longer name,
        not an everyday given name either ("Grace" of "Grace Wickramasinghe" is her name)."""
        key = _EDGE_PUNCTUATION.sub("", token).casefold()
        if longer and is_everyday_name(key):
            return False
        return key in self._not_for_names and key not in names

    def covers(self, text: str, span: Span, names: frozenset[str] = frozenset()) -> bool:
        """True if text[span.start:span.end] lies inside one occurrence of an allow-list term.

        For a name, a single-word guide term counts only for a whole one-word name of the name
        layer that is not in `names` (see the module doc).
        """
        value = text[span.start : span.end]
        one_word_name = span.layer == _NAME_LAYER and len(value.split()) == 1

        def counts(term: str) -> bool:
            return self._strong(term, span) or (one_word_name and term.casefold() not in names)

        return self._covered(text, span.start, span.end, counts)

    def holds_term(self, text: str, start: int, end: int) -> bool:
        """True if text[start:end] lies inside an occurrence of any term, single-word guide terms
        included (the name layer never grows a name over a product word)."""
        return self._covered(text, start, end, lambda term: True)

    def holds_name_term(self, text: str, start: int, end: int) -> bool:
        """True if text[start:end] lies inside a term that counts against a name: a multi-word or
        a hand-kept term, not a single-word guide term (such words are also given names)."""
        return self._covered(
            text, start, end, lambda term: term.casefold() not in self._not_for_names
        )

    def _covered(self, text: str, start: int, end: int, counts: Callable[[str], bool]) -> bool:
        if end <= start or not self._index:
            return False
        for begin in _run_starts_back(text, start, self._max_words):
            word = _WORD.match(text, begin)
            if word is None:
                continue
            for term in self._index.get(word.group().casefold(), ()):
                if not counts(term):
                    continue
                found = self._pattern(term).match(text, begin)
                if found is not None and found.end() >= end:
                    return True
        return False

    def occurrences(self, text: str, span: Span) -> list[tuple[int, int]]:
        """(start, end) of every term occurrence in `text` that overlaps the span (for a name,
        not those of single-word guide terms)."""
        if span.end <= span.start or not self._index:
            return []
        starts = set(_run_starts_back(text, span.start, self._max_words))
        starts.update(m.start() for m in _WORD_START.finditer(text, span.start, span.end))
        found = []
        for start in starts:
            word = _WORD.match(text, start)
            if word is None:
                continue
            for term in self._index.get(word.group().casefold(), ()):
                if not self._strong(term, span):
                    continue
                found_term = self._pattern(term).match(text, start)
                if found_term is not None and found_term.end() > span.start:
                    found.append((start, found_term.end()))
        return found

    def trim(self, text: str, span: Span, names: frozenset[str] = frozenset()) -> list[Span]:
        """The parts of `span` outside the term occurrences that overlap it (blank parts dropped).

        A span with no term in it comes back unchanged. A name of the name layer also loses the
        single-word guide terms at its edges that are not in `names`; one never cuts its middle
        (see the module doc).
        """
        cuts = sorted(self.occurrences(text, span))
        parts = []
        cursor = span.start
        for start, end in cuts:
            if start > cursor:
                parts.append((cursor, start))
            cursor = max(cursor, end)
        if cursor < span.end:
            parts.append((cursor, span.end))
        kept = [Span(a, b, span.kind, span.layer) for a, b in parts if text[a:b].strip()]
        if span.kind not in _NAME_KINDS or span.layer != _NAME_LAYER or not self._not_for_names:
            return kept if cuts else [span]
        peeled = [p for part in kept if (p := self._peeled(text, part, names)) is not None]
        return [span] if peeled == [span] else peeled

    def _peeled(self, text: str, span: Span, names: frozenset[str]) -> Span | None:
        """`span` without the single-word guide terms at its edges; None if nothing is left."""
        tokens = list(_TOKEN.finditer(text, span.start, span.end))
        first, last = 0, len(tokens)
        longer = len(tokens) > 1
        while first < last and self._is_weak_word(tokens[first].group(), names, longer=longer):
            first += 1
        while last > first and self._is_weak_word(tokens[last - 1].group(), names, longer=longer):
            last -= 1
        if first == last:
            return None
        if first == 0 and last == len(tokens):
            return span
        return Span(tokens[first].start(), tokens[last - 1].end(), span.kind, span.layer)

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


def _usable_term(raw: str) -> str | None:
    """The cleaned term, or None if it is too short or holds no letter ("8.1", "ID", "--")."""
    term = _clean_term(raw)
    if len(term) < _MIN_TERM_LENGTH or not any(char.isalpha() for char in term):
        return None
    return term


def chunk_terms(heading_path: str | None, content: str) -> list[str]:
    """Allow-list terms of one guide chunk: its heading parts and its short bold runs.

    The root "PeoplesHR" and the leading section number ("8.1 Leave Entry" gives "Leave Entry")
    are dropped, and so is any term shorter than 3 characters or without a letter.
    """
    candidates = []
    for part in (heading_path or "").split(_PATH_SEPARATOR):
        part = _SECTION_NUMBER.sub("", part.strip())
        if part.casefold() != _ROOT_HEADING:
            candidates.append(part)
    candidates.extend(run for run in _BOLD.findall(content) if len(run.split()) <= _MAX_BOLD_WORDS)
    usable = (_usable_term(raw) for raw in candidates)
    return [term for term in usable if term is not None]


def guide_terms(conn: Conn) -> list[str]:
    """Module names, headings and bold UI terms of the active guides, sorted, one per spelling."""
    terms: dict[str, str] = {}
    for row in conn.execute("SELECT name FROM modules"):
        term = _usable_term(row["name"])
        if term is not None:
            terms.setdefault(term.casefold(), term)
    for row in conn.execute(_ACTIVE_GUIDE_CHUNKS):
        for term in chunk_terms(row["heading_path"], row["content"]):
            terms.setdefault(term.casefold(), term)
    return sorted(terms.values())
