"""MaskedText type, the `Masker` protocol and the default masker."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import NoReturn, Protocol, runtime_checkable

_TOKEN = object()


@dataclass(frozen=True, slots=True)
class MaskedText:
    """Text that has passed through a masker. Create only via issue_masked_text().

    The issuing token is not a constructor argument, so dataclasses.replace(), copy and pickle
    cannot build a MaskedText around text that never went through a masker.
    """

    text: str
    _token: object | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._token is not _TOKEN:
            raise TypeError("MaskedText can only be issued by kb_core.masking")

    def __replace__(self, **changes: object) -> NoReturn:
        raise TypeError("MaskedText cannot be copied with changes; use issue_masked_text()")

    def __copy__(self) -> NoReturn:
        raise TypeError("MaskedText cannot be copied; use issue_masked_text()")

    def __deepcopy__(self, memo: dict[int, object]) -> NoReturn:
        raise TypeError("MaskedText cannot be copied; use issue_masked_text()")

    def __reduce__(self) -> NoReturn:
        raise TypeError("MaskedText cannot be pickled; use issue_masked_text()")


def issue_masked_text(text: str) -> MaskedText:
    """The only way to create a MaskedText; for masker implementations and test fakes.

    Code outside `kb_core.masking` and the tests must not call it (ruff TID251 bans it there);
    use a masker, and `join_masked` to put masked parts together.
    """
    masked = object.__new__(MaskedText)
    object.__setattr__(masked, "text", text)
    object.__setattr__(masked, "_token", _TOKEN)
    return masked


def join_masked(sep: str, parts: Sequence[MaskedText]) -> MaskedText:
    """Masked parts joined into one, for a prompt made of several (subject, messages, comment).

    `sep` must hold no letters or digits ("\\n\\n", "\\n---\\n"), so nothing unmasked can come in
    through it; mask a label such as "Client:" with the session and pass it as a part instead.
    """
    if any(c.isalnum() for c in sep):
        raise ValueError("join_masked: the separator must hold no letters or digits")
    for part in parts:
        if not isinstance(part, MaskedText):
            raise TypeError("join_masked takes MaskedText parts only")
    return issue_masked_text(sep.join(part.text for part in parts))


@runtime_checkable
class Masker(Protocol):
    def mask(self, text: str) -> MaskedText: ...


class MaskingUnavailableError(RuntimeError):
    """Raised when masking cannot run on this machine, e.g. the spaCy model is not installed."""


def default_masker() -> Masker:
    """The process-wide masker: the real one, with the hand-kept allow-list only."""
    from kb_core.masking.masker import get_masker  # masker imports this module

    return get_masker()
