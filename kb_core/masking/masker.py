"""PiiMasker: the five masking layers behind one call, with a MaskSession per ticket.

Layers (spec section 6): 1 known Freshdesk values, 2 common patterns, 3 per-client patterns,
4 names (Presidio), 5 the catch-all for long digit runs. A session keeps the numbering across the
parts of one ticket (subject, body, replies), so "Nimal Perera" is `<PERSON_1>` everywhere, and it
keeps the mapping placeholder -> original in memory only, to unmask a draft locally and to check
a model's output for leaks. The mapping is never stored, logged or sent; log lines name kinds and
counts, never values.

The allow-list (module names, guide headings, UI labels) exempts layers 2 to 5. A name span of
layer 4 that runs into an allow-listed term is cut back to the words outside it. Layer 1 is
always masked, with one exception: a one-word known person or company that the allow-list covers
("Payroll", "HR") is left alone, or a contact with that name would hide the product term
everywhere. A multi-word known value is never exempt, and a single-word term that only the guides
give never exempts or cuts a name (see `allowlist`).

Overlaps are settled group by group (`_resolve`): the lower layer wins, then the longer span, then
the earlier one, and the loser keeps the part nothing else covers, so no detected digit or letter
is left in clear. Before that, three rules keep one detection from hiding or tearing another: a
name the model found is cut back so it touches no other detection or literal placeholder
(`_cut_back`); overlapping spans of one kind, from any layers, become their union ("Nimal Silva"
is masked whole when only "Nimal" is a known name; `_merge_overlapping`); and a known person or
company inside a longer detection of another kind (an e-mail address on a company's domain, a date
of birth written with a month that is also a name) steps aside, so that detection is masked whole
(`_settle`).
"""

import logging
import re
import threading
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import psycopg

from kb_core.config import Settings, get_settings
from kb_core.masking.allowlist import Allowlist, file_terms, guide_terms
from kb_core.masking.client_patterns import ClientPatternsError
from kb_core.masking.client_patterns import find as find_client_patterns
from kb_core.masking.client_patterns import load as load_client_patterns
from kb_core.masking.engine import KINDS, PLACEHOLDER_RE, Kind, Numbering, Span
from kb_core.masking.known import (
    KnownValues,
    WordRules,
    after_greeting_or_title,
    names_of,
    person_names,
    single_word,
)
from kb_core.masking.known import find as find_known
from kb_core.masking.markup import to_plain
from kb_core.masking.names import (
    after_closing,
    is_everyday_name,
    is_name_word,
    is_unknown_word,
    not_name_words,
)
from kb_core.masking.names import find as find_names
from kb_core.masking.patterns import CATCH_ALL, COMMON
from kb_core.masking.patterns._text import normalise
from kb_core.masking.tables import find as find_table_cells
from kb_core.masking.types import MaskedText, issue_masked_text

type Conn = psycopg.Connection[dict[str, Any]]

log = logging.getLogger(__name__)

_NAME_KINDS: frozenset[Kind] = frozenset({"PERSON", "COMPANY"})
_NAME_LAYER = 4
# Words that may stay in front of or behind a name span once the allow-listed term is cut out of it
# ("My" in "My Leave Balance").
_FUNCTION_WORDS = frozenset({"my", "the", "a", "an", "our", "your", "his", "her", "their"})
_WORD_TOKEN = re.compile(r"\w+")
_TOKEN = re.compile(r"\S+")
_NAME_WORD = re.compile(r"[^\W\d_]{2,}")
_INITIALS = re.compile(r"(?:[A-Z]\.)+[A-Z]?|[A-Z]")  # "S", "N.", "W.A.C."
_NOT_DIGIT = re.compile(r"\D")
_CENTS = re.compile(r"[.,]\d{1,2}(?!\d)")
_NOT_ALNUM = re.compile(r"[\W_]")
_MARKDOWN_MARKS = str.maketrans({"*": " ", "`": " "})
_KIND_NAMES = "|".join(KINDS)
# Anything a model may have made of a placeholder: other case or separators, other brackets,
# escaped, HTML entities, or a bare KIND_N.
_PLACEHOLDER_LIKE = re.compile(
    rf"(?:&lt;|\\?[<\[])\s*(?:{_KIND_NAMES})[\s_-]*\d+\s*(?:\\?[>\]]|&gt;)"
    rf"|(?<![\w<\[])(?:{_KIND_NAMES})_\d+(?![\w>\]])",
    re.IGNORECASE,
)


def _echo_key(kind: Kind, value: str) -> str:
    """What makes two writings of a value the same value: digits for numbers and dates, the
    last 9 digits of a phone, the whole units of an amount, letters and digits of an ID."""
    if kind == "PHONE":
        return _NOT_DIGIT.sub("", value)[-9:]
    if kind == "AMOUNT":
        return _NOT_DIGIT.sub("", _CENTS.sub("", value))
    if kind in ("EMPLOYEE_ID", "NUMBER", "DOB"):
        return _NOT_DIGIT.sub("", value)
    if kind == "NATIONAL_ID":
        return _NOT_ALNUM.sub("", value).casefold()
    return _key(value)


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


class _Ranges:
    """Ranges kept sorted and apart, with a fast lookup of the ones that touch a given span."""

    def __init__(self, ranges: Iterable[tuple[int, int]] = ()) -> None:
        merged: list[tuple[int, int]] = []
        for start, end in sorted(ranges):
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        self._starts = [start for start, _ in merged]
        self._ends = [end for _, end in merged]

    def touching(self, start: int, end: int) -> list[tuple[int, int]]:
        """The ranges that overlap [start, end), in order."""
        low = bisect_right(self._ends, start)
        high = bisect_left(self._starts, end)
        return list(zip(self._starts[low:high], self._ends[low:high], strict=True))

    def add(self, start: int, end: int) -> None:
        """Add a range that touches none of the others."""
        i = bisect_left(self._starts, start)
        self._starts.insert(i, start)
        self._ends.insert(i, end)


def _outside(text: str, span: Span, blocked: _Ranges) -> list[Span]:
    """The parts of `span` that touch none of the blocked ranges, each cut to its words."""
    touching = blocked.touching(span.start, span.end)
    if not touching:
        return [span]
    parts = []
    cursor = span.start
    for start, end in touching:
        if start > cursor:
            parts.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < span.end:
        parts.append((cursor, span.end))
    cut = []
    for begin, stop in parts:
        words = list(_WORD_TOKEN.finditer(text, begin, stop))
        if words:
            cut.append(Span(words[0].start(), words[-1].end(), span.kind, span.layer))
    return cut


def _contains_longer(outer: Span, inner: Span) -> bool:
    return (
        outer.start <= inner.start
        and inner.end <= outer.end
        and outer.end - outer.start > inner.end - inner.start
    )


def _winners(
    text: str, spans: Sequence[Span], placeholders: Iterable[tuple[int, int]]
) -> list[Span]:
    """The spans to mask: the lower layer wins, then the longer span, then the earlier one.

    A span that loses to a winner on a partial overlap, or touches a literal placeholder, is not
    dropped whole: the part nothing else covers is kept (cut to its words), so no digit or letter
    of it is left in clear.
    """
    blocked = _Ranges(placeholders)
    kept: list[Span] = []
    for span in sorted(spans, key=lambda s: (s.layer, s.start - s.end, s.start, s.kind)):
        for piece in _outside(text, span, blocked):
            blocked.add(piece.start, piece.end)
            kept.append(piece)
    return sorted(kept, key=lambda s: (s.start, s.end))


def _clusters(spans: Sequence[Span]) -> list[list[Span]]:
    """The spans in groups that overlap each other; spans of different groups never interact."""
    groups: list[list[Span]] = []
    reach = -1
    for span in sorted(spans, key=lambda s: (s.start, s.end)):
        if groups and span.start < reach:
            groups[-1].append(span)
            reach = max(reach, span.end)
        else:
            groups.append([span])
            reach = span.end
    return groups


def _settle(text: str, spans: list[Span], placeholders: Iterable[tuple[int, int]]) -> list[Span]:
    """`_winners` for one group of overlapping spans, with known names yielding when it helps.

    A known person or company (layer 1) inside an e-mail address, a date of birth, an amount, ...
    would win and cut the longer span into pieces ("kasun.perera@" and ".example" around a
    company). The names yield when that span then survives whole; if it would not survive anyway
    (it touches a literal placeholder, say), they stay.
    """
    kept = _winners(text, spans, placeholders)
    for outer in [o for o in spans if o.kind not in _NAME_KINDS and o not in kept]:
        inside = [
            s for s in kept if s.layer == 1 and s.kind in _NAME_KINDS and _contains_longer(outer, s)
        ]
        if not inside:
            continue
        without = [s for s in spans if s not in inside]
        trial = _winners(text, without, placeholders)
        if outer in trial:
            spans, kept = without, trial
    return kept


def _resolve(text: str, spans: list[Span]) -> list[Span]:
    """The spans to mask, decided group by group (a text with 700 addresses has 700 groups)."""
    literal = _Ranges(m.span() for m in PLACEHOLDER_RE.finditer(text))
    kept: list[Span] = []
    for group in _clusters(spans):
        start, end = min(s.start for s in group), max(s.end for s in group)
        kept.extend(_settle(text, group, literal.touching(start, end)))
    return kept


def _cut_back(text: str, spans: list[Span]) -> list[Span]:
    """Cut every name the model found back so it touches no other detection or placeholder.

    Presidio often runs a name on into the next word ("Kamal Fernando\nDOB"). Left as it is, that
    span would overlap the date of birth and tear it, or lose to it and leave its own part over.
    """
    blocked = _Ranges(
        [(s.start, s.end) for s in spans if s.kind != "PERSON"]
        + [m.span() for m in PLACEHOLDER_RE.finditer(text)]
    )
    cut: list[Span] = []
    for span in spans:
        if span.kind == "PERSON" and span.layer == _NAME_LAYER:
            cut.extend(_outside(text, span, blocked))
        else:
            cut.append(span)
    return cut


def _merge_overlapping(spans: list[Span]) -> list[Span]:
    """Overlapping spans of one kind, from any layers, become one: their union, lowest layer.

    A name seen by two detectors, "204560 USD" and "USD 1,200.50" side by side: one span of the
    kind, so its numbering and its mapping value are those of the whole value.
    """
    merged: list[Span] = []
    for span in sorted(spans, key=lambda s: (s.kind, s.start, s.end)):
        last = merged[-1] if merged else None
        if last is not None and last.kind == span.kind and span.start < last.end:
            end = max(last.end, span.end)
            merged[-1] = Span(last.start, end, span.kind, min(last.layer, span.layer))
        else:
            merged.append(span)
    return merged


def _is_function_word(text: str, word: re.Match[str]) -> bool:
    """ "My", "The", ... but not an initial such as "A." in "A. Perera"."""
    return word.group().casefold() in _FUNCTION_WORDS and text[word.end() : word.end() + 1] != "."


def _without_function_words(text: str, span: Span) -> Span | None:
    """`span` without "My", "The", ... at its ends; None if nothing else is left."""
    words = list(_WORD_TOKEN.finditer(text, span.start, span.end))
    first, last = 0, len(words)
    while first < last and _is_function_word(text, words[first]):
        first += 1
    while last > first and _is_function_word(text, words[last - 1]):
        last -= 1
    if first == last:
        return None
    return Span(words[first].start(), words[last - 1].end(), span.kind, span.layer)


def _replace(text: str, spans: Sequence[Span], placeholders: Sequence[str]) -> str:
    """`text` with each span (sorted and apart, from `_resolve`) swapped for its placeholder."""
    parts = []
    cursor = 0
    for span, placeholder in zip(spans, placeholders, strict=True):
        parts.append(text[cursor : span.start])
        parts.append(placeholder)
        cursor = span.end
    parts.append(text[cursor:])
    return "".join(parts)


def _introduced(text: str, start: int) -> bool:
    """Whether a greeting, a title or a closing introduces the word at `start`."""
    return after_greeting_or_title(text, start) or after_closing(text, start)


def _name_words(value: str) -> frozenset[str]:
    """The words of a name, casefolded, two letters or more ("A. Perera" is {"perera"})."""
    return frozenset(w.casefold() for w in _NAME_WORD.findall(normalise(value)))


def _owner_index(values: Iterable[str]) -> list[tuple[frozenset[str], str]]:
    """(words, stored name) per known person, once per person however it is spelled."""
    owners: dict[frozenset[str], str] = {}
    for name in person_names(values):
        words = _name_words(name)
        if words and (words not in owners or " " not in owners[words]):
            owners[words] = name  # "kasun perera" rather than "kasun.perera"
    return list(owners.items())


def _lower_too(word: str) -> bool:
    """A name word is matched in lower case too when the model has no vector for it."""
    return is_unknown_word(word.lower())


_WORD_RULES = WordRules(lower_too=_lower_too, everyday=is_everyday_name)


@dataclass(frozen=True)
class Leak:
    """Personal data found in a text that should be clean. `repr` shows the kind only.

    `layer` is the masking layer that detects it (1 known value, 2 common pattern, 3 client
    pattern, 4 name, 5 long number); for a value the session replaced earlier, the strongest
    layer that replaced it. `echo` is True when the value is one this session replaced (an
    amount by its whole units, a phone by its last 9 digits, an ID by its letters and digits, a
    name also by any of its words): a certain leak. A new pattern or name hit with `echo` False
    is usually an example value the model made up ("e.g. **LKR 100,000**").
    """

    kind: Kind
    value: str = field(repr=False)
    layer: int = field(repr=False)
    echo: bool = field(default=False, repr=False)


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
        # The requester and the agents own any part of their name; contacts only two words or more.
        self._people = _owner_index(known.people if known else ())
        self._contacts = _owner_index(known.contacts if known else ())
        self._numbering = Numbering()
        # every written form we replaced: (kind, key) -> (form as written, strongest layer)
        self._masked_forms: dict[tuple[Kind, str], tuple[str, int]] = {}
        self._literals: dict[str, re.Pattern[str]] = {}
        self._learned: list[str] = []  # multi-word names layer 4 found in this session
        self._echoes: set[tuple[Kind, str]] = set()  # (kind, echo key) of every replaced form
        self._replaced_names: list[frozenset[str]] = []  # words of every replaced person
        self._names_cache: tuple[int, frozenset[str]] = (-1, frozenset())

    @property
    def mapping(self) -> Mapping[str, str]:
        """Read-only: placeholder -> the first form that received it. Never log or send it."""
        return self._numbering.mapping

    def mask(self, text: str) -> MaskedText:
        """The text with every personal value replaced; numbering carries over between calls.

        A multi-word name found by layer 4 is remembered for the session: its words are then
        masked on their own too ("Pradeep" after "Pradeep Kumara"), in later texts and, through a
        second pass, earlier in the same text. HTML is made plain text first (`markup`), so the
        masked text has no formatting tags or entities.
        """
        text = to_plain(text)
        if not text.strip():
            return issue_masked_text(text)
        self._numbering.reserve(text)  # a "<PERSON_1>" already in the text keeps its meaning
        patterns = self._pattern_spans(text, full=True)
        spans = self._settled(text, patterns)
        if self._learn(text, spans):
            spans = self._settled(text, patterns)
        placeholders = []
        for span in spans:  # in text order, so the numbers follow the text
            form = text[span.start : span.end]
            self._remember(span.kind, form, span.layer)
            placeholders.append(self._number(span, form))
        log.debug("text masked", extra={"spans": len(spans), "kinds": _kinds(spans)})
        return issue_masked_text(_replace(text, spans, placeholders))

    def unmask(self, text: str) -> str:
        """Put the originals back for the placeholders of this session; others stay as they are.

        Exact: only `<KIND_N>` as issued is replaced; anything that looks like a changed or an
        invented placeholder is left as it is (check `stray_placeholders` first). Callers unmask
        before converting Markdown to HTML, and HTML-escape the values they put back (a bare
        `<PERSON_1>` is an unknown tag to a Markdown renderer).
        """
        mapping = self._numbering.mapping
        return PLACEHOLDER_RE.sub(lambda m: mapping.get(m.group(), m.group()), text)

    def stray_placeholders(self, text: str) -> list[str]:
        """Placeholder look-alikes in a model's output that this session never issued, in order.

        Changed ones (`<Person_3>`, `<PERSON 3>`, `[PERSON_3]`, `PERSON_3`, `\\<PERSON_3\\>`,
        `&lt;PERSON_3&gt;`) and invented ones (`<PERSON_9>` when there is no ninth person):
        `unmask` would leave them in the text, so a draft holding any should be rewritten.
        """
        issued = self._numbering.mapping
        found = (m.group() for m in _PLACEHOLDER_LIKE.finditer(text))
        return list(dict.fromkeys(value for value in found if value not in issued))

    def find_leaks(self, text: str) -> list[Leak]:
        """Personal data in `text`, a model's output, before it is unmasked.

        Reports every value this session replaced that appears in the text (found directly, so
        a value next to a placeholder cannot hide; a one-word name by the masking case rule,
        anything else ignoring case), and every span layers 1, 2 and 5 and the names learned in
        this session would mask outside the placeholders; what the allow-list lets masking
        leave alone is left alone here too, and `*` and backticks do not hide a value.
        De-duplicated by kind and value, keeping the strongest layer.

        Gate (decision 67): block on a leak with `echo` True or of layer 1, which are certain;
        warn on the rest, new pattern or name hits, which are usually example values the model
        made up.
        """
        found: dict[tuple[Kind, str], Leak] = {}

        def add(kind: Kind, value: str, layer: int, echo: bool) -> None:
            old = found.get((kind, _key(value)))
            if old is None:
                found[(kind, _key(value))] = Leak(kind, value, layer, echo)
            else:
                found[(kind, _key(value))] = Leak(
                    kind, old.value, min(old.layer, layer), old.echo or echo
                )

        for (kind, _), (form, layer) in self._masked_forms.items():
            for start, end in self._form_matches(kind, form, text):
                if not self._allow_listed(text, Span(start, end, kind, layer)):
                    add(kind, text[start:end], layer, True)
        for span in self._spans(text, full=False):
            value = text[span.start : span.end]
            add(span.kind, value, span.layer, self._is_echo(span.kind, value))
        if found:
            kinds = dict(Counter(leak.kind for leak in found.values()))
            log.warning(
                "leak check found personal data", extra={"leaks": len(found), "kinds": kinds}
            )
        return list(found.values())

    def _number(self, span: Span, form: str) -> str:
        """The placeholder of a span.

        A person whose words all belong to exactly one known person takes the placeholder of
        that person's stored name ("Mark Villanueva", "tissa" and "Tissa Karunaratne" are all
        "TISSA KARUNARATNE"'s if that is the requester); if several known people have them, it
        gets a placeholder of its own. A name's mapping value has no line break in it.
        """
        owners = self._owners_of(span, form)
        if len(owners) == 1:
            return self._numbering.placeholder(span.kind, owners[0], exact=True)
        value = " ".join(form.split()) if span.kind in _NAME_KINDS else form
        if not owners and span.kind == "PERSON":
            # A word of a name learned in this session, even when it comes before the full name
            # in the text ("Pradeep ... Pradeep Kumara"), is numbered as that name.
            fuller = self._learned_owners(value)
            if len(fuller) == 1:
                return self._numbering.placeholder(span.kind, fuller[0])
            if len(fuller) > 1:
                return self._numbering.placeholder(span.kind, value, exact=True)
        return self._numbering.placeholder(span.kind, value, exact=len(owners) > 1)

    def _learned_owners(self, value: str) -> list[str]:
        words = _name_words(value)
        if not words or value in self._learned:
            return []
        return [name for name in self._learned if words <= _name_words(name)]

    def _owners_of(self, span: Span, form: str) -> list[str]:
        words = _name_words(form) if span.kind == "PERSON" else frozenset()
        if not words:
            return []
        candidates = self._people + (self._contacts if len(words) > 1 else [])
        return list(dict.fromkeys(name for owner, name in candidates if words <= owner))

    def _learn(self, text: str, spans: Iterable[Span]) -> bool:
        """Remember the multi-word names of layer 4; True if there is a new one.

        Only a span whose every word could be a name's is remembered (final re-review NB-5): no
        stop, greeting, closing or title word, no code-like token ("@Pradeep pls"), and no word
        of an allow-list term ("The Nopay", "Monday Payroll Run"), so a false hit of the name
        layer is not masked again everywhere in the ticket.
        """
        new = False
        for span in spans:
            if span.kind == "PERSON" and span.layer == _NAME_LAYER:
                for name in self._name_runs(text, span):
                    if name not in self._learned:
                        self._learned.append(name)
                        new = True
        return new

    def _name_runs(self, text: str, span: Span) -> list[str]:
        """The runs of two or more words in a span that each could be a name's: "Pradeep
        Kumarasiri" of a model span "Leave of Pradeep Kumarasiri"; nothing of "The Nopay"."""
        runs: list[list[str]] = [[]]
        for token in _TOKEN.finditer(text, span.start, span.end):
            if _INITIALS.fullmatch(token.group()) or (
                is_name_word(token.group()) and not self._is_product_word_at(text, token)
            ):
                runs[-1].append(token.group())
            elif runs[-1]:
                runs.append([])
        # Initials count towards the two words ("S N LOKUGE" of a staff list, decision 13), so
        # the surname is then masked on its own too; a run of initials alone is no name.
        return [
            " ".join(run)
            for run in runs
            if len(run) > 1 and not all(_INITIALS.fullmatch(word) for word in run)
        ]

    def _is_product_word_at(self, text: str, token: re.Match[str]) -> bool:
        """A word of an allow-list term there; an everyday given name only inside a term that
        counts against names ("Grace" of "Grace Wickramasinghe" is a name, "Nopay" is not)."""
        start, end = token.span()
        if not self._allowlist.holds_term(text, start, end):
            return False
        return not is_everyday_name(token.group()) or self._allowlist.holds_name_term(
            text, start, end
        )

    def _session_names(self) -> frozenset[str]:
        """The words of the requester's and agents' names and of the names learned so far."""
        if self._names_cache[0] != len(self._learned):
            words = {word for owner, _ in self._people for word in owner}
            words.update(word for name in self._learned for word in _name_words(name))
            self._names_cache = (len(self._learned), frozenset(words))
        return self._names_cache[1]

    def _remember(self, kind: Kind, form: str, layer: int) -> None:
        key = (kind, _key(form))
        old = self._masked_forms.get(key)
        if old is None:
            self._masked_forms[key] = (form, layer)
        elif layer < old[1]:
            self._masked_forms[key] = (old[0], layer)
        self._echoes.add((kind, _echo_key(kind, form)))
        if kind == "PERSON" and (words := _name_words(form)):
            self._replaced_names.append(words)

    def _is_echo(self, kind: Kind, value: str) -> bool:
        """Whether a value is one this session replaced (a name also by any of its words)."""
        if (kind, _echo_key(kind, value)) in self._echoes:
            return True
        words = _name_words(value) if kind == "PERSON" else frozenset()
        return bool(words) and any(words <= replaced for replaced in self._replaced_names)

    def _form_matches(self, kind: Kind, form: str, text: str) -> list[tuple[int, int]]:
        """Where a replaced form stands in `text`, by the rule masking used for it."""
        pattern = self._literals.get(form)
        one_word_name = kind in _NAME_KINDS and len(form.split()) == 1
        if pattern is None:
            pattern = single_word(form, _WORD_RULES) if one_word_name else _literal(form)
            self._literals[form] = pattern
        # A replaced everyday word ("May") is flagged wherever it is capitalised, greeting or
        # not: the leak check errs on the side of blocking.
        return [m.span() for m in pattern.finditer(text)]

    def _known_spans(self, text: str) -> list[Span]:
        if self._known is None:
            return []
        found = find_known(text, self._known, _WORD_RULES)
        return [s for s in found if not self._is_product_word(text, s)]

    def _learned_spans(self, text: str) -> list[Span]:
        """The names learned in this session, their words and runs of words, at layer 4."""
        if not self._learned:
            return []
        found = names_of(
            text, self._learned, layer=_NAME_LAYER, rules=_WORD_RULES, skip=not_name_words()
        )
        return [part for span in found for part in self._left_to_mask(text, span)]

    def _is_product_word(self, text: str, span: Span) -> bool:
        """A one-word known person or company that the allow-list covers (see module doc)."""
        value = text[span.start : span.end]
        return (
            span.kind in _NAME_KINDS
            and len(value.split()) == 1
            and self._allowlist.covers(text, span)
        )

    def _allow_listed(self, text: str, span: Span) -> bool:
        """Whether masking would have left this span alone: layer 1 only for a one-word name."""
        if span.layer == 1:
            return self._is_product_word(text, span)
        return self._allowlist.covers(text, span, self._session_names())

    def _spans(self, text: str, *, full: bool) -> list[Span]:
        """The spans to mask: layers 1 to 5 (`full`) or layers 1, 2 and 5 and the names learned
        in this session (the leak check)."""
        return self._settled(text, self._pattern_spans(text, full=full))

    def _settled(self, text: str, patterns: list[Span]) -> list[Span]:
        """Known values, learned names and the given pattern spans, overlaps resolved."""
        spans = self._known_spans(text) + self._learned_spans(text) + patterns
        return _resolve(text, _merge_overlapping(_cut_back(text, spans)))

    def _pattern_spans(self, text: str, *, full: bool) -> list[Span]:
        """Layers 2 and 5, and 3 and 4 when `full`, minus what the allow-list covers.

        Table cells count as layer 2, or layer 4 for the names in a "Name" column (`full` only).
        A pattern that finds a table cell as another kind yields to the cell: the column header
        decides ("Basic Salary" right above the first "Emp No" value of a pasted table).
        """
        folded = text.translate(_MARKDOWN_MARKS)  # "**85,000**": same length, same offsets
        cells = find_table_cells(folded)
        typed = {(cell.start, cell.end): cell.kind for cell in cells}
        spans = [
            span
            for module in COMMON
            for span in module.find(folded)
            if typed.get((span.start, span.end), span.kind) == span.kind
        ]
        spans += [s for s in cells if full or s.layer != _NAME_LAYER]
        if full:
            spans += find_client_patterns(text, self._client_patterns)
            spans += find_names(text, self._allowlist)
        spans += CATCH_ALL.find(folded)
        return [part for span in spans for part in self._left_to_mask(text, span)]

    def _left_to_mask(self, text: str, span: Span) -> list[Span]:
        """What of a span of layer 2 to 5 the allow-list leaves to mask.

        Nothing if a term covers it. For a name that runs into a term, the words outside the
        term, without "My", "The", ... at their ends. A name right after a greeting, a title or a
        closing is a name even when a single-word guide term spells it ("Hi Mark,", "Regards,"
        over "Grace"; fresh final review I-4).
        """
        names = self._session_names()
        if span.layer == _NAME_LAYER and _introduced(text, span.start):
            names = names | _name_words(text[span.start : span.end])
        if self._allowlist.covers(text, span, names):
            return []
        if span.layer != _NAME_LAYER:
            return [span]
        parts = self._allowlist.trim(text, span, names)
        if parts == [span]:
            return parts
        return [kept for part in parts if (kept := _without_function_words(text, part)) is not None]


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
        raise ClientPatternsError(
            "MASKING_CLIENT_PATTERNS_FILE is set but the file does not exist; "
            "fix the setting or remove it."
        )
    return load_client_patterns(path)


def _build(conn: Conn | None, settings: Settings | None) -> PiiMasker:
    settings = settings or get_settings()
    guides = guide_terms(conn) if conn is not None else []
    return PiiMasker(Allowlist.from_terms(file_terms(), guides), _client_patterns_for(settings))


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
