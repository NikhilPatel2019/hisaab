"""M7: spending, recurring payments and card dues. Every payee, amount and date here is made up,
shaped like real ones."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.ledger import recurring as rec
from hisaab.ledger.balances import cashflow
from hisaab.ledger.dates import add_months
from hisaab.ledger.spending import spending
from hisaab.models import (
    Account,
    Category,
    Document,
    RecurringSeries,
    Rule,
    StatementImport,
    Transaction,
)
from hisaab.sync import orchestrator

from .conftest import CSRF

TODAY = date(2026, 12, 16)


@pytest.fixture
def db(client: TestClient) -> Iterator[Session]:
    with client.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        yield s


class Book:
    """A tiny ledger to write made-up rows into."""

    def __init__(self, s: Session) -> None:
        self.s = s
        self.cats = {c.name: c.id for c in s.scalars(select(Category))}
        self.bank = self.account("Savings", "bank")

    def account(self, name: str, kind: str) -> int:
        a = Account(name=name, kind=kind)
        self.s.add(a)
        self.s.flush()
        return a.id

    def add(
        self,
        on: date,
        rupees: float,
        payee: str,
        category: str | None = None,
        *,
        account: int | None = None,
        source: str | None = "rule",
    ) -> Transaction:
        key = "".join(ch for ch in payee.lower() if ch.isalpha())[:12]
        t = Transaction(
            account_id=account or self.bank,
            posted_on=on,
            amount_paise=round(rupees * 100),
            description=f"UPI/{payee}/600000000000/x",
            payee=payee,
            payee_key=key,
            category_id=self.cats[category] if category else None,
            category_source=source if category else None,
        )
        self.s.add(t)
        self.s.flush()
        return t

    def monthly(
        self, start: date, n: int, rupees: float, payee: str, category: str | None, day: int = 1
    ) -> list[Transaction]:
        out = []
        for i in range(n):
            m = add_months(start, i)
            out.append(self.add(m.replace(day=min(day, 28)), rupees, payee, category))
        return out

    def found(self) -> list[RecurringSeries]:
        return list(
            self.s.scalars(
                select(RecurringSeries)
                .where(RecurringSeries.status == "suggested")
                .order_by(RecurringSeries.amount_paise)
            )
        )


@pytest.fixture
def book(db: Session) -> Book:
    return Book(db)


# --- spending ------------------------------------------------------------------------------------


def test_refund_nets_its_category_and_never_makes_a_month_negative(book: Book) -> None:
    b = book
    b.add(date(2026, 8, 3), -1_000, "Shopkart Retail", "Shopping")
    b.add(date(2026, 8, 20), 3_000, "Shopkart Retail", "Shopping")  # refund of a July order
    b.add(date(2026, 8, 5), -450, "Quickbite Foods", "Food delivery")
    b.add(date(2026, 8, 9), -120.5, "Corner Chai", None)  # not sorted yet: still spending
    b.add(date(2026, 8, 11), 700, "Someone Unknown", None)  # money in, not sorted: not spending
    sp = spending(b.s, date(2026, 8, 1), date(2026, 8, 31))
    by = {n.label: n for g in sp.nodes for n in g.children}
    assert by["Shopping"].spent_paise == 0 and by["Shopping"].back_paise == 300_000
    assert by["Food delivery"].spent_paise == 45_000
    assert by["Not sorted yet"].spent_paise == 12_050
    assert sp.total_paise == 45_000 + 12_050
    flows = {m.month: m for m in cashflow(b.s, date(2026, 8, 1), date(2026, 8, 31))}
    assert flows["2026-08"].spent_paise == 57_050  # not negative, not -2,000 off


def test_transfers_card_bills_and_investments_never_count(book: Book) -> None:
    b = book
    card = b.account("Rewards card", "credit_card")
    b.add(date(2026, 11, 2), -2_000, "Quickbite Foods", "Food delivery", account=card)
    b.add(date(2026, 11, 20), -2_000, "Card Payment", "Card bill payment")
    b.add(date(2026, 11, 20), 2_000, "Card Payment", "Card bill payment", account=card)
    b.add(date(2026, 11, 7), -30_000, "My Other Bank", "Own transfer")
    b.add(date(2026, 11, 1), -5_000, "Acme Funds", "SIP & mutual funds")
    sp = spending(b.s, date(2026, 11, 1), date(2026, 11, 30))
    assert sp.total_paise == 200_000  # the swipe, once
    assert sp.invested_paise == 500_000
    assert {g.label for g in sp.nodes} == {"Food"}
    with_inv = spending(b.s, date(2026, 11, 1), date(2026, 11, 30), include_investments=True)
    assert with_inv.total_paise == 700_000
    assert "Investments" in {g.label for g in with_inv.nodes}


def test_vs_usual_is_the_median_of_the_six_months_before(book: Book) -> None:
    b = book
    for i, rupees in enumerate([100, 200, 300, 400, 500, 10_000]):  # one trip month
        b.add(date(2026, 5 + i, 10), -rupees, "Greencart", "Groceries")
    b.add(date(2026, 11, 10), -250, "Greencart", "Groceries")
    sp = spending(b.s, date(2026, 11, 1), date(2026, 11, 30))
    food = next(g for g in sp.nodes if g.label == "Food")
    assert food.usual_paise == 35_000  # median of 100…500 and 10,000
    assert sp.usual_paise == 35_000
    assert food.series[-1] == 25_000 and food.series[-2] == 1_000_000
    assert len(food.series) == 12


def test_spending_matches_transactions_filtered_the_same_way(logged_in: TestClient) -> None:
    c = logged_in
    with c.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        b = Book(s)
        b.add(date(2026, 11, 3), -1_234.56, "Greencart", "Groceries")
        b.add(date(2026, 11, 9), -99, "Greencart", "Groceries")
        b.add(date(2026, 11, 12), 50, "Greencart", "Groceries")
        b.add(date(2026, 11, 14), -300, "Corner Chai", None)
        s.commit()
        groceries = b.cats["Groceries"]
    sp = c.get("/api/spending", params={"from": "2026-11-01", "to": "2026-11-30"}).json()
    cats = {n["label"]: n for g in sp["nodes"] for n in g["children"]}
    page = c.get(
        "/api/transactions",
        params={"category_id": groceries, "date_from": "2026-11-01", "date_to": "2026-11-30"},
    ).json()
    assert cats["Groceries"]["spent_paise"] == -page["sum_paise"] == 128_356
    food = c.get(
        "/api/transactions",
        params={"group": "Food", "date_from": "2026-11-01", "date_to": "2026-11-30"},
    ).json()
    assert food["total"] == 3
    unsorted = c.get(
        "/api/transactions",
        params={"spending": True, "date_from": "2026-11-01", "date_to": "2026-11-30"},
    ).json()
    assert -unsorted["sum_paise"] == sp["total_paise"]


# --- detection -----------------------------------------------------------------------------------


def test_one_payee_with_three_fixed_amounts_is_three_series(book: Book) -> None:
    b = book
    for rupees in (5_000, 8_000, 12_000):
        b.monthly(date(2026, 3, 1), 10, -rupees, "Acme Broking Nach", "Shares & broker")
    b.add(date(2026, 6, 14), -2_500, "Acme Broking Nach", "Shares & broker")  # a one-off top-up
    rec.detect(b.s, TODAY)
    found = b.found()
    assert [s.amount_paise for s in found] == [500_000, 800_000, 1_200_000]
    assert {(s.rhythm, s.day_of_month, s.kind) for s in found} == {("monthly", 1, "investments")}
    assert all(s.next_due_on == date(2027, 1, 1) for s in found)
    assert all(rec.state_of(s, TODAY) == "on_track" for s in found)


def test_a_28_day_recharge(book: Book) -> None:
    b = book
    for i in range(6):
        b.add(
            date(2026, 6, 3) + timedelta(days=28 * i), -299, "Jiofiber Prepaid", "Bills & recharges"
        )
    rec.detect(b.s, TODAY)
    (s,) = b.found()
    assert (s.rhythm, s.every_days, s.kind) == ("days", 28, "bills")
    assert rec.rhythm_label(s) == "Every 28 days"


def test_a_yearly_premium_that_rose_is_one_series_with_a_price_change(book: Book) -> None:
    b = book
    b.add(date(2024, 7, 12), -20_000, "Safecover Insurance", "Insurance")
    b.add(date(2025, 7, 11), -20_000, "Safecover Insurance", "Insurance")
    b.add(date(2026, 7, 13), -23_600, "Safecover Insurance", "Insurance")  # +18%
    rec.detect(b.s, TODAY)
    (s,) = b.found()
    assert s.rhythm == "yearly" and not s.varies
    assert s.flag == "price_changed" and s.amount_paise == 2_360_000
    assert rec.per_month(s.rhythm, s.every_days) == pytest.approx(1 / 12)


def test_varying_monthly_support(book: Book) -> None:
    b = book
    for i, rupees in enumerate([3_000, 5_500, 4_000, 8_000, 2_500, 6_000, 4_500]):
        b.add(add_months(date(2026, 5, 5), i), -rupees, "Asha Mehta", "Family & gifts")
    rec.detect(b.s, TODAY)
    (s,) = b.found()
    assert s.varies and s.rhythm == "monthly" and s.kind == "family"
    assert (s.amount_min_paise, s.amount_max_paise) == (250_000, 800_000)


def test_test_debits_and_one_offs_are_never_suggested(book: Book) -> None:
    b = book
    for i in range(6):
        b.add(add_months(date(2026, 6, 4), i), -1, "Bank Account Check", None)
    b.add(date(2026, 9, 9), -45_000, "Gadget World", "Gadgets & electronics")
    b.add(date(2026, 10, 1), -800, "Quickbite Foods", "Food delivery")
    b.add(date(2026, 10, 3), -650, "Quickbite Foods", "Food delivery")
    b.add(date(2026, 10, 4), -400, "Quickbite Foods", "Food delivery")
    b.add(date(2026, 10, 15), -1_200, "Quickbite Foods", "Food delivery")
    r = rec.detect(b.s, TODAY)
    assert r.suggestions == 0 and b.found() == []


def test_a_series_that_stopped_is_suggested_as_stopped(book: Book) -> None:
    b = book
    b.monthly(date(2025, 1, 1), 8, -3_000, "Acme Broking Nach", "Shares & broker")
    r = rec.detect(b.s, TODAY)
    assert (r.running, r.stopped) == (0, 1)
    (s,) = b.found()
    rec.confirm(b.s, s, TODAY)
    assert s.status == "ended"


# --- matching ------------------------------------------------------------------------------------


def _confirmed(b: Book, payee: str, rupees: float, category: str, months: int) -> RecurringSeries:
    b.monthly(add_months(date(2026, 12, 1), -(months - 1)), months, -rupees, payee, category)
    rec.detect(b.s, TODAY)
    (s,) = b.found()
    rec.confirm(b.s, s, TODAY)
    return s


def test_a_late_payment_matches_a_skipped_month_is_missed_two_ended(book: Book) -> None:
    b = book
    s = _confirmed(b, "Acme Broking Nach", 5_000, "Shares & broker", 6)
    assert s.status == "active" and s.next_due_on == date(2027, 1, 1)

    late = b.add(date(2027, 1, 5), -5_000, "Acme Broking Nach", "Shares & broker")
    m = rec.match(b.s, date(2027, 1, 6))
    assert m.matched == 1 and late.recurring_id == s.id
    assert s.next_due_on == date(2027, 2, 1) and s.flag is None

    # February doesn't come: not missed on the 6th (grace), missed on the 7th.
    rec.match(b.s, date(2027, 2, 6))
    assert s.flag is None
    rec.match(b.s, date(2027, 2, 7))
    assert s.flag == "missed" and s.status == "active"
    flags = rec.flags(b.s, date(2027, 2, 7))
    assert [f.kind for f in flags] == ["missed"] and "hasn't come" in flags[0].text

    # Nor March: two periods gone, it stopped (and stays flagged so you see it).
    rec.match(b.s, date(2027, 3, 7))
    assert s.status == "ended" and s.flag == "missed"
    assert [f.kind for f in rec.flags(b.s, date(2027, 3, 7))] == ["stopped"]

    # A payment after it ended offers to bring it back, and bringing it back picks it up.
    rec.end(b.s, s)
    back = b.add(date(2027, 4, 1), -5_000, "Acme Broking Nach", "Shares & broker")
    rec.match(b.s, date(2027, 4, 2))
    assert s.flag == "resumed" and back.recurring_id is None
    rec.reopen(b.s, s, date(2027, 4, 2))
    assert s.status == "active" and s.flag is None and back.recurring_id == s.id
    assert s.next_due_on == date(2027, 5, 1)


def test_a_price_change_on_a_confirmed_series(book: Book) -> None:
    b = book
    s = _confirmed(b, "Streambox Media", 149, "Subscriptions", 5)
    assert s.kind == "subscriptions"
    b.add(date(2027, 1, 1), -160, "Streambox Media", "Subscriptions")
    rec.match(b.s, date(2027, 1, 2))
    assert s.flag == "price_changed" and s.amount_paise == 16_000


# --- join ----------------------------------------------------------------------------------------


def test_rent_under_a_new_payee_joins_the_old_series(book: Book) -> None:
    b = book
    b.monthly(date(2025, 1, 5), 10, -7_000, "R K Shah", "Rent", day=5)
    b.monthly(date(2025, 11, 5), 8, -7_000, "Meera Patel", "Rent", day=5)
    b.monthly(date(2026, 7, 5), 6, -7_500, "Sunil Rao", "Rent", day=5)
    r = rec.detect(b.s, TODAY)
    assert r.suggestions == 3 and r.continues == 2
    newest = next(s for s in b.found() if s.name == "Sunil Rao")
    middle = next(s for s in b.found() if s.name == "Meera Patel")
    assert newest.flag == "continues" and newest.continues_from_id == middle.id
    assert middle.flag == "continues"

    n = rec.join(b.s, newest, middle)  # one click: the whole chain
    assert n == 2
    assert newest.status == "active" and newest.flag is None
    assert {k.payee_key for k in newest.keys} == {"rkshah", "meerapatel", "sunilrao"}
    payments = b.s.scalars(select(Transaction).where(Transaction.recurring_id == newest.id))
    assert len(list(payments)) == 24
    assert newest.first_paid_on == date(2025, 1, 5) and newest.last_paid_on == date(2026, 12, 5)
    assert b.s.scalar(select(RecurringSeries).where(RecurringSeries.id == middle.id)) is None


def test_saying_no_to_a_join_is_remembered(book: Book) -> None:
    b = book
    b.monthly(date(2025, 6, 5), 8, -7_000, "R K Shah", "Rent", day=5)
    b.monthly(date(2026, 2, 5), 11, -7_000, "Meera Patel", "Rent", day=5)
    rec.detect(b.s, TODAY)
    new = next(s for s in b.found() if s.name == "Meera Patel")
    rec.confirm(b.s, new, TODAY)
    new.flag = None  # "not the same"
    b.s.flush()
    rec.detect(b.s, TODAY)
    assert new.flag is None and new.continues_from_id is not None


# --- your answers --------------------------------------------------------------------------------


def test_dismissed_stays_dismissed_after_detection_and_the_nightly_step(
    client: TestClient, book: Book
) -> None:
    b = book
    b.monthly(date(2026, 4, 10), 8, -500, "Ravi Kumar", "Friends", day=10)
    rec.detect(b.s, TODAY)
    (s,) = b.found()
    rec.dismiss(b.s, s)
    b.s.commit()
    r = rec.detect(b.s, TODAY)
    assert r.suggestions == 0 and r.skipped_dismissed == 1
    b.s.commit()
    ctx = orchestrator.SyncContext(
        factory=client.app.state.sessionmaker,  # type: ignore[attr-defined]
        vault=client.app.state.vault,  # type: ignore[attr-defined]
        box=None,
    )
    res = orchestrator.run(ctx, trigger="manual", steps=("recurring",))
    assert [x.step for x in res.steps] == ["recurring"] and res.steps[0].status == "ok"
    b.s.expire_all()
    statuses = list(b.s.scalars(select(RecurringSeries.status)))
    assert statuses == ["dismissed"]


def test_confirming_can_move_the_rows_but_never_yours(book: Book) -> None:
    b = book
    rows = b.monthly(date(2026, 4, 1), 9, -5_000, "Acme Broking Nach", "Shares & broker")
    rows[0].category_source = "manual"  # you set this one yourself
    other = b.monthly(date(2026, 4, 1), 9, -8_000, "Acme Broking Nach", "Shares & broker")
    rec.detect(b.s, TODAY)
    five = next(s for s in b.found() if s.amount_paise == 500_000)
    sip = b.cats["SIP & mutual funds"]
    moved = rec.confirm(b.s, five, TODAY, category_id=sip, move_rows=True)
    assert moved == 8
    assert rows[0].category_id == b.cats["Shares & broker"]
    assert all(t.category_id == sip for t in rows[1:])
    assert all(t.category_id == b.cats["Shares & broker"] for t in other)
    rule = b.s.scalar(select(Rule).where(Rule.source == "learned"))
    assert rule is not None and rule.category_id == sip
    assert (rule.min_paise, rule.max_paise) == (450_000, 550_000)
    assert five.kind == "investments" and five.category_id == sip


# --- card dues -----------------------------------------------------------------------------------


def _bill(b: Book, card: int, total: float, minimum: float, period_end: date) -> None:
    doc = Document(
        sha256=f"{card:064d}"[-64:],
        size_bytes=1,
        filename="card.pdf",
        source="upload",
        kind="card_statement",
        status="filed",
    )
    b.s.add(doc)
    b.s.flush()
    b.s.add(
        StatementImport(
            document_id=doc.id,
            account_id=card,
            kind="card",
            period_end=period_end,
            total_due_paise=round(total * 100),
            minimum_due_paise=round(minimum * 100),
            due_date=period_end + timedelta(days=20),
            status="posted",
            created_at=datetime(2026, 11, 25),
        )
    )
    b.s.flush()


def test_card_dues_paid_part_paid_unpaid_and_paid_before_the_statement(book: Book) -> None:
    b = book
    full = b.account("Card A", "credit_card")
    part = b.account("Card B", "credit_card")
    none = b.account("Card C", "credit_card")
    early = b.account("Card D", "credit_card")
    for card in (full, part, none, early):
        _bill(b, card, 12_000, 600, date(2026, 11, 12))
    b.add(date(2026, 11, 28), 12_000, "Payment Received", "Card bill payment", account=full)
    b.add(date(2026, 11, 28), 5_000, "Payment Received", "Card bill payment", account=part)
    # Paid on the 20th; the statement (period ending the 12th) only arrived on the 25th.
    b.add(date(2026, 11, 20), 12_000, "Payment Received", "Card bill payment", account=early)
    b.add(date(2026, 11, 10), 3_000, "Payment Received", "Card bill payment", account=none)
    on = date(2026, 12, 5)
    dues = {d.account: d for d in rec.card_dues(b.s, on)}
    assert dues["Card A"].status == "paid" and not dues["Card A"].overdue
    assert dues["Card B"].status == "part_paid" and dues["Card B"].paid_paise == 500_000
    assert dues["Card B"].overdue  # due on 2 Dec
    assert dues["Card C"].status == "unpaid" and dues["Card C"].paid_paise == 0
    assert dues["Card D"].status == "paid"
    up = rec.upcoming(b.s, date(2026, 11, 25), 30)
    cards = {i.name: i for i in up.items if i.source == "card"}
    assert cards["Card B"].amount_paise == 700_000 and cards["Card A"].amount_paise == 0
    assert [f.kind for f in rec.flags(b.s, on)] == ["card_overdue", "card_overdue"]


# --- the API -------------------------------------------------------------------------------------


def test_recurring_api_round_trip(logged_in: TestClient) -> None:
    c = logged_in
    with c.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        b = Book(s)
        today = date.today()
        day = min(today.day, 28)
        b.monthly(add_months(today.replace(day=1), -6), 7, -1_500, "Fitzone Gym", "Fitness", day)
        s.commit()
    dry = c.post("/api/recurring/detect", params={"dry_run": True}, headers=CSRF).json()
    assert dry["suggestions"] == 1 and c.get("/api/recurring").json()["series"] == []
    got = c.post("/api/recurring/detect", headers=CSRF).json()
    assert got["suggestions"] == 1 and got["by_rhythm"] == {"monthly": 1}
    lst = c.get("/api/recurring").json()
    (s1,) = lst["series"]
    assert s1["status"] == "suggested" and s1["rhythm_label"].startswith("Monthly on the")
    assert lst["detected_at"] is not None
    r = c.post(f"/api/recurring/{s1['id']}/confirm", json={"name": "Gym"}, headers=CSRF)
    assert r.status_code == 200 and r.json()["series"]["status"] == "active"
    assert r.json()["series"]["monthly_paise"] == 150_000
    lst = c.get("/api/recurring").json()
    assert lst["monthly_out_paise"] == 150_000
    pays = c.get(f"/api/recurring/{s1['id']}/payments").json()
    assert len(pays["payments"]) == 7 and len(pays["expected"]) == 3
    txns = c.get("/api/transactions", params={"recurring_id": s1["id"]}).json()
    assert txns["total"] == 7 and txns["items"][0]["recurring"] == "Gym"
    up = c.get("/api/upcoming", params={"days": 40}).json()
    assert [i["name"] for i in up["items"]] == ["Gym"] and up["out_paise"] == 150_000
    dash = c.get("/api/dashboard").json()
    assert dash["upcoming"]["days"] == 30 and dash["flags"] == []
    patched = c.patch(
        f"/api/recurring/{s1['id']}", json={"rhythm": "days", "every_days": 28}, headers=CSRF
    ).json()
    assert patched["rhythm_label"] == "Every 28 days"
    assert c.post(f"/api/recurring/{s1['id']}/end", headers=CSRF).json()["status"] == "ended"
    assert c.post(f"/api/recurring/{s1['id']}/reopen", headers=CSRF).json()["status"] == "active"
    assert c.post(f"/api/recurring/{s1['id']}/confirm", json={}, headers=CSRF).status_code == 409
    assert c.get("/api/recurring/999999/payments").status_code == 404
    assert c.delete(f"/api/recurring/{s1['id']}", headers=CSRF).status_code == 204
    txns = c.get("/api/transactions", params={"recurring_id": s1["id"]}).json()
    assert txns["total"] == 0
