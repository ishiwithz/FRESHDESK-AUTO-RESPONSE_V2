"""Catch-all (layer 5): digit runs that no earlier layer claimed.

* Any run of 8 or more digits. A run inside a hex value (`0x80070005`, `0X1F2E3D4C5B`) is not
  personal data and is skipped.
* A number of 5 to 7 digits that stands alone on its line or in its table cell (between tabs or
  "|"). Staff lists pasted without a header row put the employee number on a line of its own
  ("110955" above "Mr. R W C P RATHNASURIYA"; live check of 2026-11-13, decision 13), and no
  label says what it is. A count or an amount written alone on a line is masked too: that costs
  a little of the reply's detail, never a leak. Four digits or fewer stay (a year, an error code).
"""

import re

from kb_core.masking.engine import Kind, Span

KIND: Kind = "NUMBER"
LAYER = 5
VERIFIED = False

# Digits only, so no spaces or dashes to normalise; \d also covers other scripts' digits.
# A hex token is matched first, as a whole, so the digits inside it are never looked at.
_RUN = re.compile(r"(?<!\w)(?P<hex>0[xX][0-9A-Fa-f]+)|(?<!\d)\d{8,}")
_BLANK = r"[ \u00a0]"
# Alone between two cell or line edges: start or end of the text, a line break, a tab or a "|".
_ALONE = re.compile(rf"(?:^|(?<=[\r\n\t|])){_BLANK}*(?P<number>\d{{5,7}}){_BLANK}*(?=$|[\r\n\t|])")


def find(text: str) -> list[Span]:
    runs = [Span(m.start(), m.end(), KIND, LAYER) for m in _RUN.finditer(text) if m["hex"] is None]
    alone = [Span(*m.span("number"), KIND, LAYER) for m in _ALONE.finditer(text)]
    return runs + alone
