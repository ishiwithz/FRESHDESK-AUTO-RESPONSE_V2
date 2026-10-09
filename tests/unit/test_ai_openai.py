from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import openai
import pytest
import tiktoken

from kb_core.ai import DISTILLATION_SCHEMA, AIError, Distillation, ModelCheckError
from kb_core.ai_openai import OpenAIClient
from kb_core.config import MissingSettingError, Settings
from kb_core.masking import MaskedText, issue_masked_text

Handler = Callable[[httpx.Request], httpx.Response]

GOOD_DISTILLATION = {
    "is_useful": True,
    "problem": "p",
    "cause": None,
    "resolution_steps": ["a"],
    "module": "LM",
    "category": None,
    "guide_sections_mentioned": [],
}


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, database_url="postgresql://x", **kw)  # type: ignore[call-arg]


def make_client(handler: Handler) -> OpenAIClient:
    raw = openai.OpenAI(
        api_key="test-key",
        base_url="https://api.test/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return OpenAIClient(settings(openai_api_key="test-key"), client=raw)


def embeddings_body(vectors: list[list[float]], order: list[int] | None = None) -> dict[str, Any]:
    idx = order if order is not None else list(range(len(vectors)))
    return {
        "object": "list",
        "data": [{"object": "embedding", "index": i, "embedding": vectors[i]} for i in idx],
        "model": "text-embedding-3-large",
        "usage": {"prompt_tokens": 1, "total_tokens": 1},
    }


def responses_body(text: str) -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 0,
        "model": "gpt-6-luna",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
    }


def json_response(body: dict[str, Any], status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=body)


def masked(text: str) -> MaskedText:
    return issue_masked_text(text)


def test_embed_texts_sends_model_and_dimensions() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        seen.append(json.loads(request.content))
        vecs = [[0.0] * 1024, [1.0] * 1024]
        return json_response(embeddings_body(vecs, order=[1, 0]))

    out = make_client(handler).embed_texts(["a", "b"])
    assert seen[0]["model"] == "text-embedding-3-large"
    assert seen[0]["dimensions"] == 1024
    assert out == [[0.0] * 1024, [1.0] * 1024]


def test_embed_batches_at_64() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        n = len(json.loads(request.content)["input"])
        sizes.append(n)
        return json_response(embeddings_body([[0.0] * 1024] * n))

    out = make_client(handler).embed_texts([f"t{i}" for i in range(130)])
    assert sizes == [64, 64, 2]
    assert len(out) == 130


def test_embed_truncates_long_input() -> None:
    enc = tiktoken.get_encoding("cl100k_base")
    long_text = enc.decode(enc.encode("hello world " * 5000)[:9000])
    assert len(enc.encode(long_text)) >= 9000
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        seen.extend(json.loads(request.content)["input"])
        return json_response(embeddings_body([[0.0] * 1024]))

    make_client(handler).embed_texts([long_text])
    assert len(enc.encode(seen[0])) == 8191


def test_embed_rejects_wrong_dimension() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        return json_response(embeddings_body([[0.1, 0.2, 0.3]]))

    with pytest.raises(AIError):
        make_client(handler).embed_texts(["a"])


def test_embed_masked_sends_masked_text_only() -> None:
    seen: list[Any] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        seen.append(json.loads(request.content)["input"])
        return json_response(embeddings_body([[0.0] * 1024]))

    make_client(handler).embed_masked([masked("hi <EMAIL_1>")])
    assert seen == [["hi <EMAIL_1>"]]


def test_distill_uses_strict_json_schema() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/responses"
        seen.append(json.loads(request.content))
        return json_response(responses_body(json.dumps(GOOD_DISTILLATION)))

    result = make_client(handler).distill(masked("ticket body"), "be brief")
    body = seen[0]
    assert body["model"] == "gpt-6-luna"
    assert body["instructions"] == "be brief"
    assert body["input"] == "ticket body"
    assert body["text"]["format"] == {
        "type": "json_schema",
        "name": "ticket_distillation",
        "schema": DISTILLATION_SCHEMA,
        "strict": True,
    }
    assert result == Distillation.model_validate(GOOD_DISTILLATION)


def test_distill_invalid_output_raises_without_leaking_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/responses"
        return json_response(responses_body("not json"))

    with pytest.raises(AIError) as exc:
        make_client(handler).distill(masked("secret ticket words"), "x")
    assert "secret ticket words" not in str(exc.value)


def test_describe_image_sends_data_url() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/responses"
        seen.append(json.loads(request.content))
        return json_response(responses_body("  a screen  "))

    out = make_client(handler).describe_image(b"\x89PNG", "ctx")
    content = seen[0]["input"][0]["content"]
    assert content[0] == {"type": "input_text", "text": "ctx"}
    assert content[1]["type"] == "input_image"
    assert content[1]["image_url"].startswith("data:image/png;base64,")
    assert out == "a screen"


def model_body(name: str) -> dict[str, Any]:
    return {"id": name, "object": "model", "created": 0, "owned_by": "o"}


def test_verify_models_reports_missing_model_by_env_key() -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/v1/models/gpt-6-luna":
            return json_response({"error": {"message": "nope", "type": "x"}}, 404)
        if request.url.path == "/v1/models/text-embedding-3-large":
            return json_response(model_body("text-embedding-3-large"))
        raise AssertionError(request.url.path)

    with pytest.raises(ModelCheckError, match="LLM_MODEL"):
        make_client(handler).verify_models()
    assert paths.count("/v1/models/gpt-6-luna") == 1
    assert paths.count("/v1/models/text-embedding-3-large") == 1


def test_verify_models_vision_probe() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/v1/models/"):
            return json_response(model_body(request.url.path.rsplit("/", 1)[1]))
        if request.url.path == "/v1/responses":
            return json_response({"error": {"message": "bad", "type": "x"}}, 400)
        raise AssertionError(request.url.path)

    with pytest.raises(ModelCheckError, match="VISION_MODEL"):
        make_client(handler).verify_models(probe_vision=True)


@pytest.mark.usefixtures("clean_env")
def test_client_requires_api_key() -> None:
    with pytest.raises(MissingSettingError, match="OPENAI_API_KEY"):
        OpenAIClient(settings())
