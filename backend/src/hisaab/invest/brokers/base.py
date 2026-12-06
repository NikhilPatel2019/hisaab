"""What every broker client looks like, and the errors they raise."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Protocol


class BrokerError(Exception):
    """A problem the person can fix. Shown as-is, so it never holds a token or a reply.

    `needs` says what's needed: "login" (Kite's daily login), "secret" (a key stopped working),
    "subscription" (the broker's API plan lapsed), or None for anything else.
    """

    def __init__(self, message: str, needs: str | None = None) -> None:
        super().__init__(message)
        self.needs = needs


@dataclass
class BrokerHolding:
    isin: str
    symbol: str | None
    name: str
    kind: str  # equity | mf | bond
    units: Decimal
    avg_price: Decimal | None = None
    last_price: Decimal | None = None
    price_date: date | None = None


@dataclass
class Session:
    """A broker's access token and when it stops working (UTC ISO time)."""

    token: str
    expires_at: str

    def __repr__(self) -> str:  # never leak the token through repr/logging
        return f"Session(<hidden>, expires_at={self.expires_at})"


class Http(Protocol):
    def get(self, url: str, headers: dict[str, str] | None = ..., timeout: float = ...) -> Any: ...

    def post(
        self,
        url: str,
        data: dict[str, str] | None = ...,
        json: dict[str, Any] | None = ...,
        headers: dict[str, str] | None = ...,
        timeout: float = ...,
    ) -> Any: ...


def qty(value: Any) -> Decimal:
    """A quantity from a broker's JSON: number, string or missing → Decimal, never None."""
    from hisaab.invest.num import dec

    return dec(str(value if value is not None else 0)) or Decimal(0)


def identity_of(kind: str, client_id: str) -> str:
    """A broker's client id, hashed: enough to notice a different login, never the id itself."""
    return hashlib.sha256(f"{kind}|{client_id.strip().upper()}".encode()).hexdigest()[:24]


def instrument_kind(isin: str, default: str = "equity") -> str:
    """For an exchange-traded holding. ETFs have fund-style INF… ISINs but trade like shares,
    so they stay "equity" (priced from the bhavcopy); only government bonds and SGBs differ."""
    if isin.startswith("IN00"):
        return "bond"
    return default


@dataclass(frozen=True)
class BrokerKind:
    kind: str
    label: str
    unattended: bool  # can the nightly sync refresh it without you?
    cost_note: str
    # Words in a CDSL/NSDL CAS's depository-participant name that mean "this broker".
    institution_patterns: tuple[str, ...]
    secrets: tuple[str, ...]  # names of the secrets it needs, e.g. ("api_secret",)
    config_fields: tuple[str, ...]


KINDS: dict[str, BrokerKind] = {
    "kite": BrokerKind(
        kind="kite",
        label="Zerodha",
        unattended=False,
        cost_note="Free with Kite Connect Personal. Zerodha asks you to log in once a day.",
        institution_patterns=("ZERODHA",),
        secrets=("api_secret",),
        config_fields=("api_key", "include_mf"),
    ),
    "groww": BrokerKind(
        kind="groww",
        label="Groww",
        unattended=True,
        cost_note="Needs Groww's Trade API subscription (₹499/month + GST). Runs on its own.",
        institution_patterns=("GROWW", "NEXTBILLION"),
        secrets=("api_key", "totp_seed"),
        config_fields=(),
    ),
}
