"""OpenAI adapter: the only module that imports ``openai`` (spec section 9)."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import openai
import tiktoken
from openai.types.responses import EasyInputMessageParam
from pydantic import ValidationError

from kb_core.ai import (
    DISTILLATION_SCHEMA,
    AIError,
    AIFatalError,
    AIRetryableError,
    BatchFailedError,
    BatchResults,
    Distillation,
    JsonAnswer,
    ModelCheckError,
)
from kb_core.config import Settings
from kb_core.masking import MaskedText

log = logging.getLogger(__name__)

OPENAI_TIMEOUT = openai.Timeout(60.0, connect=5.0)
OPENAI_MAX_RETRIES = 2
EMBEDDING_MAX_TOKENS = 8191
EMBEDDING_BATCH_SIZE = 64
# The probe's output limit: the icon-label limit of the guide scan (`guide_ingestor.images`), and
# the smallest `max_output_tokens` the Responses API accepts.
PROBE_MAX_TOKENS = 16
PROBE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


BATCH_RUNNING = frozenset({"validating", "in_progress", "finalizing"})
AZURE_HOST_SUFFIXES = (
    ".openai.azure.com",
    ".cognitiveservices.azure.com",
    ".services.ai.azure.com",
)


def is_azure(base_url: str | None) -> bool:
    """True for an Azure OpenAI / AI Foundry endpoint: the model settings are deployment names."""
    host = urlsplit(base_url).hostname if base_url else None
    return host is not None and host.endswith(AZURE_HOST_SUFFIXES)


def _translate(operation: str, model: str, exc: openai.OpenAIError) -> AIError:
    """Map an OpenAI failure to the AIClient contract; never includes request text."""
    where = f"OpenAI {operation} ({model})"
    if isinstance(exc, openai.APITimeoutError):
        return AIRetryableError(f"{where} timed out")
    if isinstance(exc, openai.APIConnectionError):
        return AIRetryableError(f"{where} could not connect")
    if isinstance(exc, openai.APIStatusError):
        code = exc.status_code
        if code == 429 or code >= 500:
            return AIRetryableError(f"{where} failed with status {code}")
        return AIFatalError(f"{where} failed with status {code}", code)
    return AIFatalError(f"{where} failed")


def _jsonl(text: str) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


class OpenAIClient:
    """OpenAI implementation of ``AIClient``."""

    def __init__(self, settings: Settings, client: openai.OpenAI | None = None) -> None:
        self._settings = settings
        self._client = client or openai.OpenAI(
            api_key=settings.require("openai_api_key"),
            base_url=settings.openai_base_url,
            timeout=OPENAI_TIMEOUT,
            max_retries=OPENAI_MAX_RETRIES,
        )
        if client is not None:
            settings.require("openai_api_key")
        self._encoding = tiktoken.get_encoding("cl100k_base")

    @property
    def embedding_model_id(self) -> str:
        return f"{self._settings.embedding_model}@{self._settings.embedding_dimensions}"

    def _call[T](self, operation: str, model: str, fn: Callable[[], T]) -> T:
        try:
            return fn()
        except openai.OpenAIError as exc:
            raise _translate(operation, model, exc) from None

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
            response = self._call(
                "embeddings",
                model,
                partial(self._client.embeddings.create, model=model, input=batch, dimensions=dims),
            )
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

    def _distill_body(self, text: MaskedText, instructions: str) -> dict[str, Any]:
        return {
            "model": self._settings.llm_model,
            "instructions": instructions,
            "input": text.text,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "ticket_distillation",
                    "schema": DISTILLATION_SCHEMA,
                    "strict": True,
                }
            },
        }

    def _parse_distillation(self, output_text: str) -> Distillation:
        try:
            return Distillation.model_validate(json.loads(output_text))
        except (ValueError, ValidationError):
            raise AIError(
                f"model {self._settings.llm_model} returned an invalid distillation"
            ) from None

    def distill(self, text: MaskedText, instructions: str) -> Distillation:
        self._log("distill", self._settings.llm_model, 1)
        model = self._settings.llm_model
        body = self._distill_body(text, instructions)
        response = self._call("responses", model, lambda: self._client.responses.create(**body))
        return self._parse_distillation(response.output_text)

    def draft_json(
        self, text: MaskedText, instructions: str, schema: Mapping[str, Any], name: str
    ) -> JsonAnswer:
        model = self._settings.require("draft_model")
        self._log("draft_json", model, 1)
        response = self._call(
            "responses",
            model,
            lambda: self._client.responses.create(
                model=model,
                instructions=instructions,
                input=text.text,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": name,
                        "schema": dict(schema),
                        "strict": True,
                    }
                },
            ),
        )
        usage = response.usage
        return JsonAnswer(
            text=response.output_text,
            input_tokens=usage.input_tokens if usage else 0,
            output_tokens=usage.output_tokens if usage else 0,
        )

    def submit_distill_batch(self, items: Mapping[str, MaskedText], instructions: str) -> str:
        if not items:
            raise ValueError("cannot submit an empty batch")
        lines = [
            json.dumps(
                {
                    "custom_id": custom_id,
                    "method": "POST",
                    "url": "/v1/responses",
                    "body": self._distill_body(text, instructions),
                }
            )
            for custom_id, text in items.items()
        ]
        data = "\n".join([*lines, ""]).encode("utf-8")
        self._log("distill_batch_submit", self._settings.llm_model, len(lines))
        model = self._settings.llm_model
        uploaded = self._call(
            "files",
            model,
            lambda: self._client.files.create(
                file=("distill.jsonl", data, "application/jsonl"), purpose="batch"
            ),
        )
        batch = self._call(
            "batches",
            model,
            lambda: self._client.batches.create(
                input_file_id=uploaded.id, endpoint="/v1/responses", completion_window="24h"
            ),
        )
        return batch.id

    def collect_distill_batch(self, batch_id: str) -> BatchResults | None:
        model = self._settings.llm_model
        batch = self._call("batches", model, lambda: self._client.batches.retrieve(batch_id))
        if batch.status in BATCH_RUNNING:
            return None
        if batch.status != "completed":
            raise BatchFailedError(f"batch {batch_id} ended with status {batch.status}")
        results: BatchResults = {}
        if batch.output_file_id:
            out_id = batch.output_file_id
            text = self._call("files", model, lambda: self._client.files.content(out_id)).text
            for line in _jsonl(text):
                custom_id, outcome = self._parse_batch_line(line)
                results[custom_id] = outcome
        if batch.error_file_id:
            err_id = batch.error_file_id
            text = self._call("files", model, lambda: self._client.files.content(err_id)).text
            for line in _jsonl(text):
                custom_id, outcome = self._parse_batch_line(line)
                results.setdefault(custom_id, outcome)
        return results

    def _parse_batch_line(self, line: dict[str, Any]) -> tuple[str, Distillation | str]:
        custom_id = str(line.get("custom_id", ""))
        error = line.get("error")
        if error:
            return custom_id, f"batch error {error.get('code', 'unknown')}"
        response = line.get("response") or {}
        status = response.get("status_code")
        if status != 200:
            return custom_id, f"batch request failed with status {status}"
        try:
            parsed = openai.types.responses.Response.model_validate(response.get("body"))
            return custom_id, self._parse_distillation(parsed.output_text)
        except (AIError, ValueError):
            return custom_id, "batch response was not a valid distillation"

    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        """The answer, stripped. `max_output_tokens` (Responses API) also counts reasoning
        tokens; an answer cut by it is returned as far as it got (possibly empty), with a
        warning."""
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
        limit = openai.omit if max_output_tokens is None else max_output_tokens
        response = self._call(
            "responses",
            model,
            lambda: self._client.responses.create(
                model=model, input=[message], max_output_tokens=limit
            ),
        )
        if response.status == "incomplete":
            details = response.incomplete_details
            log.warning(
                "image description incomplete",
                extra={
                    "model": model,
                    "reason": details.reason if details else None,
                    "max_output_tokens": max_output_tokens,
                },
            )
        return response.output_text.strip()

    def verify_models(self, *, probe_vision: bool = False) -> None:
        s = self._settings
        checks = [
            ("EMBEDDING_MODEL", s.embedding_model),
            ("LLM_MODEL", s.llm_model),
            ("VISION_MODEL", s.vision_model),
        ]
        azure = is_azure(s.openai_base_url)
        where = "as a deployment on the Azure endpoint" if azure else "in the OpenAI account"
        seen: set[str] = set()
        for key, name in checks:
            if name in seen:
                continue
            seen.add(name)
            self._log("verify_model", name, 1)
            try:
                if azure:
                    self._probe_deployment(key, name)
                else:
                    self._client.models.retrieve(name)
            except openai.NotFoundError:
                raise ModelCheckError(f"{key} '{name}' was not found {where}") from None
            except openai.PermissionDeniedError:
                raise ModelCheckError(
                    f"{key} '{name}' is not permitted for this OpenAI account"
                ) from None
            except openai.OpenAIError as exc:
                raise _translate("models", name, exc) from None
        if probe_vision:
            self._probe_vision()

    def _probe_deployment(self, key: str, name: str) -> None:
        """Azure's models API lists base models, not deployments, so each deployment answers one
        tiny request instead (the embedding probe also checks EMBEDDING_DIMENSIONS)."""
        if key == "EMBEDDING_MODEL":
            dims = self._settings.embedding_dimensions
            self._client.embeddings.create(model=name, input=["ping"], dimensions=dims)
        else:
            self._client.responses.create(
                model=name, input="Reply with OK.", max_output_tokens=PROBE_MAX_TOKENS
            )

    def _probe_vision(self) -> None:
        """One tiny image with the smallest output limit the guide scan uses (an icon label):
        the model must accept images and answer within that limit."""
        model = self._settings.vision_model
        try:
            answer = self.describe_image(
                PROBE_PNG, "Describe this image in one word.", max_output_tokens=PROBE_MAX_TOKENS
            )
        except AIFatalError as exc:
            if exc.status_code != 400:
                raise
            raise ModelCheckError(
                f"VISION_MODEL '{model}' refused the image probe (status 400): it may not accept "
                f"images or a {PROBE_MAX_TOKENS}-token output limit"
            ) from None
        if not answer:
            raise ModelCheckError(
                f"VISION_MODEL '{model}' gave no text within {PROBE_MAX_TOKENS} output tokens "
                "(a reasoning model can spend them all on reasoning); icon labels would be empty"
            )
