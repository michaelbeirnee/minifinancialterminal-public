"""Sentiment NLP: the same headlines read by a language model, on demand only.

The dictionary scorer in :mod:`.sentiment` is free and runs whenever a tab
opens. This module is the opposite trade: Claude reads the headlines with
actual comprehension — contrastive framing ("falls despite record profits"),
sarcasm, macro context the lexicon cannot see — and every run spends API
tokens. Two rules follow from that:

* nothing here runs automatically — a run is one explicit request, and the
  whole batch of headlines goes to the model in a single API call;
* ``/sentiment/nlp/status`` is the free half: it reports whether the feature
  is switched on (the Assistant's ``MFT_ANTHROPIC_API_KEY``) so the UI can
  draw a live button or explain a dead one without spending anything.

Each run also re-scores the same rows with the lexicon, so the result frame
carries both readings side by side and ``extra`` reports where they disagree —
which is exactly the set of headlines the model earned its tokens on.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd
from pydantic import BaseModel, Field

from ..config import settings
from ..core.errors import EmptyDataError, MissingCredentialError, ProviderError
from ..core.models import Result
from ..core.registry import command, resolve_provider
from ..core.utils import jsonable, norm_symbols
from ..providers import newsfeeds
from .news import news_company
from .sentiment import score_text

try:  # same optional dependency arrangement as backend.assistant.service
    import anthropic
except ImportError:  # pragma: no cover - exercised via availability()
    anthropic = None  # type: ignore[assignment]

# What a single press may put in front of the model. Titles plus trimmed
# summaries at this count stay well under a few thousand input tokens.
_SUMMARY_CHARS = 280

# Prices per 1M tokens for models we know, so a run can report what it cost.
# Unknown model -> cost is simply omitted; token counts are always reported.
_PRICE_PER_MTOK: Dict[str, Tuple[float, float]] = {
    "claude-opus-5": (5.00, 25.00),
    "claude-sonnet-5": (3.00, 15.00),
    "claude-haiku-4-5": (1.00, 5.00),
}

_SYSTEM = (
    "You are a financial news sentiment scorer. You are given a numbered list "
    "of news items (title, sometimes a summary). Score each item for what it "
    "signals about the subject's prospects, from -1.0 (clearly negative) to "
    "1.0 (clearly positive); 0 means neutral or no directional read. Read the "
    "whole sentence: 'falls despite record profits' is negative, a rate cut "
    "is policy news rather than bad news, and litigation news is negative "
    "even when worded blandly. Label each item bullish (score >= 0.2), "
    "bearish (<= -0.2) or neutral, and give a one-line rationale. Then give "
    "an overall score and label for the batch as a whole, weighting clearly "
    "directional stories over ambiguous ones, and a one-sentence reading of "
    "the overall mood."
)


class HeadlineScore(BaseModel):
    index: int = Field(description="The item's number in the given list")
    score: float = Field(description="-1.0 to 1.0")
    label: str = Field(description="bullish | bearish | neutral")
    rationale: str = Field(description="One line: why this score")


class NlpBatch(BaseModel):
    headlines: List[HeadlineScore]
    overall_score: float
    overall_label: str
    overall_reading: str


def model_name() -> str:
    return settings.sentiment_nlp_model or settings.assistant_model


def availability() -> Dict[str, Any]:
    """Why NLP scoring is or is not usable — drives the tab's empty state."""
    if anthropic is None:
        return {
            "enabled": False,
            "reason": "The 'anthropic' package is not installed. Run: pip install anthropic",
        }
    if not settings.anthropic_api_key:
        return {
            "enabled": False,
            "reason": (
                "No API key configured. NLP scoring shares the Assistant's key: "
                "set MFT_ANTHROPIC_API_KEY to switch both on. The dictionary "
                "scorer on the other sentiment tabs stays free either way."
            ),
        }
    return {"enabled": True, "reason": None, "model": model_name()}


def _clip(text: Any, limit: int) -> str:
    s = str(text or "").strip()
    return s[:limit]


def _prompt(records: Sequence[Dict[str, Any]]) -> str:
    lines = []
    for i, r in enumerate(records, start=1):
        title = _clip(r.get("title"), 200)
        summary = _clip(r.get("summary"), _SUMMARY_CHARS)
        # A Google News summary is usually the title again — sending it twice
        # buys nothing and costs tokens.
        if summary and summary != title:
            lines.append("{}. {} — {}".format(i, title, summary))
        else:
            lines.append("{}. {}".format(i, title))
    return "Score these news items:\n\n" + "\n".join(lines)


def score_records(records: Sequence[Dict[str, Any]]) -> Tuple[NlpBatch, Dict[str, Any]]:
    """One API call scoring the whole batch. Returns (parsed scores, usage).

    Isolated so tests (and any future backend) can replace exactly the paid
    part and nothing else.
    """
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    try:
        response = client.messages.parse(
            model=model_name(),
            max_tokens=16000,
            system=_SYSTEM,
            messages=[{"role": "user", "content": _prompt(records)}],
            output_format=NlpBatch,
        )
    except anthropic.APIStatusError as exc:
        raise ProviderError(_friendly_api_error(exc)) from exc
    except anthropic.APIConnectionError as exc:
        raise ProviderError(
            "Could not reach the Claude API. Check your network connection."
        ) from exc
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise ProviderError("The model declined to score this batch. Try again.")
    usage = {
        "model": model_name(),
        "input_tokens": getattr(response.usage, "input_tokens", 0) or 0,
        "output_tokens": getattr(response.usage, "output_tokens", 0) or 0,
    }
    prices = _PRICE_PER_MTOK.get(usage["model"])
    if prices:
        usage["estimated_cost_usd"] = round(
            usage["input_tokens"] * prices[0] / 1e6
            + usage["output_tokens"] * prices[1] / 1e6,
            4,
        )
    return response.parsed_output, usage


def _friendly_api_error(exc: "anthropic.APIStatusError") -> str:
    if exc.status_code == 401:
        return "The Anthropic API key was rejected. Check MFT_ANTHROPIC_API_KEY."
    if exc.status_code == 429:
        return "Rate limited by the Claude API. Wait a moment and try again."
    if exc.status_code >= 500:
        return "The Claude API is having trouble. Try again shortly."
    return "Claude API error ({}): {}".format(exc.status_code, exc.message)


def _norm_label(label: Any) -> str:
    lbl = str(label or "").strip().lower()
    return lbl if lbl in ("bullish", "bearish", "neutral") else "neutral"


def _fetch_frame(symbol: Optional[str], query: Optional[str],
                 limit: int) -> Tuple[pd.DataFrame, str, List[str]]:
    """The headlines to score: a ticker's stories, a search, or the wire."""
    if symbol:
        sym = norm_symbols(symbol, limit=1)[0]
        inner = news_company(symbol=sym, limit=limit, provider="yahoo")
        return inner.data, "{} stories".format(sym), list(inner.warnings)
    if query:
        return newsfeeds.google_news(query, limit), "search: {}".format(query), []
    frame = newsfeeds.world_news(None, limit)
    return frame, "market newswire", list(frame.attrs.get("errors", []))


@command("/sentiment/nlp/status", providers=("anthropic",),
         summary="Whether Claude-read sentiment is switched on")
def sentiment_nlp_status(provider: Optional[str] = None) -> Result:
    """The free half of the NLP tab: reports whether a model run is possible
    (the Assistant's key doubles as this feature's key), which model would
    serve it and the per-press headline cap — without spending a token."""
    resolve_provider(provider, ("anthropic",))
    state = availability()
    row = {
        "enabled": state["enabled"],
        "model": state.get("model") or model_name(),
        "max_headlines": settings.sentiment_nlp_max_headlines,
        "reason": state.get("reason") or "",
    }
    return Result(pd.DataFrame([row]), provider="anthropic", extra=jsonable(state))


@command("/sentiment/nlp/run", providers=("anthropic",),
         summary="Claude reads the headlines — one API call per press")
def sentiment_nlp_run(symbol: Optional[str] = None, query: Optional[str] = None,
                      limit: int = 20, provider: Optional[str] = None) -> Result:
    """Sends one batch of headlines to Claude in a single API call and returns
    each story's model score, label and one-line rationale next to the
    dictionary scorer's read of the same text. Give it a ``symbol`` for a
    ticker's stories, a free-text ``query``, or nothing for the market wire.
    ``extra`` carries the model's aggregate mood, the exact token usage the
    press cost, and the headlines where the two scorers disagree. This command
    is never called automatically — every run is an explicit request."""
    resolve_provider(provider, ("anthropic",))
    state = availability()
    if not state["enabled"]:
        raise MissingCredentialError(state["reason"])

    limit = max(1, min(int(limit), settings.sentiment_nlp_max_headlines))
    frame, note, warnings = _fetch_frame(symbol, query, limit)
    if frame is None or frame.empty:
        raise EmptyDataError("No stories found to score.")
    frame = frame.reset_index(drop=True).head(limit)
    records = frame.to_dict("records")

    batch, usage = score_records(records)
    by_index = {h.index: h for h in batch.headlines}

    rows: List[Dict[str, Any]] = []
    for i, r in enumerate(records, start=1):
        text = " . ".join(
            str(r.get(col)) for col in ("title", "summary")
            if isinstance(r.get(col), str)
        )
        lex = score_text(text)
        h = by_index.get(i)
        rows.append({
            "date": r.get("date"),
            **({"symbol": r["symbol"]} if r.get("symbol") else {}),
            "title": r.get("title"),
            "source": r.get("source"),
            "score": round(max(-1.0, min(1.0, h.score)), 3) if h else None,
            "label": _norm_label(h.label) if h else "neutral",
            "rationale": h.rationale if h else "",
            "lex_score": lex["score"],
            "lex_label": lex["label"],
            "url": r.get("url"),
        })
    df = pd.DataFrame(rows)

    scored = df.dropna(subset=["score"])
    disagreements = [
        {k: r[k] for k in ("title", "score", "label", "lex_score", "lex_label", "rationale")}
        for r in rows
        if r["score"] is not None and r["label"] != r["lex_label"]
    ]
    aggregate = {
        "score": round(max(-1.0, min(1.0, float(batch.overall_score))), 3),
        "label": _norm_label(batch.overall_label),
        "reading": batch.overall_reading,
        "articles": int(len(df)),
        "bullish": int((scored["label"] == "bullish").sum()),
        "bearish": int((scored["label"] == "bearish").sum()),
        "neutral": int((scored["label"] == "neutral").sum()),
        "as_of": pd.Timestamp.now(tz="UTC"),
    }
    if len(by_index) < len(records):
        warnings.append(
            "The model scored {} of {} headlines.".format(len(by_index), len(records))
        )
    extra = jsonable({
        "aggregate": aggregate,
        "usage": usage,
        "disagreements": disagreements,
        "note": note,
        "agreement_rate": round(
            float((scored["label"] == scored["lex_label"]).mean()), 3
        ) if len(scored) else None,
    })
    return Result(df, provider="anthropic", warnings=warnings, extra=extra)
