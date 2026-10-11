"""Layer 4: people's names.

Two detectors feed this layer:
* Presidio with the spaCy `en_core_web_lg` model finds names in running text;
* a salutation rule finds the names a language model often misses: one to three capitalised words
  straight after "Hi", "Hello", "Dear", "Thanks", "Thank you" or "Attn:", or on the line after a
  closing such as "Regards," or "Thanks,".

Words that follow a greeting but are not people ("Team", "Sir", "All", ...) and "To whom it may
concern" are never reported, whichever detector finds them. Both detectors only produce `Span`s.
The text is never logged, and the model runs on this machine.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from functools import cache
from typing import TYPE_CHECKING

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


def _model_names(text: str) -> list[Span]:
    results = analyzer().analyze(
        text=text, language=_LANGUAGE, entities=["PERSON"], score_threshold=MIN_SCORE
    )
    return _without_non_names(text, (Span(r.start, r.end, KIND, LAYER) for r in results))


def find(text: str) -> list[Span]:
    """Layer-4 PERSON spans in text order; a name both detectors find is one span."""
    if not text.strip():
        return []
    spans = set(_model_names(text)) | set(salutations(text))
    return sorted(spans, key=lambda s: (s.start, s.end))
