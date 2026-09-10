"""Robinhood — Nasdaq TotalView Level 2 order book, for Gold subscribers.

The one provider that authenticates with a personal brokerage login rather
than an API key: Robinhood Gold includes Nasdaq TotalView depth, and the
pricebook endpoint serves it to any logged-in Gold session. Robinhood has no
official API, so this module leans on the robin_stocks library, which speaks
the app's private one — including the device-approval dance a fresh login now
requires.

That dance is interactive by nature (approve in the app, or type an SMS/email
code), and a web server must never hang a request on it. The split is
therefore deliberate:

* ``python -m backend.providers.robinhood`` — run once from a real terminal.
  It logs in interactively, verifies Level 2 access, and stores a reusable
  session at ``~/.tokens/robinhood.pickle``.
* The server only ever *reuses* that stored session (plus whatever
  ``MFT_ROBINHOOD_USERNAME`` / ``_PASSWORD`` / ``_TOTP_SECRET`` allow it to do
  non-interactively). Login attempts run in a worker thread with a hard
  timeout, and any path that would prompt on stdin is made to fail fast
  instead — the error says to run the one-time login, rather than freezing a
  request forever.

Read-only by intent: nothing here places, changes or cancels an order, and
nothing else in the platform imports robin_stocks.
"""
from __future__ import annotations

import builtins
import concurrent.futures
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import settings
from ..core.errors import EmptyDataError, MissingCredentialError, ProviderError

SESSION_FILE = Path.home() / ".tokens" / "robinhood.pickle"

#: How long a *server-side* login attempt may take before we give up and tell
#: the user to run the interactive helper. A stored session validates in a
#: couple of HTTP round-trips; anything slower means Robinhood started a
#: verification workflow that needs a human.
LOGIN_TIMEOUT_SECONDS = 25.0

LOGIN_HINT = (
    "run `python -m backend.providers.robinhood` once from a terminal (approve the "
    "login in the Robinhood app); the stored session then serves this server."
)

_authed = False
_login_lock = threading.Lock()


def _require_library() -> Any:
    try:
        import robin_stocks.robinhood as r
    except ImportError:
        raise MissingCredentialError(
            "The robinhood provider needs the robin_stocks package: "
            "pip install robin_stocks (it is in requirements.txt)."
        )
    return r


def _totp_code() -> Optional[str]:
    """A fresh 2FA code from the account's TOTP secret, when one is configured."""
    if not settings.robinhood_totp_secret:
        return None
    import pyotp  # a robin_stocks dependency

    return pyotp.TOTP(settings.robinhood_totp_secret).now()


def _guarded_login(r: Any) -> None:
    """One login attempt that fails fast instead of prompting on stdin.

    robin_stocks calls the *global* ``input()`` when Robinhood answers with an
    SMS/email challenge. Swapping it out for the duration turns that hang into
    an immediate, explainable error. The window is a few seconds and only ever
    opens on this locked path.
    """

    def refuse(prompt: str = "") -> str:
        raise RuntimeError("interactive verification required")

    original = builtins.input
    builtins.input = refuse
    try:
        r.login(
            username=settings.robinhood_username,
            password=settings.robinhood_password,
            mfa_code=_totp_code(),
            store_session=True,
        )
    finally:
        builtins.input = original


def _login() -> Any:
    """Ensure this process holds an authenticated session; return robin_stocks."""
    global _authed
    r = _require_library()
    if _authed:
        return r
    with _login_lock:
        if _authed:
            return r
        has_creds = bool(settings.robinhood_username and settings.robinhood_password)
        if not SESSION_FILE.exists() and not has_creds:
            raise MissingCredentialError(
                "Robinhood Level 2 needs your own Gold login and no session is stored — "
                + LOGIN_HINT
            )
        # The device-approval workflow polls without bound and challenge codes
        # prompt on stdin, so the attempt gets a thread and a deadline rather
        # than the request itself.
        pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="rh-login")
        try:
            pool.submit(_guarded_login, r).result(timeout=LOGIN_TIMEOUT_SECONDS)
        except concurrent.futures.TimeoutError:
            raise ProviderError(
                "Robinhood login did not complete in {:.0f}s — it is almost certainly "
                "waiting on device approval, which cannot happen inside the server; "
                "{}".format(LOGIN_TIMEOUT_SECONDS, LOGIN_HINT)
            )
        except Exception as exc:  # noqa: BLE001 - robin_stocks raises plain Exceptions
            raise ProviderError(
                "Robinhood login failed ({}: {}) — {}".format(
                    type(exc).__name__, exc, LOGIN_HINT
                )
            )
        finally:
            pool.shutdown(wait=False)
        _authed = True
        return r


def _levels(raw: Any) -> List[Dict[str, Any]]:
    """``[{price: {amount: "189.5"}, quantity: 100}, ...]`` -> clean floats.

    Defensive on purpose: the pricebook is an undocumented endpoint, and a
    price arrives either as Robinhood's money dict or as a plain string.
    """
    out: List[Dict[str, Any]] = []
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        price = entry.get("price")
        if isinstance(price, dict):
            price = price.get("amount")
        try:
            out.append({"price": float(price), "size": int(entry.get("quantity"))})
        except (TypeError, ValueError):
            continue
    return out


def pricebook(symbol: str) -> Dict[str, Any]:
    """The current Level 2 snapshot for one symbol: parsed bids, asks, timestamp."""
    sym = symbol.strip().upper()
    if not sym:
        raise EmptyDataError("No symbol given")
    r = _login()
    try:
        book = r.stocks.get_pricebook_by_symbol(sym)
    except Exception as exc:  # noqa: BLE001 - robin_stocks raises plain Exceptions
        raise ProviderError("Robinhood pricebook request failed for {}: {}".format(sym, exc))
    if not isinstance(book, dict):
        raise ProviderError(
            "Robinhood returned no Level 2 book for {} — the pricebook needs an active "
            "Gold subscription and a valid session ({}).".format(sym, LOGIN_HINT)
        )
    bids, asks = _levels(book.get("bids")), _levels(book.get("asks"))
    if not bids and not asks:
        raise EmptyDataError(
            "Empty Level 2 book for {} — Nasdaq's book only populates during market "
            "hours, and only for symbols TotalView carries.".format(sym)
        )
    return {"symbol": sym, "bids": bids, "asks": asks, "updated_at": book.get("updated_at")}


# --------------------------------------------------------------------------- #
# One-time interactive login: python -m backend.providers.robinhood
# --------------------------------------------------------------------------- #
def login_interactive() -> None:
    """Full login with prompts allowed, then a Level 2 read to prove Gold works."""
    import getpass

    r = _require_library()
    username = settings.robinhood_username or input("Robinhood username (email): ")
    password = settings.robinhood_password or getpass.getpass("Robinhood password: ")
    print("Logging in — approve the prompt in the Robinhood app if one appears...")
    r.login(username=username, password=password, mfa_code=_totp_code(), store_session=True)
    print("Login OK — session stored at {}".format(SESSION_FILE))

    global _authed
    _authed = True
    try:
        book = pricebook("AAPL")
    except (ProviderError, EmptyDataError) as exc:
        print("Level 2 check: {}".format(exc))
        print("(Outside market hours an empty book is normal — try again while open.)")
        return
    bid = max((l["price"] for l in book["bids"]), default=None)
    ask = min((l["price"] for l in book["asks"]), default=None)
    print(
        "Level 2 OK — AAPL book: {} bid / {} ask levels, best {} x {}".format(
            len(book["bids"]), len(book["asks"]), bid, ask
        )
    )


if __name__ == "__main__":
    login_interactive()
