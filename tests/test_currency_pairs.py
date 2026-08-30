"""The /currency/pairs board: conventional orientation, partial failure, emptiness.

The command exists because a snapshots call cannot express the market's pair
conventions — EUR/USD and USD/JPY put the dollar on opposite sides — so what
is tested is exactly that: the orientation survives, a pair Yahoo cannot quote
becomes a warning rather than a failure, and a board with no quotes at all is
an EmptyDataError, not an empty table.
"""
from __future__ import annotations

import pytest

from backend.core.errors import EmptyDataError
from backend.extensions import currency
from backend.providers import yahoo

QUOTES = {
    "EURUSD=X": {"last_price": 1.1587, "change_percent": -0.0048,
                 "low": 1.1580, "high": 1.1660, "year_low": 1.0190, "year_high": 1.1830},
    "USDJPY=X": {"last_price": 159.68, "change_percent": 0.0042,
                 "low": 158.90, "high": 159.90, "year_low": 139.58, "year_high": 161.95},
}


def fake_quote(symbol):
    if symbol in QUOTES:
        return QUOTES[symbol]
    raise RuntimeError("no quote")


def test_the_board_keeps_the_conventional_orientation(monkeypatch):
    monkeypatch.setattr(yahoo, "quote", fake_quote)
    res = currency.currency_pairs(pairs="EURUSD,USDJPY")
    assert res.provider == "yahoo"
    assert [r["pair"] for r in res.data] == ["EUR/USD", "USD/JPY"]
    assert res.data[0]["rate"] == 1.1587
    assert res.data[1]["change_percent"] == 0.0042
    assert res.data[1]["year_high"] == 161.95


def test_an_unquotable_pair_is_a_warning_not_a_failure(monkeypatch):
    monkeypatch.setattr(yahoo, "quote", fake_quote)
    res = currency.currency_pairs(pairs="EURUSD,XXXYYY")
    assert [r["pair"] for r in res.data] == ["EUR/USD"]
    assert len(res.warnings) == 1 and "XXXYYY" in res.warnings[0]


def test_a_board_with_no_quotes_raises(monkeypatch):
    monkeypatch.setattr(yahoo, "quote", fake_quote)
    with pytest.raises(EmptyDataError):
        currency.currency_pairs(pairs="XXXYYY")


def test_the_default_board_is_the_conventional_majors(monkeypatch):
    seen = []

    def record(symbol):
        seen.append(symbol)
        raise RuntimeError("offline")

    monkeypatch.setattr(yahoo, "quote", record)
    with pytest.raises(EmptyDataError):
        currency.currency_pairs()
    assert seen == [p + "=X" for p in currency.CONVENTIONAL_PAIRS]
