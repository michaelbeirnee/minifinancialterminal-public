"""Deterministic tests for the share-class spread funnel.

Nothing here touches the network. The only input the funnel is built on —
daily closes for both legs of each watched pair — is supplied as fixtures, so
what is being tested is the reasoning across them: how a premium is measured
against its own history, which pairs are flagged, and how a leg that stopped
pricing is reported rather than swallowed.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.core.errors import EmptyDataError
from backend.extensions import arbitrage as funnel
from backend.thesis import pairs, sources

# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
N_DAYS = 750
INDEX = pd.bdate_range("2023-01-02", periods=N_DAYS)


def _walk(seed: int, drift: float = 0.0, vol: float = 0.012,
          start: float = 100.0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return start * np.exp(np.cumsum(rng.normal(drift, vol, N_DAYS)))


def _premium_path(seed: int, level: float = 0.03, phi: float = 0.9,
                  noise: float = 0.002) -> np.ndarray:
    """A premium that breathes around ``level`` without leaving it."""
    rng = np.random.default_rng(seed)
    error = np.zeros(N_DAYS)
    for t in range(1, N_DAYS):
        error[t] = phi * error[t - 1] + rng.normal(0, noise)
    return level + error


def _stretched(premium: np.ndarray, last_days: int = 63, by: float = 0.03) -> np.ndarray:
    """The same premium with its final window walked ``by`` higher."""
    out = premium.copy()
    out[-last_days:] = out[-last_days:] + np.linspace(0.0, by, last_days)
    return out


BASE = _walk(1)
STEADY = _premium_path(2)
WIDE = _stretched(STEADY)


def _series(values: np.ndarray, days: int = N_DAYS) -> pd.Series:
    return pd.Series(values[-days:], index=INDEX[-days:])


def _fake_prices(monkeypatch, closes):
    def history(symbol, start=None, end=None, interval="1d", **_kwargs):
        if symbol not in closes:
            raise RuntimeError("no history for {}".format(symbol))
        return pd.DataFrame({"close": _series(closes[symbol])})

    monkeypatch.setattr(pairs.yahoo, "history", history)


def _capture_memory(monkeypatch):
    captured = {}

    def record_events(**kwargs):
        captured.update(kwargs)
        return len(kwargs["rows"])

    from backend.thesis import memory
    monkeypatch.setattr(memory, "record_events", record_events)
    return captured


# --------------------------------------------------------------------------- #
# The premium
# --------------------------------------------------------------------------- #
def test_premium_stats_reads_a_steady_premium_as_within():
    stats = funnel.premium_stats(_series(BASE * np.exp(STEADY)), _series(BASE), 1.0)

    assert stats["state"] == "within"
    assert abs(stats["z_now"]) < 2.0
    assert stats["premium_typical"] == pytest.approx(0.03, abs=0.01)
    assert stats["observations"] == N_DAYS
    assert stats["recent_days"] == 63


def test_premium_stats_flags_a_stretched_premium_out_of_sample():
    stats = funnel.premium_stats(_series(BASE * np.exp(WIDE)), _series(BASE), 1.0)

    assert stats["state"] == "stretched"
    assert stats["z_now"] >= 2.0
    assert stats["premium_now"] > stats["premium_typical"]
    assert stats["days_outside"] > 0
    assert stats["percentile"] > 0.99
    # The estimate is on the history alone, so the stretch cannot pull the
    # typical premium towards itself.
    steady = funnel.premium_stats(_series(BASE * np.exp(STEADY)), _series(BASE), 1.0)
    assert stats["premium_typical"] == pytest.approx(steady["premium_typical"])


def test_premium_stats_honours_the_charter_parity():
    # One A equals 1,500 B: the premium is over parity, not over the raw ratio.
    stats = funnel.premium_stats(
        _series(1500.0 * BASE * np.exp(STEADY)), _series(BASE), 1500.0)
    assert stats["state"] == "within"
    assert stats["premium_typical"] == pytest.approx(0.03, abs=0.01)


def test_premium_stats_refuses_too_little_shared_history():
    assert funnel.premium_stats(
        _series(BASE * np.exp(STEADY), 200), _series(BASE, 200), 1.0) is None
    # Enough rows in total, but the recent window would leave no history.
    assert funnel.premium_stats(
        _series(BASE * np.exp(STEADY), 260), _series(BASE, 260), 1.0,
        recent_days=250) is None


def test_score_rewards_distance_and_reversion():
    fast = funnel._score(3.0, 8.0, 63)
    slow = funnel._score(3.0, 200.0, 63)
    wandering = funnel._score(3.0, None, 63)
    nearer = funnel._score(1.0, 8.0, 63)

    assert fast > slow > wandering > 0
    assert fast > nearer
    # Sign-neutral: a stretched premium and a compressed one are the same distance.
    assert funnel._score(-3.0, 8.0, 63) == fast


# --------------------------------------------------------------------------- #
# The table
# --------------------------------------------------------------------------- #
def test_the_watched_table_is_well_formed():
    legs = [leg for entry in funnel._SHARE_CLASSES for leg in (entry["a"], entry["b"])]
    assert len(legs) == len(set(legs))  # no leg belongs to two pairs
    for entry in funnel._SHARE_CLASSES:
        assert entry["a"] != entry["b"]
        assert entry["a"] == entry["a"].upper() and entry["b"] == entry["b"].upper()
        assert float(entry["parity"]) > 0
        assert entry["issuer"] and entry["note"]


def test_selection_finds_a_pair_by_either_leg_or_base_symbol():
    assert [e["issuer"] for e in funnel._selected("goog")] == ["Alphabet"]
    assert [e["issuer"] for e in funnel._selected("BRK")] == ["Berkshire Hathaway"]
    assert len(funnel._selected(None)) == len(funnel._SHARE_CLASSES)
    with pytest.raises(EmptyDataError):
        funnel._selected("AAPL")


# --------------------------------------------------------------------------- #
# The funnel
# --------------------------------------------------------------------------- #
def test_funnel_emits_the_cheap_leg_of_a_stretched_pair(monkeypatch):
    _fake_prices(monkeypatch, {"GOOGL": BASE * np.exp(WIDE), "GOOG": BASE})
    captured = _capture_memory(monkeypatch)

    result = funnel.share_class_spread(symbols="GOOGL")
    row = result.data[0]

    # The A leg walked rich, so the candidate is the C leg by convention.
    assert row["symbol"] == "GOOG" and row["pair_with"] == "GOOGL"
    assert row["rich_leg"] == "GOOGL" and row["cheap_leg"] == "GOOG"
    assert row["family"] == "premium_stretched" and row["state"] == "stretched"
    assert row["z_now"] >= 2.0 and row["score"] > 0
    assert row["issuer"] == "Alphabet"
    assert result.extra["category"] == sources.SHARE_CLASS_SPREAD
    assert result.extra["pairs_watched"] == 1 and result.extra["pairs_flagged"] == 1
    # The scan logged its own emissions for the base-rate report.
    assert captured["family"] == sources.SHARE_CLASS_SPREAD
    assert [r["symbol"] for r in captured["rows"]] == ["GOOG"]
    # And the caller was warned these are not convergence trades.
    assert "not a convergence trade" in result.warnings[0]


def test_funnel_treats_within_threshold_as_a_clean_empty(monkeypatch):
    _fake_prices(monkeypatch, {"BRK-A": 1500.0 * BASE * np.exp(STEADY), "BRK-B": BASE})
    _capture_memory(monkeypatch)

    with pytest.raises(EmptyDataError):
        funnel.share_class_spread(symbols="BRK")

    result = funnel.share_class_spread(symbols="BRK", include_within=True)
    row = result.data[0]
    assert row["family"] == "premium_within" and row["state"] == "within"
    assert result.extra["pairs_within"] == 1 and result.extra["pairs_flagged"] == 0


def test_funnel_reports_an_unpriced_pair_loudly(monkeypatch):
    # BRK never answers; the scan keeps going and says so instead of hiding it.
    _fake_prices(monkeypatch, {"GOOGL": BASE * np.exp(WIDE), "GOOG": BASE})
    _capture_memory(monkeypatch)

    result = funnel.share_class_spread(symbols="GOOGL,BRK")

    assert [r["symbol"] for r in result.data] == ["GOOG"]
    assert result.extra["pairs_unpriced"] == ["BRK-A/BRK-B"]
    assert any("BRK" in w for w in result.warnings[1:])


def test_funnel_refuses_when_nothing_prices(monkeypatch):
    _fake_prices(monkeypatch, {})
    with pytest.raises(EmptyDataError):
        funnel.share_class_spread(symbols="GOOGL")
