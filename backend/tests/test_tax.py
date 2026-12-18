"""M8: capital gains and the tax estimate. Every trade, fund, amount and date here is made up,
shaped like real ones."""

from __future__ import annotations

import io
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.models import (
    E6,
    Account,
    CapitalGain,
    Category,
    Document,
    Holding,
    Instrument,
    InvestmentTxn,
    TradeImport,
    Transaction,
)
from hisaab.sync import orchestrator
from hisaab.tax import checks, compute, lots, readers, rules, service, trades
from hisaab.tax.rules import y2024_25, y2025_26, y2026_27

from .conftest import CSRF
from .pdfs import make_pdf

L = 100_000 * 100  # one lakh, in paise


def T(
    id: int,
    on: date,
    type: str,
    units: float,
    amount: float,
    charges: float = 0,
    stt: float = 0,
    instrument: int = 1,
    account: int = 1,
) -> lots.TxnIn:
    return lots.TxnIn(
        id=id,
        account_id=account,
        instrument_id=instrument,
        folio="",
        on=on,
        type=type,
        units_e6=round(units * E6),
        amount_paise=round(amount * 100),
        charges_paise=round(charges * 100),
        stt_paise=round(stt * 100),
    )


# --- FIFO -----------------------------------------------------------------------------------------


def test_fifo_across_buys_and_partial_sells_with_charges_and_stt() -> None:
    res = lots.run(
        [
            T(1, date(2025, 1, 10), "BUY", 10, 1000, charges=10, stt=1),
            T(2, date(2025, 2, 10), "BUY", 10, 1200, charges=12),
            T(3, date(2025, 6, 1), "SELL", -15, 2250, charges=15, stt=2.25),
            T(4, date(2025, 7, 1), "SELL", -5, 800, charges=5),
        ],
        {1: "equity"},
    )
    first = [c for c in res.closed if c.sell_txn_id == 3]
    assert [(c.buy_txn_id, c.units_e6 // E6) for c in first] == [(1, 10), (2, 5)]
    # Cost carries the buy's charges; the sale's charges are shared by units; STT is kept apart.
    assert first[0].cost_paise == 101_000 and first[1].cost_paise == 60_600
    assert first[0].sale_paise == 150_000 and first[0].charges_paise == 1_000
    assert first[0].gain_paise == 150_000 - 1_000 - 101_000
    assert sum(c.stt_paise for c in first) == 225
    assert all(c.gain_paise == c.sale_paise - c.charges_paise - c.cost_paise for c in res.closed)
    last = [c for c in res.closed if c.sell_txn_id == 4]
    assert [(c.buy_txn_id, c.units_e6 // E6, c.cost_paise) for c in last] == [(2, 5, 60_600)]
    assert res.open == []


def test_sale_with_no_purchase_is_flagged_not_guessed() -> None:
    res = lots.run([T(1, date(2026, 9, 1), "SELL", -5, 500)], {1: "equity"})
    assert res.closed[0].buy_txn_id is None and res.closed[0].cost_paise == 0
    assert [i.kind for i in res.issues] == ["no_purchase"]


def test_intraday_is_left_out() -> None:
    res = lots.run(
        [
            T(1, date(2026, 5, 4), "BUY", 10, 1000),
            T(2, date(2026, 5, 4), "BUY", 5, 500),
            T(3, date(2026, 5, 4), "SELL", -10, 1100),
        ],
        {1: "equity"},
    )
    assert res.closed == [] and [i.kind for i in res.issues] == ["intraday"]
    assert [lot.units_e6 // E6 for lot in res.open] == [5]


def test_split_bonus_and_merger_keep_buy_dates() -> None:
    res = lots.run(
        [
            T(1, date(2024, 1, 5), "BUY", 10, 1000),
            T(2, date(2024, 3, 1), "SPLIT", 10, 0),  # 1:2
            T(3, date(2024, 4, 1), "BONUS", 5, 0),
            T(4, date(2025, 1, 1), "MERGER_OUT", -25, 0),
            T(5, date(2025, 1, 1), "MERGER_IN", 50, 0, instrument=2),
        ],
        {1: "equity", 2: "equity"},
    )
    held = sorted((lot.instrument_id, lot.buy_date, lot.units_e6 // E6) for lot in res.open)
    assert held == [(2, date(2024, 1, 5), 40), (2, date(2024, 4, 1), 10)]
    assert sum(lot.cost_paise for lot in res.open) == 100_000


# --- terms and rates ------------------------------------------------------------------------------


def test_twelve_months_is_short_one_day_more_is_long() -> None:
    buy = date(2025, 1, 15)
    assert (date(2026, 1, 15) - buy).days == 365
    assert lots.term_of("equity", buy, date(2026, 1, 15))[0] == "short"
    assert lots.term_of("equity", buy, date(2026, 1, 16))[0] == "long"
    # A gold fund of funds needs 24 months.
    assert lots.term_of("unlisted_other", date(2025, 1, 15), date(2026, 2, 15))[0] == "short"
    # A debt fund is always short term, unless bought before April 2023.
    assert lots.term_of("debt_fund", date(2023, 5, 1), date(2026, 6, 1))[0] == "short"
    assert lots.term_of("debt_fund", date(2023, 3, 1), date(2026, 6, 1)) == (
        "long",
        "unlisted_other",
        "cg-act-2025",
    )
    assert lots.long_term_on("equity", buy, date(2025, 6, 1)) == date(2025, 1, 16).replace(
        year=2026
    )


def test_sale_on_22_vs_23_july_2024_uses_old_vs_new_rates() -> None:
    yr = rules.for_year("2024-25")
    before = compute.bucketise(
        yr, [compute.SaleGain(date(2024, 7, 22), "short", "equity", 10_000_00)]
    )
    after = compute.bucketise(
        yr, [compute.SaleGain(date(2024, 7, 23), "short", "equity", 10_000_00)]
    )
    assert before.buckets[0].rate_bp == 1500 and after.buckets[0].rate_bp == 2000


def test_long_term_exemption_is_one_lakh_25_for_the_year_in_total() -> None:
    yr = rules.for_year("2024-25")
    g = compute.bucketise(
        yr,
        [
            compute.SaleGain(date(2024, 6, 1), "long", "equity", 1 * L),  # 10%
            compute.SaleGain(date(2024, 9, 1), "long", "equity", 1 * L),  # 12.5%
        ],
    )
    so = compute.set_off(yr, g)
    assert so.exemption_used == 125_000_00 and so.exemption_left == 0
    left = {b.rate_bp: b.amount for b in so.buckets}
    # The exemption goes to the higher rate first.
    assert left == {1250: 0, 1000: 75_000_00}


def test_losses_set_off_and_carry_forward() -> None:
    yr = rules.for_year("2026-27")
    d = date(2026, 10, 1)
    # A short-term loss can go against a long-term gain.
    g = compute.bucketise(
        yr,
        [
            compute.SaleGain(d, "short", "equity", -50_000_00),
            compute.SaleGain(d, "long", "listed_other", 80_000_00),
        ],
    )
    so = compute.set_off(yr, g)
    assert so.buckets[0].amount == 30_000_00 and so.carry_st == 0
    # A long-term loss never goes against a short-term gain: it carries forward.
    g = compute.bucketise(
        yr,
        [
            compute.SaleGain(d, "long", "equity", -40_000_00),
            compute.SaleGain(d, "short", "equity", 60_000_00),
        ],
    )
    so = compute.set_off(yr, g)
    assert so.buckets[0].amount == 60_000_00 and so.carry_lt == 40_000_00
    # Brought-forward losses are used after this year's.
    g = compute.bucketise(yr, [compute.SaleGain(d, "short", "equity", 60_000_00)])
    so = compute.set_off(yr, g, cf_st=10_000_00, cf_lt=5_000_00)
    assert so.buckets[0].amount == 50_000_00 and so.carry_lt == 5_000_00


# --- the estimate -----------------------------------------------------------------------------------


def _so(yr: rules.base.TaxYearRules, *sales: compute.SaleGain) -> compute.SetOff:
    return compute.set_off(yr, compute.bucketise(yr, sales))


def test_twelve_lakh_slab_income_with_one_lakh_stcg_pays_on_the_stcg_only() -> None:
    yr = rules.for_year("2026-27")
    so = _so(yr, compute.SaleGain(date(2026, 9, 1), "short", "equity", 1 * L))
    r = compute.compute(yr, "new", compute.Income(other=12 * L), so)
    assert r.slab_tax == 60_000_00 and r.rebate == 60_000_00
    assert r.special_tax == 20_000_00
    assert r.total == 20_800_00  # with 4% cess


def test_unused_basic_exemption_reduces_special_rate_tax() -> None:
    yr = rules.for_year("2026-27")
    so = _so(yr, compute.SaleGain(date(2026, 9, 1), "short", "equity", 5 * L))
    r = compute.compute(yr, "new", compute.Income(interest=1 * L), so)
    # ₹3L of the ₹4L basic exemption is unused: only ₹2L of the gain is taxed.
    assert r.special_tax == 40_000_00
    nonres = compute.compute(yr, "new", compute.Income(interest=1 * L), so, resident=False)
    assert nonres.special_tax == 100_000_00


def test_new_vs_old_regime() -> None:
    yr = rules.for_year("2026-27")
    so = _so(yr)
    inc = compute.Income(salary_gross=20 * L, deduction_80c=150_000_00, deduction_80d=25_000_00)
    new = compute.compute(yr, "new", inc, so)
    old = compute.compute(yr, "old", inc, so)
    # New: 20L - 75k = 19.25L → 20k + 40k + 60k + 65k = 1.85L, + cess.
    assert new.slab_tax == 185_000_00 and new.total == 192_400_00
    # Old: 20L - 50k - 1.5L - 25k = 17.75L → 12.5k + 1L + 2.325L = 3.45L, + cess.
    assert old.slab_tax == 345_000_00 and old.total == 358_800_00
    assert new.total < old.total
    # Under 12L of slab income the new regime is nil.
    assert compute.compute(yr, "new", compute.Income(salary_gross=12_75_000_00), so).total == 0


def test_advance_tax_threshold_and_a_late_gain_only_moves_march() -> None:
    yr = rules.for_year("2026-27")
    small = {d: 9_000_00 for d, _ in yr.advance_tax}
    assert compute.advance_tax(yr, small, 0, []) == (False, [])
    # Tax of 40k without the gain; a gain on 20 Dec adds 20k from the March instalment only.
    by = {d: 40_000_00 for d, _ in yr.advance_tax}
    by[date(2027, 3, 15)] = 60_000_00
    applies, inst = compute.advance_tax(yr, by, 0, [(date(2026, 6, 10), 6_000_00)])
    assert applies
    assert [i.due_paise for i in inst] == [6_000_00, 18_000_00, 30_000_00, 60_000_00]
    assert inst[0].short_paise == 0 and inst[1].short_paise == 12_000_00


def test_each_years_rules() -> None:
    assert (
        rules.year_of(date(2026, 3, 31)) == "2025-26"
        and rules.year_of(date(2026, 4, 1)) == "2026-27"
    )
    r24, r25, r26 = y2024_25.RULES, y2025_26.RULES, y2026_27.RULES
    assert compute.slab_tax(r24.new.slabs["below60"], 7 * L) == 20_000_00
    assert r24.new.rebate_limit == 700_000 and r24.new.rebate_max == 25_000
    assert r25.new.rebate_limit == 1_200_000 and r25.new.rebate_max == 60_000
    assert compute.slab_tax(r25.new.slabs["below60"], 24 * L) == 300_000_00
    assert r26.new is r25.new and r26.buyback_as_capital_gains and not r25.buyback_as_capital_gains
    assert r26.cg_for(date(2026, 9, 1)).by_class["equity"].lt_section == "198"
    assert compute.slab_tax(r26.old.slabs["80plus"], 6 * L) == 20_000_00
    for r in (r24, r25, r26):
        assert r.equity_lt_exemption == 125_000 and r.cess_bp == 400
        assert [p for _, p in r.advance_tax] == [1500, 4500, 7500, 10000]
        assert r.old.std_deduction == 50_000 and r.new.std_deduction == 75_000
    # A year with no file of its own uses the nearest one, and says so.
    assert rules.for_year("2027-28") is r26 and not rules.known("2027-28")


# --- the database side: trades, checks, SIPs, API ---------------------------------------------------


@pytest.fixture
def db(client: TestClient) -> Iterator[Session]:
    with client.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        yield s


def demat(s: Session) -> Account:
    a = Account(
        name="Demat · Sample Broking",
        kind="investment",
        tracking="holdings",
        external_key="demat:x",
    )
    s.add(a)
    s.flush()
    return a


TRADEBOOK = (
    "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,"
    "trade_id,order_id,order_execution_time\n"
    "SAMPLECO,INE000A01011,2025-04-10,NSE,EQ,EQ,buy,false,10.000000,100.00,5550001,1,"
    "2025-04-10T10:00:00\n"
    "SAMPLECO,INE000A01011,2025-08-01,NSE,EQ,EQ,buy,false,10.000000,120.00,5550002,2,"
    "2025-08-01T10:00:00\n"
    "SAMPLECO,INE000A01011,2026-09-15,NSE,EQ,EQ,sell,false,15.000000,150.00,5550003,3,"
    "2026-09-15T10:00:00\n"
    "NIFTYFUT,,2026-09-15,NFO,FO,,buy,false,50,20000,5550004,4,2026-09-15T10:00:00\n"
)


def contract_note(trade_no: str) -> bytes:
    # The real note prints (₹) after each label; the test PDF font has no rupee sign.
    return make_pdf(
        [
            "CONTRACT NOTE CUM TAX INVOICE",
            "Sample Broking Ltd",
            "Trade Date: 15/09/2026",
            "Equity",
            "Annexure A",
            f"1100000000000003 10:00:00 {trade_no} 10:00:00 SAMPLECO-EQ/INE000A01011 S NSE 15"
            " 0.0000 150.00 2250.00",
            "Pay in/Pay out obligation (Rs) 2250.00 0.00 2250.00",
            "Taxable value of Supply (Brokerage) (Rs)1 0.00 0.00",
            "Exchange transaction charges (Rs)1 (0.07) (0.07)",
            "Clearing charges (Rs)",
            "IGST (@18% of Brok, SEBI, Trans & Clearing Charges) (Rs)1 (0.02) (0.02)",
            "Securities transaction tax (Rs) (2.25) (2.25)",
            "SEBI turnover fees (Rs) (0.00) (0.00)",
            "Stamp duty (Rs) (0.00) (0.00)",
        ]
    )


def upload(c: TestClient, name: str, data: bytes, mime: str) -> dict[str, object]:
    r = c.post("/api/documents", files=[("files", (name, io.BytesIO(data), mime))], headers=CSRF)
    assert r.status_code == 201, r.text
    out: dict[str, object] = r.json()[0]
    # Arrival reads it in the background: wait for that, then make sure.
    assert c.app.state.runner.wait_idle()  # type: ignore[attr-defined]
    return out


def refresh(c: TestClient) -> None:
    r = c.post("/api/tax/refresh?wait=true", headers=CSRF)
    assert r.status_code == 202, r.text


def test_tradebook_and_contract_note_for_the_same_trade_make_one_row(
    logged_in: TestClient, db: Session
) -> None:
    acc = demat(db)
    db.commit()
    up = upload(logged_in, "tradebook-EQ-2026.csv", TRADEBOOK.encode(), "text/csv")
    assert up["outcome"] == "new" and up["status"] == "filed"
    doc = db.get(Document, up["document_id"])
    assert doc is not None and doc.kind == "broker" and doc.mime == "text/csv"
    refresh(logged_in)
    db.rollback()  # a fresh snapshot: MySQL keeps the old one inside a transaction
    rows = list(db.scalars(select(InvestmentTxn).order_by(InvestmentTxn.txn_date)))
    assert [(t.type, t.units_e6 // E6, t.account_id) for t in rows] == [
        ("BUY", 10, acc.id),
        ("BUY", 10, acc.id),
        ("SELL", -15, acc.id),
    ]
    imp = db.scalar(select(TradeImport).where(TradeImport.document_id == doc.id))
    assert imp is not None and imp.status == "warnings" and "F&O" in (imp.message or "")

    up = upload(logged_in, "CN-2026-09-15.pdf", contract_note("5550003"), "application/pdf")
    assert up["status"] == "filed"
    refresh(logged_in)
    db.rollback()  # a fresh snapshot: MySQL keeps the old one inside a transaction
    rows = list(db.scalars(select(InvestmentTxn)))
    assert len(rows) == 3
    sell = next(t for t in rows if t.type == "SELL")
    assert sell.charges_paise == 9 and sell.stt_paise == 225

    gains = list(db.scalars(select(CapitalGain).order_by(CapitalGain.id)))
    assert [(g.term, g.units_e6 // E6, g.tax_year) for g in gains] == [
        ("long", 10, "2026-27"),
        ("long", 5, "2026-27"),
    ]
    r = logged_in.get("/api/tax/gains?year=2026-27")
    sale = r.json()["sales"][0]
    assert sale["gain_paise"] == 225_000 - 9 - 100_000 - 60_000
    assert len(sale["lots"]) == 2 and sale["lots"][0]["section"] == "198"
    csv_text = logged_in.get("/api/tax/export?year=2026-27").text
    assert "Long term,198,12.5%" in csv_text and "INE000A01011" in csv_text


def test_contract_note_reader_shares_charges_by_value() -> None:
    tf = readers.read_contract_note_lines(
        [
            "Trade Date : 02-10-2026",
            "1100000000000010 09:30:00 7001 09:30:00 ALPHA-EQ/INE000B01012 B NSE 10 0.0000 100"
            " (1000.00)",
            "1100000000000011 09:31:00 7002 09:31:00 BETA-A/INE000C01013 B BSE 30 0.0100 100.01"
            " (3000.30)",
            "Taxable value of Supply (Brokerage) (₹)1 (0.30) (0.30)",
            "Exchange transaction charges (₹)1 (3.70) (3.70)",
            "Securities transaction tax (₹) (4.00) (4.00)",
        ]
    )
    assert [t.trade_id for t in tf.trades] == ["7001", "7002"]
    assert [(t.symbol, t.exchange, t.price) for t in tf.trades] == [
        ("ALPHA", "NSE", Decimal("100")),
        ("BETA", "BSE", Decimal("100.00")),
    ]
    assert [t.charges for t in tf.trades] == [Decimal("1.00"), Decimal("3.00")]
    assert sum(t.stt for t in tf.trades) == Decimal("4.00")


def test_broker_mail_that_only_mentions_contract_notes_is_not_one() -> None:
    text = (
        "Dear Investor, below are your end of day fund and securities balances. "
        "Don't ignore any SMSs or e-mails with regards to contract notes sent by the broker."
    )
    assert readers.looks_like(text) is None
    assert readers.looks_like("CONTRACT NOTE CUM TAX INVOICE Trade Date: 02/10/2026") == (
        "contract_note"
    )


def test_tax_pnl_cross_check(logged_in: TestClient, db: Session) -> None:
    from openpyxl import Workbook

    demat(db)
    db.commit()
    upload(logged_in, "tradebook-EQ-2026.csv", TRADEBOOK.encode(), "text/csv")
    wb = Workbook()
    ws = wb.active
    ws.append(["Tax P&L Statement for Equity from 2026-04-01 to 2027-03-31"])
    ws.append([])
    ws.append(["Equity - Long Term"])
    ws.append(
        [
            "Symbol",
            "ISIN",
            "Entry Date",
            "Exit Date",
            "Quantity",
            "Buy Value",
            "Sell Value",
            "Profit",
        ]
    )
    ws.append(["SAMPLECO", "INE000A01011", "2025-04-10", "2026-09-15", 10, 1000, 1500, 500])
    ws.append(["SAMPLECO", "INE000A01011", "2025-08-01", "2026-09-15", 5, 600, 750, 150])
    buf = io.BytesIO()
    wb.save(buf)
    up = upload(
        logged_in,
        "taxpnl-2026_2027.xlsx",
        buf.getvalue(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    assert up["status"] == "filed"
    refresh(logged_in)
    cross = logged_in.get("/api/tax/checks?year=2026-27").json()["crosscheck"]
    assert len(cross) == 1 and cross[0]["ok"], cross


def test_a_bonus_with_no_trade_goes_to_needs_you(logged_in: TestClient, db: Session) -> None:
    acc = demat(db)
    inst = Instrument(isin="INE000D01014", kind="equity", name="Gamma Ltd", asset_class="equity")
    db.add(inst)
    db.flush()
    db.add(
        InvestmentTxn(
            account_id=acc.id,
            instrument_id=inst.id,
            txn_date=date(2025, 5, 1),
            type="BUY",
            description="Bought GAMMA",
            units_e6=20 * E6,
            amount_paise=200_000,
            dedupe_hash="b1",
            source="tradebook",
            trade_ref="1",
        )
    )
    db.add(
        Holding(
            account_id=acc.id,
            instrument_id=inst.id,
            as_of=date(2026, 11, 30),
            units_e6=40 * E6,
            price_e6=50 * E6,
            value_paise=200_000,
        )
    )
    db.commit()
    c = checks.run(db, lots.rebuild(db))
    assert len(c.mismatches) == 1 and "bonus" in c.mismatches[0].hint
    needs = logged_in.get("/api/sync").json()["needs_you"]
    assert any(n["kind"] == "tax_units" and "shows 40" in n["title"] for n in needs)


def _fund_account(s: Session) -> tuple[Account, Instrument]:
    acc = Account(name="Mutual funds", kind="investment", tracking="holdings", external_key="mf:x")
    inst = Instrument(
        isin="INF000E01015", kind="mf", name="Sample Nifty Index Fund", asset_class="equity"
    )
    s.add_all([acc, inst])
    s.flush()
    return acc, inst


def test_fund_lots_from_a_detailed_cas_and_sip_matching(db: Session) -> None:
    acc, inst = _fund_account(db)
    bank = Account(name="Savings", kind="bank")
    db.add(bank)
    db.flush()
    sip = db.scalar(select(Category).where(Category.name == "SIP & mutual funds"))
    assert sip is not None
    for i, (on, amount) in enumerate(
        [(date(2026, 6, 5), 5_000), (date(2026, 7, 5), 5_000), (date(2026, 8, 5), 5_000)]
    ):
        db.add(
            Transaction(
                account_id=bank.id,
                posted_on=on,
                amount_paise=-amount * 100,
                description="ACH/GROWW/SIP",
                category_id=sip.id,
            )
        )
        if i == 1:
            continue  # July's money never became units
        db.add(
            InvestmentTxn(
                account_id=acc.id,
                instrument_id=inst.id,
                folio="1234:abcdef",
                txn_date=date(on.year, on.month, 7),
                type="PURCHASE_SIP",
                description="SIP Purchase",
                units_e6=50 * E6,
                amount_paise=499_975,  # less 0.005% stamp duty
                dedupe_hash=f"sip{i}",
            )
        )
    db.add(
        InvestmentTxn(
            account_id=acc.id,
            instrument_id=inst.id,
            folio="1234:abcdef",
            txn_date=date(2026, 9, 30),
            type="MISC",
            description="Address updated",
            dedupe_hash="misc",
        )
    )
    db.commit()
    res = lots.rebuild(db)
    assert [(lot.buy_date, lot.units_e6 // E6) for lot in res.open] == [
        (date(2026, 6, 7), 50),
        (date(2026, 8, 7), 50),
    ]
    total, matched, unchecked, flags = checks.sip_check(db)
    assert (total, matched, unchecked) == (3, 2, 0)
    assert [f.on for f in flags] == ["2026-07-05"]


def test_summary_harvest_entries_settings_and_lots_api(logged_in: TestClient, db: Session) -> None:
    acc = demat(db)
    inst = Instrument(isin="INE000F01016", kind="equity", name="Delta Ltd", asset_class="equity")
    db.add(inst)
    db.flush()
    for i, (on, units, amount) in enumerate(
        [(date(2025, 1, 2), 100, 100_000), (date(2026, 11, 1), 100, 150_000)]
    ):
        db.add(
            InvestmentTxn(
                account_id=acc.id,
                instrument_id=inst.id,
                txn_date=on,
                type="BUY",
                description="Bought DELTA",
                units_e6=units * E6,
                amount_paise=amount * 100,
                dedupe_hash=f"d{i}",
                source="tradebook",
                trade_ref=str(i),
            )
        )
    h = Holding(
        account_id=acc.id,
        instrument_id=inst.id,
        as_of=date(2026, 12, 1),
        units_e6=200 * E6,
        price_e6=2_000 * E6,
        value_paise=400_000_00,
    )
    db.add(h)
    db.commit()
    lots.rebuild(db)

    r = logged_in.post(
        "/api/tax/entries",
        json={"tax_year": "2026-27", "kind": "salary_gross", "amount_paise": 18 * L},
        headers=CSRF,
    )
    assert r.status_code == 201, r.text
    entry = r.json()
    r = logged_in.post(
        "/api/tax/entries",
        json={
            "tax_year": "2026-27",
            "kind": "tds",
            "amount_paise": 100_000_00,
            "paid_on": "2026-12-01",
        },
        headers=CSRF,
    )
    assert r.status_code == 201
    s = logged_in.get("/api/tax/summary?year=2026-27").json()
    assert s["salary_source"] == "form16" and s["chosen"] == "new"
    new = next(x for x in s["regimes"] if x["regime"] == "new")
    assert s["to_pay_paise"] == max(0, new["total_paise"] - 100_000_00)
    assert "2026-27" in s["years"]

    hv = logged_in.get("/api/tax/harvest?year=2026-27").json()
    assert hv["left_paise"] == 125_000_00
    # The 2025 lot is long term (₹1L of gain at ₹2,000 a share); the next one is short term,
    # so FIFO stops there.
    assert hv["picks"][0]["gain_paise"] == 100_000_00 and hv["picks"][0]["lots"] == 1
    assert hv["picks"][0]["units"] == "100"

    lots_out = logged_in.get(f"/api/holdings/{h.id}/lots").json()
    assert [x["term"] for x in lots_out["lots"]] == ["long", "short"]
    assert lots_out["lots"][1]["long_term_on"] == "2027-11-02"

    r = logged_in.patch(
        f"/api/instruments/{inst.id}", json={"tax_class": "listed_other"}, headers=CSRF
    )
    assert r.json()["tax_class_source"] == "you"
    r = logged_in.patch(f"/api/instruments/{inst.id}", json={"tax_class": None}, headers=CSRF)
    assert r.json() == {
        "id": inst.id,
        "name": "Delta Ltd",
        "tax_class": "equity",
        "tax_class_source": "auto",
    }

    r = logged_in.put(
        "/api/tax/settings",
        json={"regime": "old", "age_band": "60to80", "resident": True},
        headers=CSRF,
    )
    assert r.status_code == 200
    assert logged_in.get("/api/tax/summary?year=2026-27").json()["chosen"] == "old"
    r = logged_in.patch(
        f"/api/tax/entries/{entry['id']}", json={"amount_paise": 10 * L}, headers=CSRF
    )
    assert r.json()["amount_paise"] == 10 * L
    assert logged_in.delete(f"/api/tax/entries/{entry['id']}", headers=CSRF).status_code == 204
    assert len(logged_in.get("/api/tax/entries?year=2026-27").json()) == 1


def test_nightly_tax_step_runs_after_recurring(logged_in: TestClient, db: Session) -> None:
    assert orchestrator.STEPS.index("tax") == orchestrator.STEPS.index("recurring") + 1
    ctx = orchestrator.SyncContext(
        factory=logged_in.app.state.sessionmaker,  # type: ignore[attr-defined]
        vault=logged_in.app.state.vault,  # type: ignore[attr-defined]
        box=None,
    )
    res = orchestrator.run(ctx, trigger="manual", steps=("tax",))
    assert [x.step for x in res.steps] == ["tax"] and res.steps[0].status == "ok", res.steps


def test_unknown_sheets_are_still_refused(logged_in: TestClient) -> None:
    r = logged_in.post(
        "/api/documents",
        files=[("files", ("notes.csv", io.BytesIO(b"a,b\n1,2\n"), "text/csv"))],
        headers=CSRF,
    )
    assert r.json()[0]["outcome"] == "rejected"


def test_service_missing_data_says_what_to_upload(db: Session) -> None:
    acc = demat(db)
    inst = Instrument(isin="INE000G01017", kind="equity", name="Eta Ltd", asset_class="equity")
    db.add(inst)
    db.flush()
    db.add(
        Holding(
            account_id=acc.id,
            instrument_id=inst.id,
            as_of=date(2026, 12, 1),
            units_e6=5 * E6,
            price_e6=10 * E6,
            value_paise=5_000,
            cost_paise=4_000,
            source="broker",
        )
    )
    db.commit()
    checks.run(db, lots.rebuild(db))
    s = service.summary(db, "2026-27", date(2026, 12, 17))
    assert any(m["key"] == "tradebook" for m in s.missing)
    views = service.open_lots(db, date(2026, 12, 17))
    assert views[0].approximate and views[0].cost_paise == 4_000
    assert trades.trade_hash(
        "INE000G01017",
        readers.Trade(None, "ETA", date(2026, 1, 1), "BUY", Decimal(1), Decimal(1), "9"),
    ) == trades.trade_hash(
        "INE000G01017",
        readers.Trade(None, "ETA", date(2026, 1, 1), "BUY", Decimal(2), Decimal(3), "9"),
    )


def test_tax_entries_and_settings_survive_a_backup(db: Session) -> None:
    from hisaab.ledger.backup import export_all, restore_all
    from hisaab.models import TaxEntry, TaxSettings

    db.add(Account(name="Savings", kind="bank"))
    db.add(
        TaxEntry(tax_year="2026-27", kind="tds", amount_paise=12_345_00, paid_on=date(2026, 7, 1))
    )
    db.add(TaxSettings(id=1, regime="old", age_band="60to80", resident=True))
    db.commit()
    data = export_all(db)
    assert data["tax_entries"][0]["paid_on"] == "2026-07-01"
    restore_all(db, data, replace=True)
    e = db.scalar(select(TaxEntry))
    assert e is not None and e.amount_paise == 12_345_00 and e.paid_on == date(2026, 7, 1)
    st = db.get(TaxSettings, 1)
    assert st is not None and st.regime == "old" and st.age_band == "60to80"


def test_xlsx_with_a_wrong_stored_size_is_read_in_full() -> None:
    """Zerodha's XLSX files say every sheet is A1; the rows past it must still be read."""
    import re
    import zipfile

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Client ID", "AB1234"])
    for _ in range(12):
        ws.append([])
    ws.append(["Symbol", "ISIN", "Trade Date", "Trade Type", "Quantity", "Price"])
    ws.append(["SAMPLECO", "INE000A01011", "2025-04-21", "buy", 10, 100])
    buf = io.BytesIO()
    wb.save(buf)
    src, out = zipfile.ZipFile(buf), io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename.startswith("xl/worksheets/"):
                data = re.sub(rb'<dimension ref="[^"]*"', b'<dimension ref="A1"', data)
            z.writestr(item, data)
    data = out.getvalue()
    assert b'<dimension ref="A1"' in zipfile.ZipFile(io.BytesIO(data)).read(
        "xl/worksheets/sheet1.xml"
    )

    text = readers.sheet_text(data)
    assert "SAMPLECO" in text
    assert readers.looks_like(f"tradebook.xlsx {text}") == "tradebook"
