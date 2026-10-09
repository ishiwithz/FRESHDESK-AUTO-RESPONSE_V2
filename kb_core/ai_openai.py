"""OpenAI adapter: the only module that imports ``openai`` (spec section 9)."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Sequence

import openai
import tiktoken
from openai.types.responses import EasyInputMessageParam
from pydantic import ValidationError

from kb_core.ai import (
    DISTILLATION_SCHEMA,
    AIError,
    Distillation,
    ModelCheckError,
)
from kb_core.config import Settings
from kb_core.masking import MaskedText

log = logging.getLogger(__name__)

EMBEDDING_MAX_TOKENS = 8191
EMBEDDING_BATCH_SIZE = 64
PROBE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


class OpenAIClient:
    """Implements the embedding, distillation, vision and model-check parts of ``AIClient``."""

    def __init__(self, settings: Settings, client: openai.OpenAI | None = None) -> None:
        self._settings = settings
        self._client = client or openai.OpenAI(
            api_key=settings.require("openai_api_key"),
            base_url=settings.openai_base_url,
        )
        if client is not None:
            settings.require("openai_api_key")
        self._encoding = tiktoken.get_encoding("cl100k_base")

    @property
    def embedding_model_id(self) -> str:
        return f"{self._settings.embedding_model}@{self._settings.embedding_dimensions}"

    def _log(self, operation: str, model: str, items: int) -> None:
        log.info("ai_call", extra={"operation": operation, "model": model, "items": items})

    def _truncate(self, text: str) -> str:
        tokens = self._encoding.encode(text, disallowed_special=())
        if len(tokens) <= EMBEDDING_MAX_TOKENS:
            return text
        return self._encoding.decode(tokens[:EMBEDDING_MAX_TOKENS])

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        model = self._settings.embedding_model
        dims = self._settings.embedding_dimensions
        prepared = [self._truncate(t) for t in texts]
        vectors: list[list[float]] = []
        for start in range(0, len(prepared), EMBEDDING_BATCH_SIZE):
            batch = prepared[start : start + EMBEDDING_BATCH_SIZE]
            self._log("embed", model, len(batch))
            response = self._client.embeddings.create(model=model, input=batch, dimensions=dims)
            data = sorted(response.data, key=lambda d: d.index)
            if len(data) != len(batch):
                raise AIError(
                    f"embedding model {model} returned {len(data)} vectors for {len(batch)} inputs"
                )
            for item in data:
                if len(item.embedding) != dims:
                    raise AIError(
                        f"embedding model {model} returned {len(item.embedding)} dimensions, "
                        f"expected {dims}"
                    )
                vectors.append(list(item.embedding))
        return vectors

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed(list(texts))

    def embed_masked(self, texts: Sequence[MaskedText]) -> list[list[float]]:
        return self._embed([m.text for m in texts])

    def distill(self, text: MaskedText, instructions: str) -> Distillation:
        model = self._settings.llm_model
        self._log("distill", model, 1)
        response = self._client.responses.create(
            model=model,
            instructions=instructions,
            input=text.text,
            text={
                "format": {
                    "type": "json_schema",
                    "name": "ticket_distillation",
                    "schema": DISTILLATION_SCHEMA,
                    "strict": True,
                }
            },
        )
        try:
            return Distillation.model_validate(json.loads(response.output_text))
        except (ValueError, ValidationError) as exc:
            raise AIError(f"model {model} returned an invalid distillation") from exc

    def describe_image(self, png: bytes, context: str) -> str:
        model = self._settings.vision_model
        self._log("describe_image", model, 1)
        data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        message: EasyInputMessageParam = {
            "role": "user",
            "content": [
                {"type": "input_text", "text": context},
                {"type": "input_image", "image_url": data_url, "detail": "auto"},
            ],
        }
        response = self._client.responses.create(model=model, input=[message])
        return response.output_text.strip()

    def verify_models(self, *, probe_vision: bool = False) -> None:
        s = self._settings
        checks = [
            ("EMBEDDING_MODEL", s.embedding_model),
            ("LLM_MODEL", s.llm_model),
            ("VISION_MODEL", s.vision_model),
        ]
        seen: set[str] = set()
        for key, name in checks:
            if name in seen:
                continue
            seen.add(name)
            self._log("verify_model", name, 1)
            try:
                self._client.models.retrieve(name)
            except openai.NotFoundError as exc:
                raise ModelCheckError(
                    f"{key} '{name}' was not found in the OpenAI account"
                ) from exc
        if probe_vision:
            try:
                self.describe_image(PROBE_PNG, "Describe this image in one word.")
            except openai.BadRequestError as exc:
                raise ModelCheckError(
                    f"VISION_MODEL '{s.vision_model}' does not accept images"
                ) from exc
