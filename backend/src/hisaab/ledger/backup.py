"""Export everything to one JSON file, and restore it into any supported database.

IDs are remapped on restore, so a backup from SQLite loads into PostgreSQL or MySQL
(or a fresh SQLite) and gives the same balances. Stored secrets are not exported:
they're encrypted with your HISAAB_SECRET_KEY and should stay with it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from hisaab import __version__
from hisaab.models import (
    Account,
    BalanceSnapshot,
    Category,
    ImportBatch,
    RecurringKey,
    RecurringSeries,
    Rule,
    StatementImport,
    TaxEntry,
    TaxSettings,
    Transaction,
)

FORMAT = "hisaab-backup"
# 2: category groups, rules, and why each row has its category (M6).
# 3: recurring payments you confirmed, ended or dismissed, and which rows are theirs (M7).
# 4: figures you gave for tax (Form 16 salary, TDS, payments, deductions) and tax settings (M8).
VERSION = 4

_ACCOUNT_FIELDS = [
    "id",
    "name",
    "kind",
    "tracking",
    "institution",
    "mask",
    "currency",
    "opening_balance_paise",
    "archived",
    "is_demo",
    "notes",
]
_TXN_FIELDS = [
    "id",
    "account_id",
    "posted_on",
    "amount_paise",
    "description",
    "payee",
    "reference",
    "category_id",
    "notes",
    "source",
    "import_id",
    "dedupe_hash",
    "category_source",
    "rule_id",
    "transfer_peer_id",
    "payee_key",
    "upi_remark",
    "recurring_id",
]
_RULE_FIELDS = [
    "id",
    "source",
    "position",
    "enabled",
    "field",
    "op",
    "pattern",
    "account_id",
    "direction",
    "min_paise",
    "max_paise",
    "category_id",
    "set_payee",
    "hits",
]
_IMPORT_FIELDS = [
    "id",
    "account_id",
    "kind",
    "filename",
    "file_sha256",
    "rows_added",
    "rows_duplicate",
    "rows_skipped",
    "mapping",
]
_SNAP_FIELDS = ["id", "account_id", "as_of", "balance_paise", "source", "note"]
_SERIES_FIELDS = [
    "id",
    "name",
    "kind",
    "status",
    "direction",
    "category_id",
    "account_id",
    "rhythm",
    "every_days",
    "day_of_month",
    "amount_paise",
    "amount_min_paise",
    "amount_max_paise",
    "varies",
    "first_paid_on",
    "next_due_on",
    "last_paid_on",
    "last_amount_paise",
    "flag",
    "continues_from_id",
]
_SERIES_DATES = ("first_paid_on", "next_due_on", "last_paid_on")
_TAX_ENTRY_FIELDS = ["tax_year", "kind", "amount_paise", "paid_on", "note", "source"]


class BackupError(Exception):
    pass


def _row(obj: object, fields: list[str]) -> dict[str, Any]:
    out = {}
    for f in fields:
        v = getattr(obj, f)
        out[f] = v.isoformat() if isinstance(v, date) else v
    return out


def export_all(session: Session) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "version": VERSION,
        "app_version": __version__,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "categories": [
            _row(c, ["id", "name", "kind", "parent_id", "group_name", "hidden"])
            for c in session.scalars(select(Category).order_by(Category.id))
        ],
        # Your own rules; built-in ones come with the app, only which you switched off.
        "rules": [
            _row(r, _RULE_FIELDS)
            for r in session.scalars(select(Rule).where(Rule.source != "builtin").order_by(Rule.id))
        ],
        "builtin_rules_off": sorted(
            k
            for k in session.scalars(
                select(Rule.builtin_key).where(Rule.source == "builtin", Rule.enabled.is_(False))
            )
            if k
        ),
        "accounts": [
            _row(a, _ACCOUNT_FIELDS) for a in session.scalars(select(Account).order_by(Account.id))
        ],
        "imports": [
            _row(i, _IMPORT_FIELDS)
            for i in session.scalars(select(ImportBatch).order_by(ImportBatch.id))
        ],
        "transactions": [
            _row(t, _TXN_FIELDS)
            for t in session.scalars(select(Transaction).order_by(Transaction.id))
        ],
        "snapshots": [
            _row(s, _SNAP_FIELDS)
            for s in session.scalars(select(BalanceSnapshot).order_by(BalanceSnapshot.id))
        ],
        # Suggestions are found again from the ledger; only your answers are kept.
        "recurring": [
            {**_row(s, _SERIES_FIELDS), "payee_keys": sorted(k.payee_key for k in s.keys)}
            for s in session.scalars(
                select(RecurringSeries)
                .where(RecurringSeries.status != "suggested")
                .order_by(RecurringSeries.id)
            )
        ],
        "tax_entries": [
            _row(e, _TAX_ENTRY_FIELDS)
            for e in session.scalars(select(TaxEntry).order_by(TaxEntry.id))
        ],
        "tax_settings": [
            _row(t, ["regime", "age_band", "resident"])
            for t in session.scalars(select(TaxSettings))
        ],
    }


def ledger_is_empty(session: Session) -> bool:
    return not session.scalar(select(func.count()).select_from(Account))


def wipe_ledger(session: Session) -> None:
    # Statement results describe what's in the ledger, so they go with it (and are read again).
    session.execute(delete(StatementImport))
    session.execute(delete(TaxEntry))
    session.execute(delete(TaxSettings))
    session.execute(update(Transaction).values(recurring_id=None))
    session.execute(update(RecurringSeries).values(continues_from_id=None))
    session.execute(delete(RecurringKey))
    session.execute(delete(RecurringSeries))
    for model in (Transaction, BalanceSnapshot, ImportBatch, Account):
        session.execute(delete(model))
    session.flush()


def restore_all(session: Session, data: dict[str, Any], replace: bool = False) -> dict[str, int]:
    if data.get("format") != FORMAT:
        raise BackupError("This isn't a hisaab backup file.")
    if int(data.get("version", 0)) > VERSION:
        raise BackupError("This backup is from a newer hisaab. Update first.")
    if not ledger_is_empty(session):
        if not replace:
            raise BackupError(
                "This database already has accounts. Restore into an empty one, "
                "or pass --replace to wipe it first."
            )
        wipe_ledger(session)

    # Categories: match on (kind, name); create any that are missing.
    existing = {(c.kind, c.name): c for c in session.scalars(select(Category))}
    cat_map: dict[int, int] = {}
    pending_parents: list[tuple[Category, int]] = []
    for c in data.get("categories", []):
        cat = existing.get((c["kind"], c["name"]))
        if cat is None:
            cat = Category(name=c["name"], kind=c["kind"])
            session.add(cat)
            session.flush()
            existing[(cat.kind, cat.name)] = cat
        cat_map[c["id"]] = cat.id
        if "group_name" in c:
            cat.group_name = c["group_name"]
        if "hidden" in c:
            cat.hidden = bool(c["hidden"])
        if c.get("parent_id"):
            pending_parents.append((cat, c["parent_id"]))
    for cat, old_parent in pending_parents:
        cat.parent_id = cat_map.get(old_parent)

    acct_map: dict[int, int] = {}
    for a in data.get("accounts", []):
        fields = {k: v for k, v in a.items() if k != "id"}
        account = Account(**fields)
        session.add(account)
        session.flush()
        acct_map[a["id"]] = account.id

    import_map: dict[int, int] = {}
    for i in data.get("imports", []):
        fields = {k: v for k, v in i.items() if k != "id"}
        fields["account_id"] = acct_map[i["account_id"]]
        batch = ImportBatch(**fields)
        session.add(batch)
        session.flush()
        import_map[i["id"]] = batch.id

    rule_map: dict[int, int] = {}
    if "rules" in data:
        session.execute(delete(Rule).where(Rule.source != "builtin"))
    for r in data.get("rules", []):
        if r.get("category_id") not in cat_map:
            continue
        fields = {k: v for k, v in r.items() if k != "id"}
        fields["category_id"] = cat_map[r["category_id"]]
        fields["account_id"] = acct_map.get(r["account_id"]) if r.get("account_id") else None
        rule = Rule(**fields)
        session.add(rule)
        session.flush()
        rule_map[r["id"]] = rule.id
    off = set(data.get("builtin_rules_off", []))
    if off:
        from hisaab.ledger.rules import ensure_builtins

        ensure_builtins(session)
        for rule in session.scalars(select(Rule).where(Rule.source == "builtin")):
            rule.enabled = rule.builtin_key not in off

    series_map: dict[int, int] = {}
    links: list[tuple[RecurringSeries, int]] = []
    for r in data.get("recurring", []):
        fields = {k: v for k, v in r.items() if k not in ("id", "payee_keys", "continues_from_id")}
        fields["category_id"] = cat_map.get(r["category_id"]) if r.get("category_id") else None
        fields["account_id"] = acct_map.get(r["account_id"]) if r.get("account_id") else None
        for f in _SERIES_DATES:
            fields[f] = date.fromisoformat(r[f]) if r.get(f) else None
        series = RecurringSeries(**fields)
        series.keys = [RecurringKey(payee_key=k) for k in r.get("payee_keys", [])]
        session.add(series)
        session.flush()
        series_map[r["id"]] = series.id
        if r.get("continues_from_id"):
            links.append((series, r["continues_from_id"]))
    for series, old in links:
        series.continues_from_id = series_map.get(old)

    txns = []
    peers: list[tuple[Transaction, int]] = []
    old_ids: dict[int, Transaction] = {}
    for t in data.get("transactions", []):
        fields = {k: v for k, v in t.items() if k not in ("id", "transfer_peer_id")}
        fields["account_id"] = acct_map[t["account_id"]]
        fields["posted_on"] = date.fromisoformat(t["posted_on"])
        fields["category_id"] = cat_map.get(t["category_id"]) if t.get("category_id") else None
        fields["import_id"] = import_map.get(t["import_id"]) if t.get("import_id") else None
        fields["rule_id"] = rule_map.get(t["rule_id"]) if t.get("rule_id") else None
        fields["recurring_id"] = (
            series_map.get(t["recurring_id"]) if t.get("recurring_id") else None
        )
        if fields.get("category_source") == "rule" and fields["rule_id"] is None:
            fields["category_source"] = None  # a built-in rule: sorted again by the rules
            fields["category_id"] = None
        txn = Transaction(**fields)
        txns.append(txn)
        old_ids[t["id"]] = txn
        if t.get("transfer_peer_id"):
            peers.append((txn, t["transfer_peer_id"]))
    for start in range(0, len(txns), 1000):
        session.add_all(txns[start : start + 1000])
        session.flush()
    for txn, old_peer in peers:
        other = old_ids.get(old_peer)
        txn.transfer_peer_id = other.id if other is not None else None
        if other is None and txn.category_source == "transfer":
            txn.category_source, txn.category_id = None, None
    session.flush()

    for s in data.get("snapshots", []):
        fields = {k: v for k, v in s.items() if k != "id"}
        fields["account_id"] = acct_map[s["account_id"]]
        fields["as_of"] = date.fromisoformat(s["as_of"])
        session.add(BalanceSnapshot(**fields))
    for e in data.get("tax_entries", []):
        fields = {k: e.get(k) for k in _TAX_ENTRY_FIELDS}
        fields["paid_on"] = date.fromisoformat(e["paid_on"]) if e.get("paid_on") else None
        session.add(TaxEntry(**fields))
    for t in data.get("tax_settings", [])[:1]:
        session.add(
            TaxSettings(id=1, regime=t["regime"], age_band=t["age_band"], resident=t["resident"])
        )
    session.commit()
    return {
        "accounts": len(acct_map),
        "transactions": len(txns),
        "snapshots": len(data.get("snapshots", [])),
        "imports": len(import_map),
    }
