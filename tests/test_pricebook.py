"""The Robinhood Level 2 pricebook command and provider.

Offline. The provider's parsing and credential guards are exercised directly,
and the command's ladder shaping against a hand-built book; nothing here
imports robin_stocks or talks to Robinhood.
"""
from __future__ import annotations

import pytest

from backend.config import settings
from backend.core.errors import EmptyDataError, MissingCredentialError
from backend.core.registry import REGISTRY
from backend.extensions import live
from backend.providers import PROVIDERS, robinhood


# --------------------------------------------------------------------------- #
# Provider
# --------------------------------------------------------------------------- #
def test_robinhood_is_registered_as_a_keyed_provider():
    row = PROVIDERS["robinhood"]
    assert row["module"] == "robinhood"
    assert row["requires_key"] is True


def test_levels_parse_money_dicts_plain_strings_and_junk():
    levels = robinhood._levels([
        {"price": {"amount": "189.50", "currency_code": "USD"}, "quantity": 100},
        {"price": "189.40", "quantity": 250},
        {"price": None, "quantity": 5},
        {"price": "not-a-number", "quantity": 5},
        "junk",
    ])
    assert levels == [{"price": 189.5, "size": 100}, {"price": 189.4, "size": 250}]


def test_login_without_session_or_credentials_names_the_setup_path(monkeypatch, tmp_path):
    monkeypatch.setattr(robinhood, "_authed", False)
    monkeypatch.setattr(robinhood, "SESSION_FILE", tmp_path / "robinhood.pickle")
    monkeypatch.setattr(settings, "robinhood_username", None)
    monkeypatch.setattr(settings, "robinhood_password", None)
    # The guard must fire before robin_stocks matters, so a stub is enough.
    monkeypatch.setattr(robinhood, "_require_library", lambda: object())
    with pytest.raises(MissingCredentialError) as exc:
        robinhood._login()
    assert "backend.providers.robinhood" in str(exc.value)


def test_pricebook_with_both_sides_empty_is_empty_data(monkeypatch):
    class FakeStocks:
        @staticmethod
        def get_pricebook_by_symbol(sym):
            return {"bids": [], "asks": [], "updated_at": None}

    class FakeR:
        stocks = FakeStocks()

    monkeypatch.setattr(robinhood, "_login", lambda: FakeR())
    with pytest.raises(EmptyDataError):
        robinhood.pricebook("AAPL")


# --------------------------------------------------------------------------- #
# The command form
# --------------------------------------------------------------------------- #
BOOK = {
    "symbol": "AAPL",
    "bids": [{"price": 189.4, "size": 300}, {"price": 189.5, "size": 100}],
    "asks": [{"price": 189.7, "size": 80}, {"price": 189.6, "size": 120}],
    "updated_at": "2026-09-04T15:00:00Z",
}


def test_pricebook_command_is_registered():
    spec = REGISTRY["/equity/price/pricebook"]
    assert spec.providers == ("robinhood",)
    assert {p["name"] for p in spec.parameters} >= {"symbol", "depth", "provider"}


def test_pricebook_command_builds_a_best_first_ladder(monkeypatch):
    monkeypatch.setattr(robinhood, "pricebook", lambda s: dict(BOOK, symbol=s))
    res = live.price_pricebook(symbol="aapl", depth=10)
    df = res.data
    bids = df[df["side"] == "bid"]
    asks = df[df["side"] == "ask"]
    # Best first regardless of the provider's ordering: highest bid, lowest ask.
    assert list(bids["price"]) == [189.5, 189.4]
    assert list(asks["price"]) == [189.6, 189.7]
    assert list(bids["size_cum"]) == [100, 400]
    assert res.extra["best_bid"] == 189.5 and res.extra["best_ask"] == 189.6
    assert res.extra["spread"] == pytest.approx(0.1)
    assert res.extra["mid"] == pytest.approx(189.55)
    assert res.extra["imbalance"] == pytest.approx(400 / 600)


def test_pricebook_command_depth_caps_each_side(monkeypatch):
    deep = {
        "symbol": "AAPL",
        "bids": [{"price": 189.0 - i, "size": 10} for i in range(30)],
        "asks": [{"price": 190.0 + i, "size": 10} for i in range(30)],
        "updated_at": None,
    }
    monkeypatch.setattr(robinhood, "pricebook", lambda s: deep)
    res = live.price_pricebook(symbol="AAPL", depth=5)
    assert list(res.data["side"].value_counts()) == [5, 5]


def test_pricebook_command_takes_one_symbol_only(monkeypatch):
    monkeypatch.setattr(robinhood, "pricebook", lambda s: BOOK)
    with pytest.raises(EmptyDataError):
        live.price_pricebook(symbol="AAPL,MSFT")
