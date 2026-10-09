import math

import pytest
from pydantic import ValidationError

from kb_core.ai import DISTILLATION_SCHEMA, AIClient, Distillation
from kb_core.masking import issue_masked_text
from tests.support.fake_ai import FakeAI

VALID = {
    "is_useful": True,
    "problem": "p",
    "cause": None,
    "resolution_steps": ["a"],
    "module": None,
    "category": None,
    "guide_sections_mentioned": [],
}


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.hypot(*a) * math.hypot(*b))


def test_fake_ai_satisfies_protocol() -> None:
    assert isinstance(FakeAI(), AIClient)


def test_fake_embeddings_are_deterministic_unit_vectors() -> None:
    a = FakeAI().embed_texts(["Leave balance"])
    b = FakeAI().embed_texts(["Leave balance"])
    assert a == b and len(a[0]) == 1024 and math.isclose(math.hypot(*a[0]), 1.0)


def test_fake_embeddings_reflect_word_overlap() -> None:
    q, near, far = FakeAI().embed_texts(
        ["leave balance not showing", "Leave Balance screen shows days", "Payroll tax report"]
    )
    assert cosine(q, near) > cosine(q, far)


def test_embed_masked_records_only_masked_text() -> None:
    ai = FakeAI()
    ai.embed_masked([issue_masked_text("x <EMAIL_1>")])
    assert ai.embed_masked_inputs[0].text == "x <EMAIL_1>" and ai.embed_text_inputs == []


def test_distillation_schema_is_strict() -> None:
    assert DISTILLATION_SCHEMA["additionalProperties"] is False
    assert (
        set(DISTILLATION_SCHEMA["required"])
        == set(DISTILLATION_SCHEMA["properties"])
        == set(Distillation.model_fields)
    )


def test_distillation_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        Distillation.model_validate({**VALID, "extra": 1})


def test_fake_batch_round_trip() -> None:
    ai = FakeAI()
    bid = ai.submit_distill_batch({"t1": issue_masked_text("p")}, "instr")
    result = ai.collect_distill_batch(bid)
    assert result is not None
    item = result["t1"]
    assert isinstance(item, Distillation) and item.problem == "p"
