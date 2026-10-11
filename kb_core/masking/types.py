"""MaskedText type and the masking hook (the real masker arrives in Phase 3)."""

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
    """The only way to create a MaskedText; for masker implementations and test fakes."""
    masked = object.__new__(MaskedText)
    object.__setattr__(masked, "text", text)
    object.__setattr__(masked, "_token", _TOKEN)
    return masked


@runtime_checkable
class Masker(Protocol):
    def mask(self, text: str) -> MaskedText: ...


class MaskingUnavailableError(RuntimeError):
    """Raised when masking is requested but no real masker exists yet."""


class _UnavailableMasker:
    def mask(self, text: str) -> MaskedText:
        raise MaskingUnavailableError(
            "Masking is not available until Phase 3; search and ticket ingestion "
            "refuse to send unmasked text to OpenAI."
        )


def default_masker() -> Masker:
    return _UnavailableMasker()
