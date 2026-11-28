from __future__ import annotations

import json
from pathlib import Path

import pytest

from windowmeter.pricing import FALLBACK, PriceBook, model_key
from windowmeter.usage import Usage


@pytest.mark.parametrize("model,key", [
    ("claude-opus-4-5-20251101", "opus-4.5"),
    ("claude-sonnet-4-20250514", "sonnet-4"),
    ("claude-haiku-4-5@20251001", "haiku-4.5"),
    ("anthropic.claude-sonnet-4-5-20250929-v1:0", "sonnet-4.5"),
    ("claude-3-7-sonnet-20250219", "sonnet-3.7"),
    ("claude-fable-5-2", "fable-5.2"),
    ("claude-opus-5-20260101", "opus-5"),
    ("gpt-4o", None),
    ("", None),
    (None, None),
])
def test_model_key(model: str | None, key: str | None) -> None:
    assert model_key(model) == key


def test_unknown_model_uses_fallback_and_is_recorded() -> None:
    book = PriceBook()
    assert book.rates("some-other-model") is FALLBACK
    assert book.rates(None) is FALLBACK
    assert book.unpriced == {"some-other-model", "unknown"}
    book.rates("claude-opus-4-5-20251101")
    assert "claude-opus-4-5-20251101" not in book.unpriced


def test_haiku_55_long_prompt_uses_higher_tier() -> None:
    book = PriceBook()
    low = book.rates("claude-haiku-5-5", prompt_tokens=100_000)
    high = book.rates("claude-haiku-5-5", prompt_tokens=100_001)
    assert high.input > low.input


def test_cost_prices_each_token_class_separately() -> None:
    from windowmeter.pricing import Rates

    r = Rates(1, 2, 3, 4, 5)
    u = Usage(input=1_000_000, write_5m=1_000_000, write_1h=1_000_000, read=1_000_000,
              output=1_000_000)
    assert r.cost(u) == 15
    assert r.write_rate(u) == 2.5
    assert r.write_rate(Usage(input=5)) == 2  # no writes: falls back to the 5m price


def _prices(tmp_path: Path, payload: object) -> str:
    p = tmp_path / "prices.json"
    p.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    return str(p)


def test_prices_file_overrides_and_defaults(tmp_path: Path) -> None:
    book = PriceBook.from_file(_prices(tmp_path, {"claude-opus-5-5": {"input": 4, "read": 0.2}}))
    r = book.rates("claude-opus-5-5")
    assert (r.input, r.read, r.write_5m, r.write_1h, r.output) == (4, 0.2, 5, 8, 20)
    assert not book.unpriced


def test_prices_file_matches_by_family_key(tmp_path: Path) -> None:
    book = PriceBook.from_file(_prices(tmp_path, {"opus-4.5": {"input": 1}}))
    assert book.rates("claude-opus-4-5-20251101").input == 1


@pytest.mark.parametrize("payload,fragment", [
    ("{bad", "Expecting property name"),
    ([1, 2], "JSON object"),
    ({"m": 3}, "needs at least an 'input'"),
    ({"m": {"output": 3}}, "needs at least an 'input'"),
    ({"m": {"input": "abc"}}, "must be a number"),
    ({"m": {"input": True}}, "must be a number"),
    ({"m": {"input": 1, "read": None}}, "'m' read must be a number"),
    ({"m": {"input": -3}}, ">= 0"),
    ({"m": {"input": 1, "output": -1}}, "'m' output must be a finite number >= 0"),
    ('{"m": {"input": 1e999}}', "finite"),
    ('{"m": {"input": NaN}}', "finite"),
    ({"m": {"input": 1, "cache_read": 0.1}}, "unknown field\\(s\\) cache_read"),
])
def test_prices_file_rejects_bad_values(tmp_path: Path, payload: object, fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        PriceBook.from_file(_prices(tmp_path, payload))
