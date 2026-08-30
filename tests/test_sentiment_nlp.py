"""Sentiment NLP command tests.

The paid Claude call is isolated in ``score_records``, so these run fully
offline: the availability gate is tested as-is (no key in the test env), and
the run command is tested by faking exactly the model call and the newswire.
"""
import pandas as pd
import pytest

from backend.core.errors import EmptyDataError, MissingCredentialError
from backend.core.registry import REGISTRY, execute
from backend.extensions import sentiment_nlp as nlp


# --------------------------------------------------------------------------- #
# Registration + availability gating
# --------------------------------------------------------------------------- #
def test_commands_registered():
    assert "/sentiment/nlp/status" in REGISTRY
    assert "/sentiment/nlp/run" in REGISTRY


def test_status_reports_disabled_without_key(monkeypatch):
    monkeypatch.setattr(nlp.settings, "anthropic_api_key", None)
    obj = execute("/sentiment/nlp/status")
    row = obj.results[0]
    assert row["enabled"] is False
    assert "MFT_ANTHROPIC_API_KEY" in row["reason"]
    assert row["max_headlines"] > 0


def test_status_reports_enabled_with_key(monkeypatch):
    monkeypatch.setattr(nlp.settings, "anthropic_api_key", "sk-test")
    obj = execute("/sentiment/nlp/status")
    row = obj.results[0]
    assert row["enabled"] is True
    assert row["model"]


def test_run_refuses_without_key(monkeypatch):
    monkeypatch.setattr(nlp.settings, "anthropic_api_key", None)
    with pytest.raises(MissingCredentialError):
        execute("/sentiment/nlp/run", query="markets")


# --------------------------------------------------------------------------- #
# The run itself, with the paid call faked
# --------------------------------------------------------------------------- #
def _fake_batch(scores):
    return nlp.NlpBatch(
        headlines=[
            nlp.HeadlineScore(index=i, score=s, label=l, rationale="because")
            for i, (s, l) in enumerate(scores, start=1)
        ],
        overall_score=sum(s for s, _ in scores) / len(scores),
        overall_label="bullish",
        overall_reading="Coverage leans positive.",
    )


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(nlp.settings, "anthropic_api_key", "sk-test")
    frame = pd.DataFrame([
        {"date": pd.Timestamp("2026-08-28", tz="UTC"), "title": "Shares surge on record profits",
         "summary": "", "source": "wire", "url": "http://x/1"},
        {"date": pd.Timestamp("2026-08-28", tz="UTC"),
         "title": "Shares fall despite strong growth and record profits",
         "summary": "", "source": "wire", "url": "http://x/2"},
    ])
    monkeypatch.setattr(nlp.newsfeeds, "world_news", lambda sources, limit: frame)
    return frame


def test_run_pairs_model_and_lexicon_scores(enabled, monkeypatch):
    usage = {"model": "claude-opus-5", "input_tokens": 500, "output_tokens": 200}
    monkeypatch.setattr(
        nlp, "score_records",
        lambda records: (_fake_batch([(0.8, "bullish"), (-0.6, "bearish")]), usage),
    )
    obj = execute("/sentiment/nlp/run")
    rows = obj.results
    assert [r["label"] for r in rows] == ["bullish", "bearish"]
    # The lexicon misreads the contrastive second headline — that is the point
    # of the tab, and the disagreement must be surfaced.
    assert rows[1]["lex_label"] == "bullish"
    assert len(obj.extra["disagreements"]) == 1
    assert obj.extra["usage"]["input_tokens"] == 500
    assert obj.extra["aggregate"]["label"] == "bullish"
    assert obj.extra["agreement_rate"] == 0.5


def test_run_warns_on_partial_scoring(enabled, monkeypatch):
    monkeypatch.setattr(
        nlp, "score_records",
        lambda records: (_fake_batch([(0.8, "bullish")]), {"model": "m", "input_tokens": 1, "output_tokens": 1}),
    )
    obj = execute("/sentiment/nlp/run")
    assert any("scored 1 of 2" in w for w in obj.warnings)
    assert obj.results[1]["score"] is None


def test_run_clamps_scores_and_labels(enabled, monkeypatch):
    monkeypatch.setattr(
        nlp, "score_records",
        lambda records: (_fake_batch([(1.7, "BULLISH"), (-0.2, "meh")]),
                         {"model": "m", "input_tokens": 1, "output_tokens": 1}),
    )
    obj = execute("/sentiment/nlp/run")
    assert obj.results[0]["score"] == 1.0
    assert obj.results[0]["label"] == "bullish"
    assert obj.results[1]["label"] == "neutral"


def test_run_raises_on_empty_wire(monkeypatch):
    monkeypatch.setattr(nlp.settings, "anthropic_api_key", "sk-test")
    monkeypatch.setattr(nlp.newsfeeds, "world_news", lambda sources, limit: pd.DataFrame())
    with pytest.raises(EmptyDataError):
        execute("/sentiment/nlp/run")


def test_cost_estimate_for_known_model():
    batch_usage = nlp._PRICE_PER_MTOK["claude-opus-5"]
    assert batch_usage == (5.00, 25.00)


def test_prompt_numbers_items_and_skips_duplicate_summary():
    text = nlp._prompt([
        {"title": "A big story", "summary": "A big story"},
        {"title": "Second story", "summary": "More detail here"},
    ])
    assert "1. A big story\n" in text
    assert "A big story — A big story" not in text
    assert "2. Second story — More detail here" in text
