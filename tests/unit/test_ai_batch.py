from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from kb_core.ai import AIClient, BatchFailedError, Distillation, get_ai_client
from kb_core.ai_openai import OpenAIClient
from tests.unit.test_ai_openai import (
    GOOD_DISTILLATION,
    json_response,
    make_client,
    masked,
    responses_body,
    settings,
)


def batch_body(status: str, **kw: Any) -> dict[str, Any]:
    return {
        "id": "batch_1",
        "object": "batch",
        "endpoint": "/v1/responses",
        "input_file_id": "file_in",
        "completion_window": "24h",
        "created_at": 0,
        "status": status,
        **kw,
    }


def file_body(file_id: str) -> dict[str, Any]:
    return {
        "id": file_id,
        "object": "file",
        "bytes": 1,
        "created_at": 0,
        "filename": "distill.jsonl",
        "purpose": "batch",
        "status": "processed",
    }


def test_submit_uploads_jsonl_and_creates_batch() -> None:
    uploaded: list[bytes] = []
    created: list[dict[str, Any]] = []
    distill_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/files":
            uploaded.append(request.content)
            return json_response(file_body("file_in"))
        if path == "/v1/batches":
            created.append(json.loads(request.content))
            return json_response(batch_body("validating"))
        if path == "/v1/responses":
            distill_bodies.append(json.loads(request.content))
            return json_response(responses_body(json.dumps(GOOD_DISTILLATION)))
        raise AssertionError(path)

    client = make_client(handler)
    batch_id = client.submit_distill_batch({"t1": masked("one"), "t2": masked("two")}, "be brief")
    assert batch_id == "batch_1"
    raw = uploaded[0].decode()
    assert 'name="purpose"' in raw and "batch" in raw
    lines = [json.loads(ln) for ln in raw.splitlines() if ln.startswith('{"custom_id"')]
    assert [ln["custom_id"] for ln in lines] == ["t1", "t2"]
    assert all(ln["method"] == "POST" and ln["url"] == "/v1/responses" for ln in lines)
    client.distill(masked("one"), "be brief")
    assert lines[0]["body"] == distill_bodies[0]
    assert lines[1]["body"]["input"] == "two"
    assert created[0]["endpoint"] == "/v1/responses"
    assert created[0]["completion_window"] == "24h"
    assert created[0]["input_file_id"] == "file_in"


def test_submit_rejects_empty_batch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(request.url.path)

    with pytest.raises(ValueError):
        make_client(handler).submit_distill_batch({}, "x")


@pytest.mark.parametrize("status", ["validating", "in_progress", "finalizing"])
def test_collect_returns_none_while_running(status: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/batches/batch_1"
        return json_response(batch_body(status))

    assert make_client(handler).collect_distill_batch("batch_1") is None


@pytest.mark.parametrize("status", ["failed", "expired", "cancelling", "cancelled"])
def test_collect_raises_on_failed_batch(status: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return json_response(batch_body(status))

    with pytest.raises(BatchFailedError, match=status):
        make_client(handler).collect_distill_batch("batch_1")


def test_collect_parses_results_and_per_item_errors() -> None:
    good = {
        "id": "r1",
        "custom_id": "t1",
        "response": {
            "status_code": 200,
            "request_id": "q1",
            "body": responses_body(json.dumps(GOOD_DISTILLATION)),
        },
        "error": None,
    }
    bad = {
        "id": "r2",
        "custom_id": "t2",
        "response": {"status_code": 400, "request_id": "q2", "body": {"error": {"message": "x"}}},
        "error": None,
    }
    err = {
        "id": "r3",
        "custom_id": "t3",
        "response": None,
        "error": {"code": "batch_expired", "message": "too slow"},
    }
    files = {
        "file_out": "\n".join(json.dumps(x) for x in (good, bad)) + "\n",
        "file_err": json.dumps(err) + "\n",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/batches/batch_1":
            return json_response(
                batch_body("completed", output_file_id="file_out", error_file_id="file_err")
            )
        if path.startswith("/v1/files/") and path.endswith("/content"):
            return httpx.Response(200, text=files[path.split("/")[3]])
        raise AssertionError(path)

    out = make_client(handler).collect_distill_batch("batch_1")
    assert out is not None
    assert out["t1"] == Distillation.model_validate(GOOD_DISTILLATION)
    assert isinstance(out["t2"], str) and "400" in out["t2"]
    assert isinstance(out["t3"], str) and "batch_expired" in out["t3"]
    assert set(out) == {"t1", "t2", "t3"}


def test_get_ai_client_returns_openai_client() -> None:
    client = get_ai_client(settings(openai_api_key="test-key"))
    assert isinstance(client, OpenAIClient)
    assert isinstance(client, AIClient)
