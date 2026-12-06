from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from hisaab.invest import cas, importer
from hisaab.invest.brokers import kite as kite_mod
from hisaab.invest.brokers import service
from hisaab.invest.brokers.base import BrokerError
from hisaab.invest.brokers.groww import GrowwClient
from hisaab.invest.brokers.http import read_only
from hisaab.invest.brokers.kite import KiteClient
from hisaab.invest.valuation import positions, revalue
from hisaab.models import (
    Account,
    BalanceSnapshot,
    BrokerConnection,
    Holding,
    Instrument,
    Price,
    Secret,
    SyncRun,
)

from .broker_fakes import (
    FUND,
    GROWW_KEY,
    GROWW_TOKEN,
    INFY,
    KITE_TOKEN,
    SGB,
    TCS,
    TOTP_SEED,
    FakeBrokerHttp,
    groww_routes,
    kite_routes,
)
from .conftest import CSRF

KITE_SECRET = "kitesecretSECRET0004"


# --- clients ----------------------------------------------------------------------------------


def test_kite_exchange_uses_the_checksum_and_expires_at_six_am() -> None:
    http = FakeBrokerHttp(kite_routes())
    now = datetime(2026, 12, 5, 4, 0, tzinfo=UTC)  # 09:30 IST
    s, user = kite_mod.exchange(read_only(http, "Kite"), "apikey123", KITE_SECRET, "reqtok123", now)
    assert user == "AB1234" and s.token == KITE_TOKEN
    # 6 AM IST tomorrow = 00:30 UTC.
    assert s.expires_at == "2026-12-06T00:30:00+00:00"
    sent = http.calls[0]["data"]
    import hashlib

    assert (
        sent["checksum"] == hashlib.sha256(b"apikey123reqtok123" + KITE_SECRET.encode()).hexdigest()
    )
    assert KITE_SECRET not in repr(sent)  # the secret itself is never sent
    # Before 6 AM IST, the token dies the same morning.
    early = datetime(2026, 12, 4, 22, 0, tzinfo=UTC)  # 03:30 IST on the 5th
    assert kite_mod.expiry_after(early) == datetime(2026, 12, 5, 0, 30, tzinfo=UTC)


def test_kite_holdings_add_settling_shares_and_read_coin_funds() -> None:
    from hisaab.invest.brokers.base import Session

    http = FakeBrokerHttp(kite_routes())
    c = KiteClient(
        read_only(http, "Kite"), "apikey123", Session(KITE_TOKEN, "2099-01-01T00:00:00+00:00")
    )
    items = {h.isin: h for h in c.holdings()}
    assert set(items) == {INFY, SGB, FUND}  # the zero-quantity line is dropped
    assert items[INFY].units == Decimal(12)  # 10 settled + 2 on T+1
    assert items[INFY].last_price == Decimal("1500.0")  # the close, not a live price
    assert items[SGB].kind == "bond"
    assert items[FUND].kind == "mf" and items[FUND].price_date == date(2026, 12, 3)
    assert http.calls[0]["headers"]["Authorization"] == f"token apikey123:{KITE_TOKEN}"
    assert http.calls[0]["headers"]["X-Kite-Version"] == "3"
    assert repr(c) == "KiteClient(<hidden>)"


def test_kite_expired_token_means_log_in_again() -> None:
    from hisaab.invest.brokers.base import Session

    http = FakeBrokerHttp(kite_routes())
    http.routes[("GET", "https://api.kite.trade/portfolio/holdings")] = (
        403,
        {"status": "error", "error_type": "TokenException", "message": f"bad {KITE_TOKEN}"},
    )
    c = KiteClient(read_only(http, "Kite"), "apikey123", Session(KITE_TOKEN, "2099-01-01"))
    with pytest.raises(BrokerError) as e:
        c.holdings()
    assert e.value.needs == "login"
    assert KITE_TOKEN not in str(e.value)


def test_groww_makes_a_token_with_totp_and_reuses_it() -> None:
    http = FakeBrokerHttp(groww_routes())
    now = datetime(2026, 12, 5, 21, 0, tzinfo=UTC)
    c = GrowwClient(read_only(http, "Groww"), GROWW_KEY, TOTP_SEED, None, now=now)
    items = c.holdings()
    assert [(h.isin, h.units) for h in items] == [(TCS, Decimal(3))]
    post = http.calls[0]
    assert post["json"]["key_type"] == "totp" and len(post["json"]["totp"]) == 6
    assert post["headers"]["Authorization"] == f"Bearer {GROWW_KEY}"
    assert http.calls[1]["headers"]["Authorization"] == f"Bearer {GROWW_TOKEN}"
    assert http.calls[1]["headers"]["X-API-VERSION"] == "1.0"
    assert c.new_session and c.session is not None
    # Next time, with the saved token: no new token request.
    http.calls.clear()
    c2 = GrowwClient(read_only(http, "Groww"), GROWW_KEY, TOTP_SEED, c.session, now=now)
    c2.holdings()
    assert http.urls("POST") == []


@pytest.mark.parametrize(("status", "needs"), [(401, "secret"), (403, "subscription")])
def test_groww_rejections_say_what_to_fix(status: int, needs: str) -> None:
    http = FakeBrokerHttp(groww_routes(token_status=status))
    c = GrowwClient(read_only(http, "Groww"), GROWW_KEY, TOTP_SEED)
    with pytest.raises(BrokerError) as e:
        c.holdings()
    assert e.value.needs == needs
    assert GROWW_KEY not in str(e.value) and TOTP_SEED not in str(e.value)


def test_only_read_only_urls_can_be_called() -> None:
    http = FakeBrokerHttp({})
    ro = read_only(http, "Kite")
    for method, url in (
        ("POST", "https://api.kite.trade/orders/regular"),
        ("GET", "https://api.kite.trade/orders"),
        ("POST", "https://api.groww.in/v1/order/create"),
        ("GET", "https://evil.example/portfolio/holdings"),
    ):
        with pytest.raises(BrokerError):
            ro.post(url) if method == "POST" else ro.get(url)
    assert http.calls == []


def test_network_errors_never_echo_the_request() -> None:
    class Boom:
        def get(self, url: str, **_k: Any) -> Any:
            raise ConnectionError(f"failed with {KITE_TOKEN}")

    with pytest.raises(BrokerError) as e:
        read_only(Boom(), "Kite").get("https://api.kite.trade/portfolio/holdings")
    assert KITE_TOKEN not in str(e.value)
    assert e.value.__cause__ is None and e.value.__context__ is None


# --- through the app --------------------------------------------------------------------------


def add_kite(c: TestClient, http: FakeBrokerHttp, **config: Any) -> dict[str, Any]:
    c.app.state.broker_http = http  # type: ignore[attr-defined]
    r = c.post(
        "/api/brokers",
        json={
            "kind": "kite",
            "name": "Zerodha",
            "config": {"api_key": "apikey123", **config},
            "secrets": {"api_secret": KITE_SECRET},
        },
        headers=CSRF,
    )
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    assert body["needs"] == "login" and body["has"]["api_secret"]
    assert body["redirect_url"].endswith("/api/brokers/kite/callback")
    return body


def kite_login(c: TestClient, broker_id: int, *, state: str | None = None) -> Any:
    r = c.post(f"/api/brokers/{broker_id}/kite/login", headers=CSRF)
    assert r.status_code == 200, r.text
    url = r.json()["login_url"]
    q = parse_qs(urlparse(url).query)
    assert q["api_key"] == ["apikey123"]
    sent_state = parse_qs(q["redirect_params"][0])["state"][0]
    r = c.get(
        "/api/brokers/kite/callback",
        params={
            "action": "login",
            "status": "success",
            "request_token": "reqtok123",
            "state": state if state is not None else sent_state,
        },
        follow_redirects=False,
    )
    c.app.state.runner.wait_idle()  # type: ignore[attr-defined]
    return r


def zerodha_cas_account(session: Any, on: date, units: str = "8") -> Account:
    """What a CDSL CAS makes for a Zerodha demat (fictional numbers)."""
    result = cas.CasResult(
        file_type="CDSL",
        cas_type=None,
        period_start=on.replace(day=1),
        period_end=on,
        accounts=[
            cas.CasAccount(
                key="demat:zerodha-demo",
                kind="demat",
                name="Demat · ZERODHA BROKING LIMITED",
                institution="ZERODHA BROKING LIMITED",
                mask="5678",
                value=Decimal("11200"),
                holdings=[
                    cas.CasHolding(
                        isin=INFY,
                        name="INFOSYS LIMITED",
                        kind="equity",
                        asset_class="equity",
                        units=Decimal(units),
                        price=Decimal("1400"),
                        value=Decimal(units) * 1400,
                    )
                ],
            )
        ],
        warnings=[],
    )
    importer.apply(session, result, None)
    session.commit()
    acc = session.scalar(select(Account).where(Account.external_key == "demat:zerodha-demo"))
    assert acc is not None
    return acc


def test_kite_login_links_to_the_cas_demat_and_never_double_counts(
    logged_in: TestClient,
) -> None:
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as s:
        cas_acc = zerodha_cas_account(s, date(2026, 11, 30))
        cas_id = cas_acc.id
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http)

    r = kite_login(c, b["id"])
    assert r.status_code == 303 and r.headers["location"] == "/settings?kite=ok#brokers"

    with factory() as s:
        conn = s.get(BrokerConnection, b["id"])
        assert conn.account_id == cas_id and conn.needs is None
        assert conn.identity and "AB1234" not in conn.identity
        accounts = s.scalars(select(Account).where(Account.tracking == "holdings")).all()
        assert [a.id for a in accounts] == [cas_id]  # no second demat account
        today = max(s.scalars(select(Holding.as_of).where(Holding.account_id == cas_id)))
        rows = s.scalars(
            select(Holding).where(Holding.account_id == cas_id, Holding.as_of == today)
        ).all()
        assert {r.source for r in rows} == {"broker"}
        assert len(rows) == 3  # INFY, SGB, the Coin fund
        infy = next(r for r in rows if r.units_e6 == 12_000_000)
        inst = s.get(Instrument, infy.instrument_id)
        assert inst.name == "INFOSYS LIMITED"  # the CAS's name survives the ticker
        assert inst.symbol == "INFY"
        # Valued at the broker's close until the bhavcopy arrives.
        ps = {p.instrument.isin: p for p in positions(s, today)}
        assert ps[INFY].value_paise == 12 * 1500 * 100 and ps[INFY].price_source == "broker"
        # A newer market price takes over without touching the units.
        s.add(Price(instrument_id=inst.id, price_date=today, price_e6=1_600_000_000, source="nse"))
        s.commit()
        ps = {p.instrument.isin: p for p in positions(s, today)}
        assert ps[INFY].value_paise == 12 * 1600 * 100 and ps[INFY].price_source == "nse"
        # Net worth counts the demat once.
        revalue(s, today)
        snaps = s.scalars(select(BalanceSnapshot).where(BalanceSnapshot.as_of == today)).all()
        assert len(snaps) == 1

    # The token is stored encrypted, and the API only says it exists.
    listed = c.get("/api/brokers").json()[0]
    assert listed["has"]["access_token"] and listed["session_valid_until"]
    assert KITE_TOKEN not in c.get("/api/brokers").text
    with factory() as s:
        assert all(KITE_TOKEN not in x.ciphertext for x in s.scalars(select(Secret)))
    run = c.get("/api/sync").json()["last_run"]
    assert run["trigger"] == "login"
    assert [x["step"] for x in run["steps"]] == ["brokers", "prices", "revalue"]
    assert run["steps"][0]["status"] == "ok"


def test_kite_callback_refuses_bad_reused_or_logged_out_state(logged_in: TestClient) -> None:
    c = logged_in
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http)
    r = kite_login(c, b["id"], state="forged")
    assert "reason=state" in r.headers["location"]
    # The real state was used up by that attempt: replaying it fails too.
    r = c.get(
        "/api/brokers/kite/callback",
        params={"status": "success", "request_token": "reqtok123", "state": "anything"},
        follow_redirects=False,
    )
    assert "reason=state" in r.headers["location"]
    assert http.urls("POST") == []  # never asked Kite for a token
    # Denied at Zerodha's end.
    r = c.post(f"/api/brokers/{b['id']}/kite/login", headers=CSRF)
    q = parse_qs(urlparse(r.json()["login_url"]).query)
    st = parse_qs(q["redirect_params"][0])["state"][0]
    r = c.get(
        "/api/brokers/kite/callback",
        params={"status": "cancelled", "state": st},
        follow_redirects=False,
    )
    assert "reason=denied" in r.headers["location"]
    # Logged out: nothing happens.
    c.post("/api/auth/logout", headers=CSRF)
    r = c.get(
        "/api/brokers/kite/callback",
        params={"status": "success", "request_token": "reqtok123", "state": st},
        follow_redirects=False,
    )
    assert "reason=logged_out" in r.headers["location"]
    assert http.urls("POST") == []


def test_kite_without_a_login_waits_for_you_at_night(logged_in: TestClient) -> None:
    c = logged_in
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http)
    r = c.post("/api/sync/run?wait=true", headers=CSRF)
    assert r.status_code == 202
    status = c.get("/api/sync").json()
    brokers_step = next(s for s in status["last_run"]["steps"] if s["step"] == "brokers")
    assert brokers_step["status"] == "needs_you"
    assert status["needs_you"][0]["kind"] == "login"
    assert status["needs_you"][0]["broker_id"] == b["id"]
    assert http.calls == []  # never called Kite with no token


def test_two_matching_demats_ask_you_to_choose_and_relink_moves_history(
    logged_in: TestClient,
) -> None:
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as s:
        a1 = zerodha_cas_account(s, date(2026, 11, 30))
        a2 = Account(
            name="Demat · ZERODHA (spouse)",
            kind="investment",
            tracking="holdings",
            institution="ZERODHA BROKING LIMITED",
            external_key="demat:other",
        )
        s.add(a2)
        s.commit()
        a1_id = a1.id
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http)
    kite_login(c, b["id"])
    got = c.get("/api/brokers").json()[0]
    assert got["needs"] == "link"
    assert got["account_name"] == "Demat · Zerodha"
    made = got["account_id"]
    assert c.get("/api/sync").json()["needs_you"][0]["kind"] == "link"

    r = c.patch(f"/api/brokers/{b['id']}", json={"account_id": a1_id}, headers=CSRF)
    assert r.status_code == 200, r.text
    assert r.json()["needs"] is None and r.json()["account_id"] == a1_id
    with factory() as s:
        assert s.get(Account, made) is None  # the broker-made account is gone…
        dates = set(s.scalars(select(Holding.as_of).where(Holding.account_id == a1_id)))
        assert len(dates) == 2  # …its day moved across, next to the CAS's


def test_a_later_cas_adopts_the_broker_account(logged_in: TestClient) -> None:
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http)
    kite_login(c, b["id"])
    made = c.get("/api/brokers").json()[0]["account_id"]
    with factory() as s:
        acc = zerodha_cas_account(s, date(2026, 11, 30))
        assert acc.id == made  # the CAS found the broker's account, not a new one
        assert acc.external_key == "demat:zerodha-demo"
        assert acc.name == "Demat · ZERODHA BROKING LIMITED"
        n = s.scalar(select(func.count(Account.id)).where(Account.tracking == "holdings"))
        assert n == 1
        # The older CAS only fills in history; the broker's day is still what you hold.
        today = max(s.scalars(select(Holding.as_of).where(Holding.account_id == made)))
        assert today > date(2026, 11, 30)


def _folio_fund(session: Any, units: str = "100") -> None:
    """A CAMS/KFintech CAS showing the same fund held in a folio (not in the demat)."""
    res = cas.CasResult(
        file_type="CAMS",
        cas_type="DETAILED",
        period_start=None,
        period_end=date(2026, 11, 30),
        accounts=[
            cas.CasAccount(
                key="mf:demo",
                kind="mf",
                name="Mutual funds",
                institution="CAMS / KFintech",
                mask=None,
                value=Decimal(units) * 50,
                holdings=[
                    cas.CasHolding(
                        isin=FUND,
                        name="DEMO FLEXI CAP FUND",
                        kind="mf",
                        asset_class="equity",
                        units=Decimal(units),
                        price=Decimal(50),
                        value=Decimal(units) * 50,
                        folio="999:abcdef",
                    )
                ],
            )
        ],
        warnings=[],
    )
    importer.apply(session, res, None)
    session.commit()


def test_coin_funds_are_demat_units_even_when_a_folio_holds_the_same_fund(
    logged_in: TestClient,
) -> None:
    """Coin keeps funds in the demat; CAMS/KFintech only show folio units. Same ISIN, two
    lots: both count."""
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as s:
        _folio_fund(s)
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http)
    kite_login(c, b["id"])
    got = c.get("/api/brokers").json()[0]
    assert got["last_summary"] == "3 holdings"
    with factory() as s:
        fund = s.scalar(select(Instrument).where(Instrument.isin == FUND))
        rows = s.scalars(select(Holding).where(Holding.instrument_id == fund.id)).all()
        assert {(r.source, r.units_e6) for r in rows} == {
            ("cas", 100_000_000),
            ("broker", 100_123_000),
        }


def zerodha_cas_with_coin(session: Any, on: date) -> Account:
    acc = zerodha_cas_account(session, on)
    result = cas.CasResult(
        file_type="CDSL",
        cas_type=None,
        period_start=on.replace(day=1),
        period_end=on,
        accounts=[
            cas.CasAccount(
                key="demat:zerodha-demo",
                kind="demat",
                name=acc.name,
                institution=acc.institution,
                mask="5678",
                value=Decimal("16200"),
                holdings=[
                    cas.CasHolding(
                        isin=INFY,
                        name="INFOSYS LIMITED",
                        kind="equity",
                        asset_class="equity",
                        units=Decimal(8),
                        price=Decimal(1400),
                        value=Decimal(11200),
                    ),
                    cas.CasHolding(
                        isin=FUND,
                        name="DEMO FLEXI CAP FUND",
                        kind="mf",
                        asset_class="equity",
                        units=Decimal(100),
                        price=Decimal(50),
                        value=Decimal(5000),
                    ),
                ],
            )
        ],
        warnings=[],
    )
    importer.apply(session, result, None)
    session.commit()
    return acc


def test_funds_the_broker_does_not_report_are_carried_forward(logged_in: TestClient) -> None:
    """With Coin funds turned off, the demat's funds from the CAS stay instead of vanishing."""
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    with factory() as s:
        acc_id = zerodha_cas_with_coin(s, date(2026, 11, 30)).id
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http, include_mf=False)
    kite_login(c, b["id"])
    assert "https://api.kite.trade/mf/holdings" not in http.urls()
    got = c.get("/api/brokers").json()[0]
    assert got["last_summary"] == "2 holdings · 1 funds kept from the last statement"
    with factory() as s:
        today = max(s.scalars(select(Holding.as_of).where(Holding.account_id == acc_id)))
        rows = s.scalars(
            select(Holding).where(Holding.account_id == acc_id, Holding.as_of == today)
        ).all()
        fund = s.scalar(select(Instrument).where(Instrument.isin == FUND))
        kept = next(r for r in rows if r.instrument_id == fund.id)
        assert kept.units_e6 == 100_000_000 and kept.source == "broker"


def test_etfs_from_the_exchange_are_priced_like_shares() -> None:
    from hisaab.invest.brokers.base import Session as BS

    http = FakeBrokerHttp(kite_routes())
    http.routes[("GET", "https://api.kite.trade/portfolio/holdings")] = (
        200,
        {
            "status": "success",
            "data": [
                {
                    "tradingsymbol": "DEMOBEES",
                    "isin": "INF000X01011",
                    "quantity": 4,
                    "close_price": 250,
                }
            ],
        },
    )
    c = KiteClient(read_only(http, "Kite"), "apikey123", BS(KITE_TOKEN, "2099-01-01"))
    assert [h.kind for h in c.holdings(include_mf=False)] == ["equity"]


def test_groww_runs_unattended_and_keeps_its_token(logged_in: TestClient) -> None:
    c = logged_in
    http = FakeBrokerHttp(groww_routes())
    c.app.state.broker_http = http  # type: ignore[attr-defined]
    r = c.post(
        "/api/brokers",
        json={
            "kind": "groww",
            "name": "Groww",
            "secrets": {"api_key": GROWW_KEY, "totp_seed": "jbsw y3dp ehpk 3pxp"},
        },
        headers=CSRF,
    )
    assert r.status_code == 201, r.text
    assert r.json()["needs"] is None
    for _ in range(2):
        assert c.post("/api/sync/run?wait=true", headers=CSRF).status_code == 202
    assert http.urls("POST") == ["https://api.groww.in/v1/token/api/access"]  # once, then reused
    got = c.get("/api/brokers").json()[0]
    assert got["last_error"] is None and got["last_summary"] == "1 holdings"
    assert got["account_name"] == "Demat · Groww"
    assert GROWW_KEY not in c.get("/api/brokers").text


def test_secrets_never_leak_into_errors_runs_api_or_logs(
    logged_in: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    c = logged_in
    caplog.set_level(logging.DEBUG)
    http = FakeBrokerHttp(groww_routes(token_status=401))
    c.app.state.broker_http = http  # type: ignore[attr-defined]
    c.post(
        "/api/brokers",
        json={
            "kind": "groww",
            "name": "Groww",
            "secrets": {"api_key": GROWW_KEY, "totp_seed": TOTP_SEED},
        },
        headers=CSRF,
    )
    c.post("/api/sync/run?wait=true", headers=CSRF)
    http.routes.update(groww_routes(holdings_status=500))
    c.post("/api/sync/run?wait=true", headers=CSRF)
    seen = [
        c.get("/api/brokers").text,
        c.get("/api/sync").text,
        c.get("/api/sync/runs").text,
        c.get("/api/secrets").text,
        caplog.text,
    ]
    with c.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        seen += [r.steps for r in s.scalars(select(SyncRun))]
        seen += [str(x.last_error) for x in s.scalars(select(BrokerConnection))]
    for text in seen:
        for secret in (GROWW_KEY, TOTP_SEED, GROWW_TOKEN):
            assert secret not in text
    assert c.get("/api/brokers").json()[0]["needs"] == "secret"


def test_new_keys_clear_what_was_needed_and_bad_input_is_refused(logged_in: TestClient) -> None:
    c = logged_in
    r = c.post(
        "/api/brokers",
        json={"kind": "groww", "name": "Groww", "secrets": {"api_key": GROWW_KEY}},
        headers=CSRF,
    )
    b = r.json()
    assert b["needs"] == "secret"
    r = c.patch(
        f"/api/brokers/{b['id']}", json={"secrets": {"totp_seed": "not valid 0189!"}}, headers=CSRF
    )
    assert r.status_code == 422
    r = c.patch(f"/api/brokers/{b['id']}", json={"secrets": {"totp_seed": TOTP_SEED}}, headers=CSRF)
    assert r.json()["needs"] is None and r.json()["has"]["totp_seed"]
    r = c.post(
        "/api/brokers",
        json={"kind": "kite", "name": "Z", "config": {"api_key": "bad key!"}},
        headers=CSRF,
    )
    assert r.status_code == 422
    r = c.post(
        "/api/brokers",
        json={"kind": "groww", "name": "G", "secrets": {"order_pin": "1234"}},
        headers=CSRF,
    )
    assert r.status_code == 422
    assert c.delete(f"/api/brokers/{b['id']}", headers=CSRF).status_code == 204
    with c.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        assert not [x for x in s.scalars(select(Secret.name)) if x.startswith("broker.")]


def test_access_log_hides_the_kite_request_token() -> None:
    from hisaab.main import RedactQuery

    rec = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4", "GET", "/api/brokers/kite/callback?request_token=abc&state=xyz", "1.1", 303),
        None,
    )
    RedactQuery().filter(rec)
    assert "abc" not in rec.getMessage() and "xyz" not in rec.getMessage()


def test_sync_connection_records_needs_and_clears_them(logged_in: TestClient) -> None:
    c = logged_in
    factory = c.app.state.sessionmaker  # type: ignore[attr-defined]
    box = c.app.state.secret_box  # type: ignore[attr-defined]
    http = FakeBrokerHttp(kite_routes())
    b = add_kite(c, http)
    with factory() as s:
        conn = s.get(BrokerConnection, b["id"])
        from hisaab.invest.brokers.base import Session as BS

        service.save_session(
            s, box, conn, BS(KITE_TOKEN, (datetime.now(UTC) + timedelta(hours=3)).isoformat())
        )
        res = service.sync_connection(s, box, conn, date(2026, 12, 5), http)
        assert res.holdings == 3 and conn.needs is None
        http.routes[("GET", "https://api.kite.trade/portfolio/holdings")] = (403, {})
        with pytest.raises(BrokerError):
            service.sync_connection(s, box, conn, date(2026, 12, 5), http)
        conn = s.get(BrokerConnection, b["id"])
        assert conn.needs == "login" and conn.session_expires_at is None
