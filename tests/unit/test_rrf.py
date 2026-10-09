import math
from uuid import uuid4

from kb_core.search import rrf


def test_rrf_scores_and_order() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    out = rrf([[a, b], [b, c]])
    assert [x for x, _ in out] == [b, a, c]
    assert math.isclose(dict(out)[b], 1 / 62 + 1 / 61) and math.isclose(dict(out)[a], 1 / 61)
