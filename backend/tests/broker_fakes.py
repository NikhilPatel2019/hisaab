"""Fake Kite and Groww servers. Every client id, ISIN and token here is made up."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

KITE_TOKEN = "kite-access-SECRET-0001"
GROWW_TOKEN = "groww-access-SECRET-0002"
GROWW_KEY = "groww-api-key-SECRET-0003-abcdefghijkl"
TOTP_SEED = "JBSWY3DPEHPK3PXP"

INFY = "INE009A01021"
TCS = "INE467B01029"
SGB = "IN0020200195"
FUND = "INF179K01BB8"


class Resp:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body) if not isinstance(body, str) else body
        self.content = self.text.encode()

    def json(self) -> Any:
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


Route = tuple[int, Any] | Callable[[dict[str, Any]], tuple[int, Any]]


class FakeBrokerHttp:
    def __init__(self, routes: dict[tuple[str, str], Route]) -> None:
        self.routes = routes
        self.calls: list[dict[str, Any]] = []

    def _answer(self, call: dict[str, Any]) -> Resp:
        self.calls.append(call)
        route = self.routes.get((call["method"], call["url"]))
        if route is None:
            return Resp(404, {"status": "error"})
        status, body = route(call) if callable(route) else route
        return Resp(status, body)

    def get(self, url: str, headers: dict[str, str] | None = None, timeout: float = 0) -> Resp:
        return self._answer({"method": "GET", "url": url, "headers": headers or {}})

    def post(
        self,
        url: str,
        data: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 0,
    ) -> Resp:
        return self._answer(
            {"method": "POST", "url": url, "data": data, "json": json, "headers": headers or {}}
        )

    def urls(self, method: str | None = None) -> list[str]:
        return [c["url"] for c in self.calls if method is None or c["method"] == method]


def kite_routes() -> dict[tuple[str, str], Route]:
    routes: dict[tuple[str, str], Route] = {
        ("POST", "https://api.kite.trade/session/token"): (
            200,
            {"status": "success", "data": {"user_id": "AB1234", "access_token": KITE_TOKEN}},
        ),
        ("GET", "https://api.kite.trade/user/profile"): (
            200,
            {"status": "success", "data": {"user_id": "AB1234"}},
        ),
        ("GET", "https://api.kite.trade/portfolio/holdings"): (
            200,
            {
                "status": "success",
                "data": [
                    {
                        "tradingsymbol": "INFY",
                        "exchange": "NSE",
                        "isin": INFY,
                        "quantity": 10,
                        "t1_quantity": 2,
                        "average_price": 1400.5,
                        "last_price": 1510.0,
                        "close_price": 1500.0,
                        "mtf": {"quantity": 0},
                    },
                    {
                        "tradingsymbol": "SGBAUG28",
                        "exchange": "NSE",
                        "isin": SGB,
                        "quantity": 5,
                        "t1_quantity": 0,
                        "average_price": 5000,
                        "last_price": 6100,
                        "close_price": 6000,
                    },
                    {"tradingsymbol": "GONE", "isin": TCS, "quantity": 0, "t1_quantity": 0},
                ],
            },
        ),
        ("GET", "https://api.kite.trade/mf/holdings"): (
            200,
            {
                "status": "success",
                "data": [
                    {
                        "tradingsymbol": FUND,
                        "fund": "DEMO FLEXI CAP FUND - DIRECT GROWTH",
                        "folio": "999",
                        "quantity": 100.123,
                        "average_price": 50.0,
                        "last_price": 61.25,
                        "last_price_date": "2026-12-03",
                    }
                ],
            },
        ),
    }
    return routes


def groww_routes(
    token_status: int = 200, holdings_status: int = 200
) -> dict[tuple[str, str], Route]:
    return {
        ("POST", "https://api.groww.in/v1/token/api/access"): (
            token_status,
            {"token": GROWW_TOKEN, "expiry": "2099-01-01T06:00:00+05:30", "isActive": True}
            if token_status == 200
            else {"error": f"bad key {GROWW_KEY} {TOTP_SEED}"},
        ),
        ("GET", "https://api.groww.in/v1/holdings/user"): (
            holdings_status,
            {
                "status": "SUCCESS",
                "payload": {
                    "holdings": [
                        {
                            "isin": TCS,
                            "trading_symbol": "TCS",
                            "quantity": 3,
                            "average_price": 3500,
                        },
                    ]
                },
            }
            if holdings_status == 200
            else {"error": f"token {GROWW_TOKEN} rejected"},
        ),
    }
