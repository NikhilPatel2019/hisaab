"""Groww, through its Trade API (needs Groww's API subscription).

The API key doesn't expire. With the TOTP key Groww shows when you create it, hisaab makes the
day's access token itself, so the nightly run needs nobody. A token is reused until it expires,
which keeps us far below Groww's limit of 150 token requests a day.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from hisaab.invest.brokers.base import (
    BrokerError,
    BrokerHolding,
    Http,
    Session,
    instrument_kind,
    qty,
)
from hisaab.invest.brokers.kite import expiry_after
from hisaab.invest.brokers.totp import TotpError, totp
from hisaab.invest.num import dec
from hisaab.models import as_utc

API = "https://api.groww.in/v1"


def _check(r: Any, what: str) -> dict[str, Any]:
    if r.status_code == 401:
        raise BrokerError(
            f"Groww didn't accept the {what}. Check the API key and TOTP key.", needs="secret"
        )
    if r.status_code == 403:
        raise BrokerError(
            "Groww refused access. Check that your Trade API subscription is active.",
            needs="subscription",
        )
    if r.status_code == 429:
        raise BrokerError("Groww says too many requests. It'll try again next time.")
    if r.status_code >= 400:
        raise BrokerError(f"Groww answered with an error ({r.status_code}).")
    try:
        body = r.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise BrokerError("Groww sent something hisaab didn't understand.")
    return body


def _parse_expiry(value: Any, now: datetime) -> datetime:
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                from zoneinfo import ZoneInfo

                dt = dt.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
            return dt.astimezone(UTC)
        except ValueError:
            pass
    return expiry_after(now)  # Groww tokens also end at 6 AM


class GrowwClient:
    kind = "groww"
    reports_mf = False  # does holdings() cover funds held in the demat?
    label = "Groww"

    def __init__(
        self,
        http: Http,
        api_key: str,
        totp_seed: str,
        session: Session | None = None,
        now: datetime | None = None,
    ) -> None:
        self.http = http
        self._api_key, self._seed = api_key, totp_seed
        self.session = session
        self.new_session = False  # True once we've made a fresh token the caller should keep
        self._now = now
        self.warnings: list[str] = []

    def __repr__(self) -> str:
        return "GrowwClient(<hidden>)"

    def _clock(self) -> datetime:
        return self._now or datetime.now(UTC)

    def _token(self) -> str:
        now = self._clock()
        if self.session is not None:
            exp = as_utc(datetime.fromisoformat(self.session.expires_at))
            if exp is not None and exp - now > timedelta(minutes=5):
                return self.session.token
        try:
            code = totp(self._seed, now.timestamp())
        except TotpError as exc:
            raise BrokerError(str(exc), needs="secret") from None
        r = self.http.post(
            f"{API}/token/api/access",
            json={"key_type": "totp", "totp": code},
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        body = _check(r, "TOTP login")
        token = body.get("token")
        if not isinstance(token, str) or not token:
            raise BrokerError("Groww's login reply was missing the token.")
        self.session = Session(
            token=token, expires_at=_parse_expiry(body.get("expiry"), now).isoformat()
        )
        self.new_session = True
        return token

    def _get(self, url: str) -> Any:
        headers = {
            "Authorization": f"Bearer {self._token()}",
            "Accept": "application/json",
            "X-API-VERSION": "1.0",
        }
        r = self.http.get(url, headers=headers)
        if r.status_code == 401 and not self.new_session:
            # The saved token was revoked early: make a new one and try once more.
            self.session = None
            headers["Authorization"] = f"Bearer {self._token()}"
            r = self.http.get(url, headers=headers)
        body = _check(r, "access token")
        if body.get("status") not in (None, "SUCCESS"):
            raise BrokerError("Groww couldn't return your holdings right now.")
        return body.get("payload") or {}

    def client_id(self) -> str:
        # Groww's API has no profile call; one API key belongs to one Groww account.
        return "groww:" + self._api_key[-12:]

    def holdings(self, *, include_mf: bool = True) -> list[BrokerHolding]:
        out: list[BrokerHolding] = []
        for h in self._get(f"{API}/holdings/user").get("holdings") or []:
            isin = str(h.get("isin") or "").strip().upper()
            units = qty(h.get("quantity"))
            if len(isin) != 12 or units <= 0:
                continue
            symbol = str(h.get("trading_symbol") or "").strip() or None
            out.append(
                BrokerHolding(
                    isin=isin,
                    symbol=symbol,
                    name=symbol or isin,
                    kind=instrument_kind(isin),
                    units=units,
                    avg_price=dec(str(h.get("average_price"))) or None,
                )
            )
        return out
