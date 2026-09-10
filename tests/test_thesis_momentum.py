"""The quantitative-momentum funnel: Gray & Vogel's construction on a synthetic tape.

Four names with the same amount of history and very different paths are enough
to test every cut the funnel makes: a steady riser (smooth momentum), a name
that got there in jumps (choppy momentum), a flat line, a decliner, and one
whose entire gain sits inside the skipped month — the short-term-reversal
exclusion the 12-2 window exists for.
"""
from __future__ import annotations

import pandas as pd
import pytest

from backend.extensions import thesis_candidates as candidates
from backend.extensions import thesis_momentum as momentum
from backend.thesis import sources


def _capture_memory(monkeypatch):
    from backend.thesis import memory

    calls = []

    def record_events(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(memory, "record_events", record_events)
    return calls


def _panel(rows: int = 260, end: str = "2026-09-04") -> pd.DataFrame:
    idx = pd.bdate_range(end=end, periods=rows)
    n = len(idx)
    drift = lambda rate: 100.0 * pd.Series(rate, index=idx).cumprod()  # noqa: E731
    jumpy = 100.0 * pd.Series(
        [1.25 if i % 20 == 19 else 0.999 for i in range(n)], index=idx).cumprod()
    # Flat for a year, then doubles inside the final 21 trading days.
    recent = 100.0 * pd.Series(
        [1.034 if i >= n - 21 else 1.0 for i in range(n)], index=idx).cumprod()
    return pd.DataFrame({
        "SMOOTH": drift(1.002), "JUMPY": jumpy, "RECENT": recent,
        "MILD": drift(1.001), "FLAT": pd.Series(100.0, index=idx),
        "DRIFT": drift(0.9995), "LOSER": drift(0.998), "SINK": drift(0.997),
    })


def _fake_universe(monkeypatch, panel: pd.DataFrame) -> None:
    from backend.extensions import screener
    from backend.providers import markets

    members = pd.DataFrame(
        [{"symbol": symbol, "name": "{} Corp".format(symbol.title())}
         for symbol in panel.columns])
    monkeypatch.setattr(markets, "index_constituents", lambda index: members)
    monkeypatch.setattr(screener, "_close_panel_bulk",
                        lambda symbols, start: panel)
    # Hydration answers with nothing: rows stay thin, never wrong.
    monkeypatch.setattr(candidates.yahoo, "info", lambda symbol: {})


def test_smooth_paths_outrank_equal_momentum_earned_in_jumps(monkeypatch):
    _fake_universe(monkeypatch, _panel())
    calls = _capture_memory(monkeypatch)

    result = momentum.quantitative_momentum(
        index="sp500", momentum_pct=25.0, quality_pct=50.0,
        include_choppy=True)

    emitted = {row["symbol"]: row for row in result.data}
    # The leg is the top two of eight by 12-2 momentum; the quality cut keeps
    # the smoothest one and include_choppy surfaces the other for the log.
    assert set(emitted) == {"SMOOTH", "JUMPY"}
    assert emitted["SMOOTH"]["family"] == "smooth_momentum"
    assert emitted["JUMPY"]["family"] == "choppy_momentum"
    # FIP is signed by the run: a winner of daily gains is deeply negative,
    # a winner built from a few jumps against a falling tape is positive.
    assert emitted["SMOOTH"]["fip"] == pytest.approx(-1.0)
    assert emitted["JUMPY"]["fip"] > 0.5
    # The jumpy name has the larger return and still ranks below the smooth
    # one, because the score carries the path as well as the percentile.
    assert emitted["JUMPY"]["momentum_12_2"] > emitted["SMOOTH"]["momentum_12_2"]
    assert result.data[0]["symbol"] == "SMOOTH"
    assert emitted["JUMPY"]["momentum_rank"] == pytest.approx(1.0)
    assert emitted["SMOOTH"]["momentum_rank"] == pytest.approx(1.0 - 1.0 / 7.0,
                                                               abs=1e-4)
    # The skipped month is reported but never part of the measurement.
    assert emitted["SMOOTH"]["skipped_month"] == pytest.approx(0.043, abs=0.005)

    extra = result.extra
    assert extra["as_of"] == "2026-09-04"
    assert extra["measured"] == 8
    assert extra["momentum_leg"] == 2
    assert extra["smooth_kept"] == 1
    assert extra["next_rebalance"] == "2026-11-30"
    assert extra["category"] == sources.QUANTITATIVE_MOMENTUM

    assert len(calls) == 1
    assert calls[0]["family"] == sources.QUANTITATIVE_MOMENTUM
    recorded = {row["symbol"]: row for row in calls[0]["rows"]}
    assert recorded["SMOOTH"]["known_on"] == "2026-09-04"
    assert recorded["SMOOTH"]["payload"]["fip"] == pytest.approx(-1.0)


def test_the_quality_cut_is_the_default_and_drops_the_choppy_leg(monkeypatch):
    _fake_universe(monkeypatch, _panel())
    _capture_memory(monkeypatch)

    result = momentum.quantitative_momentum(index="nasdaq100", momentum_pct=25.0)

    assert [row["symbol"] for row in result.data] == ["SMOOTH"]
    assert result.data[0]["family"] == "smooth_momentum"
    assert any("attention signal" in warning for warning in result.warnings)


def test_a_gain_inside_the_skip_month_is_not_momentum(monkeypatch):
    """RECENT doubled last month; the 12-2 window refuses to see it."""
    _fake_universe(monkeypatch, _panel())
    _capture_memory(monkeypatch)

    with_skip = momentum.quantitative_momentum(
        index="sp400", momentum_pct=25.0, quality_pct=100.0,
        include_choppy=True)
    assert "RECENT" not in {row["symbol"] for row in with_skip.data}

    without_skip = momentum.quantitative_momentum(
        index="dowjones", skip_days=0, momentum_pct=25.0, quality_pct=100.0,
        include_choppy=True)
    assert "RECENT" in {row["symbol"] for row in without_skip.data}
    # With nothing skipped there is no skipped-month column to report.
    assert all(row["skipped_month"] is None for row in without_skip.data)


def test_coverage_is_judged_on_the_measured_window_not_the_download(monkeypatch):
    """The download's padding rows are not evidence against a name.

    LATE listed exactly where the 252-day window begins: it covers every row
    the screen measures and only misses the padding in front, so it is
    ranked. YOUNGX misses a hundred rows inside the window itself and still
    drops.
    """
    panel = _panel(rows=280)
    n = len(panel.index)
    late = 100.0 * pd.Series(1.0015, index=panel.index).cumprod()
    late.iloc[: n - 252] = float("nan")
    panel["LATE"] = late
    youngx = 100.0 * pd.Series(1.003, index=panel.index).cumprod()
    youngx.iloc[: n - 152] = float("nan")
    panel["YOUNGX"] = youngx
    _fake_universe(monkeypatch, panel)
    _capture_memory(monkeypatch)

    result = momentum.quantitative_momentum(index="latepass", momentum_pct=25.0)

    assert result.extra["measured"] == 9  # the eight regulars plus LATE
    assert result.extra["thin_dropped"] == 1  # YOUNGX, short inside the window
    assert [row["symbol"] for row in result.data] == ["SMOOTH"]


def test_sp900_merges_the_large_and_mid_cap_tables(monkeypatch):
    """The combined universe arrives as two constituent reads, deduped."""
    from backend.extensions import screener
    from backend.providers import markets

    panel = _panel()
    columns = list(panel.columns)
    halves = {"sp500": columns[:4], "sp400": columns[3:]}  # one overlap

    def members(index):
        assert index in halves  # sp900 must arrive split, never verbatim
        return pd.DataFrame([{"symbol": s, "name": "{} Corp".format(s.title())}
                             for s in halves[index]])

    monkeypatch.setattr(markets, "index_constituents", members)
    monkeypatch.setattr(screener, "_close_panel_bulk",
                        lambda symbols, start: panel[symbols])
    monkeypatch.setattr(candidates.yahoo, "info", lambda symbol: {})
    _capture_memory(monkeypatch)

    result = momentum.quantitative_momentum(index="sp900", momentum_pct=25.0)

    assert result.extra["universe"] == "sp900"
    assert result.extra["measured"] == 8  # the union, the overlap deduped
    assert [row["symbol"] for row in result.data] == ["SMOOTH"]


def _factor_frame(index: pd.DatetimeIndex) -> pd.DataFrame:
    """Deterministic factor tape: distinct periodic patterns, never collinear."""
    n = len(index)
    return pd.DataFrame({
        "mkt_rf": [0.0004 + 0.0010 * ((i * 7) % 5 - 2) for i in range(n)],
        "smb": [0.0002 * ((i * 3) % 7 - 3) for i in range(n)],
        "hml": [0.0001 * ((i * 5) % 11 - 5) for i in range(n)],
        "umd": [0.0003 * ((i * 11) % 13 - 6) for i in range(n)],
        "rf": [0.0001] * n,
    }, index=index)


def _fake_factors(monkeypatch, index: pd.DatetimeIndex) -> pd.DataFrame:
    factors = _factor_frame(index)
    monkeypatch.setattr(momentum, "_factor_history", lambda: factors)
    return factors


def _fake_backtest_universe(monkeypatch, rows: int = 780) -> pd.DataFrame:
    """The synthetic panel plus a SPY benchmark leg, served for any index."""
    from backend.extensions import screener
    from backend.providers import markets

    panel = _panel(rows=rows)
    panel["SPY"] = 100.0 * pd.Series(1.0003, index=panel.index).cumprod()
    members = pd.DataFrame([{"symbol": s, "name": "{} Corp".format(s.title())}
                            for s in panel.columns if s != "SPY"])
    monkeypatch.setattr(markets, "index_constituents", lambda index: members)
    monkeypatch.setattr(screener, "_close_panel_bulk",
                        lambda symbols, start: panel)
    _fake_factors(monkeypatch, panel.index)
    return panel


def test_a_recent_listing_waits_for_full_window_coverage(monkeypatch):
    """The screen's coverage floor holds at every formation of the walk.

    YOUNG lists ~100 trading days before the end of the span with an
    explosive tape. Measured over its two months alone it would out-rank
    every twelve-month return; the per-formation coverage gate keeps it out
    of the ranking until it covers the window like everyone else.
    """
    from backend.extensions import screener
    from backend.providers import markets

    panel = _panel(rows=780)
    n = len(panel.index)
    young = 100.0 * pd.Series(1.05, index=panel.index).cumprod()
    young.iloc[: n - 100] = float("nan")
    panel["YOUNG"] = young
    panel["SPY"] = 100.0 * pd.Series(1.0003, index=panel.index).cumprod()
    members = pd.DataFrame([{"symbol": s, "name": "{} Corp".format(s.title())}
                            for s in panel.columns if s != "SPY"])
    monkeypatch.setattr(markets, "index_constituents", lambda index: members)
    monkeypatch.setattr(screener, "_close_panel_bulk",
                        lambda symbols, start: panel)
    _fake_factors(monkeypatch, panel.index)

    result = momentum.quantitative_momentum_backtest(
        index="young", years=3, momentum_pct=25.0)

    held = {s for r in result.data for s in r["leaders"].split(", ")}
    assert "YOUNG" not in held
    assert all(r["leaders"] == "SMOOTH" for r in result.data)


def test_the_backtest_walks_only_the_books_rebalance_dates(monkeypatch):
    """Selection is recomputed at each season month-end from prices up to it."""
    panel = _fake_backtest_universe(monkeypatch)

    result = momentum.quantitative_momentum_backtest(
        index="sp600", years=3, momentum_pct=25.0)

    rows, x = result.data, result.extra
    assert x["rebalances"] == len(rows) >= 6
    assert {int(r["rebalance"][5:7]) for r in rows} <= {2, 5, 8, 11}
    # The lookback consumes the first year of the span: nothing simulates
    # before a full window exists.
    assert x["simulated_from"] >= str(panel.index[252].date())
    # SMOOTH wins the quality cut at every rebalance, so the portfolio is one
    # name and it never turns over.
    assert all(r["holdings"] == 1 for r in rows)
    assert all(r["leaders"] == "SMOOTH" for r in rows)
    assert rows[0]["turnover"] is None
    assert all(r["turnover"] == 0.0 for r in rows[1:])

    stats = x["stats"]
    assert stats["strategy"]["total_return"] > stats["universe"]["total_return"]
    assert stats["spy"]["total_return"] is not None
    series = x["series"]
    assert (len(series["dates"]) == len(series["strategy"])
            == len(series["universe"]) == len(series["spy"]))
    # The sampled curve ends exactly where the stats say the strategy did.
    assert series["strategy"][-1] == pytest.approx(
        1.0 + stats["strategy"]["total_return"], abs=0.01)
    assert any("survivorship" in warning for warning in result.warnings)

    # The risk block rides on every run. SMOOTH rises every single day, so
    # the strategy has no drawdown episodes at all; the fake SPY is a flat
    # ramp, so the degenerate-variance fields surrender to None instead of
    # smuggling NaN into the payload.
    assert stats["strategy"]["vol_annual"] is not None
    assert stats["strategy"]["downside_vol"] == 0.0
    risk = x["risk"]
    assert risk["worst_drawdowns"] == []
    vs = risk["vs_spy"]
    assert vs["observations"] >= 60
    assert vs["beta"] is None and vs["correlation"] is None
    assert vs["active_return_annual"] > 0

    # Every run carries the academy's grading: CAPM alone, Fama-French's
    # three, and Carhart's four with the UMD column momentum answers to.
    fm = x["factor_models"]
    assert set(fm["models"]) == {"capm", "ff3", "carhart4"}
    assert set(fm["models"]["capm"]["betas"]) == {"mkt_rf"}
    assert set(fm["models"]["ff3"]["betas"]) == {"mkt_rf", "smb", "hml"}
    assert set(fm["models"]["carhart4"]["betas"]) == {"mkt_rf", "smb", "hml",
                                                      "umd"}
    assert fm["observations"] >= 60
    assert fm["from"] == x["simulated_from"]


def test_the_hold_period_sets_the_rebalance_calendar(monkeypatch):
    """The walk steps whole holds from the November anchor."""
    _fake_backtest_universe(monkeypatch)

    semi = momentum.quantitative_momentum_backtest(
        index="hold6", years=3, momentum_pct=25.0, hold_months=6)
    # A six-month hold lands on May and November month-ends only.
    assert {int(r["rebalance"][5:7]) for r in semi.data} <= {5, 11}
    assert semi.extra["gate"]["hold_months"] == 6

    monthly = momentum.quantitative_momentum_backtest(
        index="hold1", years=3, momentum_pct=25.0, hold_months=1)
    # A one-month hold remakes the portfolio at every month-end, so the
    # calendar is no longer the book's four season months.
    months = {int(r["rebalance"][5:7]) for r in monthly.data}
    assert not (months <= {2, 5, 8, 11})
    assert len(monthly.data) > len(semi.data)
    # Every record reports the return of its own holding span.
    assert all("period_return" in r for r in monthly.data)


def test_drift_lets_winners_grow_between_remakes(monkeypatch):
    """The default holds the shares bought at formation; daily re-equal-
    weighting is the switched-off alternative, and they genuinely differ
    once the portfolio carries more than one name."""
    _fake_backtest_universe(monkeypatch)

    drifted = momentum.quantitative_momentum_backtest(
        index="drift4", years=3, momentum_pct=50.0, quality_pct=100.0)
    daily = momentum.quantitative_momentum_backtest(
        index="daily4", years=3, momentum_pct=50.0, quality_pct=100.0,
        drift=False)

    assert drifted.extra["gate"]["drift"] is True
    assert daily.extra["gate"]["drift"] is False
    assert all(r["holdings"] == 4 for r in drifted.data)
    # Same names, same rebalance calendar — only the weights between
    # remakes differ, and over three years that shows up in the curve.
    assert ([r["rebalance"] for r in drifted.data]
            == [r["rebalance"] for r in daily.data])
    assert ([r["leaders"] for r in drifted.data]
            == [r["leaders"] for r in daily.data])
    assert (drifted.extra["series"]["strategy"]
            != daily.extra["series"]["strategy"])


def test_drift_and_daily_weighting_agree_on_a_single_holding(monkeypatch):
    """With one name there is nothing to drift: both modes are the same walk."""
    _fake_backtest_universe(monkeypatch)

    drifted = momentum.quantitative_momentum_backtest(
        index="drift1", years=3, momentum_pct=25.0)
    daily = momentum.quantitative_momentum_backtest(
        index="daily1", years=3, momentum_pct=25.0, drift=False)

    assert all(r["holdings"] == 1 for r in drifted.data)
    assert drifted.extra["stats"]["strategy"] == daily.extra["stats"]["strategy"]
    assert drifted.extra["series"]["strategy"] == daily.extra["series"]["strategy"]
    assert ([r["period_return"] for r in drifted.data]
            == [r["period_return"] for r in daily.data])


def test_cap_weighting_tilts_the_tranche_to_the_biggest_names(monkeypatch):
    """A name that dwarfs the rest by market value IS the portfolio.

    SMOOTH carries a trillion-dollar cap against everyone else's single
    dollar, so the cap-weighted four-name walk collapses (to well past the
    payload's rounding) onto the pure-SMOOTH walk the equal-weight screen
    produces with a one-name portfolio.
    """
    _fake_backtest_universe(monkeypatch)
    monkeypatch.setattr(momentum, "_market_caps",
                        lambda symbols: {s: (1e12 if s == "SMOOTH" else 1.0)
                                         for s in symbols})

    capped = momentum.quantitative_momentum_backtest(
        index="capdom", years=3, momentum_pct=50.0, quality_pct=100.0,
        weighting="cap")
    pure = momentum.quantitative_momentum_backtest(
        index="capbase", years=3, momentum_pct=25.0)

    assert capped.extra["gate"]["weighting"] == "cap"
    assert capped.extra["cap_gaps"] == 0
    assert all(r["holdings"] == 4 for r in capped.data)
    assert capped.extra["series"]["strategy"] == pure.extra["series"]["strategy"]
    assert capped.extra["stats"]["strategy"] == pure.extra["stats"]["strategy"]


def test_missing_caps_fall_back_to_equal_weight(monkeypatch):
    """No cap table, no silent distortion: the walk is the equal-weight walk."""
    _fake_backtest_universe(monkeypatch)
    monkeypatch.setattr(momentum, "_market_caps",
                        lambda symbols: {s: None for s in symbols})

    capped = momentum.quantitative_momentum_backtest(
        index="capless", years=3, momentum_pct=50.0, quality_pct=100.0,
        weighting="cap")
    equal = momentum.quantitative_momentum_backtest(
        index="capless-eq", years=3, momentum_pct=50.0, quality_pct=100.0)

    assert capped.extra["cap_gaps"] > 0
    assert equal.extra["gate"]["weighting"] == "equal"
    assert capped.extra["series"]["strategy"] == equal.extra["series"]["strategy"]
    assert ([r["period_return"] for r in capped.data]
            == [r["period_return"] for r in equal.data])


def test_overlap_holds_staggered_monthly_tranches(monkeypatch):
    """Jegadeesh–Titman overlap: monthly formation, only the expiring slice trades."""
    _fake_backtest_universe(monkeypatch)

    result = momentum.quantitative_momentum_backtest(
        index="lap3", years=3, momentum_pct=25.0, hold_months=3, overlap=True)
    quarterly = momentum.quantitative_momentum_backtest(
        index="lap-base", years=3, momentum_pct=25.0)

    rows = result.data
    assert result.extra["gate"]["overlap"] is True
    # Formation is monthly regardless of the hold — roughly three formations
    # for every one the quarterly walk makes.
    assert len(rows) > 2 * len(quarterly.data)
    assert not ({int(r["rebalance"][5:7]) for r in rows} <= {2, 5, 8, 11})
    # Turnover compares each new tranche to the one expiring now, so the
    # first hold's worth of tranches has nothing to trade against; after
    # that SMOOTH wins every formation and nothing ever turns over.
    assert [r["turnover"] for r in rows[:3]] == [None, None, None]
    assert all(r["turnover"] == 0.0 for r in rows[3:])
    assert all(r["leaders"] == "SMOOTH" for r in rows)
    assert result.extra["stats"]["strategy"]["total_return"] is not None


def test_drawdown_episodes_report_peak_trough_and_recovery():
    """Two dips of different depths come back deepest-first, dated."""
    idx = pd.bdate_range(end="2026-09-04", periods=8)
    daily = pd.Series([0.0, -0.10, 0.05, 0.07, 0.0, -0.02, 0.01, 0.011],
                      index=idx)

    episodes = momentum._drawdown_episodes(daily)

    assert len(episodes) == 2
    deep, shallow = episodes
    assert deep["depth"] == pytest.approx(-0.10)
    assert deep["peak"] == str(idx[0].date())
    assert deep["trough"] == str(idx[1].date())
    assert deep["recovered"] == str(idx[3].date())
    assert deep["trading_days"] == 3
    assert shallow["depth"] == pytest.approx(-0.02)
    assert shallow["recovered"] == str(idx[7].date())

    # A dip still under water at the end of the sample reports no recovery.
    open_ended = momentum._drawdown_episodes(
        pd.Series([0.01, -0.05, 0.01], index=idx[:3]))
    assert open_ended[0]["recovered"] is None


def test_risk_vs_benchmark_recovers_a_constructed_beta():
    """A walk that is exactly 1.5× the benchmark reads back as beta 1.5."""
    idx = pd.bdate_range(end="2026-09-04", periods=300)
    bench = pd.Series([0.0004 + 0.001 * ((i * 7) % 5 - 2) for i in range(300)],
                      index=idx)
    strategy = 1.5 * bench

    vs = momentum._risk_vs_benchmark(strategy, bench)

    assert vs["beta"] == pytest.approx(1.5, abs=1e-6)
    assert vs["correlation"] == pytest.approx(1.0, abs=1e-6)
    assert vs["vol_ratio"] == pytest.approx(1.5, abs=1e-4)
    # The active leg is 0.5× the benchmark: real tracking error, and an
    # information ratio grading the extra return against it.
    assert vs["tracking_error"] > 0
    assert vs["information_ratio"] is not None
    assert vs["observations"] == 300

    # Too little overlap answers None rather than a noisy estimate.
    assert momentum._risk_vs_benchmark(strategy.head(30), bench.head(30)) is None
    assert momentum._risk_vs_benchmark(strategy, None) is None


def test_factor_regressions_recover_a_constructed_loading(monkeypatch):
    """A walk that IS half the market comes back as beta 0.5 and the premium."""
    idx = pd.bdate_range(end="2026-09-04", periods=400)
    factors = _fake_factors(monkeypatch, idx)
    daily = 0.5 * factors["mkt_rf"] + factors["rf"] + 0.0002

    out = momentum._factor_models({
        "dates": [str(d.date()) for d in idx],
        "strategy": [float(v) for v in daily],
    })

    assert out["observations"] == 400
    capm = out["models"]["capm"]
    assert capm["betas"]["mkt_rf"] == pytest.approx(0.5, abs=1e-4)
    # The 2bp/day premium the factors cannot explain is the alpha, ×252.
    assert capm["alpha_annual"] == pytest.approx(0.0002 * 252, abs=1e-3)
    assert capm["r_squared"] > 0.99
    # The wider models find nothing to load on the factors not in the recipe.
    carhart = out["models"]["carhart4"]
    assert carhart["betas"]["mkt_rf"] == pytest.approx(0.5, abs=1e-4)
    for other in ("smb", "hml", "umd"):
        assert carhart["betas"][other] == pytest.approx(0.0, abs=1e-4)


def test_the_backtest_survives_a_missing_factor_feed(monkeypatch):
    """The factor feed is context: down, it warns; the walk still answers."""
    _fake_backtest_universe(monkeypatch)

    def down():
        raise momentum.EmptyDataError("factor library unreachable")

    monkeypatch.setattr(momentum, "_factor_history", down)

    result = momentum.quantitative_momentum_backtest(
        index="nofactors", years=3, momentum_pct=25.0)

    assert result.extra["factor_models"] is None
    assert result.extra["rebalances"] == len(result.data) > 0
    assert any("Factor regressions unavailable" in w for w in result.warnings)


def test_momentum_commands_can_be_saved_as_strategies(auth_client):
    """The Current Strategies tab stores dials via /api/user/saved.

    The server validates the path and the parameter names against the
    registry spec at save time, so a saved strategy that would explode on a
    re-run months later is refused on the way in.
    """
    created = auth_client.post("/api/user/saved", json={
        "name": "QM screen — sp900",
        "command_path": "/thesis/quantitative_momentum",
        "parameters": {"index": "sp900", "momentum_pct": 10, "quality_pct": 50},
        "description": "Saved from Thesis — Momentum (screen)",
    })
    assert created.status_code == 201
    backtest = auth_client.post("/api/user/saved", json={
        "name": "QM backtest — sp900",
        "command_path": "/thesis/quantitative_momentum_backtest",
        "parameters": {"index": "sp900", "years": 5,
                       "hold_months": 6, "overlap": True},
    })
    assert backtest.status_code == 201

    listed = auth_client.get("/api/user/saved").json()
    assert {"QM screen — sp900", "QM backtest — sp900"} <= {
        r["name"] for r in listed}

    undeclared = auth_client.post("/api/user/saved", json={
        "name": "broken",
        "command_path": "/thesis/quantitative_momentum",
        "parameters": {"indexx": "sp500"},
    })
    assert undeclared.status_code == 400


def test_the_rebalance_calendar_lands_on_the_books_month_ends():
    assert momentum._next_rebalance("2026-09-04") == "2026-11-30"
    assert momentum._next_rebalance("2026-02-28") == "2026-02-28"
    assert momentum._next_rebalance("2026-03-01") == "2026-05-31"
    assert momentum._next_rebalance("2028-02-01") == "2028-02-29"
    assert momentum._next_rebalance("2026-12-15") == "2027-02-28"
