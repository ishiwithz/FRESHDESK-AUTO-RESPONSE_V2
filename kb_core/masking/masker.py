"""PiiMasker: the five masking layers behind one call, with a MaskSession per ticket.

Layers (spec section 6): 1 known Freshdesk values, 2 common patterns, 3 per-client patterns,
4 names (Presidio), 5 the catch-all for long digit runs. A session keeps the numbering across the
parts of one ticket (subject, body, replies), so "Nimal Perera" is `<PERSON_1>` everywhere, and it
keeps the mapping placeholder -> original in memory only, to unmask a draft locally and to check
a model's output for leaks. The mapping is never stored, logged or sent; log lines name kinds and
counts, never values.

The allow-list (module names, guide headings, UI labels) exempts layers 2 to 5. Layer 1 is
always masked, with one exception: a one-word known person or company that the allow-list covers
("Payroll", "HR") is left alone, or a contact with that name would hide the product term
everywhere. A multi-word known value is never exempt.
"""

import logging
import re
import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import psycopg

from kb_core.config import Settings, get_settings
from kb_core.masking.allowlist import Allowlist, file_terms, guide_terms
from kb_core.masking.client_patterns import find as find_client_patterns
from kb_core.masking.client_patterns import load as load_client_patterns
from kb_core.masking.engine import PLACEHOLDER_RE, Kind, Numbering, Span, apply, resolve
from kb_core.masking.known import KnownValues
from kb_core.masking.known import find as find_known
from kb_core.masking.names import find as find_names
from kb_core.masking.patterns import CATCH_ALL, COMMON
from kb_core.masking.types import MaskedText, issue_masked_text

type Conn = psycopg.Connection[dict[str, Any]]

log = logging.getLogger(__name__)

_NAME_KINDS: frozenset[Kind] = frozenset({"PERSON", "COMPANY"})


def _key(value: str) -> str:
    return " ".join(value.split()).casefold()


def _literal(value: str) -> re.Pattern[str]:
    """The value as written: any white space between its words, whole words only, any case."""
    body = r"\s+".join(re.escape(word) for word in value.split())
    before = r"(?<!\w)" if re.match(r"\w", value) else ""
    after = r"(?!\w)" if re.search(r"\w$", value) else ""
    return re.compile(f"{before}{body}{after}", re.IGNORECASE)


def _kinds(spans: Sequence[Span]) -> dict[str, int]:
    return dict(Counter(span.kind for span in spans))


@dataclass(frozen=True)
class Leak:
    """Personal data found in a text that should be clean. `repr` shows the kind only."""

    kind: Kind
    value: str = field(repr=False)


class MaskSession:
    """Masks the texts of one ticket with one numbering. Not thread-safe; make one per ticket."""

    def __init__(
        self,
        allowlist: Allowlist,
        client_patterns: Sequence[re.Pattern[str]] = (),
        known: KnownValues | None = None,
    ) -> None:
        self._allowlist = allowlist
        self._client_patterns = tuple(client_patterns)
        self._known = known
        self._numbering = Numbering()
        self._masked_forms: dict[tuple[Kind, str], str] = {}  # every written form we replaced
        self._literals: dict[str, re.Pattern[str]] = {}

    @property
    def mapping(self) -> Mapping[str, str]:
        """Read-only: placeholder -> the first form that received it. Never log or send it."""
        return self._numbering.mapping

    def mask(self, text: str) -> MaskedText:
        """The text with every personal value replaced; numbering carries over between calls."""
        if not text.strip():
            return issue_masked_text(text)
        self._numbering.reserve(text)  # a "<PERSON_1>" already in the text keeps its meaning
        spans = resolve(self._known_spans(text) + self._pattern_spans(text, names=True), text)
        for span in spans:
            form = text[span.start : span.end]
            self._masked_forms.setdefault((span.kind, _key(form)), form)
        log.debug("text masked", extra={"spans": len(spans), "kinds": _kinds(spans)})
        return issue_masked_text(apply(text, spans, self._numbering))

    def unmask(self, text: str) -> str:
        """Put the originals back for the placeholders of this session; others stay as they are."""
        mapping = self._numbering.mapping
        return PLACEHOLDER_RE.sub(lambda m: mapping.get(m.group(), m.group()), text)

    def find_leaks(self, text: str) -> list[Leak]:
        """Personal data in `text`, a model's output, before it is unmasked.

        Reports every value this session replaced that appears in the text (found directly,
        ignoring case, so a value next to a placeholder cannot hide), and every span layers 1, 2
        and 5 would mask outside the placeholders. De-duplicated by kind and value.
        """
        found: dict[tuple[Kind, str], Leak] = {}

        def add(kind: Kind, value: str) -> None:
            found.setdefault((kind, _key(value)), Leak(kind, value))

        for (kind, _), form in self._masked_forms.items():
            for match in self._literal(form).finditer(text):
                add(kind, match.group())
        patterns = self._pattern_spans(text, names=False, client=False)
        for span in resolve(self._known_spans(text) + patterns, text):
            add(span.kind, text[span.start : span.end])
        if found:
            kinds = dict(Counter(leak.kind for leak in found.values()))
            log.warning(
                "leak check found personal data", extra={"leaks": len(found), "kinds": kinds}
            )
        return list(found.values())

    def _literal(self, form: str) -> re.Pattern[str]:
        pattern = self._literals.get(form)
        if pattern is None:
            pattern = self._literals[form] = _literal(form)
        return pattern

    def _known_spans(self, text: str) -> list[Span]:
        if self._known is None:
            return []
        return [s for s in find_known(text, self._known) if not self._is_product_word(text, s)]

    def _is_product_word(self, text: str, span: Span) -> bool:
        """A one-word known person or company that the allow-list covers (see module doc)."""
        value = text[span.start : span.end]
        return (
            span.kind in _NAME_KINDS
            and len(value.split()) == 1
            and self._allowlist.covers(text, span)
        )

    def _pattern_spans(self, text: str, *, names: bool, client: bool = True) -> list[Span]:
        """Layers 2 and 5, and 3 and 4 unless switched off, minus what the allow-list covers."""
        spans = [span for module in COMMON for span in module.find(text)]
        if client:
            spans += find_client_patterns(text, self._client_patterns)
        if names:
            spans += find_names(text)
        spans += CATCH_ALL.find(text)
        return [span for span in spans if not self._allowlist.covers(text, span)]


class PiiMasker:
    """The masker. `mask` is a one-off session; `session` is one ticket with its known values."""

    def __init__(
        self,
        allowlist: Allowlist,
        client_patterns: Mapping[int, tuple[re.Pattern[str], ...]] | None = None,
    ) -> None:
        self._allowlist = allowlist
        self._client_patterns = dict(client_patterns or {})

    def mask(self, text: str) -> MaskedText:
        """Mask one text with no known values (satisfies `Masker`)."""
        return self.session().mask(text)

    def session(
        self, known: KnownValues | None = None, company_id: int | None = None
    ) -> MaskSession:
        patterns = self._client_patterns.get(company_id, ()) if company_id is not None else ()
        return MaskSession(self._allowlist, patterns, known)


_cache: dict[bool, PiiMasker] = {}  # by "built with a database connection"
_cache_lock = threading.Lock()


def _client_patterns_for(settings: Settings) -> dict[int, tuple[re.Pattern[str], ...]]:
    path = settings.masking_client_patterns_file
    if path is not None and not path.is_file():
        raise ValueError(
            "MASKING_CLIENT_PATTERNS_FILE is set but the file does not exist; "
            "fix the setting or remove it."
        )
    return load_client_patterns(path)


def _build(conn: Conn | None, settings: Settings | None) -> PiiMasker:
    settings = settings or get_settings()
    terms = file_terms()
    if conn is not None:
        terms += guide_terms(conn)
    return PiiMasker(Allowlist.from_terms(terms), _client_patterns_for(settings))


def get_masker(conn: Conn | None = None, *, settings: Settings | None = None) -> PiiMasker:
    """The masker of this process, built on first use and then reused.

    With a connection the allow-list holds the file terms and the terms of the guides in the
    database; without one, the file terms only. The first call of each kind decides: later
    guides or settings need a restart (or `clear_masker_cache`). The client patterns come from
    `settings.masking_client_patterns_file`; a file that is set but missing is an error.
    """
    key = conn is not None
    with _cache_lock:
        masker = _cache.get(key)
        if masker is None:
            masker = _cache[key] = _build(conn, settings)
    return masker


def clear_masker_cache() -> None:
    """Forget the cached maskers (for tests, and after the guides or settings change)."""
    with _cache_lock:
        _cache.clear()
