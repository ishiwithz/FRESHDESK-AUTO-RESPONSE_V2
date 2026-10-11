"""Pattern detectors: one small module per kind of personal data.

Each module has `KIND`, `LAYER`, `VERIFIED` (False until its regexes are checked against real
samples, spec section 6) and `find(text)`, which returns spans that index `text` as given.
`COMMON` are the layer-2 patterns, `CATCH_ALL` the layer-5 digit-run detector.
"""

from typing import Protocol

from kb_core.masking.engine import Kind, Span
from kb_core.masking.patterns import dob, email, employee_no, id_code, long_number, money, phone


class PatternModule(Protocol):
    KIND: Kind
    LAYER: int
    VERIFIED: bool

    def find(self, text: str) -> list[Span]: ...


COMMON: tuple[PatternModule, ...] = (email, phone, id_code, employee_no, money, dob)
CATCH_ALL: PatternModule = long_number

__all__ = ["CATCH_ALL", "COMMON", "PatternModule"]
