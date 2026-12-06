"""The only door broker clients have to the internet: an allowlist of read-only URLs.

hisaab never places, changes or cancels orders. Keys that *could* trade are only ever sent to
the URLs below, so a bug can't turn into a trade.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from hisaab.invest.brokers.base import BrokerError, Http

log = logging.getLogger("hisaab.brokers")

ALLOWED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("POST", re.compile(r"^https://api\.kite\.trade/session/token$")),
    ("GET", re.compile(r"^https://api\.kite\.trade/user/profile$")),
    ("GET", re.compile(r"^https://api\.kite\.trade/portfolio/holdings$")),
    ("GET", re.compile(r"^https://api\.kite\.trade/mf/holdings$")),
    ("POST", re.compile(r"^https://api\.groww\.in/v1/token/api/access$")),
    ("GET", re.compile(r"^https://api\.groww\.in/v1/holdings/user$")),
)


def allowed(method: str, url: str) -> bool:
    return any(m == method and p.match(url) for m, p in ALLOWED)


class ReadOnlyHttp:
    """Wraps a requests-like session; refuses anything not on the allowlist."""

    def __init__(self, inner: Any, label: str) -> None:
        self.inner, self.label = inner, label

    def _check(self, method: str, url: str) -> None:
        if not allowed(method, url):
            raise BrokerError(f"hisaab refused to call {url.split('?')[0]}: it only reads.")

    def get(self, url: str, headers: dict[str, str] | None = None, timeout: float = 30) -> Any:
        self._check("GET", url)
        return self._send(lambda: self.inner.get(url, headers=headers, timeout=timeout))

    def post(
        self,
        url: str,
        data: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 30,
    ) -> Any:
        self._check("POST", url)
        return self._send(
            lambda: self.inner.post(url, data=data, json=json, headers=headers, timeout=timeout)
        )

    def _send(self, call: Any) -> Any:
        failure = None
        try:
            return call()
        except Exception as exc:  # noqa: BLE001 - network errors; keep the message generic
            failure = type(exc).__name__
        # Raised outside the except block so nothing from the request is chained onto it.
        log.warning("%s request failed: %s", self.label, failure)
        raise BrokerError(f"Couldn't reach {self.label} ({failure}).")


def http_session() -> Http:
    import requests

    session: Http = requests.Session()  # type: ignore[assignment]
    return session


def read_only(inner: Any | None, label: str) -> ReadOnlyHttp:
    return ReadOnlyHttp(inner if inner is not None else http_session(), label)
