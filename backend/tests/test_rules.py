"""M6: categories and rules. Every narration and payee here is made up, shaped like real ones."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

from hisaab.db import make_engine
from hisaab.ledger.payee import clean, clean_card, is_transfer_narration, payee_key, upi_remark
from hisaab.ledger.rules import _Half, find_pairs, is_own_name
from hisaab.migrate import downgrade, upgrade
from hisaab.models import Transaction

from .conftest import CSRF

# --- payee cleaning ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("narration", "payee"),
    [
        ("Razorpay*Swiggy LimiteBengaluru", "Swiggy Limite"),
        ("RAZ*QUICKBITE FOODS MUMBAI IN", "Quickbite Foods"),
        ("PYU*Quickbite Food Bangalore IN", "Quickbite Food"),
        ("PAYU*STREAMBOX MEDIA GURGAON", "Streambox Media"),
        ("RSP*CITY CAB SERVICES 080123456", "City Cab Services"),
        ("CASHFREE*GREENCART PUNE", "Greencart"),
        ("IND*SHOPKART RETAIL NEW DELHI IN", "Shopkart Retail"),
        ("PTM*TEA STALL 12345", "Tea Stall"),
        ("PPSL*METRO CARD TOPUP", "Metro Card Topup"),
        ("WWW QUICKBITE COM BANGALORE", "Quickbite"),
        ("WWW.SHOPKART.COM", "Shopkart"),
    ],
)
def test_card_payees_lose_gateway_city_and_digits(narration: str, payee: str) -> None:
    assert clean_card(narration) == payee
    assert clean(narration).payee == payee


def test_truncated_upi_payees_share_a_key() -> None:
    a = clean("UPI/SHREE KRISHNA DAIRY/612300001111/milk")
    b = clean("UPI/SHREE KRISHNA DAIR/612300002222/UPI")
    assert a.payee == "Shree Krishna Dairy" and b.payee == "Shree Krishna Dair"
    assert a.key == b.key == "shreekrishna"
    assert a.remark == "milk" and b.remark is None
    assert payee_key("Zomato Ltd.") == "zomatoltd"
    assert upi_remark("UPI/R K SHAH/KKBK/612300003333/rent") == "rent"
    assert upi_remark("UPI/A SHOP/shop@okaxis/Paid via CRED/HDFC/612300004444") == "Paid via CRED"


def test_sbi_narrations_lose_their_entry_kind_and_branch() -> None:
    upi = clean(
        "WDL TFR UPI/DR/600000000001/Corner C/YESB/chai@okaxis/chai 00000000001 AT 01234 SOMEPLACE"
    )
    assert (upi.payee, upi.key, upi.remark) == ("Corner C", "cornerc", "chai")
    assert is_transfer_narration("DEP TFR INB IMPS/600000000002/ASHA VERMA")
    assert clean("DEBIT ACHDr NACH00000000000001 Sample Fund").payee == "Sample Fund"
    assert clean("CEMTEX DEP ACHCr NACH00000000000002 SAMPLE STEEL LTD").payee == "Sample Steel Ltd"
    # Other banks' narrations are left as they are.
    assert clean("UPI/SHREE KRISHNA DAIRY/612300001111/milk AT 12345 TOWN").remark is not None


def test_own_name_survives_upi_truncation() -> None:
    assert is_own_name("Asha Verma", "ASHA VERMA")
    assert is_own_name("Asha Kumari Verma", "Asha Kumari Ver")
    assert not is_own_name("Asha Verma", "Asha")  # a first name alone could be anyone
    assert not is_own_name("Asha Verma", "Ravi Verma Stores")
    assert not is_own_name(None, "Asha Verma")


# --- helpers ----------------------------------------------------------------------------------


def account(c: TestClient, name: str, kind: str = "bank") -> int:
    r = c.post("/api/accounts", json={"name": name, "kind": kind}, headers=CSRF)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def add(
    c: TestClient, account_id: int, on: date, paise: int, narration: str, **extra: Any
) -> dict[str, Any]:
    body = {
        "account_id": account_id,
        "posted_on": on.isoformat(),
        "amount_paise": paise,
        "description": narration,
        **extra,
    }
    r = c.post("/api/transactions", json=body, headers=CSRF)
    assert r.status_code == 201, r.text
    out: dict[str, Any] = r.json()
    return out


def rows(c: TestClient, **params: Any) -> dict[int, dict[str, Any]]:
    r = c.get("/api/transactions", params={"limit": 500, **params})
    assert r.status_code == 200, r.text
    return {t["id"]: t for t in r.json()["items"]}


def cats(c: TestClient) -> dict[str, int]:
    return {x["name"]: x["id"] for x in c.get("/api/categories").json()}


def import_csv(c: TestClient, account_id: int, content: str) -> dict[str, Any]:
    body = {"account_id": account_id, "filename": "export.csv", "content": content}
    p = c.post("/api/imports/preview", json=body, headers=CSRF)
    assert p.status_code == 200, p.text
    r = c.post("/api/imports", json={**body, "mapping": p.json()["mapping"]}, headers=CSRF)
    assert r.status_code == 201, r.text
    out: dict[str, Any] = r.json()
    return out


D = date(2026, 10, 5)


# --- rules ------------------------------------------------------------------------------------


def test_built_in_rules_sort_new_rows_and_say_why(logged_in: TestClient) -> None:
    c = logged_in
    bank = account(c, "Savings")
    food = add(c, bank, D, -45000, "UPI/SWIGGY LIMITED/612300001111/food")
    pay = add(c, bank, D, 12000000, "NEFT CR-SAMPLE EMPLOYER PVT LTD-SALARY OCT 2026")
    tea = add(c, bank, D, -2000, "UPI/CORNER CHAI/612300002222/UPI")
    assert food["category"] == "Food delivery" and food["category_source"] == "rule"
    assert food["why"] == "Built-in: Swiggy" and food["payee"] == "Swiggy"
    assert pay["category"] == "Salary"
    assert tea["category"] is None and tea["why"] is None
    assert tea["payee_key"] == "cornerchai"
    milk = add(c, bank, D, -6000, "UPI/SHREE KRISHNA DAIR/612300004444/UPI")
    assert milk["category"] == "Groceries" and milk["payee"] == "Shree Krishna Dair"
    assert milk["why"] == "Built-in: shop name says dairy, kirana, grocer…"


def test_your_rule_beats_a_built_in_and_first_match_wins(logged_in: TestClient) -> None:
    c = logged_in
    k = cats(c)
    bank = account(c, "Savings")
    # Below: a second rule that would also match; the one made later sits on top.
    r1 = c.post(
        "/api/rules",
        json={"field": "payee", "op": "starts", "pattern": "swiggy", "category_id": k["Groceries"]},
        headers=CSRF,
    )
    assert r1.status_code == 201, r1.text
    r2 = c.post(
        "/api/rules",
        json={
            "field": "remark",
            "op": "is",
            "pattern": "office lunch",
            "category_id": k["Dining out"],
        },
        headers=CSRF,
    )
    assert r2.status_code == 201
    t1 = add(c, bank, D, -30000, "UPI/SWIGGY LIMITED/612300001111/office lunch")
    t2 = add(c, bank, D, -30000, "UPI/SWIGGY LIMITED/612300003333/dinner")
    assert t1["category"] == "Dining out" and t1["rule_id"] == r2.json()["id"]
    assert t2["category"] == "Groceries" and t2["why"] == 'Payee starts with "swiggy"'

    # Switched off: skipped, and the built-in one sorts it again on a re-run.
    for r in (r1, r2):
        p = c.patch(f"/api/rules/{r.json()['id']}", json={"enabled": False}, headers=CSRF)
        assert p.status_code == 200 and p.json()["enabled"] is False
    preview = c.post("/api/rules/apply", params={"dry_run": True}, headers=CSRF).json()
    assert preview["dry_run"] is True and preview["changed"] == 2
    assert {d["category"]: d["delta"] for d in preview["deltas"]} == {
        "Food delivery": 2,
        "Groceries": -1,
        "Dining out": -1,
    }
    assert rows(c)[t1["id"]]["category"] == "Dining out"  # a preview changes nothing
    done = c.post("/api/rules/apply", params={"dry_run": False}, headers=CSRF).json()
    assert done["changed"] == 2
    assert {t["category"] for t in rows(c).values()} == {"Food delivery"}


def test_rules_list_order_test_and_validation(logged_in: TestClient) -> None:
    c = logged_in
    k = cats(c)
    bank = account(c, "Savings")
    add(c, bank, D, -9900, "UPI/GOKUL TAILORS/612300001111/stitching")
    add(c, bank, D, -4500, "UPI/GOKUL TAILOR/612300002222/UPI")
    add(c, bank, D, -4500, "UPI/OTHER SHOP/612300003333/UPI", category_id=k["Shopping"])
    bad = c.post(
        "/api/rules",
        json={"op": "pattern", "pattern": "(unclosed", "category_id": k["Groceries"]},
        headers=CSRF,
    )
    assert bad.status_code == 422
    test = c.post(
        "/api/rules/test",
        json={
            "field": "payee",
            "op": "starts",
            "pattern": "Gokul Tailo",
            "category_id": k["Groceries"],
        },
        headers=CSRF,
    ).json()
    assert test["matches"] == 2 and test["would_change"] == 2 and test["set_by_you"] == 0
    a = c.post("/api/rules", json={"pattern": "gokul", "category_id": k["Groceries"]}, headers=CSRF)
    b = c.post("/api/rules", json={"pattern": "shop", "category_id": k["Shopping"]}, headers=CSRF)
    listed = c.get("/api/rules").json()
    mine = [r["id"] for r in listed if r["source"] != "builtin"]
    assert mine == [b.json()["id"], a.json()["id"]]  # newest on top
    assert any(r["source"] == "builtin" and r["builtin_key"] == "swiggy" for r in listed)
    r = c.post("/api/rules/reorder", json={"ids": [a.json()["id"], b.json()["id"]]}, headers=CSRF)
    assert [x["id"] for x in r.json() if x["source"] != "builtin"] == [
        a.json()["id"],
        b.json()["id"],
    ]
    assert (
        c.post("/api/rules/reorder", json={"ids": [a.json()["id"]]}, headers=CSRF).status_code
        == 422
    )
    builtin = next(x for x in listed if x["source"] == "builtin")
    assert c.delete(f"/api/rules/{builtin['id']}", headers=CSRF).status_code == 409
    assert (
        c.patch(f"/api/rules/{builtin['id']}", json={"pattern": "x"}, headers=CSRF).status_code
        == 422
    )


def test_a_category_you_set_is_never_changed(logged_in: TestClient) -> None:
    c = logged_in
    k = cats(c)
    bank = account(c, "Savings")
    csv = (
        "Date,Narration,Withdrawal Amt.,Deposit Amt.\n"
        "05/10/2026,UPI/SWIGGY LIMITED/612300001111/food,450.00,\n"
        "06/10/2026,UPI/SWIGGY LIMITED/612300002222/food,300.00,\n"
    )
    import_csv(c, bank, csv)
    first = next(t for t in rows(c).values() if t["amount_paise"] == -45000)
    assert first["category"] == "Food delivery"
    mine = c.patch(
        f"/api/transactions/{first['id']}", json={"category_id": k["Family & gifts"]}, headers=CSRF
    ).json()
    assert mine["category_source"] == "manual" and mine["why"] == "You"
    assert mine["others_same_payee"] == 1  # the prompt: "also the other 1 from this payee?"
    assert rows(c)[first["id"] + 1]["category"] == "Food delivery"  # not without a yes

    # A rule of yours, a re-run, the same file again and a sync: still yours.
    c.post("/api/rules", json={"pattern": "swiggy", "category_id": k["Groceries"]}, headers=CSRF)
    c.post("/api/rules/apply", params={"dry_run": False}, headers=CSRF)
    again = import_csv(c, bank, csv)
    assert again["rows_added"] == 0
    from hisaab.sync import orchestrator

    app: Any = c.app
    ctx = orchestrator.SyncContext(
        factory=app.state.sessionmaker, vault=app.state.vault, box=app.state.secret_box
    )
    res = orchestrator.run(ctx, trigger="manual", steps=("categories",))
    assert res.steps[0].step == "categories" and res.steps[0].status == "ok"
    after = rows(c)
    assert after[first["id"]]["category"] == "Family & gifts"
    assert after[first["id"] + 1]["category"] == "Groceries"


def test_csv_category_column_counts_as_yours(logged_in: TestClient) -> None:
    c = logged_in
    bank = account(c, "Savings")
    import_csv(
        c,
        bank,
        "Date,Narration,Amount,Category\n05/10/2026,UPI/SWIGGY LIMITED/6123/food,-450.00,Groceries\n",
    )
    (t,) = rows(c).values()
    assert t["category"] == "Groceries" and t["category_source"] == "manual"


def test_learned_rule_sorts_the_same_payee_only(logged_in: TestClient) -> None:
    c = logged_in
    k = cats(c)
    bank = account(c, "Savings")
    milk = [
        add(
            c,
            bank,
            D + timedelta(days=i),
            -6000,
            f"UPI/SHREE KRISHNA TAILOR{'S' if i % 2 else ''}/61230000{i}/UPI",
        )
        for i in range(4)
    ]
    other = add(c, bank, D, -6000, "UPI/SHREE GANESH STORES/612399990000/UPI")
    refund = add(c, bank, D, 6000, "UPI/SHREE KRISHNA TAILORS/612388880000/back")
    r = c.patch(
        f"/api/transactions/{milk[0]['id']}",
        json={"category_id": k["Groceries"]},
        headers=CSRF,
    ).json()
    assert r["others_same_payee"] == 3
    r = c.patch(
        f"/api/transactions/{milk[0]['id']}",
        json={"category_id": k["Groceries"], "make_rule": True},
        headers=CSRF,
    ).json()
    assert r["learned"] == 3
    now = rows(c)
    assert all(now[m["id"]]["category"] == "Groceries" for m in milk)
    assert now[milk[1]["id"]]["why"] == 'Payee starts with "Shree Krishna"'
    assert now[other["id"]]["category"] is None
    assert now[refund["id"]]["category"] is None  # money in isn't the same as money out
    # Future rows from the payee are sorted as they come.
    later = add(c, bank, D + timedelta(days=9), -6000, "UPI/SHREE KRISHNA TAILORS/612377770000/UPI")
    assert later["category"] == "Groceries"
    learned = [x for x in c.get("/api/rules").json() if x["source"] == "learned"]
    assert len(learned) == 1 and learned[0]["rows"] == 4


def test_sort_screen_groups_by_payee_and_sorts_a_group(logged_in: TestClient) -> None:
    c = logged_in
    k = cats(c)
    bank = account(c, "Savings")
    for i in range(3):
        add(c, bank, D + timedelta(days=i), -15000, f"UPI/MS PRIYA TUTOR/6123000{i}/fees")
    add(c, bank, D, -5000, "UPI/CORNER CHAI/612388880000/UPI")
    g = c.get("/api/transactions/unsorted-groups").json()
    assert g["rows_unsorted"] == 4 and g["groups_total"] == 2
    top = g["groups"][0]
    assert top["payee_key"] == "mspriyatutor" and top["count"] == 3
    assert top["direction"] == "out" and top["total_paise"] == -45000
    done = c.post(
        "/api/transactions/sort-group",
        json={"payee_key": "mspriyatutor", "direction": "out", "category_id": k["Education"]},
        headers=CSRF,
    )
    assert done.status_code == 200, done.text
    assert done.json()["sorted"] == 3
    g = c.get("/api/transactions/unsorted-groups").json()
    assert g["rows_unsorted"] == 1 and [x["payee_key"] for x in g["groups"]] == ["cornerchai"]


def test_sort_screen_shows_enough_to_decide(logged_in: TestClient) -> None:
    c = logged_in
    k = cats(c)
    bank = account(c, "Savings")
    card = account(c, "Card", "credit_card")
    add(c, bank, D, -20000, "UPI/RAHUL SHARMA/612300000001/dinner split")
    add(c, bank, D + timedelta(days=5), -150000, "UPI/RAHUL SHARMA/6123000002/rahul.s@okaxis/trip")
    add(c, card, D + timedelta(days=9), -30000, "UPI/Rahul Sharma/612300000003/dinner split")
    add(c, bank, D + timedelta(days=12), 50000, "UPI/RAHUL SHARMA/612300000004/back")
    # One already sorted by hand: shown as a hint for the rest.
    old = add(c, bank, D - timedelta(days=30), -10000, "UPI/RAHUL SHARMA/612300000009/gift")
    r = c.patch(
        f"/api/transactions/{old['id']}", json={"category_id": k["Family & gifts"]}, headers=CSRF
    )
    assert r.status_code == 200, r.text
    g = c.get("/api/transactions/unsorted-groups").json()
    top = g["groups"][0]
    assert top["payee_key"] == "rahulsharma" and top["direction"] == "out" and top["count"] == 3
    assert top["first_on"] == D.isoformat()
    assert top["last_on"] == (D + timedelta(days=9)).isoformat()
    assert (top["smallest_paise"], top["largest_paise"]) == (20000, 150000)
    assert top["names"] == ["Rahul Sharma"]
    assert top["upi_ids"] == ["rahul.s@okaxis"]
    assert top["remarks"][0] == "dinner split"
    assert [r["amount_paise"] for r in top["recent"]] == [-30000, -150000, -20000]
    assert top["recent"][0]["account"] == "Card"
    assert top["accounts"] == ["Card", "Savings"]
    assert top["other_way"] == 1
    assert top["seen_as"] == [{"category": "Family & gifts", "count": 1}]


def test_friends_is_a_category(logged_in: TestClient) -> None:
    got = [x for x in logged_in.get("/api/categories").json() if x["name"] == "Friends"]
    assert len(got) == 1 and got[0]["kind"] == "expense" and got[0]["group_name"] == "Family"


# --- transfers --------------------------------------------------------------------------------


def test_transfers_pair_between_your_accounts(logged_in: TestClient) -> None:
    c = logged_in
    icici = account(c, "ICICI Savings")
    kotak = account(c, "Kotak Savings")
    card = account(c, "Rewards card", "credit_card")
    out = add(c, icici, D, -3000000, "IMPS/P2A/612300001111/SELF")
    into = add(c, kotak, D + timedelta(days=1), 3000000, "IMPS/612300001111/FROM ICICI")
    assert into["category"] == "Own transfer" and into["category_source"] == "transfer"
    both = rows(c)
    assert both[out["id"]]["transfer_peer_id"] == into["id"]
    assert both[out["id"]]["why"] == "Transfer → Kotak Savings"
    assert both[out["id"]]["category"] == "Own transfer"

    # A card paid from the bank; the card's credit posts four days later.
    pay = add(c, kotak, D + timedelta(days=10), -2500000, "BIL/ONL/000123/SOME PAYMENT")
    got = add(c, card, D + timedelta(days=14), 2500000, "ONLINE PMT 0012")
    assert got["category"] == "Card bill payment"
    assert rows(c)[pay["id"]]["category"] == "Card bill payment"

    # Two equal candidates: nothing is paired.
    add(c, kotak, D + timedelta(days=20), 100000, "UPI/SOMEONE/612322220000/UPI")
    add(c, kotak, D + timedelta(days=21), 100000, "UPI/SOMEONE ELSE/612333330000/UPI")
    x = add(c, icici, D + timedelta(days=20), -100000, "UPI/A FRIEND/612311110000/UPI")
    assert rows(c)[x["id"]]["transfer_peer_id"] is None

    # Unpair: sorted by the rules again, and not paired again by a re-run.
    r = c.delete(f"/api/transactions/{out['id']}/pair", headers=CSRF)
    assert r.status_code == 200 and r.json()["transfer_peer_id"] is None
    assert r.json()["category_source"] != "transfer"
    c.post("/api/rules/apply", params={"dry_run": False}, headers=CSRF)
    assert rows(c)[out["id"]]["transfer_peer_id"] is None
    # …and paired by hand.
    p = c.post(f"/api/transactions/{out['id']}/pair", json={"other_id": into["id"]}, headers=CSRF)
    assert p.status_code == 200 and p.json()["transfer_peer_id"] == into["id"]
    bad = c.post(f"/api/transactions/{x['id']}/pair", json={"other_id": into["id"]}, headers=CSRF)
    assert bad.status_code == 422


def test_pairing_needs_exactly_one_candidate_each_side() -> None:
    d0 = date(2026, 10, 1)
    pool = [
        _Half(1, 10, d0, -500),
        _Half(2, 20, d0 + timedelta(days=2), 500),
        _Half(3, 10, d0, -700),  # two debits could be the other half of #4
        _Half(4, 20, d0, 700),
        _Half(5, 30, d0, -700),
        _Half(6, 10, d0, -900),  # too far apart for two banks…
        _Half(7, 20, d0 + timedelta(days=4), 900),
        _Half(8, 10, d0, -400),  # …but not when one side is a card
        _Half(9, 40, d0 + timedelta(days=4), 400),
    ]
    assert sorted(find_pairs(pool, None, {40}, set())) == [(1, 2), (8, 9)]
    assert find_pairs(pool, {2}, {40}, set()) == [(1, 2)]


def test_undoing_one_side_of_a_transfer_unpairs_the_other(logged_in: TestClient) -> None:
    c = logged_in
    icici = account(c, "ICICI Savings")
    kotak = account(c, "Kotak Savings")
    sent = import_csv(
        c, icici, "Date,Narration,Amount\n05/10/2026,NEFT DR-OWN ACCOUNT-TRANSFER,-30000.00\n"
    )
    import_csv(
        c, kotak, "Date,Narration,Amount\n06/10/2026,NEFT CR-OWN ACCOUNT-TRANSFER,30000.00\n"
    )
    (kept,) = rows(c, account_id=kotak).values()
    assert kept["category_source"] == "transfer" and kept["transfer_peer_id"] is not None
    r = c.delete(f"/api/imports/{sent['import_id']}", headers=CSRF)
    assert r.status_code == 200 and r.json()["transactions_removed"] == 1
    (kept,) = rows(c, account_id=kotak).values()
    assert kept["transfer_peer_id"] is None and kept["category_source"] != "transfer"


def test_own_name_upi_is_a_transfer(logged_in: TestClient) -> None:
    c = logged_in
    r = c.put("/api/statement-passwords/facts", json={"name": "Asha Kumari Verma"}, headers=CSRF)
    assert r.status_code in (200, 204), r.text
    bank = account(c, "Savings")
    me = add(c, bank, D, 500000, "UPI/ASHA KUMARI VER/612300001111/UPI")
    other = add(c, bank, D, 500000, "UPI/RAVI KUMAR/612300002222/UPI")
    assert me["category"] == "Own transfer" and me["why"] == "Your own name"
    assert other["category"] is None


def test_paired_transfers_and_card_bills_are_not_spending(logged_in: TestClient) -> None:
    c = logged_in
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    bank = account(c, "Savings")
    other = account(c, "Second bank")
    card = account(c, "Card", "credit_card")
    add(c, bank, today, -1000000, "IMPS/P2A/612300001111/SELF")
    add(c, other, today, 1000000, "IMPS/612300001111/FROM SAVINGS")
    add(c, bank, today, -200000, "UPI/CRED CLUB/612300003333/Payment")
    add(c, card, today, 200000, "PAYMENT RECEIVED - THANK YOU")
    add(c, card, today, -45000, "RAZ*SWIGGY LIMITEBENGALURU")
    d = c.get("/api/dashboard").json()
    assert d["month_spent_paise"] == 45000
    this = next(m for m in d["cashflow"] if m["month"] == today.strftime("%Y-%m"))
    assert this["income_paise"] == 0 and this["spent_paise"] == 45000
    assert d["uncategorised"] == 0


# --- categories -------------------------------------------------------------------------------


def test_categories_have_groups_and_can_be_renamed_hidden_merged(logged_in: TestClient) -> None:
    c = logged_in
    listed = {x["name"]: x for x in c.get("/api/categories").json()}
    assert listed["Groceries"]["group_name"] == "Food"
    assert listed["Home & repairs"]["group_name"] == "Home"
    assert listed["Lent & borrowed"]["kind"] == "transfer"
    assert listed["Salary"]["group_name"] is None

    a = c.post(
        "/api/categories",
        json={"name": "Pets", "kind": "expense", "group_name": "Home"},
        headers=CSRF,
    ).json()
    b = c.post("/api/categories", json={"name": "Pet food", "kind": "expense"}, headers=CSRF).json()
    bank = account(c, "Savings")
    t = add(c, bank, D, -50000, "UPI/PAWS SHOP/6123/UPI", category_id=b["id"])
    c.post("/api/rules", json={"pattern": "paws", "category_id": b["id"]}, headers=CSRF)
    r = c.patch(
        f"/api/categories/{a['id']}", json={"name": "Pet care", "hidden": True}, headers=CSRF
    )
    assert r.json()["name"] == "Pet care" and r.json()["hidden"] is True
    assert (
        c.patch(f"/api/categories/{a['id']}", json={"name": "Pet food"}, headers=CSRF).status_code
        == 409
    )
    bad = c.post(
        f"/api/categories/{b['id']}/merge", json={"into_id": cats(c)["Salary"]}, headers=CSRF
    )
    assert bad.status_code == 422
    m = c.post(f"/api/categories/{b['id']}/merge", json={"into_id": a["id"]}, headers=CSRF)
    assert m.status_code == 200 and m.json()["transactions"] == 1 and m.json()["rules"] == 1
    assert rows(c)[t["id"]]["category"] == "Pet care"
    assert "Pet food" not in cats(c)


# --- migration --------------------------------------------------------------------------------


def test_migration_0007_marks_existing_categories_as_yours(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm6.db'}"
    upgrade(url, "0006")
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO accounts (name, kind, tracking, currency, opening_balance_paise,"
                " archived, is_demo, created_at) VALUES ('A', 'bank', 'transactions', 'INR', 0,"
                " 0, 0, '2026-10-01')"
            )
        )
        groceries = conn.execute(
            text("SELECT id FROM categories WHERE name = 'Groceries'")
        ).scalar()
        for i, cat in enumerate((groceries, None)):
            conn.execute(
                text(
                    "INSERT INTO transactions (account_id, posted_on, amount_paise, description,"
                    " category_id, source, created_at, updated_at) VALUES (1, '2026-10-01', -100,"
                    " :d, :c, 'manual', '2026-10-01', '2026-10-01')"
                ),
                {"c": cat, "d": f"row {i}"},
            )
    engine.dispose()
    upgrade(url)
    engine = make_engine(url)
    assert "rules" in inspect(engine).get_table_names()
    with engine.connect() as conn:
        got = (
            conn.execute(text("SELECT category_source FROM transactions ORDER BY id"))
            .scalars()
            .all()
        )
        assert got == ["manual", None]
        new = conn.execute(
            text("SELECT name, group_name FROM categories WHERE name IN ('Home & repairs', 'Rent')")
        ).all()
        assert dict(new) == {"Home & repairs": "Home", "Rent": "Home"}
    engine.dispose()
    downgrade(url, "0006")
    upgrade(url)  # the four new categories are kept by a downgrade and not added twice
    engine = make_engine(url)
    with engine.connect() as conn:
        n = conn.execute(text("SELECT count(*) FROM categories WHERE name = 'Lent & borrowed'"))
        assert n.scalar() == 1
    engine.dispose()


def test_backup_keeps_your_rules_and_why(logged_in: TestClient) -> None:
    from hisaab.ledger.backup import export_all, restore_all

    c = logged_in
    k = cats(c)
    icici = account(c, "ICICI Savings")
    kotak = account(c, "Kotak Savings")
    add(c, icici, D, -3000000, "IMPS/P2A/612300001111/SELF")
    add(c, kotak, D, 3000000, "IMPS/612300001111/FROM ICICI")
    c.post(
        "/api/rules",
        json={"pattern": "corner chai", "category_id": k["Snacks & drinks"]},
        headers=CSRF,
    )
    add(c, kotak, D, -2000, "UPI/CORNER CHAI/612300002222/UPI")
    app: Any = c.app
    with app.state.sessionmaker() as s:
        data = export_all(s)
        assert data["version"] == 3 and len(data["rules"]) == 1
        restore_all(s, data, replace=True)
        txns = list(s.scalars(select(Transaction).order_by(Transaction.id)))
        a, b, chai = txns
        assert a.transfer_peer_id == b.id and b.transfer_peer_id == a.id
        assert chai.category_source == "rule" and chai.rule_id is not None


def test_rows_posted_from_a_statement_are_sorted(
    logged_in: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from .statement_pdfs import november_bank, statement_pdf
    from .test_statement_import import auto_post, read, upload

    monkeypatch.setattr("hisaab.docs.api.kick_cas_import", lambda _r, _db: None)
    c = logged_in
    auto_post(c)
    doc = upload(c, "nov.pdf", statement_pdf("hdfc-savings", november_bank()))
    posted = read(c, doc["document_id"])
    assert posted["status"] == "posted"
    got = {
        t["description"].split()[0]: t for t in rows(c, account_id=posted["account_id"]).values()
    }
    assert got["NEFT"]["category"] == "Salary"
    assert got["ATM"]["category"] == "Cash withdrawal"
    assert got["INTEREST"]["category"] == "Interest"
    assert got["SMS"]["category"] == "Fees & charges"
    assert got["ACH"]["category"] == "SIP & mutual funds"
    assert all(t["category_source"] in ("rule", None) for t in got.values())


def test_every_builtin_rule_fits_its_columns() -> None:
    """SQLite ignores column lengths; Postgres and MySQL refuse a value that is too long."""
    from hisaab.ledger.builtin_rules import PACK
    from hisaab.models import Rule

    cols = Rule.__table__.c
    for name, values in {
        "builtin_key": [b.key for b in PACK],
        "field": [b.field for b in PACK],
        "op": [b.op for b in PACK],
        "pattern": [b.pattern for b in PACK],
        "set_payee": [b.payee for b in PACK if b.payee],
        "direction": [b.direction for b in PACK if b.direction],
    }.items():
        limit = getattr(cols[name].type, "length", None)
        if limit is not None:
            too_long = [v for v in values if len(v) > limit]
            assert not too_long, f"{name} longer than {limit}: {too_long[:3]}"


def test_a_pattern_that_is_too_long_is_refused_clearly(logged_in: TestClient) -> None:
    c = logged_in
    k = cats(c)
    r = c.post(
        "/api/rules", json={"pattern": "a" * 301, "category_id": k["Groceries"]}, headers=CSRF
    )
    assert r.status_code == 422
    assert "300" in r.text
    ok = c.post(
        "/api/rules", json={"pattern": "a" * 300, "category_id": k["Groceries"]}, headers=CSRF
    )
    assert ok.status_code == 201, ok.text
