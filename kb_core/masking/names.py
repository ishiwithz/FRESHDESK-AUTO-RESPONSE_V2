"""Layer 4: people's names.

Three detectors feed this layer:
* Presidio with the spaCy `en_core_web_lg` model finds names in running text;
* a salutation rule finds the names a language model often misses: one to three capitalised words
  straight after "Hi", "Hello", "Dear", "Thanks", "Thank you" or "Attn:", or on the line after a
  closing such as "Regards," or "Thanks,";
* a backstop takes a run of one to three capitalised words that the model's own vocabulary has
  never seen ("Thusitha Hettiarachchi"): Presidio misses a third of such names in running text,
  and a capitalised word without a vector is almost never an English word. All-capital words
  (OTP), words with digits, single letters and the words below are not taken.

Words that follow a greeting but are not people ("Team", "Sir", "All", ...) and "To whom it may
concern" are never reported, whichever detector finds them. Both detectors only produce `Span`s.
The text is never logged, and the model runs on this machine.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from functools import cache, lru_cache
from typing import TYPE_CHECKING, Any

from kb_core.masking.engine import Kind, Span
from kb_core.masking.types import MaskingUnavailableError

if TYPE_CHECKING:
    from presidio_analyzer import AnalyzerEngine

KIND: Kind = "PERSON"
LAYER = 4
MIN_SCORE = 0.6

# Common ways to address a group or a role; a span made only of these (and of the greeting word
# itself: the model may tag "Dear Madam" whole) is not a person.
_NOT_NAMES = frozenset(
    {
        "hi",
        "hello",
        "dear",
        "attn",
        "team",
        "all",
        "sir",
        "madam",
        "support",
        "everyone",
        "there",
        "colleagues",
        "hr",
        "admin",
        "customer",
        # What follows "Thanks" / "Thank you" in everyday phrases: "Thanks In Advance", "Thank You
        # For Your Help", "Thanks Again", "Thanks Please find ...".
        "again",
        "very",
        "much",
        "and",
        "regards",
        "in",
        "advance",
        "for",
        "you",
        "your",
        "the",
        "a",
        "help",
        "update",
        "reply",
        "response",
        "info",
        "information",
        "kind",
        "so",
        "lot",
        "please",
        "on",
        "to",
        "from",
        "with",
        "of",
        "it",
        "this",
        "that",
        "my",
        "our",
        # Shorthand of the support desk, title case: "Tks", "Rgds,", "Pls check", "Fyi".
        "tks",
        "thx",
        "rgds",
        "regds",
        "pls",
        "plz",
        "inbox",
        "fyi",
    }
)
_NOT_NAME_PHRASE = re.compile(r"(?<!\w)to\s+whom\s+it\s+may\s+concern(?!\w)", re.IGNORECASE)
_WORDS = re.compile(r"[^\W\d_]+")

_MODEL = "en_core_web_lg"
_NOISY_LOGGERS = ("presidio-analyzer", "spacy")
_LANGUAGE = "en"

_LETTER = r"[^\W\d_]"
_UPPER = "[A-ZÀ-ÖØ-Þ]"
# A capitalised word of two letters or more, with inner ' or - ("D'Silva", "Anne-Marie").
_WORD = rf"{_UPPER}(?:{_LETTER}|['\u2019-]{_LETTER}){_LETTER}*(?:['\u2019-]{_LETTER}+)*"
_BLANKS = r"[ \t\u00a0]"
_NON_BLANK = re.compile(r"[^ \t\u00a0]+")
_NAME = rf"{_WORD}(?:{_BLANKS}+{_WORD}){{0,2}}"

_CAPITALISED = re.compile(rf"(?<!\w)(?P<word>{_WORD})(?!\w)")
_POSSESSIVE = re.compile(r"['\u2019][sS]$")
_GAP = re.compile(rf"{_BLANKS}+")
_RUN = 3  # most words in one backstop span

_GREETING = re.compile(
    rf"(?<!\w)(?:(?P<lead>(?i:hi|hello|dear|thanks|thank{_BLANKS}+you)){_BLANKS}+|(?i:attn):{_BLANKS}*)"
    rf"(?P<name>{_NAME})"
)
_CLOSING = re.compile(
    rf"^{_BLANKS}*(?i:best{_BLANKS}+regards|regards|thank{_BLANKS}+you|thanks)"
    rf"{_BLANKS}*,{_BLANKS}*\r?\n{_BLANKS}*(?P<name>{_NAME})",
    re.MULTILINE,
)


@cache
def analyzer() -> AnalyzerEngine:
    """Presidio on spaCy `en_core_web_lg`, built once per process (a few seconds, about 1 GB)."""
    # Presidio reports its set-up at INFO, some of it while it is imported, so quieten it first.
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.ERROR)
    import spacy.util
    from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_analyzer.predefined_recognizers import SpacyRecognizer

    if not spacy.util.is_package(_MODEL):  # Presidio would try to download it
        raise MaskingUnavailableError(f"The spaCy model {_MODEL} is not installed; run uv sync.")
    nlp_engine = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": _LANGUAGE, "model_name": _MODEL}],
        }
    ).create_engine()
    registry = RecognizerRegistry(supported_languages=[_LANGUAGE])
    registry.add_recognizer(SpacyRecognizer(supported_language=_LANGUAGE))
    return AnalyzerEngine(registry=registry, nlp_engine=nlp_engine, supported_languages=[_LANGUAGE])


def _without_non_names(text: str, spans: Iterable[Span]) -> list[Span]:
    """Drop spans made only of "Team", "Sir", "All" ... or lying inside "To whom it may concern"."""
    phrases = [m.span() for m in _NOT_NAME_PHRASE.finditer(text)]
    kept = []
    for span in spans:
        words = _WORDS.findall(text[span.start : span.end].casefold())
        if words and all(word in _NOT_NAMES for word in words):
            continue
        if any(start <= span.start and span.end <= stop for start, stop in phrases):
            continue
        kept.append(span)
    return kept


def _is_non_name(token: str) -> bool:
    words = _WORDS.findall(token.casefold())
    return bool(words) and all(word in _NOT_NAMES for word in words)


def _after_thanks(text: str, span: Span) -> Span | None:
    """The name after "Thanks" / "Thank you".

    It starts at its first word, so if that word is an everyday one ("In", "For", "Please") there
    is no name; everyday words at its end ("Kasun Please") are cut off.
    """
    words = list(_NON_BLANK.finditer(text, span.start, span.end))
    last = len(words)
    while last > 0 and _is_non_name(words[last - 1].group()):
        last -= 1
    if last == 0 or _is_non_name(words[0].group()):
        return None
    return Span(span.start, words[last - 1].end(), KIND, LAYER)


def _greeting_names(text: str) -> Iterable[Span]:
    for m in _GREETING.finditer(text):
        span = Span(m.start("name"), m.end("name"), KIND, LAYER)
        lead = m.group("lead")
        if lead is not None and lead.casefold().startswith("thank"):
            thanked = _after_thanks(text, span)
            if thanked is not None:
                yield thanked
        else:
            yield span


def salutations(text: str) -> list[Span]:
    """Names after a greeting or a closing; needs no model."""
    return _without_non_names(
        text,
        (
            *_greeting_names(text),
            *(Span(m.start("name"), m.end("name"), KIND, LAYER) for m in _CLOSING.finditer(text)),
        ),
    )


@lru_cache(maxsize=50_000)  # bounded: tickets bring new words all the time
def _has_vector(part: str) -> bool:
    nlp_engine: Any = analyzer().nlp_engine  # Presidio's spaCy engine; no second model is loaded
    return bool(nlp_engine.nlp[_LANGUAGE].vocab.has_vector(part))


def is_unknown_word(word: str) -> bool:
    """Whether the model's vocabulary has no vector for the word (as written; every part of a
    hyphenated or apostrophe word of two letters or more)."""
    parts = [part for part in _WORDS.findall(word) if len(part) > 1]
    return bool(parts) and not any(_has_vector(part) for part in parts)


def _backstop_word(word: str) -> bool:
    return not word.isupper() and not _is_non_name(word) and is_unknown_word(word)


def unknown_words(text: str) -> list[Span]:
    """The backstop: runs of one to three capitalised words that the model does not know.

    Words must stand next to each other on one line; a known word, a comma or a possessive "'s"
    ends a run. A longer run is cut into spans of three.
    """
    spans: list[Span] = []
    run: list[tuple[int, int]] = []

    def flush() -> None:
        for i in range(0, len(run), _RUN):
            group = run[i : i + _RUN]
            spans.append(Span(group[0][0], group[-1][1], KIND, LAYER))
        run.clear()

    for m in _CAPITALISED.finditer(text):
        start, end, word = m.start("word"), m.end("word"), m.group("word")
        possessive = _POSSESSIVE.search(word)
        if possessive:
            end, word = start + possessive.start(), word[: possessive.start()]
        if not _backstop_word(word):
            flush()
            continue
        if run and not _GAP.fullmatch(text, run[-1][1], start):
            flush()
        run.append((start, end))
        if possessive:
            flush()
    flush()
    return _without_non_names(text, spans)


def _model_names(text: str) -> list[Span]:
    results = analyzer().analyze(
        text=text, language=_LANGUAGE, entities=["PERSON"], score_threshold=MIN_SCORE
    )
    return _without_non_names(text, (Span(r.start, r.end, KIND, LAYER) for r in results))


def find(text: str) -> list[Span]:
    """Layer-4 PERSON spans in text order; a name two detectors find is one span."""
    if not text.strip():
        return []
    spans = set(_model_names(text)) | set(salutations(text)) | set(unknown_words(text))
    merged: list[Span] = []
    for span in sorted(spans, key=lambda s: (s.start, s.end)):
        if merged and span.start < merged[-1].end:  # the same name seen by two detectors
            merged[-1] = Span(merged[-1].start, max(merged[-1].end, span.end), KIND, LAYER)
        else:
            merged.append(span)
    return merged
