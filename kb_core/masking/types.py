"""MaskedText type and the masking hook (the real masker arrives in Phase 3)."""

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

_TOKEN = object()


@dataclass(frozen=True, slots=True)
class MaskedText:
    """Text that has passed through a masker. Create only via issue_masked_text()."""

    text: str
    _token: object | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._token is not _TOKEN:
            raise TypeError("MaskedText can only be issued by kb_core.masking")


def issue_masked_text(text: str) -> MaskedText:
    """The only way to create a MaskedText; for masker implementations and test fakes."""
    return MaskedText(text, _TOKEN)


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
