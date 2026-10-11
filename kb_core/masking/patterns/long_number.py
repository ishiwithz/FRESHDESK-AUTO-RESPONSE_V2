"""Catch-all (layer 5): any run of 8 or more digits that no earlier layer claimed."""

import re

from kb_core.masking.engine import Kind, Span

KIND: Kind = "NUMBER"
LAYER = 5
VERIFIED = False

# Digits only, so no spaces or dashes to normalise; \d also covers other scripts' digits.
_RUN = re.compile(r"(?<!\d)\d{8,}")


def find(text: str) -> list[Span]:
    return [Span(m.start(), m.end(), KIND, LAYER) for m in _RUN.finditer(text)]
