"""Zerodha, through Kite Connect Personal (free; no market data, which hisaab doesn't need).

Zerodha asks you to log in through their page once a day. The token you get is valid until
6 AM the next morning, and Zerodha's terms don't allow automating that login. So: you tap
"Log in to Kite", hisaab syncs right away, and the nightly run uses the token if it's still valid.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from hisaab.invest.brokers.base import (
    BrokerError,
    BrokerHolding,
    Http,
    Session,
    instrument_kind,
    qty,
)
from hisaab.invest.num import dec

API = "https://api.kite.trade"
LOGIN = "https://kite.zerodha.com/connect/login"
IST = ZoneInfo("Asia/Kolkata")


def login_url(api_key: str, state: str) -> str:
    # Kite sends redirect_params back to the redirect URL untouched.
    return f"{LOGIN}?" + urlencode(
        {"v": "3", "api_key": api_key, "redirect_params": f"state={quote(state)}"}
    )


def expiry_after(now: datetime) -> datetime:
    """Kite tokens stop working at 6 AM IST: today's if it's still to come, else tomorrow's."""
    local = now.astimezone(IST)
    six = datetime.combine(local.date(), time(6, 0), IST)
    if local >= six:
        six += timedelta(days=1)
    return six.astimezone(UTC)


def _check(r: Any) -> dict[str, Any]:
    if r.status_code == 403:
        raise BrokerError("Your Kite login has expired. Log in to Kite again.", needs="login")
    if r.status_code in (400, 401):
        raise BrokerError(
            "Kite didn't accept the API key or secret. Check them in Settings.", needs="secret"
        )
    if r.status_code == 429:
        raise BrokerError("Kite says too many requests. It'll try again next time.")
    if r.status_code >= 400:
        raise BrokerError(f"Kite answered with an error ({r.status_code}).")
    try:
        body = r.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("status") != "success":
        raise BrokerError("Kite sent something hisaab didn't understand.")
    return body


def exchange(
    http: Http, api_key: str, api_secret: str, request_token: str, now: datetime | None = None
) -> tuple[Session, str]:
    """Trade the request_token from the login redirect for an access token. Returns
    (session, Kite user id)."""
    checksum = hashlib.sha256((api_key + request_token + api_secret).encode()).hexdigest()
    r = http.post(
        f"{API}/session/token",
        data={"api_key": api_key, "request_token": request_token, "checksum": checksum},
        headers={"X-Kite-Version": "3"},
    )
    if r.status_code == 403:
        # A stale or reused request_token, or a wrong secret: both mean "log in again".
        raise BrokerError(
            "Kite didn't accept that login. Check the API secret, then log in again.",
            needs="login",
        )
    data = _check(r).get("data") or {}
    token, user = data.get("access_token"), data.get("user_id")
    if not isinstance(token, str) or not token or not isinstance(user, str):
        raise BrokerError("Kite's login reply was missing the token.")
    expires = expiry_after(now or datetime.now(UTC))
    return Session(token=token, expires_at=expires.isoformat()), user


def _day(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


class KiteClient:
    kind = "kite"
    reports_mf = True  # does holdings() cover funds held in the demat?
    label = "Kite"

    def __init__(self, http: Http, api_key: str, session: Session) -> None:
        self.http = http
        self._headers = {
            "X-Kite-Version": "3",
            "Authorization": f"token {api_key}:{session.token}",
        }
        self.warnings: list[str] = []

    def __repr__(self) -> str:
        return "KiteClient(<hidden>)"

    def _get(self, path: str) -> Any:
        return _check(self.http.get(f"{API}{path}", headers=self._headers)).get("data")

    def client_id(self) -> str:
        data = self._get("/user/profile") or {}
        user = data.get("user_id") if isinstance(data, dict) else None
        if not isinstance(user, str) or not user:
            raise BrokerError("Kite's profile reply was missing your client id.")
        return user

    def holdings(self, *, include_mf: bool = True) -> list[BrokerHolding]:
        out: list[BrokerHolding] = []
        margin = 0
        for h in self._get("/portfolio/holdings") or []:
            isin = str(h.get("isin") or "").strip().upper()
            if len(isin) != 12:
                continue
            mtf = h.get("mtf") if isinstance(h.get("mtf"), dict) else {}
            mtf_units = qty(mtf.get("quantity"))
            if mtf_units:
                margin += 1
            # quantity is what's settled (T+2); t1 is still settling; MTF is bought on margin.
            units = qty(h.get("quantity")) + qty(h.get("t1_quantity")) + mtf_units
            if units <= 0:
                continue
            symbol = str(h.get("tradingsymbol") or "").strip() or None
            out.append(
                BrokerHolding(
                    isin=isin,
                    symbol=symbol,
                    name=symbol or isin,
                    kind=instrument_kind(isin),
                    units=units,
                    avg_price=dec(str(h.get("average_price"))) or None,
                    # The last close, not a live price: Personal has no market data, and a
                    # nightly value should be a closing one anyway.
                    last_price=dec(str(h.get("close_price")))
                    or dec(str(h.get("last_price")))
                    or None,
                )
            )
        if margin:
            self.warnings.append(
                f"{margin} holding(s) bought on margin (MTF): the loan isn't tracked yet."
            )
        if include_mf:
            for f in self._get("/mf/holdings") or []:
                isin = str(f.get("tradingsymbol") or "").strip().upper()
                units = qty(f.get("quantity"))
                if len(isin) != 12 or units <= 0:
                    continue
                out.append(
                    BrokerHolding(
                        isin=isin,
                        symbol=None,
                        name=str(f.get("fund") or isin).strip()[:200],
                        kind="mf",
                        units=units,
                        avg_price=dec(str(f.get("average_price"))) or None,
                        last_price=dec(str(f.get("last_price"))) or None,
                        price_date=_day(f.get("last_price_date")),
                    )
                )
        return out
