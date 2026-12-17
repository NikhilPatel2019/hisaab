"""Fund houses' statements for one folio (CAMS, KFintech). Every fund, folio, amount and date
here is made up; the lines copy only how the real statements are laid out."""

from __future__ import annotations

import io
from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.docs import classify
from hisaab.invest import cas, fundmail, importer
from hisaab.models import (
    E6,
    Account,
    AppMeta,
    CasImport,
    Document,
    Holding,
    Instrument,
    InvestmentTxn,
)

from .conftest import CSRF
from .pdfs import make_pdf

ISIN_A = "INF000A01016"
ISIN_B = "INF000B01014"

# CAMS, one fund house's layout: the scheme heading carries the ISIN, each row is
# date, kind, amount, NAV, price, units, balance; the stamp duty follows on its own line.
CAMS_ROWS = [
    "Account Statement Statement Date : 05-Dec-2026",
    "Folio Number : 1100223344",
    "(01-Dec-2026 till 05-Dec-2026)",
    "PORTFOLIO SUMMARY",
    "Sample Nifty Index Fund - Direct Plan - Growth 05-Dec-2026 12.5000 1,050.000 13,125.00"
    " 12,000.00 0.00",
    "Sample Nifty Index Fund - Direct Plan - Growth - ISIN - " + ISIN_A + " NAV Rs. 12.5000",
    "Date Type of Transaction Amount (Rs.) NAV (Rs.) Price (Rs.) Units Balance Units",
    "Opening Balance as on 01/12/2026 970.000",
    "03-Dec-2026 SIP Purchase-BSE - Instalment No - 7/120 999.95 12.4994 12.4994 80.000 1,050.000",
    "Gross Amount: Rs.1000/-; Stamp Duty charges Levied 0.05",
    "Current Cost : 12,000.00 Lien / Lock Units :0.000 Available Units : 1,050.000",
]

# CAMS, another fund house: folio and ISIN on one line, the scheme on the next; a second page repeats
# the opening balance.
SPLIT_ROWS = [
    "STATEMENT OF ACCOUNT",
    "From 01-APR-2026 To 30-SEP-2026",
    "Folio Number : 22334455 ISIN : " + ISIN_B + " Statement Date : 30-Sep-2026",
    "AB123C Sample Gilt Fund Direct Growth NAV as on 30/09/2026 : 60.0000",
    "Date Transaction Type Amount NAV Price Number of Units Balance Units",
    "Opening Balance 100.000",
    "08/08/2026 Purchase - Systematic-BSE - Instalment No - 5/120-Exchange 499.98 59.9976"
    " 59.99 8.334 108.334",
    "Gross Amount: Rs.500/-; Stamp Duty Charges Levied 0.02",
    "... continued on next page",
    "FOLIO NUMBER : 22334455",
    "Opening Balance 100.000",
    "08/09/2026 Purchase - Systematic-BSE - Instalment No - 6/120-Exchange 499.98 61.0000"
    " 61.00 8.196 116.530",
    "Gross Amount: Rs.500/-; Stamp Duty Charges Levied 0.02",
]

# KFintech: date, NAV date, kind, amount, NAV, load, price, units, balance;
# a "Gross" line before each row carries only the gross amount.
KFIN_ROWS = [
    "Account Statement",
    "Statement Date : 05 Nov 2026",
    "Folio Number : 99887766554",
    "PAN KYC Status",
    "Primary Holder ABCPE1234F Compliant",
    "Scheme : Sample Flexi Cap Fund-Direct Plan Growth-Growth (SF-DG-G)- ISIN : " + ISIN_A,
    "Date Nav Date Transaction Type Amount (Rs) NAV (Rs) *Load (Rs) Price (Rs) Units Balance",
    "02/10/2026 02/10/2026 Gross Systematic Investment 2,000.00",
    "02/10/2026 02/10/2026 Net Systematic Investment (12/Perpetual) 1,999.90 100.0000 0.0000"
    " 100.0000 19.999 19.999",
    "Existing Folio with SIP",
    "03/11/2026 03/11/2026 Gross Systematic Investment 2,000.00",
    "03/11/2026 03/11/2026 Net Systematic Investment (13/Perpetual) 1,999.90 99.9950 0.0000"
    " 99.9950 20.000 39.999",
]

# KFintech, another fund house: the folio's first purchase comes before the period's opening balance,
# the row has no date of its own ("NAV Dt:" with the date on the next line), and the stamp
# duty is printed before the row it belongs to.
LATE_OPENING_ROWS = [
    "Statement of Account",
    "Folio No. 55443322110",
    "Transaction Details",
    "SAMPLE GOLD FUND OF FUND - DIRECT PLAN- ISIN : " + ISIN_B,
    "NAV Date Transaction Description Amount NAV Price Units Charges Balance Units",
    "Net Systematic Investment (NAV Dt: 1,999.90 20.0000 20.0000 99.995 0.1000 99.995",
    "01/04/2026)",
    "(1/9999)",
    "New Purchase with SIP",
    "01/04/2026 Gross Systematic Investment (NAV Dt: 2,000.00",
    "01/04/2026)",
    "Stamp Duty @ 0.005 % 0.10",
    "Opening Balance 300.000",
    "02/11/2026 Gross Systematic Investment (NAV Dt: 2,000.00",
    "02/11/2026)",
    "Stamp Duty @ 0.005 % 0.10",
    "Net Systematic Investment (NAV Dt: 1,999.90 25.0000 25.0000 79.996 0.1000 379.996",
    "02/11/2026)",
]


def test_cams_statement_rows() -> None:
    fm = fundmail.read_lines(CAMS_ROWS)
    assert fm.folio == "1100223344" and fm.pan is None
    assert len(fm.txns) == 1
    t = fm.txns[0]
    assert (t.isin, t.on, t.type) == (ISIN_A, date(2026, 12, 3), "PURCHASE_SIP")
    assert (t.amount, t.price, t.units, t.balance) == (
        Decimal("999.95"),
        Decimal("12.4994"),
        Decimal("80.000"),
        Decimal("1050.000"),
    )
    assert t.stamp == Decimal("0.05")
    assert t.name == "Sample Nifty Index Fund - Direct Plan - Growth"
    assert fm.warnings == []


def test_cams_statement_with_a_repeated_opening_balance() -> None:
    fm = fundmail.read_lines(SPLIT_ROWS)
    assert [(t.on, t.units, t.balance) for t in fm.txns] == [
        (date(2026, 8, 8), Decimal("8.334"), Decimal("108.334")),
        (date(2026, 9, 8), Decimal("8.196"), Decimal("116.530")),
    ]
    assert fm.txns[0].name == "Sample Gilt Fund Direct Growth"
    assert all(t.stamp == Decimal("0.02") for t in fm.txns)
    assert fm.warnings == []


def test_kfintech_statement_rows_and_pan() -> None:
    fm = fundmail.read_lines(KFIN_ROWS)
    assert fm.pan == "ABCPE1234F"
    assert [(t.on, t.amount, t.price, t.units) for t in fm.txns] == [
        (date(2026, 10, 2), Decimal("1999.90"), Decimal("100.0000"), Decimal("19.999")),
        (date(2026, 11, 3), Decimal("1999.90"), Decimal("99.9950"), Decimal("20.000")),
    ]
    assert fm.warnings == []


def test_kfintech_layout_with_late_opening_rows_dates_and_stamp_duty() -> None:
    fm = fundmail.read_lines(LATE_OPENING_ROWS)
    assert [(t.on, t.units, t.balance, t.stamp) for t in fm.txns] == [
        (date(2026, 4, 1), Decimal("99.995"), Decimal("99.995"), Decimal("0.10")),
        (date(2026, 11, 2), Decimal("79.996"), Decimal("379.996"), Decimal("0.10")),
    ]
    assert fm.warnings == []


def test_units_that_dont_add_up_are_reported() -> None:
    rows = list(SPLIT_ROWS)
    rows[11] = rows[11].replace("116.530", "117.530")
    fm = fundmail.read_lines(rows)
    assert len(fm.txns) == 2 and fm.warnings


def test_a_redemption_takes_units_out() -> None:
    rows = CAMS_ROWS[:8] + [
        "04-Dec-2026 Redemption 1,250.00 12.5000 12.5000 100.000 870.000",
    ]
    t = fundmail.read_lines(rows).txns[0]
    assert (t.type, t.units, t.amount) == ("REDEMPTION", Decimal("-100.000"), Decimal("1250.00"))


def test_no_folio_is_not_a_fund_statement() -> None:
    with pytest.raises(fundmail.FundMailError):
        fundmail.read_lines(["Notice of postal ballot", "Units of the scheme"])


def test_classified_as_a_fund_statement() -> None:
    text = "\n".join(CAMS_ROWS)
    got = classify.classify(
        sender="statements@example-registrar.test",
        filename="statement.pdf",
        subject="Account statement",
        text=text,
        rules=[],
        accounts=[],
    )
    assert got.kind == "fund_statement"
    bank = "Statement of Account\nSavings Account\nOpening Balance 1,000.00 Closing Balance 900.00"
    got = classify.classify(
        sender="alerts@example-bank.test",
        filename="statement.pdf",
        subject="",
        text=bank,
        rules=[],
        accounts=[],
    )
    assert got.kind == "bank_statement"


# --- into the ledger ------------------------------------------------------------------------


@pytest.fixture
def db(client: TestClient) -> Iterator[Session]:
    with client.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        yield s


def _held(s: Session, isin: str, units: str, on: date) -> tuple[Account, Instrument]:
    """A mutual fund account as a CAS makes it, holding one fund."""
    acc = s.scalar(select(Account).where(Account.external_key == "mf:sample"))
    if acc is None:
        acc = Account(
            name="Mutual funds",
            kind="investment",
            tracking="holdings",
            institution="MF folios (via CAS)",
            external_key="mf:sample",
        )
        s.add(acc)
    inst = Instrument(isin=isin, kind="mf", name="Sample fund", asset_class="equity")
    s.add(inst)
    s.flush()
    s.add(
        Holding(
            account_id=acc.id,
            instrument_id=inst.id,
            folio=cas.folio_tag("1100223344"),
            as_of=on,
            units_e6=int(Decimal(units) * E6),
            price_e6=12 * E6,
            value_paise=0,
        )
    )
    s.flush()
    return acc, inst


def _upload(c: TestClient, name: str, data: bytes) -> dict[str, object]:
    r = c.post(
        "/api/documents",
        files=[("files", (name, io.BytesIO(data), "application/pdf"))],
        headers=CSRF,
    )
    assert r.status_code == 201, r.text
    assert c.app.state.runner.wait_idle()  # type: ignore[attr-defined]
    out: dict[str, object] = r.json()[0]
    return out


def test_statement_on_arrival_adds_the_purchase_once(
    logged_in: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(logged_in.app.state.settings, "auto_import_cas", True)  # type: ignore[attr-defined]
    acc, inst = _held(db, ISIN_A, "1050", date(2026, 12, 31))
    db.commit()
    up = _upload(logged_in, "statement.pdf", make_pdf(CAMS_ROWS))
    doc = db.get(Document, up["document_id"])
    assert doc is not None and doc.kind == "fund_statement" and doc.status == "filed"
    db.rollback()
    rows = list(db.scalars(select(InvestmentTxn).order_by(InvestmentTxn.id)))
    assert [(r.type, r.units_e6, r.amount_paise, r.source) for r in rows] == [
        ("PURCHASE_SIP", 80 * E6, 99_995, "rta_mail"),
        ("STAMP_DUTY_TAX", None, 5, "rta_mail"),
    ]
    assert rows[0].account_id == acc.id and rows[0].folio == cas.folio_tag("1100223344")
    imp = db.scalar(select(CasImport).where(CasImport.document_id == doc.id))
    assert imp is not None and imp.file_type == "FUND_MAIL" and imp.txns == 2

    # The same purchase in another mail (a confirmation) adds nothing.
    again = [*CAMS_ROWS, "Thank you for investing"]
    _upload(logged_in, "confirmation.pdf", make_pdf(again))
    db.rollback()
    assert len(list(db.scalars(select(InvestmentTxn)))) == 2


def test_a_detailed_cas_takes_the_place_of_mailed_rows(db: Session) -> None:
    acc, inst = _held(db, ISIN_A, "1050", date(2026, 12, 31))
    db.commit()
    importer.apply_fund_mail(db, fundmail.read_lines(CAMS_ROWS), None)
    db.commit()
    result = cas.CasResult(
        "CAMS",
        "DETAILED",
        date(2026, 12, 1),
        date(2026, 12, 31),
        [
            cas.CasAccount(
                key="mf:sample",
                kind="mf",
                name="Mutual funds",
                institution="CAMS / KFintech",
                mask=None,
                value=Decimal(0),
                txns=[
                    cas.CasTxn(
                        isin=ISIN_A,
                        folio=cas.folio_tag("1100223344"),
                        on=date(2026, 12, 3),
                        type="PURCHASE_SIP",
                        description="SIP Purchase-BSE - Instalment No - 7/120",
                        units=Decimal("80.000"),
                        price=Decimal("12.4994"),
                        amount=Decimal("999.95"),
                        balance=Decimal("1050.000"),
                    ),
                    cas.CasTxn(
                        isin=ISIN_A,
                        folio=cas.folio_tag("1100223344"),
                        on=date(2026, 12, 3),
                        type="STAMP_DUTY_TAX",
                        description="*** Stamp Duty ***",
                        units=None,
                        price=None,
                        amount=Decimal("0.05"),
                        balance=None,
                    ),
                ],
            )
        ],
        [],
    )
    importer.apply(db, result, None)
    db.commit()
    rows = list(db.scalars(select(InvestmentTxn).order_by(InvestmentTxn.id)))
    assert [(r.type, r.source) for r in rows] == [
        ("PURCHASE_SIP", "cas"),
        ("STAMP_DUTY_TAX", "cas"),
    ]
    assert rows[0].description.startswith("SIP Purchase-BSE")


def test_two_accounts_with_the_fund_go_by_the_closing_balance(db: Session) -> None:
    mf, inst = _held(db, ISIN_A, "1050", date(2026, 12, 31))
    broker = Account(name="Broker", kind="investment", tracking="holdings", external_key="b:1")
    db.add(broker)
    db.flush()
    db.add(
        Holding(
            account_id=broker.id,
            instrument_id=inst.id,
            folio="",
            as_of=date(2026, 12, 31),
            units_e6=40 * E6,
            price_e6=12 * E6,
            value_paise=0,
        )
    )
    db.commit()
    fm = fundmail.read_lines(CAMS_ROWS)
    fm.folio = "9988776655"  # a folio neither account names
    fm.txns[0].balance = Decimal("40.000")
    importer.apply_fund_mail(db, fm, None)
    db.commit()
    row = db.scalar(select(InvestmentTxn).where(InvestmentTxn.type == "PURCHASE_SIP"))
    assert row is not None and row.account_id == broker.id


def test_old_registrar_mail_is_filed_again_once(logged_in: TestClient, db: Session) -> None:
    _held(db, ISIN_A, "1050", date(2026, 12, 31))
    db.commit()
    up = _upload(logged_in, "statement.pdf", make_pdf(CAMS_ROWS))
    doc = db.get(Document, up["document_id"])
    assert doc is not None
    # As it was kept before hisaab could read these: "other", from the registrar.
    doc.kind, doc.institution, doc.classified_by = "other", "CAMS", "builtin:registrar"
    for r in db.scalars(select(InvestmentTxn)):
        db.delete(r)
    db.execute(CasImport.__table__.delete())
    db.commit()
    vault = logged_in.app.state.vault  # type: ignore[attr-defined]
    assert importer.refile_fund_mail(db, vault, None) == 1
    assert importer.refile_fund_mail(db, vault, None) == 0
    assert db.get(AppMeta, importer.REFILED) is not None
    summary = importer.import_pending(db, vault, None)
    assert summary.fund_mails == 1
    assert db.scalar(select(InvestmentTxn).where(InvestmentTxn.type == "PURCHASE_SIP"))
