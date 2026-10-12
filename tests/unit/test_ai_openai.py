from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import openai
import pytest
import tiktoken

from kb_core.ai import (
    DISTILLATION_SCHEMA,
    AIError,
    AIFatalError,
    AIRetryableError,
    Distillation,
    ModelCheckError,
)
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
    assert "max_output_tokens" not in seen[0]  # no limit unless one is given


def test_describe_image_sends_the_output_limit() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return json_response(responses_body("Edit"))

    assert make_client(handler).describe_image(b"\x89PNG", "ctx", max_output_tokens=16) == "Edit"
    assert seen[0]["max_output_tokens"] == 16


def incomplete_body(text: str) -> dict[str, Any]:
    body = responses_body(text)
    body["status"] = "incomplete"
    body["incomplete_details"] = {"reason": "max_output_tokens"}
    if not text:
        body["output"] = []
    return body


def test_describe_image_cut_by_the_limit_returns_what_it_got(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(incomplete_body("A leave form with"))

    with caplog.at_level("WARNING", logger="kb_core.ai_openai"):
        out = make_client(handler).describe_image(b"\x89PNG", "ctx", max_output_tokens=200)
    assert out == "A leave form with"
    [record] = [r for r in caplog.records if r.getMessage() == "image description incomplete"]
    assert (record.__dict__["reason"], record.__dict__["max_output_tokens"]) == (
        "max_output_tokens",
        200,
    )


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


def _probe_handler(answer: dict[str, Any], seen: list[dict[str, Any]]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/v1/models/"):
            return json_response(model_body(request.url.path.rsplit("/", 1)[1]))
        seen.append(json.loads(request.content))
        return json_response(answer)

    return handler


def test_vision_probe_uses_the_icon_output_limit() -> None:
    seen: list[dict[str, Any]] = []
    make_client(_probe_handler(responses_body("White"), seen)).verify_models(probe_vision=True)
    [probe] = seen
    assert probe["max_output_tokens"] == 16


def test_vision_probe_without_text_fails_the_model_check() -> None:
    seen: list[dict[str, Any]] = []
    client = make_client(_probe_handler(incomplete_body(""), seen))
    with pytest.raises(ModelCheckError, match="VISION_MODEL 'gpt-6-luna' gave no text within 16"):
        client.verify_models(probe_vision=True)


@pytest.mark.usefixtures("clean_env")
def test_client_requires_api_key() -> None:
    with pytest.raises(MissingSettingError, match="OPENAI_API_KEY"):
        OpenAIClient(settings())


SECRET = "secret ticket words"


def test_embeddings_500_is_retryable_without_input_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"error": {"message": f"echo {SECRET}", "type": "x"}}, 500)

    with pytest.raises(AIRetryableError) as exc:
        make_client(handler).embed_texts([SECRET])
    assert SECRET not in str(exc.value)
    assert "500" in str(exc.value) and "text-embedding-3-large" in str(exc.value)
    assert exc.value.__cause__ is None


def test_responses_429_is_retryable_without_input_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"error": {"message": "slow down", "type": "x"}}, 429)

    with pytest.raises(AIRetryableError) as exc:
        make_client(handler).distill(masked(SECRET), "x")
    assert SECRET not in str(exc.value)
    assert "429" in str(exc.value)


def test_read_timeout_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(AIRetryableError) as exc:
        make_client(handler).embed_texts([SECRET])
    assert SECRET not in str(exc.value)


def test_connection_error_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(AIRetryableError):
        make_client(handler).embed_texts([SECRET])


def test_401_is_fatal_without_input_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"error": {"message": "bad key", "type": "x"}}, 401)

    with pytest.raises(AIFatalError) as exc:
        make_client(handler).distill(masked(SECRET), "x")
    assert SECRET not in str(exc.value)
    assert "401" in str(exc.value)


def test_batch_calls_are_translated() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"error": {"message": "boom", "type": "x"}}, 503)

    client = make_client(handler)
    with pytest.raises(AIRetryableError):
        client.collect_distill_batch("batch_1")
    with pytest.raises(AIRetryableError):
        client.submit_distill_batch({"a": masked(SECRET)}, "x")


AZURE_URL = "https://res.openai.azure.com/openai/v1/"


def make_azure_client(handler: Handler) -> OpenAIClient:
    raw = openai.OpenAI(
        api_key="test-key",
        base_url=AZURE_URL,
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    azure = settings(
        openai_api_key="test-key",
        openai_base_url=AZURE_URL,
        embedding_model="emb-dev",
        llm_model="chat-dev",
        vision_model="chat-dev",
    )
    return OpenAIClient(azure, client=raw)


def test_verify_models_on_azure_probes_each_deployment_once() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/models/" not in request.url.path  # Azure's models API does not know deployments
        calls.append((request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/embeddings"):
            return json_response(embeddings_body([[0.0] * 1024]))
        return json_response(responses_body("OK"))

    make_azure_client(handler).verify_models()
    assert [(path.rsplit("/", 1)[1], body["model"]) for path, body in calls] == [
        ("embeddings", "emb-dev"),
        ("responses", "chat-dev"),
    ]
    assert calls[0][1]["dimensions"] == 1024
    assert calls[1][1]["max_output_tokens"] == 16


def test_verify_models_on_azure_names_a_missing_deployment() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/embeddings"):
            return json_response(embeddings_body([[0.0] * 1024]))
        return json_response({"error": {"code": "DeploymentNotFound", "message": "x"}}, 404)

    with pytest.raises(
        ModelCheckError, match="LLM_MODEL 'chat-dev' was not found as a deployment on the Azure"
    ):
        make_azure_client(handler).verify_models()


def test_verify_models_403_names_env_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"error": {"message": "no access", "type": "x"}}, 403)

    with pytest.raises(ModelCheckError, match="EMBEDDING_MODEL"):
        make_client(handler).verify_models()


def test_verify_models_5xx_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response({"error": {"message": "boom", "type": "x"}}, 500)

    with pytest.raises(AIRetryableError):
        make_client(handler).verify_models()


def test_default_client_timeout_and_retries() -> None:
    client = OpenAIClient(settings(openai_api_key="test-key"))
    raw = client._client
    assert (raw.timeout.read, raw.timeout.connect) == (60.0, 5.0)
    assert raw.max_retries == 2


def test_distill_invalid_output_does_not_chain_model_output() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(responses_body("not json " + SECRET))

    with pytest.raises(AIError) as exc:
        make_client(handler).distill(masked("x"), "x")
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ is True


def test_draft_json_uses_draft_model_schema_and_reports_tokens() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = responses_body('{"ok": true}')
        body["usage"] = {
            "input_tokens": 120,
            "output_tokens": 30,
            "total_tokens": 150,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }
        return json_response(body)

    raw = openai.OpenAI(
        api_key="k",
        base_url="https://api.test/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    client = OpenAIClient(settings(openai_api_key="k", draft_model="draft-dep"), client=raw)
    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    out = client.draft_json(masked("Hi <PERSON_1>"), "rules", schema, "reply_draft")
    assert seen[0]["model"] == "draft-dep" and seen[0]["input"] == "Hi <PERSON_1>"
    assert seen[0]["text"]["format"]["strict"] is True
    assert (out.text, out.input_tokens, out.output_tokens) == ('{"ok": true}', 120, 30)


def test_draft_json_needs_draft_model() -> None:
    with pytest.raises(MissingSettingError):
        make_client(lambda r: json_response({})).draft_json(masked("x"), "r", {}, "n")
