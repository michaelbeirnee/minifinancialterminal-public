"""Free / open-source market-data providers.

Every provider here is either public-domain government data or a public
endpoint that needs no paid subscription. Three of them (FRED, EIA, BLS) can
optionally use a *free* API key for higher limits or extra endpoints; each has
a documented key-free path so the platform is fully functional unconfigured.

+-----------------+-------------------------------------------+-----------+
| Module          | Covers                                    | Key       |
+=================+===========================================+===========+
| ``yahoo``       | prices, fundamentals, options, screeners  | no        |
| ``sec``         | XBRL fundamentals, filings, FTD, insiders | no        |
| ``fred``        | US macro, rates, credit spreads           | optional  |
| ``treasury``    | yield curves, auctions, debt, NY Fed rates| no        |
| ``intl``        | ECB, World Bank, IMF, OECD, FX            | no        |
| ``finra``       | short volume, dark pool, CFTC COT         | no        |
| ``markets``     | Stooq, Cboe, Nasdaq, index membership     | no        |
| ``coingecko``   | crypto market data                        | no        |
| ``govstats``    | EIA energy, BLS labour & prices           | optional  |
| ``newsfeeds``   | RSS newswires, Google News                | no        |
| ``congress``    | Senate STOCK Act transaction reports      | no        |
| ``spdr``        | full daily holdings for SPDR ETF baskets   | no        |
| ``thirteenf``   | SEC 13F data sets — every filer's holdings| no        |
| ``fomc``        | the Fed's own FOMC meeting calendar       | no        |
| ``attention``   | Wikipedia pageviews, Trends, job boards   | no        |
| ``physical``    | TSA, AAR rail, Port of LA, WARN, grids,   | one       |
|                 | NWS weather, USDA crop condition          | (NASS)    |
| ``digital``     | GDELT, Hacker News, Steam, GitHub,        | one       |
|                 | Cloudflare Radar, Stocktwits              | (Radar)   |
| ``consumer``    | Facteus free card panel — brand-level     | no        |
|                 | spend, YoY growth, category share         |           |
| ``alpaca``      | live trades and bid/ask, IEX feed (stream)| optional  |
| ``robinhood``   | Nasdaq TotalView Level 2 order book       | Gold login|
+-----------------+-------------------------------------------+-----------+

The one exception to "no paid subscription" is ``robinhood``: the library is
free, but the Level 2 pricebook rides the user's own Robinhood Gold login.
"""
from __future__ import annotations

from typing import Dict, List

PROVIDERS: Dict[str, Dict[str, object]] = {
    "yahoo": {"module": "yahoo", "requires_key": False,
              "description": "Yahoo Finance via yfinance — the broadest single free source"},
    "sec": {"module": "sec", "requires_key": False,
            "description": "SEC EDGAR — XBRL fundamentals, filings, insider and FTD data"},
    "fred": {"module": "fred", "requires_key": False,
             "description": "St. Louis Fed FRED — macro, rates and credit series"},
    "treasury": {"module": "treasury", "requires_key": False,
                 "description": "US Treasury, TreasuryDirect and NY Fed reference rates"},
    "ecb": {"module": "intl", "requires_key": False,
            "description": "European Central Bank SDMX data portal"},
    "worldbank": {"module": "intl", "requires_key": False,
                  "description": "World Bank open data indicators"},
    "imf": {"module": "intl", "requires_key": False,
            "description": "IMF World Economic Outlook DataMapper"},
    "oecd": {"module": "intl", "requires_key": False, "description": "OECD SDMX data explorer"},
    "frankfurter": {"module": "intl", "requires_key": False,
                    "description": "ECB FX reference rates, simplified"},
    "finra": {"module": "finra", "requires_key": False,
              "description": "FINRA short-sale volume and OTC/ATS transparency"},
    "cftc": {"module": "finra", "requires_key": False,
             "description": "CFTC Commitments of Traders"},
    "stooq": {"module": "markets", "requires_key": False,
              "description": "Stooq end-of-day price history"},
    "cboe": {"module": "markets", "requires_key": False,
             "description": "Cboe delayed options chains and index definitions"},
    "nasdaq": {"module": "markets", "requires_key": False,
               "description": "Nasdaq public calendars and listed-company screener"},
    "wikipedia": {"module": "markets", "requires_key": False,
                  "description": "Index constituent tables"},
    "multpl": {"module": "markets", "requires_key": False,
               "description": "Long-run S&P 500 valuation history"},
    "coingecko": {"module": "coingecko", "requires_key": False,
                  "description": "Crypto prices, market caps and dominance"},
    "eia": {"module": "govstats", "requires_key": True,
            "description": "US Energy Information Administration (free key)"},
    "bls": {"module": "govstats", "requires_key": False,
            "description": "Bureau of Labor Statistics (free key optional)"},
    "rss": {"module": "newsfeeds", "requires_key": False,
            "description": "Public financial newswire RSS feeds"},
    "senate": {"module": "congress", "requires_key": False,
               "description": "Senate EFD — STOCK Act periodic transaction reports"},
    "ssga": {"module": "spdr", "requires_key": False,
             "description": "State Street — full daily holdings for every SPDR fund"},
    "federalreserve": {"module": "fomc", "requires_key": False,
                       "description": "Federal Reserve Board — the FOMC meeting calendar"},
    "wikimedia": {"module": "attention", "requires_key": False,
                  "description": "Wikimedia REST metrics — daily pageviews per article"},
    "greenhouse": {"module": "attention", "requires_key": False,
                   "description": "Public Greenhouse job boards — open roles per company"},
    "lever": {"module": "attention", "requires_key": False,
              "description": "Public Lever job boards — open roles per company"},
    "tsa": {"module": "physical", "requires_key": False,
            "description": "TSA checkpoint throughput — daily air-travel demand"},
    "aar": {"module": "physical", "requires_key": False,
            "description": "AAR weekly rail traffic releases — carloads and intermodal"},
    "portla": {"module": "physical", "requires_key": False,
               "description": "Port of Los Angeles monthly container statistics"},
    "edd": {"module": "physical", "requires_key": False,
            "description": "California EDD WARN notices — layoff filings"},
    "ercot": {"module": "physical", "requires_key": False,
              "description": "ERCOT dashboards — Texas grid load and fuel mix"},
    "caiso": {"module": "physical", "requires_key": False,
              "description": "CAISO Today's Outlook — California grid load and fuel mix"},
    "nws": {"module": "physical", "requires_key": False,
            "description": "National Weather Service — active alerts"},
    "nass": {"module": "physical", "requires_key": True,
             "description": "USDA NASS Quick Stats — weekly crop condition (free key)"},
    "gdelt": {"module": "digital", "requires_key": False,
              "description": "GDELT DOC 2.0 — global news volume and tone by query"},
    "hackernews": {"module": "digital", "requires_key": False,
                   "description": "Hacker News via Algolia — tech-narrative mentions"},
    "steam": {"module": "digital", "requires_key": False,
              "description": "Steam charts — live player counts for gaming names"},
    "github": {"module": "digital", "requires_key": False,
               "description": "GitHub repos — stars and release cadence (free token optional)"},
    "cloudflare": {"module": "digital", "requires_key": True,
                   "description": "Cloudflare Radar — domain traffic ranks (free token)"},
    "stocktwits": {"module": "digital", "requires_key": False,
                   "description": "Stocktwits symbol streams with bull/bear tags"},
    "facteus": {"module": "consumer", "requires_key": False,
                "description": "Facteus free brand panel — card-spend trends for ~266 tickers"},
    "clevelandfed": {"module": "macro_alt", "requires_key": False,
                     "description": "Cleveland Fed daily inflation nowcasts"},
    "redfin": {"module": "macro_alt", "requires_key": False,
               "description": "Redfin Data Center — national housing market tracker"},
    "zillow": {"module": "macro_alt", "requires_key": False,
               "description": "Zillow Research — ZHVI home values and ZORI rents"},
    "indeed": {"module": "macro_alt", "requires_key": False,
               "description": "Indeed Hiring Lab — daily US job-postings index"},
    "aisi": {"module": "macro_alt", "requires_key": False,
             "description": "AISI — weekly US raw steel production"},
    "comtrade": {"module": "macro_alt", "requires_key": False,
                 "description": "UN Comtrade public preview — lagged global trade"},
    "entsoe": {"module": "macro_alt", "requires_key": True,
               "description": "ENTSO-E transparency — EU grid load (free key)"},
    "usaspending": {"module": "political", "requires_key": False,
                    "description": "USAspending.gov — federal contract awards and obligations"},
    "senatelda": {"module": "political", "requires_key": False,
                  "description": "Senate LDA — quarterly lobbying filings by client"},
    # Streaming only (backend.stream): Yahoo's streamer rides the ``yahoo``
    # entry above; Alpaca is the one source that wants a key.
    "alpaca": {"module": "stream", "requires_key": True,
               "description": "Alpaca Markets — licensed live trades and bid/ask on the free IEX feed"},
    "local": {"module": "stream", "requires_key": False,
              "description": "The local Parquet tick store — history the recorder wrote down"},
    "robinhood": {"module": "robinhood", "requires_key": True,
                  "description": "Robinhood — Nasdaq TotalView Level 2 order book (your own Gold login)"},
}


def provider_table() -> List[Dict[str, object]]:
    return [dict(name=k, **v) for k, v in sorted(PROVIDERS.items())]
