"""AI contract: every model call goes through an ``AIClient`` (spec section 9)."""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from kb_core.config import Settings
from kb_core.masking import MaskedText


class Distillation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    is_useful: bool
    problem: str
    cause: str | None
    resolution_steps: list[str]
    module: str | None
    category: str | None
    guide_sections_mentioned: list[str]


DISTILLATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "is_useful",
        "problem",
        "cause",
        "resolution_steps",
        "module",
        "category",
        "guide_sections_mentioned",
    ],
    "properties": {
        "is_useful": {"type": "boolean"},
        "problem": {"type": "string"},
        "cause": {"type": ["string", "null"]},
        "resolution_steps": {"type": "array", "items": {"type": "string"}},
        "module": {"type": ["string", "null"]},
        "category": {"type": ["string", "null"]},
        "guide_sections_mentioned": {"type": "array", "items": {"type": "string"}},
    },
}


class JsonAnswer(BaseModel):
    """A model's JSON answer (not yet validated by the caller) and the tokens it cost."""

    model_config = ConfigDict(frozen=True)

    text: str
    input_tokens: int
    output_tokens: int


class AIError(RuntimeError):
    """Base class for AI adapter failures."""


class AIRetryableError(AIError):
    """Transient failure (connection, timeout, rate limit, 5xx): the caller may retry later."""


class AIFatalError(AIError):
    """Permanent failure (bad request, auth, permission, not found): retrying will not help."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ModelCheckError(AIError):
    """A configured model is unavailable or unusable."""


class BatchFailedError(AIError):
    """A batch job failed as a whole."""


type BatchResults = dict[str, Distillation | str]


@runtime_checkable
class AIClient(Protocol):
    @property
    def embedding_model_id(self) -> str: ...

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed guide text only."""
        ...

    def embed_masked(self, texts: Sequence[MaskedText]) -> list[list[float]]:
        """Embed ticket text and search queries."""
        ...

    def distill(self, text: MaskedText, instructions: str) -> Distillation: ...

    def draft_json(
        self, text: MaskedText, instructions: str, schema: Mapping[str, Any], name: str
    ) -> JsonAnswer:
        """A JSON answer of DRAFT_MODEL that follows `schema`, for a masked ticket prompt."""
        ...

    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        """The model's answer to `context` about the image, at most `max_output_tokens` long
        (reasoning tokens included); may be empty."""
        ...

    def verify_models(self, *, probe_vision: bool = False) -> None: ...

    def submit_distill_batch(self, items: Mapping[str, MaskedText], instructions: str) -> str: ...

    def collect_distill_batch(self, batch_id: str) -> BatchResults | None:
        """Return None while the batch is not finished."""
        ...


def get_ai_client(settings: Settings) -> AIClient:
    from kb_core.ai_openai import OpenAIClient

    return OpenAIClient(settings)
