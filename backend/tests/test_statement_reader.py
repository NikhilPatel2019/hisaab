"""M5: reading bank and card statement PDFs. Every statement here is made up in the test."""

from __future__ import annotations

import io
import socket
from dataclasses import replace
from datetime import date

import pytest

from hisaab.statements import checkcmd, formats
from hisaab.statements.check import check
from hisaab.statements.engine import _amount_text, build, read_table
from hisaab.statements.formats import generic
from hisaab.statements.model import Statement, amount_of
from hisaab.statements.words import Line, ScanError, StatementError, Word, read_pages

from .statement_pdfs import (
    BANK_FORMATS,
    CARD_FORMATS,
    Item,
    Printed,
    Spec,
    Txn,
    blank_scan,
    inr,
    november_bank,
    november_card,
    render,
    statement_pdf,
)


def read(fmt: str, spec: Spec, password: str = "") -> Statement:
    data = statement_pdf(fmt, spec, password=password or None)
    pages = read_pages(data, password, encrypted=bool(password))
    return formats.read(pages, "card" if fmt in CARD_FORMATS else "bank", None)


def spec_for(fmt: str) -> Spec:
    return november_card() if fmt in CARD_FORMATS else november_bank()


# --- every format, row for row ---------------------------------------------------------------


@pytest.mark.parametrize("fmt", BANK_FORMATS + CARD_FORMATS)
def test_each_format_reads_every_row_and_adds_up(fmt: str) -> None:
    spec = spec_for(fmt)
    s = read(fmt, spec)
    assert s.format == fmt and s.format != "generic"
    assert [(r.posted_on, r.amount_paise) for r in s.rows] == [(t.on, t.amount) for t in spec.txns]
    # Long narrations wrap onto a second (or third) line and come back joined.
    for t, r in zip(spec.txns, s.rows, strict=True):
        assert r.description.endswith(t.desc), (t.desc, r.description)
    assert s.mask == spec.mask
    assert (s.period_start, s.period_end) == (spec.start, spec.end)
    assert s.pages > 1  # the table breaks across pages mid-way
    c = check(s)
    assert c.ok and c.checked, c.message


@pytest.mark.parametrize("fmt", BANK_FORMATS)
def test_bank_balances_and_references(fmt: str) -> None:
    spec = november_bank()
    s = read(fmt, spec)
    assert s.opening_paise in (None, spec.opening)
    c = check(s)
    assert (c.opening_paise, c.closing_paise) == (
        spec.opening,
        spec.opening + sum(t.amount for t in spec.txns),
    )
    # Two identical ₹20 teas on the same day are two rows, not one.
    teas = [r for r in s.rows if "TEA STALL" in r.description]
    assert len(teas) == 2 and teas[0].amount_paise == teas[1].amount_paise == -2000


@pytest.mark.parametrize("fmt", CARD_FORMATS)
def test_card_summary_due_date_and_foreign_spend(fmt: str) -> None:
    spec = november_card()
    s = read(fmt, spec)
    owed = spec.opening - sum(t.amount for t in spec.txns)
    assert s.total_due_paise == owed == 1_966_350
    assert s.previous_balance_paise == spec.opening
    assert (s.minimum_due_paise, s.due_date, s.credit_limit_paise) == (
        150_000,
        date(2026, 12, 2),
        20_000_000,
    )
    usd = next(r for r in s.rows if "USD" in r.description)
    assert usd.amount_paise == -101_050  # the rupee amount, not the dollars
    refund = next(r for r in s.rows if r.description.startswith("REFUND"))
    assert refund.amount_paise == 49_900  # "Cr" means money back onto the card


def test_amounts_with_markers() -> None:
    assert amount_of("1,23,456.78") == 12_345_678
    assert amount_of("1,234.00 Dr") == -123_400
    assert amount_of("1,234.00 Cr") == 123_400
    assert amount_of("1,234.00CR") == 123_400
    assert amount_of("-50.25") == -5_025
    assert amount_of("nonsense") is None


@pytest.mark.parametrize("fmt", ["hdfc-savings", "sbi-card"])
def test_the_generic_reader_handles_a_layout_it_has_not_seen(fmt: str) -> None:
    spec = spec_for(fmt)
    kind = "card" if fmt in CARD_FORMATS else "bank"
    pages = read_pages(statement_pdf(fmt, spec))
    template = generic.template_for(pages.lines, kind)
    assert template is not None
    s = build(template, pages)
    assert s.format == "generic"
    assert [(r.posted_on, r.amount_paise) for r in s.rows] == [(t.on, t.amount) for t in spec.txns]
    assert check(s).ok


# --- the paisa check -------------------------------------------------------------------------


def _bank_with(alter: object) -> Spec:
    return replace(november_bank(), alter=alter)


def test_one_paisa_off_is_caught_and_names_the_row() -> None:
    def off_by_one(rows: list[Printed]) -> list[Printed]:
        rows[4] = replace(rows[4], amount=rows[4].amount - 1)
        return rows

    for fmt in BANK_FORMATS:
        c = check(read(fmt, _bank_with(off_by_one)))
        assert c.checked and not c.ok, fmt
        assert c.row == 5 and "Row 5" in c.message and abs(c.diff_paise or 0) == 1, (fmt, c)


def test_a_missing_row_is_caught() -> None:
    def drop(rows: list[Printed]) -> list[Printed]:
        return rows[:3] + rows[4:]

    for fmt in BANK_FORMATS:
        c = check(read(fmt, _bank_with(drop)))
        assert c.checked and not c.ok, fmt


def test_a_swapped_sign_is_caught() -> None:
    def flip(rows: list[Printed]) -> list[Printed]:
        rows[1] = replace(rows[1], amount=-rows[1].amount)
        return rows

    for fmt in BANK_FORMATS:
        c = check(read(fmt, _bank_with(flip)))
        assert c.checked and not c.ok and c.row == 2, (fmt, c)


@pytest.mark.parametrize("fmt", CARD_FORMATS)
def test_a_card_whose_rows_dont_reach_the_total_due(fmt: str) -> None:
    one_paisa = replace(november_card(), alter_facts={"total": 1})
    c = check(read(fmt, one_paisa))
    assert c.checked and not c.ok and abs(c.diff_paise or 0) == 1

    def drop(rows: list[Printed]) -> list[Printed]:
        return rows[1:]

    c = check(read(fmt, replace(november_card(), alter=drop)))
    assert c.checked and not c.ok

    def flip(rows: list[Printed]) -> list[Printed]:
        rows[2] = replace(rows[2], amount=-rows[2].amount)
        return rows

    c = check(read(fmt, replace(november_card(), alter=flip)))
    assert c.checked and not c.ok


# --- what can't be read ----------------------------------------------------------------------


def test_a_scan_is_told_apart() -> None:
    with pytest.raises(ScanError):
        read_pages(blank_scan())


def test_not_a_statement_at_all() -> None:
    from .pdfs import make_pdf

    pages = read_pages(make_pdf(["A letter about nothing in particular", "Regards", "Someone"]))
    with pytest.raises(StatementError):
        formats.read(pages, "bank", None)


def test_password_protected_statement() -> None:
    spec = november_bank()
    s = read("hdfc-savings", spec, password="Plum-Kite-77")
    assert len(s.rows) == len(spec.txns) and check(s).ok
    locked = statement_pdf("hdfc-savings", spec, password="Plum-Kite-77")
    with pytest.raises(StatementError) as err:
        read_pages(locked, "wrong-guess", encrypted=True)
    assert "wrong-guess" not in str(err.value) and "Plum-Kite-77" not in str(err.value)


def test_parsing_never_touches_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []

    class NoSocket:
        def __init__(self, *a: object, **k: object) -> None:
            calls.append(a)
            raise OSError("no network while reading statements")

    monkeypatch.setattr(socket, "socket", NoSocket)
    monkeypatch.setattr(socket, "create_connection", NoSocket)
    for fmt in BANK_FORMATS + CARD_FORMATS:
        s = read(fmt, spec_for(fmt))
        assert check(s).ok
        checkcmd.run(statement_pdf(fmt, spec_for(fmt)), "", io.StringIO(), layout=True)
    assert calls == []


# --- statement-check -------------------------------------------------------------------------


def _secrets(spec: Spec) -> list[str]:
    """Everything statement-check must never print: narrations, amounts, digits, dates."""
    out = [spec.mask, inr(spec.opening), "2026"]
    for t in spec.txns:
        out += [w for w in t.desc.split() if len(w) >= 5]
        out.append(inr(abs(t.amount)))
        if t.ref:
            out.append(t.ref)
    return out


@pytest.mark.parametrize("fmt", BANK_FORMATS + CARD_FORMATS)
def test_statement_check_says_only_safe_things(fmt: str) -> None:
    spec = spec_for(fmt)
    out = io.StringIO()
    code = checkcmd.run(statement_pdf(fmt, spec), "", out, layout=True)
    text = out.getvalue()
    assert code == checkcmd.EXIT_OK, text
    assert (
        f"Format     {fmt} v{formats.BY_NAME[fmt].version}" in text
        and "✓ Adds up to the paisa." in text
    )
    assert f"Rows       {len(spec.txns)}" in text
    vocab = checkcmd._vocabulary()
    leaked = [s for s in _secrets(spec) if s in text and s.upper() not in vocab]
    assert leaked == [], leaked


def test_statement_check_verdicts() -> None:
    def off(rows: list[Printed]) -> list[Printed]:
        rows[0] = replace(rows[0], amount=rows[0].amount + 1)
        return rows

    out = io.StringIO()
    bad = statement_pdf("sbi-savings", _bank_with(off))
    assert checkcmd.run(bad, "", out) == checkcmd.EXIT_DOESNT_ADD_UP
    assert "✗ Row 1" in out.getvalue()

    out = io.StringIO()
    assert checkcmd.run(blank_scan(), "", out) == checkcmd.EXIT_UNREADABLE
    assert "scan" in out.getvalue()

    out = io.StringIO()
    assert checkcmd.run(b"not a pdf", "", out) == checkcmd.EXIT_UNREADABLE

    locked = statement_pdf("axis-card", november_card(), password="Owl-Moon-3")
    assert checkcmd.needs_password(locked)
    out = io.StringIO()
    assert checkcmd.run(locked, "Owl-Moon-3", out, kind="card") == checkcmd.EXIT_OK
    assert "Owl-Moon-3" not in out.getvalue()


def test_a_single_row_statement_still_reads() -> None:
    spec = Spec(
        txns=[Txn(date(2026, 11, 3), "NEFT CR-SAMPLE PAYER", 100_000, "N1")],
        start=date(2026, 11, 1),
        end=date(2026, 11, 30),
        opening=50_000,
    )
    for fmt in BANK_FORMATS:
        s = read(fmt, spec)
        assert [r.amount_paise for r in s.rows] == [100_000] and check(s).ok, fmt


def test_a_date_run_into_the_next_word_still_starts_a_row() -> None:
    # Seen in a real ICICI statement: the date and the mode with no space between them.
    fmt = "icici-savings"
    spec = replace(november_bank(), glued=True)
    s = read(fmt, spec)
    assert [(r.posted_on, r.amount_paise) for r in s.rows] == [(t.on, t.amount) for t in spec.txns]
    assert check(s).ok


@pytest.mark.parametrize(("off", "adds_up"), [(50, True), (150, False)])
def test_hdfc_card_total_rounded_to_the_rupee(off: int, adds_up: bool) -> None:
    spec = replace(november_card(), alter_facts={"total": off})  # 19,663.50 printed as 19,664
    s = read("hdfc-card", spec)
    assert check(s).ok is adds_up
    if adds_up:
        assert s.total_due_paise == 1_966_350  # what's owed, to the paisa


def test_summary_labels_set_over_two_lines() -> None:
    s = read("hdfc-card", replace(november_card(), stacked=True))
    assert s.previous_balance_paise == 1_500_000 and s.total_due_paise == 1_966_350
    assert s.credits_paise is not None and s.debits_paise is not None
    c = check(s)
    assert c.ok and c.checked, c.message


@pytest.mark.parametrize("fmt", CARD_FORMATS)
def test_a_side_panel_beside_the_rows_is_left_out(fmt: str) -> None:
    spec = replace(november_card(), sidebar=True)
    s = read(fmt, spec)
    assert [(r.posted_on, r.amount_paise) for r in s.rows] == [(t.on, t.amount) for t in spec.txns]
    assert not any("3.5%" in r.description for r in s.rows)
    assert check(s).ok


def test_the_money_not_a_points_figure_before_it() -> None:
    def w(text: str, x: float) -> Word:
        return Word(text=text, x0=x, x1=x + 20, top=0, bottom=8)

    assert _amount_text([w("12", 450), w("1,234.50", 520)]) == "1,234.50"
    assert _amount_text([w("+", 500), w("C1,000.00", 510), w("l", 560)]) == "+1,000.00"
    assert _amount_text([w("450.00", 520), w("CR", 560)]) == "450.00 CR"


def test_a_numbered_table_with_units_in_its_header() -> None:
    """A serial-number column before the date, a date in three words, and "(Dr.)"/"(Cr.)" set
    after the column names, with amounts right-aligned past them: positions only, made up."""

    def line(top: float, *words: tuple[str, float, float]) -> Line:
        return Line(page=1, top=top, words=[Word(t, a, b, top, top + 8) for t, a, b in words])

    header = line(
        100,
        ("#", 38, 44),
        ("Date", 75, 95),
        ("Description", 124, 170),
        ("Withdrawal", 355, 398),
        ("(Dr.)", 400, 420),
        ("Deposit", 429, 458),
        ("(Cr.)", 460, 480),
        ("Balance", 498, 530),
    )
    debit = line(
        114,
        ("1", 38, 42),
        ("02", 70, 78),
        ("Nov", 79, 92),
        ("2026", 93, 110),
        ("SAMPLE", 124, 150),
        ("1,000.00", 401, 438),
        ("-", 485, 488),
        ("9,000.00", 536, 573),
    )
    credit = line(
        128,
        ("2", 38, 42),
        ("03", 70, 78),
        ("Nov", 79, 92),
        ("2026", 93, 110),
        ("SAMPLE", 124, 150),
        ("-", 416, 419),
        ("500.00", 457, 487),
        ("9,500.00", 536, 573),
    )
    template = generic.template_for([header, debit, credit], "bank")
    assert template is not None
    rows = read_table(template, [header, debit, credit]).rows
    assert [(r.posted_on, r.amount_paise, r.balance_paise) for r in rows] == [
        (date(2026, 11, 2), -100_000, 900_000),
        (date(2026, 11, 3), 50_000, 950_000),
    ]


def _netbanking_pdf() -> bytes:
    """ICICI's net-banking download, laid out like the real one; every figure is made up."""
    head = [
        Item(
            84,
            99,
            "Statement of Transactions in Account no. 000101234321 in INR for the period"
            " June 30, 2024 - September 30, 2024",
        ),
        Item(20, 130, "SAMPLE HOLDER"),
        Item(60, 217, "Transaction"),
        Item(399, 217, "Withdrawal"),
        Item(474, 217, "Deposit"),
        Item(532, 217, "Balance"),
        Item(24, 222, "S No."),
        Item(122, 222, "Cheque Number"),
        Item(247, 222, "Transaction Remarks"),
        Item(74, 227, "Date"),
        Item(396, 227, "Amount (INR)"),
        Item(462, 227, "Amount (INR)"),
        Item(538, 227, "(INR)"),
    ]
    # (serial, date, remarks lines, withdrawal, deposit, balance); remarks start 5pt above.
    rows = [
        (
            1,
            "30.06.2024",
            ["Credit trxn", "000101234321:Int.Pd:30-03-2024 to 29-06-2024"],
            None,
            "92.00",
            "1,092.00",
        ),
        (
            2,
            "03.07.2024",
            ["Fund transfer", "INF/000100000001/Salary June 2024"],
            None,
            "50,000.00",
            "51,092.00",
        ),
        (
            3,
            "10.07.2024",
            ["CORNER CHAI", "UPI/cornerchai@okaxis/UPI", "Payment//4190000001/"],
            "120.00",
            None,
            "50,972.00",
        ),
    ]
    items = list(head)
    top = 247.0
    for n, day, remarks, out, into, bal in rows:
        items.append(Item(192, top - 5, remarks[0]))
        items += [Item(30, top, str(n)), Item(61, top, day), Item(571, top, bal, "R")]
        if out:
            items.append(Item(453, top, out, "R"))
        if into:
            items.append(Item(519, top, into, "R"))
        for k, more in enumerate(remarks[1:]):
            items.append(Item(192, top + 5 + 10 * k, more))
        top += 10 * len(remarks) + 10
    items += [
        Item(230, top + 80, "www.example.bank Dial your Bank 1800-000-0000"),
        Item(19, top + 110, "Sincerly,"),
        Item(196, top + 140, "Legends for transactions in your Account Statement"),
    ]
    return render([items])


def test_icici_netbanking_download_reads_remarks_above_and_below() -> None:
    s = formats.read(read_pages(_netbanking_pdf()), "bank", "ICICI Bank")
    assert s.format == "icici-savings-netbanking"
    assert [(r.posted_on, r.amount_paise) for r in s.rows] == [
        (date(2024, 6, 30), 9_200),
        (date(2024, 7, 3), 5_000_000),
        (date(2024, 7, 10), -12_000),
    ]
    assert s.rows[0].description.startswith("Credit trxn 000101234321:Int.Pd")
    assert s.rows[1].description == "Fund transfer INF/000100000001/Salary June 2024"
    assert s.rows[2].description == "CORNER CHAI UPI/cornerchai@okaxis/UPI Payment//4190000001/"
    assert (s.period_start, s.period_end) == (date(2024, 6, 30), date(2024, 9, 30))
    assert s.mask == "4321"
    assert check(s).ok


def _sbi_estatement() -> bytes:
    """SBI's emailed statement for a period: a relationship summary page first, then the table
    with its headings drawn rather than written (only "Balance" is text), each row's narration
    starting on a line just above its date. Everything here is made up."""
    opening = 25_000_00
    rows = [
        ("02/11/2026", "DEP TFR", "IMPS/600000000001/SAMPLE EMPLOYER", "SALARY", 60_000_00),
        ("05/11/2026", "DEBIT ACHDr", "NACH000000000001 Sample Fund", "", -2_500_00),
        ("09/11/2026", "WDL TFR", "UPI/DR/600000000002/Corner", "Chai/okaxis/Tran", -20_00),
        ("25/11/2026", "INTEREST CREDIT", "", "", 123_45),
    ]
    first = [
        Item(30, 20, "Welcome:"),
        Item(30, 100, "Balance(Rs.) Balance(Rs.) Balance(Rs.)"),
        Item(30, 504, "SB( 01) 1,23,456.78"),
    ]
    second = [
        Item(30, 92, "State Bank of India"),
        Item(348, 276, "Account Number : 00000004321"),
        Item(203, 487, "Statement From : 01-11-2026 to 30-11-2026"),
        Item(514, 536, "Balance"),
    ]
    third = [Item(514, 31, "Balance")]
    bal, top, page = opening, 566.0, second
    for n, (day, lead, desc, more, amount) in enumerate(rows):
        if n == 2:
            page, top = third, 65.0
        bal += amount
        if desc:
            page.append(Item(138, top, lead))
        else:
            desc = lead  # a one-line row: the narration sits on the date line
        page += [
            Item(27, top + 7, day),
            Item(82, top + 7, day),
            Item(138, top + 7, desc),
            Item(304, top + 7, "-"),
            Item(383, top + 7, inr(-amount), "R") if amount < 0 else Item(366, top + 7, "-"),
            Item(465, top + 7, inr(amount), "R") if amount > 0 else Item(446, top + 7, "-"),
            Item(551, top + 7, inr(bal), "R"),
        ]
        if more:
            page.append(Item(138, top + 19, more))
        top += 30
    page += [
        Item(187, top + 40, "Statement Summary : 01-11-2026 To 30-11-2026"),
        Item(22, top + 68, "Brought Forward ( ) Dr Count Cr Count"),
        Item(460, top + 68, "Closing Balance ( )"),
        Item(103, top + 97, inr(opening) + "CR", "R"),
        Item(546, top + 97, inr(bal) + "CR", "R"),
        Item(
            30,
            top + 140,
            "This is a computer generated statement and does not require a signature.",
        ),
    ]
    for n, p in enumerate((second, third), start=1):
        p.append(Item(260, 750, f"Page no. {n}"))
    return render([first, second, third])


def test_sbi_estatement_with_headings_drawn_not_written() -> None:
    pages = read_pages(_sbi_estatement())
    s = formats.read(pages, "bank", "State Bank of India")
    assert s.format == "sbi-savings-estatement"
    assert [(r.posted_on, r.amount_paise) for r in s.rows] == [
        (date(2026, 11, 2), 60_000_00),
        (date(2026, 11, 5), -2_500_00),
        (date(2026, 11, 9), -20_00),
        (date(2026, 11, 25), 123_45),
    ]
    # The line above the date starts the row's narration; the one below carries it on.
    assert s.rows[0].description == "DEP TFR IMPS/600000000001/SAMPLE EMPLOYER SALARY"
    assert s.rows[2].description == "WDL TFR UPI/DR/600000000002/Corner Chai/okaxis/Tran"
    assert s.rows[3].description == "INTEREST CREDIT"
    # Period and account number come from the statement page, after the summary page.
    assert (s.period_start, s.period_end) == (date(2026, 11, 1), date(2026, 11, 30))
    assert s.mask == "4321"
    assert (s.opening_paise, s.closing_paise) == (25_000_00, 25_000_00 + 57_603_45)
    assert check(s).ok
