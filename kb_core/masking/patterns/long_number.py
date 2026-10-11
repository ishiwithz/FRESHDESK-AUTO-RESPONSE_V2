"""Catch-all (layer 5): any run of 8 or more digits that no earlier layer claimed.

A run inside a hex value (`0x80070005`, `0X1F2E3D4C5B`) is not personal data and is skipped.
"""

import re

from kb_core.masking.engine import Kind, Span

KIND: Kind = "NUMBER"
LAYER = 5
VERIFIED = False

# Digits only, so no spaces or dashes to normalise; \d also covers other scripts' digits.
# A hex token is matched first, as a whole, so the digits inside it are never looked at.
_RUN = re.compile(r"(?<!\w)(?P<hex>0[xX][0-9A-Fa-f]+)|(?<!\d)\d{8,}")


def find(text: str) -> list[Span]:
    return [Span(m.start(), m.end(), KIND, LAYER) for m in _RUN.finditer(text) if m["hex"] is None]
