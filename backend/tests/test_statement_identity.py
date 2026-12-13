"""Whose statement, and which account: the holder's name and the number in the header."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from hisaab.config import Settings
from hisaab.db import make_engine
from hisaab.docs.vault import Vault
from hisaab.models import Account, Document
from hisaab.statements import importer
from hisaab.statements.engine import _unrounded
from hisaab.statements.holder import holder_of
from hisaab.statements.identity import account_key, bank_from_ifsc, find_number, legacy_key
from hisaab.statements.model import Statement
from hisaab.statements.words import Line, Word

from .conftest import CSRF
from .statement_pdfs import november_bank, statement_pdf
from .test_statement_import import accounts_of, auto_post, december_bank, read, upload


@pytest.mark.parametrize(
    ("saved", "header", "verdict"),
    [
        ("Sample Person", "MR SAMPLE PERSON 12 SOME ROAD", "yes"),
        ("Sample Kumar Person", "S K PERSON", "yes"),  # initials for all but the surname
        ("Sample Person", "Statement for Shri. Person Sample", "yes"),  # order and titles
        ("Sampleperson", "SAMPLE PERSON", "yes"),  # saved as one word
        ("Sample", "Dear Sample, your statement", "yes"),  # a single word
        ("Samplewala Person", "SAMPLE W PERSONAL LOAN OFFERS", "maybe"),  # only part of it
        ("Sample Person", "ASHA VERMA 12 OTHER ROAD", "no"),
        ("Sample Person", "", "maybe"),  # nothing to compare with
        ("", "ASHA VERMA", "maybe"),  # no name saved
    ],
)
def test_holder_of(saved: str, header: str, verdict: str) -> None:
    assert holder_of(saved, header) == verdict


def _line(top: float, page: int, *texts: str) -> Line:
    x, words = 30.0, []
    for t in texts:
        words.append(Word(t, x, x + 6 * len(t), top, top + 8))
        x += 6 * len(t) + 4
    return Line(page=page, top=top, words=words)


def test_find_number_reads_the_header_not_the_rows() -> None:
    lines = [
        _line(40, 1, "SAMPLE", "BANK"),
        _line(60, 1, "Account", "No", ":", "1234567890"),
        _line(100, 1, "Date", "Narration", "Amount"),  # the table starts here
        _line(114, 1, "02/11/26", "TRANSFER", "TO", "Account", "No", "9988776655", "1,000.00"),
    ]
    assert find_number(lines, {2, 3}, "bank") == "1234567890"
    # With nothing in the header, a number in the rows isn't taken for it.
    assert find_number(lines[2:], {0, 1}, "bank") is None


def test_find_number_takes_a_grouped_card_number_but_not_a_word_after_the_number() -> None:
    card = [_line(60, 1, "Card", "No:", "4567", "89XX", "XXXX", "1234")]
    assert find_number(card, set(), "card") == "456789XXXXXX1234"
    bank = [_line(60, 1, "Account", "No:", "12345678901", "12")]
    assert find_number(bank, set(), "bank") == "12345678901"


def test_a_masked_card_number_in_a_side_panel_counts_but_not_one_in_a_row() -> None:
    lines = [
        _line(40, 1, "SAMPLE", "CARD"),
        _line(100, 1, "Date", "Details", "Amount"),  # the table starts here
        _line(114, 1, "4100XXXXXXXX1234", "02/11/26", "SHOP", "1,000.00"),  # a row
        _line(128, 1, "4567XXXXXXXX9876"),  # the side panel, beside the table
    ]
    assert find_number(lines, {1, 2}, "card") == "4567XXXXXXXX9876"
    assert find_number(lines[:3], {1, 2}, "card") is None


def _card(**kw: Any) -> Statement:
    base: dict[str, Any] = {
        "kind": "card",
        "format": "test",
        "version": 1,
        "pages": 1,
        "previous_balance_paise": 1_000_00,
        "credits_paise": 1_000_00,
        "debits_paise": 19_663_50,
        "fees_paise": 0,
        "total_due_paise": 19_664_00,
    }
    base.update(kw)
    return Statement(**base)


def test_unrounded() -> None:
    assert _unrounded(_card()) == 19_663_50  # printed rounded up to the rupee
    assert _unrounded(_card(total_due_paise=19_663_00)) == 19_663_00  # not how it rounds
    assert _unrounded(_card(total_due_paise=19_665_00)) == 19_665_00  # more than a rupee off
    assert _unrounded(_card(total_due_paise=19_663_51)) == 19_663_51  # not a whole rupee
    assert _unrounded(_card(debits_paise=None)) == 19_664_00  # nothing to work it out from


def _session(settings: Settings) -> Session:
    return Session(make_engine(settings.database_url))


def test_an_account_keyed_the_old_way_is_found_and_rekeyed(
    logged_in: TestClient, settings: Settings
) -> None:
    c = logged_in
    auto_post(c, False)
    first = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    with _session(settings) as s:
        account = s.get(Account, first["account_id"])
        assert account is not None and (account.external_key or "").startswith("stmh:")
        new_key = account.external_key
        # As the first version stored it: an unkeyed hash of the number.
        account.external_key = legacy_key("HDFC Bank", "bank", "50100000004321")
        s.commit()
    dec = read(
        c, upload(c, "dec.pdf", statement_pdf("hdfc-savings", december_bank()))["document_id"]
    )
    assert dec["account_id"] == first["account_id"] and len(accounts_of(c)) == 1
    with _session(settings) as s:
        account = s.get(Account, first["account_id"])
        assert account is not None and account.external_key == new_key


def test_a_full_number_finds_the_account_its_masked_statements_made(
    logged_in: TestClient, settings: Settings
) -> None:
    # ICICI: emailed statements print "XXXXXXXX1234", the net-banking download the full number.
    c = logged_in
    auto_post(c, False)
    first = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    box = c.app.state.secret_box  # type: ignore[attr-defined]
    with _session(settings) as s:
        account = s.get(Account, first["account_id"])
        assert account is not None
        account.external_key = account_key(box, "HDFC Bank", "bank", "XXXXXXXXXX4321")
        s.commit()
    dec = read(
        c, upload(c, "dec.pdf", statement_pdf("hdfc-savings", december_bank()))["document_id"]
    )
    assert dec["account_id"] == first["account_id"] and len(accounts_of(c)) == 1


def test_two_readers_making_the_same_account_end_up_with_one(
    logged_in: TestClient, settings: Settings
) -> None:
    c = logged_in
    auto_post(c, False)
    first = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    box = c.app.state.secret_box  # type: ignore[attr-defined]
    with _session(settings) as s:
        doc = s.get(Document, first["document_id"])
        assert doc is not None
        st = importer.read_document(s, Vault(settings.vault_dir), box, doc)
        # This reader didn't see the account the other one made: creating it again gets theirs.
        got = importer._create_for(s, box, doc, st)
        assert got is not None and got.id == first["account_id"]
        s.commit()
        assert len(list(s.scalars(select(Account).where(Account.kind == "bank")))) == 1


def test_only_the_one_account_at_a_bank_doesnt_learn_another_number(
    logged_in: TestClient, settings: Settings
) -> None:
    c = logged_in
    auto_post(c, False)
    body = {"name": "Old HDFC", "kind": "bank", "institution": "HDFC Bank"}
    r = c.post("/api/accounts", json=body, headers=CSRF)
    assert r.status_code == 201, r.text
    mine = r.json()["id"]
    si = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    # The number is printed, and the account has no last 4 digits to match: a new one is made,
    # and the old one isn't stamped with this number.
    assert si["account_id"] not in (None, mine)
    with _session(settings) as s:
        old = s.get(Account, mine)
        assert old is not None and old.mask is None and old.external_key is None


def test_bank_from_ifsc() -> None:
    assert bank_from_ifsc("Branch : Sample Road IFSC Code : KVBL0001234 MICR 600000000") == (
        "Karur Vysya Bank"
    )
    assert bank_from_ifsc("IFSC: AUBL0002345") == "AU Small Finance Bank"
    assert bank_from_ifsc("IFSC: ZZZZ0001234") is None  # not one we know
    assert bank_from_ifsc("Ref KVBL123 and HDFC Bank") is None  # not an IFSC's shape


def test_an_unknown_banks_account_is_named_from_its_ifsc(logged_in: TestClient) -> None:
    c = logged_in
    auto_post(c, False)
    spec = replace(november_bank(), issuer="SAMPLE BANK OF NOWHERE LIMITED", ifsc="KVBL0001234")
    si = read(c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", spec))["document_id"])
    [made] = accounts_of(c)
    assert si["account_id"] == made["id"]
    assert made["institution"] == "Karur Vysya Bank"
    assert made["name"] == "Karur Vysya Account ··4321"


def test_a_failed_save_logs_no_account_name_or_digits(
    logged_in: TestClient,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    c = logged_in
    auto_post(c, False)
    first = read(
        c, upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))["document_id"]
    )
    box = c.app.state.secret_box  # type: ignore[attr-defined]
    with _session(settings) as s:
        taken = s.get(Account, first["account_id"])
        assert taken is not None
        key = taken.external_key

    def clashing(session: Session, *_: object) -> Account:
        # Saving an account that clashes with one already there fails inside the database.
        account = Account(name="Sample Leaky ··4321", kind="bank", mask="4321", external_key=key)
        session.add(account)
        session.flush()
        return account

    monkeypatch.setattr(importer, "_found_by_key", lambda *_: None)
    monkeypatch.setattr(importer, "_create_for", clashing)
    upload(c, "dec.pdf", statement_pdf("hdfc-savings", december_bank()))
    caplog.clear()
    with _session(settings) as s:
        summary = importer.import_pending(s, Vault(settings.vault_dir), box, auto_post=False)
    assert summary.failed == 1
    assert "failed (IntegrityError)" in caplog.text
    assert "Leaky" not in caplog.text and "4321" not in caplog.text
