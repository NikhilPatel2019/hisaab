"""M5: statements from the Postbox into the ledger. Every statement here is made up in the test."""

from __future__ import annotations

import io
import json
import logging
from collections import Counter
from dataclasses import replace
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from hisaab.config import Settings
from hisaab.models import Transaction

from .conftest import CSRF
from .statement_pdfs import Printed, Spec, Txn, inr, november_bank, november_card, statement_pdf


@pytest.fixture(autouse=True)
def read_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uploads would read statements in the background; these tests read them in the request."""
    monkeypatch.setattr("hisaab.docs.api.kick_cas_import", lambda _r, _db: None)


def upload(c: TestClient, name: str, data: bytes) -> dict[str, Any]:
    r = c.post(
        "/api/documents",
        files=[("files", (name, io.BytesIO(data), "application/pdf"))],
        headers=CSRF,
    )
    assert r.status_code == 201, r.text
    out: dict[str, Any] = r.json()[0]
    return out


def read(c: TestClient, doc_id: int) -> dict[str, Any]:
    r = c.post("/api/statements/read", json={"document_id": doc_id}, headers=CSRF)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


def auto_post(c: TestClient, on: bool = True) -> None:
    c.app.state.settings.auto_import_statements = on  # type: ignore[attr-defined]


def account(c: TestClient, name: str, kind: str = "bank", mask: str | None = None) -> int:
    body: dict[str, Any] = {"name": name, "kind": kind}
    if mask:
        body["mask"] = mask
    r = c.post("/api/accounts", json=body, headers=CSRF)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def ledger(c: TestClient, account_id: int) -> list[dict[str, Any]]:
    r = c.get("/api/transactions", params={"account_id": account_id, "limit": 500})
    assert r.status_code == 200, r.text
    items: list[dict[str, Any]] = r.json()["items"]
    return items


def balance(c: TestClient, account_id: int) -> int:
    return int(c.get(f"/api/accounts/{account_id}").json()["balance_paise"])


def december_bank(mask: str = "4321") -> Spec:
    """The month after november_bank, opening where November closed. Rows before 6 December,
    so balances "today" include them."""
    nov = november_bank(mask)
    opening = nov.opening + sum(t.amount for t in nov.txns)
    txns = [
        Txn(date(2026, 12, 1), "UPI/MILK BOOTH/dec 621100001111", -6000, "621100001111"),
        Txn(date(2026, 12, 3), "NEFT CR-SAMPLE EMPLOYER PVT LTD-SALARY DEC 2026", 8500000, "N3122"),
        Txn(date(2026, 12, 4), "UPI/BOOK SHOP/novels 622200002222", -89900, "622200002222"),
    ]
    return Spec(
        txns=txns, start=date(2026, 12, 1), end=date(2026, 12, 31), mask=mask, opening=opening
    )


def csv_of(spec: Spec, shift: dict[int, int] | None = None, rename: bool = True) -> str:
    """The same month as the bank's CSV export: different narration text, some value dates."""
    shift = shift or {}
    lines = ["Date,Narration,Chq./Ref.No.,Withdrawal Amt.,Deposit Amt.,Closing Balance"]
    bal = spec.opening
    for i, t in enumerate(spec.txns):
        bal += t.amount
        on = date.fromordinal(t.on.toordinal() + shift.get(i, 0))
        desc = t.desc.replace("/", "-").upper() if rename else t.desc
        out, inn = (inr(-t.amount), "") if t.amount < 0 else ("", inr(t.amount))
        lines.append(f'{on:%d/%m/%Y},{desc},{t.ref},"{out}","{inn}","{inr(bal)}"')
    return "\n".join(lines) + "\n"


def import_csv(c: TestClient, account_id: int, content: str) -> dict[str, Any]:
    body = {"account_id": account_id, "filename": "export.csv", "content": content}
    p = c.post("/api/imports/preview", json=body, headers=CSRF)
    assert p.status_code == 200, p.text
    r = c.post("/api/imports", json={**body, "mapping": p.json()["mapping"]}, headers=CSRF)
    assert r.status_code == 201, r.text
    return {"preview": p.json(), **r.json()}


def shape(c: TestClient, account_id: int) -> tuple[Counter[int], int]:
    """What the ledger holds, ignoring narration wording and which source got there first."""
    return Counter(t["amount_paise"] for t in ledger(c, account_id)), balance(c, account_id)


# --- from the Postbox to the ledger ----------------------------------------------------------


def test_first_statement_finds_its_account_and_the_next_one_posts_into_it(
    logged_in: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    c = logged_in
    auto_post(c)
    nov = november_bank()
    doc = upload(c, "nov.pdf", statement_pdf("hdfc-savings", nov))
    assert doc["status"] == "filed"
    # The account number in the header is enough: the account is made, and the statement,
    # which adds up, is posted into it.
    posted = read(c, doc["document_id"])
    assert posted["format"] == "hdfc-savings" and posted["mask"] == "4321"
    assert posted["status"] == "posted" and posted["rows_added"] == 14
    si = posted
    acct = posted["account_id"]
    made = c.get(f"/api/accounts/{acct}").json()
    assert made["mask"] == "4321" and made["kind"] == "bank"
    assert made["name"] == "HDFC Account ··4321" and made["institution"] == "HDFC Bank"
    closing = nov.opening + sum(t.amount for t in nov.txns)
    assert balance(c, acct) == closing
    assert posted["statement_balance_paise"] == posted["ledger_balance_paise"] == closing
    assert len(ledger(c, acct)) == 14  # both ₹20 teas

    # December's statement finds its account by the last four digits and posts by itself.
    dec = upload(c, "dec.pdf", statement_pdf("hdfc-savings", december_bank()))
    si2 = read(c, dec["document_id"])
    assert si2["status"] == "posted" and si2["account_id"] == acct and si2["rows_added"] == 3
    assert balance(c, acct) == closing + sum(t.amount for t in december_bank().txns)
    listed = c.get("/api/statements", params={"account_id": acct}).json()
    assert [s["id"] for s in listed] == [si2["id"], si["id"]]

    # The detail view reads the original again and says what each row became.
    detail = c.get(f"/api/statements/{si2['id']}").json()
    assert detail["check"]["ok"] is True and {r["status"] for r in detail["rows"]} == {"added"}

    # Nothing in the logs gives the statement away.
    for t in nov.txns + december_bank().txns:
        assert t.desc not in caplog.text and inr(abs(t.amount)) not in caplog.text
    assert "4321" not in caplog.text


def test_an_earlier_statement_moves_the_opening_balance_back(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    nov, dec = november_bank(), december_bank()
    first = read(c, upload(c, "dec.pdf", statement_pdf("hdfc-savings", dec))["document_id"])
    acct = first["account_id"]
    closing = dec.opening + sum(t.amount for t in dec.txns)
    assert balance(c, acct) == closing
    # The month before arrives later: the opening balance is now November's, and every balance
    # still comes out as the statements print it.
    earlier = read(c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", nov))["document_id"])
    assert earlier["status"] == "posted" and earlier["account_id"] == acct
    assert c.get(f"/api/accounts/{acct}").json()["opening_balance_paise"] == nov.opening
    assert balance(c, acct) == closing
    assert earlier["statement_balance_paise"] == earlier["ledger_balance_paise"]


def test_undo_and_read_again(logged_in: TestClient) -> None:
    c = logged_in
    acct = account(c, "Salary", mask="4321")
    doc = upload(c, "nov.pdf", statement_pdf("sbi-savings", november_bank()))
    si = read(c, doc["document_id"])
    assert si["status"] == "waiting" and si["account_id"] == acct  # auto-post is off
    manual = c.post(
        "/api/transactions",
        json={
            "account_id": acct,
            "posted_on": "2026-11-20",
            "amount_paise": -77_700,
            "description": "Cash to a friend",
        },
        headers=CSRF,
    )
    assert manual.status_code == 201
    r = c.post(f"/api/statements/{si['id']}/post", json={}, headers=CSRF)
    assert r.status_code == 200 and r.json()["status"] == "posted", r.text
    assert len(ledger(c, acct)) == 15
    # The statement doesn't have the cash row: it is shown, never deleted.
    detail = c.get(f"/api/statements/{si['id']}").json()
    assert [u["amount_paise"] for u in detail["unmatched"]] == [-77_700]
    needs = [n["kind"] for n in c.get("/api/sync").json()["needs_you"]]
    assert "statement_differs" in needs

    again = c.post(f"/api/statements/{si['id']}/post", json={}, headers=CSRF)
    assert again.status_code == 409
    assert c.post(f"/api/statements/{si['id']}/reread", headers=CSRF).status_code == 409

    undo = c.delete(f"/api/statements/{si['id']}/import", headers=CSRF)
    assert undo.json() == {"transactions_removed": 14}
    assert [t["amount_paise"] for t in ledger(c, acct)] == [-77_700]
    assert c.get(f"/api/statements/{si['id']}").json()["status"] == "waiting"

    auto_post(c)
    r = c.post(f"/api/statements/{si['id']}/reread", headers=CSRF)
    assert r.json()["status"] == "posted" and len(ledger(c, acct)) == 15

    # Undo from the imports list does the same.
    batch = next(i for i in c.get("/api/imports").json() if i["kind"] == "statement")
    assert c.delete(f"/api/imports/{batch['id']}", headers=CSRF).status_code == 200
    assert len(ledger(c, acct)) == 1
    assert c.get(f"/api/statements/{si['id']}").json()["status"] == "waiting"


def test_a_statement_that_doesnt_add_up_waits(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    acct = account(c, "Salary", mask="4321")

    def off(rows: list[Printed]) -> list[Printed]:
        rows[2] = replace(rows[2], amount=rows[2].amount + 1)
        return rows

    doc = upload(c, "nov.pdf", statement_pdf("axis-savings", replace(november_bank(), alter=off)))
    si = read(c, doc["document_id"])
    assert si["status"] == "mismatch" and si["message"] == "Row 3's balance doesn't match."
    assert ledger(c, acct) == []
    needs = c.get("/api/sync").json()["needs_you"]
    assert any(n["kind"] == "statement_mismatch" for n in needs)
    refused = c.post(f"/api/statements/{si['id']}/post", json={}, headers=CSRF)
    assert refused.status_code == 409
    forced = c.post(f"/api/statements/{si['id']}/post", json={"force": True}, headers=CSRF)
    assert forced.status_code == 200 and forced.json()["status"] == "posted"


def test_card_dues(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    card = account(c, "Rewards card", kind="credit_card", mask="9876")
    assert c.get(f"/api/accounts/{card}/dues").json()["total_due_paise"] is None
    doc = upload(c, "card.pdf", statement_pdf("icici-card", november_card()))
    si = read(c, doc["document_id"])
    assert si["status"] == "posted" and si["account_id"] == card, si
    dues = c.get(f"/api/accounts/{card}/dues").json()
    dues.pop("overdue")  # depends on today's date
    assert dues == {
        "account_id": card,
        "statement_id": si["id"],
        "period_end": "2026-11-12",
        "total_due_paise": 1_966_350,
        "minimum_due_paise": 150_000,
        "due_date": "2026-12-02",
        "credit_limit_paise": 20_000_000,
        "paid_paise": 0,
        "status": "unpaid",
    }
    # Owed on a card is negative in the ledger; the previous balance became the opening one.
    assert balance(c, card) == -1_966_350
    assert si["statement_balance_paise"] == si["ledger_balance_paise"] == -1_966_350
    assert c.get("/api/accounts/999999/dues").status_code == 404


def test_a_scan_and_a_locked_statement(logged_in: TestClient, settings: Settings) -> None:
    from .statement_pdfs import blank_scan

    c = logged_in
    auto_post(c)
    account(c, "Salary", mask="4321")
    # A scan can't be told apart from other PDFs by its text, so file it by hand first.
    scan = upload(c, "scan.pdf", blank_scan())
    c.patch(
        f"/api/documents/{scan['document_id']}",
        json={"kind": "bank_statement"},
        headers=CSRF,
    )
    si = read(c, scan["document_id"])
    assert si["status"] == "scan"
    assert any(n["kind"] == "statement_scan" for n in c.get("/api/sync").json()["needs_you"])

    # A statement locked with a password saved in M2 opens with it.
    pw = "Lantern-Fig-58"
    locked = upload(c, "locked.pdf", statement_pdf("hdfc-savings", november_bank(), password=pw))
    assert locked["status"] == "needs_password"
    opened = c.post(
        f"/api/documents/{locked['document_id']}/unlock",
        json={"password": pw, "save_as": "Bank"},
        headers=CSRF,
    )
    assert opened.json()["opened"] is True
    si = read(c, locked["document_id"])
    assert si["status"] == "posted" and si["rows_added"] == 14
    assert pw not in json.dumps(si)


# --- dedupe: every order ends with the same ledger --------------------------------------------


def test_csv_then_pdf_then_csv_again(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    nov = november_bank()
    acct = account(c, "Salary", mask="4321")
    # The CSV export words the narrations differently and books two rows a day or two later.
    first = import_csv(c, acct, csv_of(nov, shift={2: 1, 9: 2}))
    assert first["rows_added"] == 14
    before = shape(c, acct)

    si = read(c, upload(c, "nov.pdf", statement_pdf("icici-savings", nov))["document_id"])
    assert si["status"] == "posted", si
    assert (si["rows_added"], si["rows_matched"]) == (0, 14)
    assert shape(c, acct) == before
    # Every ledger row is now confirmed by the statement.
    with c.app.state.sessionmaker() as s:  # type: ignore[attr-defined]
        confirmed = s.scalars(select(Transaction.confirmed_by)).all()
    assert confirmed == [si["id"]] * 14

    again = import_csv(c, acct, csv_of(nov, rename=False))
    assert again["rows_added"] == 0
    assert shape(c, acct) == before


def test_pdf_then_csv(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    nov = november_bank()
    acct = account(c, "Salary", mask="4321")
    si = read(c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", nov))["document_id"])
    assert si["rows_added"] == 14
    after_pdf = shape(c, acct)
    res = import_csv(c, acct, csv_of(nov, shift={0: 1, 5: 3}))
    assert res["rows_added"] == 0, res
    pv = res["preview"]
    # Rows worded the same are plain duplicates; the rest are matched by amount and date.
    assert pv["rows_duplicate"] + pv["rows_matched"] == 14 and pv["rows_matched"] > 0, pv
    assert shape(c, acct) == after_pdf

    # The same month the other way round, in another account, ends the same.
    other = account(c, "Salary copy")
    import_csv(c, other, csv_of(nov, shift={0: 1, 5: 3}))
    assert Counter(t["amount_paise"] for t in ledger(c, other)) == after_pdf[0]


def test_overlapping_statements(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    nov, dec = november_bank(), december_bank()
    acct = account(c, "Salary", mask="4321")
    # A mid-month to mid-month statement shares half of November with the monthly one.
    mid_txns = [t for t in nov.txns if t.on.day >= 15] + dec.txns[:2]
    opening = nov.opening + sum(t.amount for t in nov.txns if t.on.day < 15)
    mid = Spec(
        txns=mid_txns,
        start=date(2026, 11, 15),
        end=date(2026, 12, 14),
        mask="4321",
        opening=opening,
    )
    a = read(c, upload(c, "nov.pdf", statement_pdf("sbi-savings", nov))["document_id"])
    b = read(c, upload(c, "mid.pdf", statement_pdf("sbi-savings", mid))["document_id"])
    assert a["status"] == b["status"] == "posted", b
    assert (b["rows_added"], b["rows_matched"]) == (2, len(mid_txns) - 2)
    d = read(c, upload(c, "dec.pdf", statement_pdf("sbi-savings", dec))["document_id"])
    assert (d["rows_added"], d["rows_matched"]) == (1, 2)
    end = dec.opening + sum(t.amount for t in dec.txns)
    assert balance(c, acct) == end
    assert len(ledger(c, acct)) == len(nov.txns) + len(dec.txns)


def test_a_monthly_charge_isnt_taken_for_last_months_one(logged_in: TestClient) -> None:
    """The same charge at the end of one month and at the start of the next is two charges."""
    c = logged_in
    auto_post(c)
    acct = account(c, "Salary", mask="4321")
    fee = "SMS ALERT CHARGES FOR THE QUARTER"
    nov = november_bank()
    nov = replace(nov, txns=[*nov.txns, Txn(date(2026, 11, 30), fee, -3000)])
    dec = december_bank()
    opening = nov.opening + sum(t.amount for t in nov.txns)
    dec = replace(dec, opening=opening, txns=[Txn(date(2026, 12, 1), fee, -3000), *dec.txns])
    a = read(c, upload(c, "nov.pdf", statement_pdf("sbi-savings", nov))["document_id"])
    d = read(c, upload(c, "dec.pdf", statement_pdf("sbi-savings", dec))["document_id"])
    assert a["status"] == d["status"] == "posted", d
    assert (d["rows_added"], d["rows_matched"]) == (len(dec.txns), 0)
    assert balance(c, acct) == opening + sum(t.amount for t in dec.txns)


def test_two_equal_rows_on_one_day_stay_two(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    nov = november_bank()
    acct = account(c, "Salary", mask="4321")
    # The ledger has one of the two teas already (typed in by hand).
    c.post(
        "/api/transactions",
        json={
            "account_id": acct,
            "posted_on": "2026-11-07",
            "amount_paise": -2000,
            "description": "UPI/TEA STALL/chai 611122223333",
        },
        headers=CSRF,
    )
    si = read(c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", nov))["document_id"])
    assert si["status"] == "posted" and (si["rows_added"], si["rows_matched"]) == (13, 1)
    teas = [t for t in ledger(c, acct) if t["amount_paise"] == -2000]
    assert len(teas) == 2


def test_an_ambiguous_pair_waits_for_you(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    acct = account(c, "Salary", mask="4321")
    ids = []
    for on, what in (("2026-11-04", "Cash"), ("2026-11-06", "Withdrawal")):
        r = c.post(
            "/api/transactions",
            json={
                "account_id": acct,
                "posted_on": on,
                "amount_paise": -500_000,
                "description": what,
            },
            headers=CSRF,
        )
        ids.append(r.json()["id"])
    si = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    assert si["status"] == "ambiguous" and si["rows_ambiguous"] == 1, si
    assert any(n["kind"] == "statement_ambiguous" for n in c.get("/api/sync").json()["needs_you"])
    detail = c.get(f"/api/statements/{si['id']}").json()
    (row,) = [r for r in detail["rows"] if r["status"] == "ambiguous"]
    assert sorted(x["id"] for x in row["candidates"]) == sorted(ids)

    no_answer = c.post(f"/api/statements/{si['id']}/post", json={}, headers=CSRF)
    assert no_answer.status_code == 409 and f"row {row['n']}" in no_answer.json()["detail"]
    wrong = c.post(
        f"/api/statements/{si['id']}/post",
        json={"choices": [{"row": row["n"], "txn_id": 999_999}]},
        headers=CSRF,
    )
    assert wrong.status_code == 409
    r = c.post(
        f"/api/statements/{si['id']}/post",
        json={"choices": [{"row": row["n"], "txn_id": ids[1]}]},
        headers=CSRF,
    )
    assert r.status_code == 200 and r.json()["status"] == "posted", r.text
    assert len(ledger(c, acct)) == 2 + 13  # the other ₹5,000 stays as it was


# --- sync, CLI and the leak test ------------------------------------------------------------


def test_sync_step_and_cli(
    logged_in: TestClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    from hisaab import cli
    from hisaab.sync import orchestrator

    c = logged_in
    auto_post(c)
    account(c, "Salary", mask="4321")
    upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))
    ctx = c.app.state.make_sync_ctx()  # type: ignore[attr-defined]
    res = orchestrator.run(ctx, trigger="manual", steps=["statements"])
    (step,) = res.steps
    assert step.step == "statements" and step.status == "ok", step
    assert step.text == "1 statement read · 1 posted"

    upload(c, "dec.pdf", statement_pdf("hdfc-savings", december_bank()))
    settings.auto_import_statements = True
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.main(["statements"]) == 0
    assert capsys.readouterr().out.strip() == "✓ 1 statement read · 1 posted"
    assert cli.main(["statements"]) == 0
    assert "No new statements" in capsys.readouterr().out

    f = tmp_path / "s.pdf"
    f.write_bytes(statement_pdf("axis-card", november_card()))
    assert cli.main(["statement-check", str(f), "--layout"]) == 0
    out = capsys.readouterr().out
    assert "axis-card" in out and "9876" not in out and "SAMPLE" not in out

    locked = tmp_path / "locked.pdf"
    locked.write_bytes(statement_pdf("sbi-card", november_card(), password="Pine-Cone-4"))
    monkeypatch.setattr("sys.stdin", io.StringIO("Pine-Cone-4\n"))
    assert cli.main(["statement-check", str(locked), "--password-stdin"]) == 0
    assert "Pine-Cone-4" not in capsys.readouterr().out


def test_errors_and_responses_never_carry_statement_contents(
    logged_in: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    c = logged_in
    auto_post(c)
    nov = november_bank()

    def off(rows: list[Printed]) -> list[Printed]:
        rows[6] = replace(rows[6], amount=rows[6].amount - 100)
        return rows

    si = read(
        c,
        upload(c, "bad.pdf", statement_pdf("hdfc-savings", replace(nov, alter=off)))["document_id"],
    )
    needs = c.get("/api/sync").json()["needs_you"]
    listing = c.get("/api/statements").json()
    text = json.dumps([si, needs, listing]) + caplog.text
    for t in nov.txns:
        assert t.desc not in text and inr(abs(t.amount)) not in text
        assert str(abs(t.amount)) not in caplog.text
    assert "4321" not in caplog.text
    assert si["message"] == "Row 7's balance doesn't match."


def test_a_card_number_in_a_narration_doesnt_file_the_statement_under_the_card(
    logged_in: TestClient,
) -> None:
    c = logged_in
    auto_post(c)
    # November's bank statement pays at a pharmacy with the card ending 9876.
    card = account(c, "Rewards card", kind="credit_card", mask="9876")
    doc = upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))
    si = read(c, doc["document_id"])
    assert si["account_id"] not in (None, card), si
    assert ledger(c, card) == []
    found = c.get(f"/api/accounts/{si['account_id']}").json()
    assert found["kind"] == "bank" and found["mask"] == "4321"

    # Undone and read again with an account with other last 4 digits: that isn't taken either.
    c.delete(f"/api/statements/{si['id']}/import", headers=CSRF)
    account(c, "Old savings", mask="1111")
    again = read(c, doc["document_id"])
    assert again["account_id"] == found["id"]

    # Filing it by hand is always respected.
    c.delete(f"/api/statements/{again['id']}/import", headers=CSRF)
    salary = account(c, "Salary")
    c.patch(f"/api/documents/{doc['document_id']}", json={"account_id": salary}, headers=CSRF)
    si = read(c, doc["document_id"])
    assert si["status"] == "posted" and si["account_id"] == salary


# --- accounts found from the statements themselves ---------------------------------------------


def accounts_of(c: TestClient) -> list[dict[str, Any]]:
    return [a for a in c.get("/api/accounts").json() if a["kind"] in ("bank", "credit_card")]


def test_two_statements_of_one_account_make_one_account(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c, False)
    a = read(
        c, upload(c, "nov.pdf", statement_pdf("icici-savings", november_bank()))["document_id"]
    )
    b = read(
        c, upload(c, "dec.pdf", statement_pdf("icici-savings", december_bank()))["document_id"]
    )
    assert a["account_id"] == b["account_id"] is not None
    assert a["status"] == b["status"] == "waiting"  # filed, not posted: posting is off
    [made] = accounts_of(c)
    assert made["name"] == "ICICI Savings ··4321" and made["institution"] == "ICICI Bank"


def test_two_cards_of_one_bank_make_two_accounts(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c, False)
    one = read(
        c, upload(c, "a.pdf", statement_pdf("hdfc-card", november_card("1111")))["document_id"]
    )
    two = read(
        c, upload(c, "b.pdf", statement_pdf("hdfc-card", november_card("2222")))["document_id"]
    )
    assert None not in (one["account_id"], two["account_id"])
    assert one["account_id"] != two["account_id"]
    names = sorted(a["name"] for a in accounts_of(c))
    assert names == ["HDFC Card ··1111", "HDFC Card ··2222"]
    found = c.get("/api/statements/found-accounts").json()
    assert found["banks"] == 1 and found["unfiled"] == 0
    assert [(a["name"], a["statements"]) for a in found["accounts"]] == [
        ("HDFC Card ··1111", 1),
        ("HDFC Card ··2222", 1),
    ]
    assert {a["kind"] for a in accounts_of(c)} == {"credit_card"}


def test_an_account_you_made_is_found_by_its_last_four_digits(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c, False)
    mine = account(c, "Salary (from CSV)", mask="4321")
    si = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    assert si["account_id"] == mine and len(accounts_of(c)) == 1
    # It now knows the number too, so the next statement goes there whatever else changes.
    si2 = read(
        c, upload(c, "dec.pdf", statement_pdf("hdfc-savings", december_bank()))["document_id"]
    )
    assert si2["account_id"] == mine and len(accounts_of(c)) == 1


def test_someone_elses_statement_waits_for_you(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    r = c.put("/api/statement-passwords/facts", json={"name": "Asha Verma"}, headers=CSRF)
    assert r.status_code == 200, r.text
    si = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    assert si["status"] == "needs_account" and si["account_id"] is None
    assert "someone else's name" in si["message"]
    assert accounts_of(c) == []
    needs = c.get("/api/sync").json()["needs_you"]
    assert any(n["kind"] == "statement_needs_account" for n in needs), needs

    # Your own name, written another way, is yours: initials and order don't matter.
    c.put("/api/statement-passwords/facts", json={"name": "Sample Person"}, headers=CSRF)
    assert read(c, si["document_id"])["account_id"] is not None


def test_no_number_printed_still_asks(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c)
    spec = replace(november_bank(), number=False)
    si = read(c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", spec))["document_id"])
    assert si["status"] == "needs_account" and si["account_id"] is None
    assert accounts_of(c) == []


def test_a_bank_without_a_template_still_gets_its_account(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c, False)
    spec = replace(november_bank(), issuer="SAMPLE CO-OPERATIVE BANK OF NOWHERE")
    doc = upload(c, "nov.pdf", statement_pdf("hdfc-savings", spec))
    si = read(c, doc["document_id"])
    assert si["format"] == "generic" and si["account_id"] is not None, si
    [made] = accounts_of(c)
    assert made["mask"] == "4321" and made["kind"] == "bank"
    # Next month's statement of the same account goes to the same place.
    si2 = read(
        c,
        upload(
            c,
            "dec.pdf",
            statement_pdf("hdfc-savings", replace(december_bank(), issuer=spec.issuer)),
        )["document_id"],
    )
    assert si2["account_id"] == si["account_id"] and len(accounts_of(c)) == 1


def test_the_number_wins_over_the_name(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c, False)
    first = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    assert first["account_id"] is not None
    # A name saved later that the statement doesn't carry: the account's own number still files it.
    c.put("/api/statement-passwords/facts", json={"name": "Asha Verma"}, headers=CSRF)
    dec = read(
        c, upload(c, "dec.pdf", statement_pdf("hdfc-savings", december_bank()))["document_id"]
    )
    assert dec["account_id"] == first["account_id"]


def test_same_last_four_at_another_bank_is_another_account(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c, False)
    icici = read(
        c, upload(c, "a.pdf", statement_pdf("icici-card", november_card("1234")))["document_id"]
    )
    hdfc = read(
        c, upload(c, "b.pdf", statement_pdf("hdfc-card", november_card("1234")))["document_id"]
    )
    assert None not in (icici["account_id"], hdfc["account_id"])
    assert icici["account_id"] != hdfc["account_id"]
    assert len(accounts_of(c)) == 2
