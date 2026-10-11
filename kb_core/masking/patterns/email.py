"""E-mail addresses."""

import re

from kb_core.masking.engine import Kind, Span

KIND: Kind = "EMAIL"
LAYER = 2
VERIFIED = False

# The lookbehind lets the local part start only at the beginning of a run, so a long run of
# word characters is scanned once, not once per character.
_EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}")


def find(text: str) -> list[Span]:
    return [Span(m.start(), m.end(), KIND, LAYER) for m in _EMAIL.finditer(text)]
