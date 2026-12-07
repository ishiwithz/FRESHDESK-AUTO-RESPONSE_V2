"""Layer 4: people's names.

Three detectors feed this layer:
* Presidio with the spaCy `en_core_web_lg` model finds names in running text. A name it runs
  over a line break, a tab or a "|" is cut there (no name spans two lines or two cells), and a
  piece on a later line that starts with a job-title word ("Senior HR Executive" under a
  signature) is dropped;
* a salutation rule finds the names a language model often misses: one to three capitalised words
  straight after "Hi", "Hello", "Dear", "Thanks", "Thank you" or "Attn:"; on the line after a
  closing ("Regards", "Thanks & Regards", "Kind regards", "Best", "Cheers", "Sincerely", "Yours
  faithfully", "Rgds", "BR", ...; the comma is optional and one blank line may come first), unless
  that line is only a title or a team ("HR Manager", "Payroll Team"), or prose follows the name
  on its line after a closing with no comma or with a blank line (a separator, a number, a title
  or a contact word may follow: "Dinesh Pinto / HR"); and one to four capitalised or ALL-CAPS
  words after a label ("Name:", "Employee:", "Employee Name:", "Requester:");
* a backstop takes a run of one to three capitalised words that the model's own vocabulary has
  never seen ("Thusitha Hettiarachchi"): Presidio misses a third of such names in running text,
  and a capitalised word without a vector is almost never an English word. All-capital words
  (OTP), words with digits, single letters, code identifiers (a capital inside the word after its
  first two letters, as in "LeaveApply", or a word ending in Exception or Error) and the words
  below are not taken.

Words that follow a greeting but are not people ("Team", "Sir", "All", ...), field labels ("NIC",
"Tel") and "To whom it may concern" are never reported, whichever detector finds them. The
detectors only produce `Span`s. The text is never logged, and the model runs on this machine.
`is_everyday_name` tells the other layers which words of a name are also everyday English words
("May", "Mark"), from the hand-kept `everyday_names.txt`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from functools import cache, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb_core.masking.engine import Kind, Span
from kb_core.masking.types import MaskingUnavailableError

if TYPE_CHECKING:
    from presidio_analyzer import AnalyzerEngine

    from kb_core.masking.allowlist import Allowlist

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
        # Field labels the model sometimes tags: "NIC: 901234567V", "Tel: 077 ...".
        "nic",
        "tel",
        "mobile",
        "mob",
        "phone",
        "fax",
        "email",
        "dob",
        "epf",
        "etf",
        "ext",
        # Mail header words of a quoted thread: "Sent: Monday", "Subject: ...".
        "sent",
        "subject",
        "cc",
        "bcc",
        "date",
    }
)
# Words that start a job title or a team, on the line under a name or after a closing.
_TITLE_WORDS = frozenset(
    {
        "senior", "junior", "assistant", "associate", "executive", "manager", "officer",
        "analyst", "head", "lead", "director", "engineer", "consultant", "coordinator",
        "specialist", "administrator", "admin", "accountant", "supervisor", "clerk", "intern",
        "trainee", "chief", "deputy", "general", "hr", "hris", "payroll", "finance", "accounts",
        "it", "team", "department", "dept", "human", "resources", "operations", "sales",
        "marketing", "technical", "support", "group", "ceo", "cfo", "coo", "cto", "vp",
        "president", "secretary", "partner", "developer", "architect", "designer", "service",
        "services", "desk", "helpdesk", "customer", "office", "branch",
    }
)  # fmt: skip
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
_B = _BLANKS
_CLOSING_WORDS = (
    rf"(?:thanks|thank{_B}+you|many{_B}+thanks){_B}*(?:&|and){_B}*(?:best{_B}+|kind{_B}+)?regards"
    rf"|(?:kind|kindest|warm|warmest|best|with{_B}+best){_B}+regards|best{_B}+wishes"
    rf"|yours{_B}+(?:sincerely|faithfully|truly)|regards|best|cheers|sincerely|rgds|regds"
    rf"|b\.?{_B}?rgds|br|thank{_B}+you|thanks|many{_B}+thanks|tks|thx"
)
# The closing alone on its line (comma optional), at most one blank line, then the name.
_CLOSING = re.compile(
    rf"^{_B}*(?i:{_CLOSING_WORDS}){_B}*(?P<mark>[,.!]?){_B}*\r?\n(?P<blank>{_B}*\r?\n)?{_B}*"
    rf"(?P<name>{_NAME})",
    re.MULTILINE,
)
# A closing alone on its line right above a position (one blank line at most): "Thanks,\nGrace".
_CLOSING_ABOVE = re.compile(
    rf"(?:^|\n){_B}*(?i:{_CLOSING_WORDS}){_B}*[,.!]?{_B}*\r?\n(?:{_B}*\r?\n)?{_B}*$"
)
_CLOSING_REACH = 64
_REST_OF_LINE = re.compile(r"[^\r\n]*")
# What may follow a name on its signature line: a separator, a number, a title or a contact word
# ("Dinesh Pinto / HR", "Ishara Costa, Payroll Officer", "Saman Islam Tel 077 ...").
_SIGNATURE_MARKS = "-\u2013\u2014|,/(+"
_CONTACT_WORDS = frozenset(
    {"tel", "telephone", "phone", "mobile", "mob", "cell", "ext", "extension", "fax", "whatsapp",
     "email", "mail"}
)  # fmt: skip
_INITIAL = r"[A-ZÀ-ÖØ-Þ]\."
_LABEL_NAME = rf"(?:{_WORD}|{_INITIAL})(?:{_B}*(?:{_WORD}|{_INITIAL})){{0,3}}"
_LABELLED = re.compile(
    rf"(?<!\w)(?P<label>(?i:(?:(?:employee|emp|staff|full|first|last|given|requester){_B}+)?name"
    rf"|employee|requester)){_B}*:{_B}*(?P<name>{_LABEL_NAME})"
)
# Words that end a name after a label: what follows it on a payslip line ("TISSA KARUNARATNE Net
# Pay 85,000", "Kasun Annual Leave 14.5 days").
_LABEL_NAME_STOP = frozenset(
    {"net", "gross", "basic", "pay", "salary", "allowance", "fixed", "annual", "casual", "medical",
     "leave", "balance", "days", "hours", "emp", "employee", "no", "id", "code", "dob", "nic",
     "tel", "mobile", "phone", "email", "epf", "etf", "department", "designation", "total"}
)  # fmt: skip
_BREAK = re.compile(r"[\r\n\t|]+")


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


def _is_title(token: str) -> bool:
    words = _WORDS.findall(token.casefold())
    return bool(words) and all(word in _TITLE_WORDS or word in _NOT_NAMES for word in words)


def _ends_signature_name(token: str) -> bool:
    """A title or contact word: what follows a name on its signature line, never a word of it."""
    key = token.casefold()
    return key in _TITLE_WORDS or key in _CONTACT_WORDS


def _starts_name(words: list[str]) -> bool:
    """Whether a closing's words start a name: not a stop, greeting or closing word ("We", "On
    Mon", "Sent"), except an everyday given name with a name word after it ("May Pinto")."""
    if is_name_word(words[0]):
        return True
    return is_everyday_name(words[0]) and len(words) > 1 and is_name_word(words[1])


def _starts_signature(text: str, end: int) -> bool:
    """Whether the rest of the line after a name is empty or the rest of a signature."""
    rest = _REST_OF_LINE.match(text, end)
    line = rest.group().strip(" \t\u00a0") if rest else ""
    if not line or line[0] in _SIGNATURE_MARKS or line[0].isdigit():
        return True
    word = _WORDS.match(line)
    return word is not None and _ends_signature_name(word.group())


def _closing_names(text: str) -> Iterable[Span]:
    """The name on the line after a closing, unless that line is a title or a team.

    The name stops before a title or contact word ("Dinesh Pinto HR Executive"). After a closing
    with no comma, or with a blank line after it, the rest of the name's line must be empty or
    the rest of a signature (a separator, a number, a title or contact word), or the first words
    of the next paragraph would be taken ("Thanks.\\n\\nAttendance Sync failed"; final re-review
    NB-4, fresh final review I-1).
    """
    for m in _CLOSING.finditer(text):
        found = list(_NON_BLANK.finditer(text, m.start("name"), m.end("name")))
        words = [w.group() for w in found]
        kept = next((k for k in range(1, len(words)) if _ends_signature_name(words[k])), len(words))
        start, end = found[0].start(), found[kept - 1].end()
        if _is_title(text[start:end]) or not _starts_name(words[:kept]):
            continue
        signed = m.group("mark") == "," and m.group("blank") is None
        if not signed and not _starts_signature(text, end):
            continue
        yield Span(start, end, KIND, LAYER)


def after_closing(text: str, start: int) -> bool:
    """Whether `start` begins the line under a closing ("Thanks,\\nGrace", "Regards\\n\\nMark")."""
    return _CLOSING_ABOVE.search(text, max(0, start - _CLOSING_REACH), start) is not None


_WORD_BEFORE = re.compile(rf"[^\W\d_](?:{_BLANKS}|-)*$")  # "Shift Name:", "File-Name:"


def _labelled_names(text: str, terms: Allowlist | None) -> Iterable[Span]:
    """Names after "Name:", "Employee:", "Employee Name:" or "Requester:" (not "Shift Name:").

    Other text may stand before the label (".Payslip EMPLOYEE: TISSA ..."), but a bare "Name:"
    right after a word is that word's name ("Shift Name:", "Company Name:"). The name stops
    before a payslip word ("Net Pay", "Basic Salary", "Annual Leave") or an allow-list term
    (final re-review, M3 gap); a single-word guide term stops it only at its end, since such a
    word in the middle is a given name ("KASUN MARK PERERA"; ruling R-c, fresh final review I-5).
    """
    for m in _LABELLED.finditer(text):
        line_start = text.rfind("\n", 0, m.start()) + 1
        bare = " ".join(m.group("label").split()).casefold() == "name"
        if bare and _WORD_BEFORE.search(text, line_start, m.start()):
            continue
        words = list(_NON_BLANK.finditer(text, m.start("name"), m.end("name")))
        kept = 0
        while kept < len(words):
            word = words[kept]
            if _is_label_stop(word.group()) or _is_name_term(terms, text, *word.span()):
                break
            if _is_term(terms, text, *word.span()) and not _name_follows(
                text, words[kept + 1 :], terms
            ):
                break
            kept += 1
        if kept:
            yield Span(words[0].start(), words[kept - 1].end(), KIND, LAYER)


def _is_label_stop(token: str) -> bool:
    return token.casefold().strip(".") in _LABEL_NAME_STOP


def _name_follows(text: str, rest: list[re.Match[str]], terms: Allowlist | None) -> bool:
    """Whether the next word of a label name is neither a payslip word nor a term."""
    return bool(rest) and not (
        _is_label_stop(rest[0].group()) or _is_term(terms, text, *rest[0].span())
    )


# A courtesy title before a name. "MS" in capitals needs its full stop ("MS Excel" is a product).
_COURTESY_TITLE = re.compile(
    rf"(?<![\w.])(?:(?:Mr|MR|Mrs|MRS|Ms|Miss|MISS|Mx|Dr|DR|Prof)\.?|MS\.){_BLANKS}+(?=\S)"
)
# Initials as people write them in lists: "R", "S.", "W.A.C.", "W.A.C".
_INITIALS = rf"(?:{_UPPER}\.)+{_UPPER}?|{_UPPER}"
_TITLED_TOKEN = re.compile(rf"(?P<core>{_WORD}|{_INITIALS})(?P<tail>[,;:.!?)]*)")
_INITIALS_TOKEN = re.compile(_INITIALS)
_MAX_TITLED_TOKENS = 7  # "Mr. R W C P RATHNASURIYA": initials first, then the surname


def _titled_names(text: str) -> Iterable[Span]:
    """Names right after a courtesy title: "Mr. R W C P RATHNASURIYA", "Miss. W.A.C. DEWMINI".

    Staff lists write a name as initials and a surname in capitals, which the language model does
    not read as a name (live check of 2026-11-13). After "Mr", "Mrs", "Ms", "Miss", "Mx", "Dr" or
    "Prof" the name is the initials and capitalised or ALL-CAPS words that follow on the line,
    seven at most. It stops at punctuation after a word, at a word that is no name word ("Please",
    "The") and at a lower-case word, and it needs one word of two letters or more: initials alone
    ("Mr. R") are not taken. The title itself is not masked.
    """
    for title in _COURTESY_TITLE.finditer(text):
        line_end = _REST_OF_LINE.match(text, title.end())
        stop = line_end.end() if line_end else len(text)
        start = end = None
        has_word = False
        for token in list(_NON_BLANK.finditer(text, title.end(), stop))[:_MAX_TITLED_TOKENS]:
            m = _TITLED_TOKEN.fullmatch(token.group())
            if m is None:
                break
            core = m.group("core")
            initials = _INITIALS_TOKEN.fullmatch(core) is not None
            if not initials and not is_name_word(core):
                break
            start = token.start() if start is None else start
            end = token.start() + m.end("core")
            has_word = has_word or not initials
            if m.group("tail") and not initials:
                break
        if start is not None and end is not None and has_word:
            yield Span(start, end, KIND, LAYER)


def salutations(text: str, terms: Allowlist | None = None) -> list[Span]:
    """Names after a greeting, a closing, a label or a courtesy title; needs no model."""
    return _without_non_names(
        text,
        (
            *_greeting_names(text),
            *_closing_names(text),
            *_labelled_names(text, terms),
            *_titled_names(text),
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


@cache
def _lexicon() -> frozenset[str]:
    """English words the model's own pipeline lists: its lemmatizer index and its stop words."""
    nlp_engine: Any = analyzer().nlp_engine  # Presidio's spaCy engine, as in `_has_vector`
    nlp = nlp_engine.nlp[_LANGUAGE]
    words: set[str] = set(nlp.Defaults.stop_words)
    if "lemmatizer" in nlp.pipe_names:
        lookups = nlp.get_pipe("lemmatizer").lookups
        if lookups.has_table("lemma_index"):
            index = lookups.get_table("lemma_index")
            for key in index:
                words.update(index[key])
    return frozenset(words)


@cache
def not_name_words() -> frozenset[str]:
    """Words that never stand for a person on their own: stop words, greetings and courtesy
    words, field labels and job titles (lower case)."""
    from spacy.lang.en.stop_words import STOP_WORDS

    return frozenset(STOP_WORDS) | _NOT_NAMES | _TITLE_WORDS


EVERYDAY_NAMES_FILE = Path(__file__).parent / "everyday_names.txt"


@cache
def everyday_names(path: Path = EVERYDAY_NAMES_FILE) -> frozenset[str]:
    """The hand-kept everyday words that are also given names, casefolded (one per line)."""
    words = set()
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        word = line.strip()
        if word and not word.startswith("#"):
            words.add(word.casefold())
    return frozenset(words)


def is_everyday_name(word: str) -> bool:
    """Whether a word of a name is also an everyday English word ("May", "Mark", "Will").

    Only the short hand-kept list in `everyday_names.txt` counts (final re-review, Deviation 1):
    the model's English lexicon also lists many regional given names and surnames ("Silva",
    "Dias", "Costa", "Islam"), and its vocabulary has vectors for nearly every name.
    """
    return word.casefold() in everyday_names()


# A capital right after a letter ("LeaveApply"); not one after "'" or "-" ("D'Silva", "Anne-Marie").
_INNER_CAPITAL = re.compile(r"(?<=[^\W\d_])[A-ZÀ-ÖØ-Þ]")
_CODE_SUFFIX = re.compile(r"(?:Exception|Error)$")


# A surname prefix, then a capitalised rest: "DeZoysa", "McAllister" (final re-review NB-6)
_PREFIXED_SURNAME = re.compile(r"(?:De|Di|Da|Dos|La|Le|Mc|Mac|Van)[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]+")


def _is_code_word(word: str) -> bool:
    """An identifier, not a name: a capital inside it after its first two letters, or a name
    that ends in Exception or Error ("LeaveApply", "SqlException", "ParseError"); a surname
    prefix and a capitalised rest ("DeZoysa", "McAllister") is a name."""
    if _PREFIXED_SURNAME.fullmatch(word):
        return False
    return bool(_INNER_CAPITAL.search(word, 2) or _CODE_SUFFIX.search(word))


def _backstop_word(word: str) -> bool:
    return (
        not word.isupper()
        and not _is_code_word(word)
        and not _is_non_name(word)
        and is_unknown_word(word)
    )


def _is_term(terms: Allowlist | None, text: str, start: int, end: int) -> bool:
    return terms is not None and terms.holds_term(text, start, end)


def _is_name_term(terms: Allowlist | None, text: str, start: int, end: int) -> bool:
    return terms is not None and terms.holds_name_term(text, start, end)


# Closing words and weekdays: never a word of a name to remember for the session.
_CLOSING_NAME_WORDS = frozenset(
    {"thanks", "thank", "best", "cheers", "sincerely", "yours", "faithfully", "truly", "wishes",
     "kind", "kindest", "warm", "warmest", "br", "many", "monday", "tuesday", "wednesday",
     "thursday", "friday", "saturday", "sunday"}
)  # fmt: skip
_NAME_TOKEN = re.compile(rf"{_LETTER}+(?:['\u2019-]{_LETTER}+)*")
_INITIAL_TOKEN = re.compile(rf"{_UPPER}\.")


def is_name_word(token: str) -> bool:
    """Whether a word may be part of a name the session remembers (final re-review NB-5).

    Letters only (an inner ' or - allowed) or an initial ("A."); not a stop word, greeting,
    courtesy, closing, title or team word or a weekday; not an all-capital word of two letters
    (OT, HR). "@Pradeep", "pls", "The", "OT" and "Monday" are not.
    """
    if _INITIAL_TOKEN.fullmatch(token):
        return True
    if not _NAME_TOKEN.fullmatch(token) or (len(token) <= 2 and token.isupper()):
        return False
    key = token.casefold()
    return key not in not_name_words() and key not in _CLOSING_NAME_WORDS


def unknown_words(text: str, terms: Allowlist | None = None) -> list[Span]:
    """The backstop: runs of one to three capitalised words that the model does not know.

    Words must stand next to each other on one line; a known word, a word of an allow-list term
    (`terms`, single-word guide terms included), a comma or a possessive "'s" ends a run. A longer
    run is cut into spans of three.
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
        if not _backstop_word(word) or _is_term(terms, text, start, end):
            flush()
            continue
        if run and not _GAP.fullmatch(text, run[-1][1], start):
            flush()
        run.append((start, end))
        if possessive:
            flush()
    flush()
    return _without_non_names(text, spans)


def _pieces(text: str, start: int, end: int) -> list[Span]:
    """A model span cut at line breaks, tabs and "|", each piece trimmed to its words.

    A piece after the first is dropped when it starts with a job-title word: the model often runs
    a signature's name into the title line under it ("Dilani Jayawardena\\nSenior").
    """
    bounds = [start]
    for m in _BREAK.finditer(text, start, end):
        bounds += [m.start(), m.end()]
    bounds.append(end)
    pieces = []
    for i in range(0, len(bounds), 2):
        words = list(_NON_BLANK.finditer(text, bounds[i], bounds[i + 1]))
        if not words or (i > 0 and _is_title(words[0].group())):
            continue
        pieces.append(Span(words[0].start(), words[-1].end(), KIND, LAYER))
    return pieces


def _model_names(text: str) -> list[Span]:
    results = analyzer().analyze(
        text=text, language=_LANGUAGE, entities=["PERSON"], score_threshold=MIN_SCORE
    )
    return _without_non_names(text, (p for r in results for p in _pieces(text, r.start, r.end)))


_NEXT_WORD = re.compile(rf"[ \u00a0]+(?P<word>{_WORD})(?!\w)")  # in the same cell: no tab


def _is_proper_noun(word: str) -> bool:
    """A capitalised word the English lexicon does not list: a name, not a word ("Ocampo")."""
    bare = _POSSESSIVE.sub("", word)
    return (
        not bare.isupper()
        and not _is_code_word(bare)
        and bare.casefold() not in not_name_words()
        and bare.lower() not in _lexicon()
    )


def _extended(text: str, span: Span, terms: Allowlist | None = None) -> Span:
    """A name with the rest of it that the model left out: the next word on the line when it
    is a proper noun, or the next two when an everyday word stands between ("Rhea" + "May
    Ocampo", where the model took "May" for the month). The new last word is never a word of an
    allow-list term (`terms`, single-word guide terms included): "Kasun Wickramage Nopay" stays
    "Kasun Wickramage" (final re-review NB-7); a guide term in the middle ("May" as a bold UI
    word in "Rhea May Ocampo") does not stop the name (ruling R-c)."""
    first = _NEXT_WORD.match(text, span.end)
    if first is None:
        return span
    if _is_proper_noun(first["word"]):
        if _is_term(terms, text, *first.span("word")):
            return span
        return Span(span.start, first.end(), KIND, LAYER)
    second = _NEXT_WORD.match(text, first.end())
    if (
        second is not None
        and not _is_non_name(first["word"])
        and _is_proper_noun(second["word"])
        and not _is_term(terms, text, *second.span("word"))
    ):
        return Span(span.start, second.end(), KIND, LAYER)
    return span


def _merged(spans: Iterable[Span]) -> list[Span]:
    merged: list[Span] = []
    for span in sorted(spans, key=lambda s: (s.start, s.end)):
        if merged and span.start < merged[-1].end:  # the same name seen by two detectors
            merged[-1] = Span(merged[-1].start, max(merged[-1].end, span.end), KIND, LAYER)
        else:
            merged.append(span)
    return merged


def find(text: str, terms: Allowlist | None = None) -> list[Span]:
    """Layer-4 PERSON spans in text order; a name two detectors find is one span.

    With `terms` the backstop and the growth of a name stop at allow-listed words; cutting a
    found span around a term is the masker's job.
    """
    if not text.strip():
        return []
    spans = (
        set(_model_names(text)) | set(salutations(text, terms)) | set(unknown_words(text, terms))
    )
    return _merged(_extended(text, span, terms) for span in _merged(spans))
