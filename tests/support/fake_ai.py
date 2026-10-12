"""Deterministic fake AI client for tests (no network, no ``hash()``)."""

import hashlib
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from kb_core.ai import BatchResults, Distillation, JsonAnswer
from kb_core.masking import MaskedText

_TOKEN = re.compile(r"[a-z0-9]+")


def _default_distill(text: MaskedText) -> Distillation:
    return Distillation(
        is_useful=True,
        problem=text.text[:200],
        cause=None,
        resolution_steps=[],
        module=None,
        category=None,
        guide_sections_mentioned=[],
    )


class FakeAI:
    dims: int = 1024
    embedding_model_id = "fake-embedding@1024"

    def __init__(
        self,
        distill_result: Callable[[MaskedText], Distillation] | None = None,
        draft_result: Callable[[MaskedText], str] | None = None,
    ) -> None:
        self.distill_result = distill_result or _default_distill
        self.draft_result = draft_result or (lambda text: "{}")
        self.draft_inputs: list[tuple[MaskedText, str]] = []
        self.embed_text_inputs: list[str] = []
        self.embed_masked_inputs: list[MaskedText] = []
        self.distill_inputs: list[MaskedText] = []
        self.describe_inputs: list[tuple[bytes, str]] = []
        self.describe_limits: list[int | None] = []  # max_output_tokens of each describe call
        self.verify_calls = 0
        self.submit_calls = 0
        self.collect_calls = 0
        self._batches: dict[str, dict[str, MaskedText]] = {}

    @property
    def call_count(self) -> int:
        return (
            len(self.embed_text_inputs)
            + len(self.embed_masked_inputs)
            + len(self.distill_inputs)
            + len(self.describe_inputs)
            + len(self.draft_inputs)
            + self.verify_calls
            + self.submit_calls
            + self.collect_calls
        )

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dims
        tokens = _TOKEN.findall(text.lower())
        for token in tokens:
            data = token.encode()
            idx = int.from_bytes(hashlib.blake2b(data, digest_size=8).digest()) % self.dims
            sign = 1.0 if hashlib.blake2b(data + b"#", digest_size=8).digest()[-1] & 1 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]]:
        self.embed_text_inputs.extend(texts)
        return [self._embed(t) for t in texts]

    def embed_masked(self, texts: Sequence[MaskedText]) -> list[list[float]]:
        self.embed_masked_inputs.extend(texts)
        return [self._embed(t.text) for t in texts]

    def distill(self, text: MaskedText, instructions: str) -> Distillation:
        self.distill_inputs.append(text)
        return self.distill_result(text)

    def draft_json(
        self, text: MaskedText, instructions: str, schema: Mapping[str, Any], name: str
    ) -> JsonAnswer:
        self.draft_inputs.append((text, instructions))
        return JsonAnswer(
            text=self.draft_result(text), input_tokens=len(text.text) // 4, output_tokens=100
        )

    def describe_image(
        self, png: bytes, context: str, *, max_output_tokens: int | None = None
    ) -> str:
        self.describe_inputs.append((png, context))
        self.describe_limits.append(max_output_tokens)
        return f"fake description {hashlib.sha256(png).hexdigest()[:8]}"

    def verify_models(self, *, probe_vision: bool = False) -> None:
        self.verify_calls += 1

    def submit_distill_batch(self, items: Mapping[str, MaskedText], instructions: str) -> str:
        self.submit_calls += 1
        batch_id = f"fake-batch-{len(self._batches) + 1}"
        self._batches[batch_id] = dict(items)
        return batch_id

    def collect_distill_batch(self, batch_id: str) -> BatchResults | None:
        self.collect_calls += 1
        items = self._batches[batch_id]
        return {cid: self.distill(text, "") for cid, text in items.items()}
