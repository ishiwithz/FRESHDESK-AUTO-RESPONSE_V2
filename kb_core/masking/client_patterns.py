"""Layer 3: per-client regular expressions for employee numbers.

The file is JSON shaped `{"42": ["EMP\\d{5}"]}`: the Freshdesk company id, then its regexes. They
are written by the owner, who knows how each client numbers its staff. A bad file stops the load
with an error that names the company id and the pattern's position, never the regex text; a file
that cannot be read or is not UTF-8 stops it with an error that names the file only.
"""

import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path

from kb_core.masking.engine import Kind, Span

KIND: Kind = "EMPLOYEE_ID"
LAYER = 3

log = logging.getLogger(__name__)


class ClientPatternsError(ValueError):
    """The client-patterns file is missing, unreadable or wrong; the message holds no regex."""


def _compile(company: int, index: int, source: object) -> re.Pattern[str]:
    if not isinstance(source, str):
        raise ClientPatternsError(f"company {company}: pattern {index} is not a string")
    if not source:
        raise ClientPatternsError(f"company {company}: pattern {index} is empty")
    try:
        return re.compile(source)
    except re.error as exc:
        raise ClientPatternsError(
            f"company {company}: pattern {index} is not a valid regular expression ({exc.msg})"
        ) from None


def _company_id(key: str) -> int:
    if not re.fullmatch(r"[0-9]+", key):
        raise ClientPatternsError(f"company id {key!r} is not a whole number")
    return int(key)


def load(path: Path | None) -> dict[int, tuple[re.Pattern[str], ...]]:
    """Company id -> compiled patterns. `None`, or a file that is not there, gives `{}`."""
    if path is None:
        return {}
    if not path.is_file():
        log.warning("masking client patterns file not found", extra={"file": path.name})
        return {}
    try:
        content = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:  # its message quotes the bytes: say what, not which
        raise ClientPatternsError(f"client patterns file {path} is not UTF-8 text") from None
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        message = f"client patterns file {path} cannot be read ({reason})"
        raise ClientPatternsError(message) from None
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ClientPatternsError(f"client patterns file is not valid JSON ({exc.msg})") from None
    if not isinstance(data, dict):
        raise ClientPatternsError(
            "client patterns file must be a JSON object of company id -> list"
        )

    loaded: dict[int, tuple[re.Pattern[str], ...]] = {}
    for key, sources in data.items():
        company = _company_id(key)
        if company in loaded:
            raise ClientPatternsError(f"company {company} appears twice")
        if not isinstance(sources, list):
            raise ClientPatternsError(f"company {company}: expected a list of regular expressions")
        loaded[company] = tuple(_compile(company, i, source) for i, source in enumerate(sources))
    return loaded


def find(text: str, patterns: Sequence[re.Pattern[str]]) -> list[Span]:
    """Every non-empty match of every pattern, as an EMPLOYEE_ID span."""
    return [
        Span(m.start(), m.end(), KIND, LAYER)
        for pattern in patterns
        for m in pattern.finditer(text)
        if m.end() > m.start()
    ]
