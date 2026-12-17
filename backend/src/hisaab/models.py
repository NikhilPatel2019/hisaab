"""Tables.

Money is stored as whole paise in a BIGINT: no floats, and the same on every database.
Amounts are signed from the account's point of view: money out is negative. A credit card's
balance is therefore negative while you owe the bank, so net worth is a plain sum.

Rules that keep one schema working on SQLite, PostgreSQL and MySQL:
- every string column has a length (MySQL needs it for indexes),
- constraint names come from a naming convention (Alembic batch mode needs them),
- timestamps are stored in UTC.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(dt: datetime | None) -> datetime | None:
    """SQLite and MySQL hand timestamps back without a zone; they were stored as UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class AppMeta(Base):
    __tablename__ = "app_meta"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class Secret(Base):
    """A value we must keep but must never show: bank PDF passwords, broker API keys."""

    __tablename__ = "secrets"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


# --- ledger -------------------------------------------------------------------------------

ACCOUNT_KINDS = (
    "bank",
    "cash",
    "wallet",
    "deposit",
    "investment",
    "retirement",
    "property",
    "other_asset",
    "credit_card",
    "loan",
    "other_liability",
)
LIABILITY_KINDS = frozenset({"credit_card", "loan", "other_liability"})
TRACKING_MODES = ("transactions", "balance", "holdings")
CATEGORY_KINDS = ("expense", "income", "transfer", "investment")
TXN_SOURCES = ("manual", "csv", "demo", "restore", "statement")


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    # "transactions": balance = opening + sum of transactions.
    # "balance": you record what it's worth now and then (EPF, FD, a house).
    # "holdings": units of funds and shares from your CAS, valued at market prices.
    tracking: Mapped[str] = mapped_column(String(20), default="transactions")
    institution: Mapped[str | None] = mapped_column(String(100), nullable=True)
    mask: Mapped[str | None] = mapped_column(String(8), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    opening_balance_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Links an account to where it comes from (a demat account, an investor's MF folios),
    # as a hash: account numbers themselves are never stored.
    external_key: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    transactions: Mapped[list[Transaction]] = relationship(
        back_populates="account", passive_deletes=True
    )

    @property
    def is_liability(self) -> bool:
        return self.kind in LIABILITY_KINDS


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("kind", "name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(60))
    kind: Mapped[str] = mapped_column(String(12))
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), nullable=True
    )
    # A short top level for reports ("Food", "Home", …). Income, transfers and investments
    # have none: their kind is their group.
    group_name: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Hidden categories stay on old rows but drop out of pickers.
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


RULE_SOURCES = ("user", "learned", "builtin")
RULE_FIELDS = ("payee", "narration", "remark")
RULE_OPS = ("contains", "starts", "is", "pattern", "own_name")
CATEGORY_SOURCES = ("manual", "rule", "transfer")


class Rule(Base):
    """'Rows like this go in that category.' One ordered list: your rules (made by hand or
    learned from a correction) top to bottom, then the built-in ones. First match wins."""

    __tablename__ = "rules"
    __table_args__ = (UniqueConstraint("builtin_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(10))
    # Stable id of a built-in rule, so an update of the pack finds it again (and leaves it off
    # if you switched it off).
    builtin_key: Mapped[str | None] = mapped_column(String(60), nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    field: Mapped[str] = mapped_column(String(10))
    op: Mapped[str] = mapped_column(String(10))
    pattern: Mapped[str] = mapped_column(Text)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=True
    )
    direction: Mapped[str | None] = mapped_column(String(3), nullable=True)  # in | out
    min_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    max_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id", ondelete="CASCADE"))
    set_payee: Mapped[str | None] = mapped_column(String(100), nullable=True)
    hits: Mapped[int] = mapped_column(Integer, default=0)
    last_hit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


RECURRING_STATUSES = ("suggested", "active", "dismissed", "ended")
RECURRING_KINDS = ("investments", "home", "bills", "subscriptions", "family", "income", "other")
RHYTHMS = ("weekly", "monthly", "days", "quarterly", "halfyearly", "yearly")
# missed: a payment didn't come by its date (and grace). price_changed: the amount moved.
# continues: maybe the same thing under a new payee (continues_from_id). resumed: a payment
# came after the series ended.
RECURRING_FLAGS = ("missed", "price_changed", "continues", "resumed")


class RecurringSeries(Base):
    """Money that goes out (or comes in) on a schedule: a SIP, rent, a subscription, salary.
    Hisaab suggests them from your ledger; only the ones you confirm are tracked."""

    __tablename__ = "recurring_series"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(10))
    direction: Mapped[str] = mapped_column(String(3))  # in | out
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), nullable=True
    )
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    rhythm: Mapped[str] = mapped_column(String(12))
    # For rhythm "days": every 28, 56 or 84 days (recharge packs).
    every_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    day_of_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The usual amount (positive), and for a varying one the range it moves in.
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    amount_min_paise: Mapped[int] = mapped_column(BigInteger)
    amount_max_paise: Mapped[int] = mapped_column(BigInteger)
    varies: Mapped[bool] = mapped_column(Boolean, default=False)
    first_paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_amount_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    flag: Mapped[str | None] = mapped_column(String(14), nullable=True)
    # The series this one may carry on (flag "continues"), or did carry on after a join. Kept
    # with no flag when you said it doesn't, so it isn't asked again.
    continues_from_id: Mapped[int | None] = mapped_column(
        ForeignKey("recurring_series.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    keys: Mapped[list[RecurringKey]] = relationship(
        back_populates="series", cascade="all, delete-orphan", passive_deletes=True
    )


class RecurringKey(Base):
    """A payee key a series is paid to. More than one after a join (rent, new landlord)."""

    __tablename__ = "recurring_keys"
    __table_args__ = (
        UniqueConstraint("series_id", "payee_key"),
        Index("ix_recurring_keys_payee_key", "payee_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("recurring_series.id", ondelete="CASCADE"))
    payee_key: Mapped[str] = mapped_column(String(12))

    series: Mapped[RecurringSeries] = relationship(back_populates="keys")


IMPORT_KINDS = ("csv", "statement")


class ImportBatch(Base):
    """One CSV file, or one statement, brought into one account. Lets you see what came from
    where, and undo it."""

    __tablename__ = "imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(10), default="csv", server_default="csv")
    # The statement in the Postbox this batch came from (kind "statement").
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64))
    rows_added: Mapped[int] = mapped_column(Integer, default=0)
    rows_duplicate: Mapped[int] = mapped_column(Integer, default=0)
    rows_skipped: Mapped[int] = mapped_column(Integer, default=0)
    mapping: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("account_id", "dedupe_hash"),
        Index("ix_transactions_account_posted", "account_id", "posted_on"),
        Index("ix_transactions_posted", "posted_on"),
        Index("ix_transactions_payee_key", "payee_key"),
        Index("ix_transactions_recurring_id", "recurring_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    posted_on: Mapped[date] = mapped_column(Date)
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    description: Mapped[str] = mapped_column(String(500))
    payee: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(100), nullable=True)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")
    import_id: Mapped[int | None] = mapped_column(
        ForeignKey("imports.id", ondelete="SET NULL"), nullable=True
    )
    # Same file imported twice → same hashes → nothing added the second time.
    dedupe_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The statement that found this row already in the ledger and vouched for it.
    confirmed_by: Mapped[int | None] = mapped_column(
        ForeignKey("statement_imports.id", ondelete="SET NULL"), nullable=True
    )
    # Why the row has its category: "manual" (you; never changed by any rule), "rule" (rule_id
    # says which), "transfer" (paired with transfer_peer_id), or null when not sorted yet.
    category_source: Mapped[str | None] = mapped_column(String(10), nullable=True)
    rule_id: Mapped[int | None] = mapped_column(
        ForeignKey("rules.id", ondelete="SET NULL"), nullable=True
    )
    # The other half of a transfer between two of your accounts. A row pointing at itself was
    # unpaired by you: it isn't paired again by itself.
    transfer_peer_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True
    )
    # Lowercase letters of the clean payee, first 12: groups truncated variants of one payee.
    payee_key: Mapped[str | None] = mapped_column(String(12), nullable=True)
    upi_remark: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The recurring payment (SIP, rent, subscription…) this row is one payment of.
    recurring_id: Mapped[int | None] = mapped_column(
        ForeignKey("recurring_series.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    account: Mapped[Account] = relationship(back_populates="transactions")
    category: Mapped[Category | None] = relationship()


class BalanceSnapshot(Base):
    """What an account was worth on a day: the value of a balance-tracked account,
    or a checkpoint ("the bank says ₹13,300") for a transaction-tracked one."""

    __tablename__ = "balance_snapshots"
    __table_args__ = (UniqueConstraint("account_id", "as_of"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    as_of: Mapped[date] = mapped_column(Date)
    balance_paise: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(20), default="manual")
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)


# --- documents (statements, CAS, tax forms) -------------------------------------------------

DOC_KINDS = (
    "bank_statement",
    "card_statement",
    "cas",
    "fund_statement",
    "broker",
    "tax",
    "payslip",
    "insurance",
    "other",
    "unknown",
)
DOC_STATUSES = ("needs_password", "needs_review", "filed", "ignored")
DOC_SOURCES = ("upload", "drive", "imap", "folder")


class Document(Base):
    """One unique file, stored once in the vault exactly as received (named by its SHA-256).

    Decrypted copies are never stored: they're made in memory when you open one.
    """

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    filename: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(100), default="application/pdf")
    source: Mapped[str] = mapped_column(String(20))
    sender: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    # Which stored password or recipe opened it. An id, never the password itself.
    unlocked_with: Mapped[str | None] = mapped_column(String(100), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="needs_review")
    kind: Mapped[str] = mapped_column(String(20), default="unknown")
    institution: Mapped[str | None] = mapped_column(String(100), nullable=True)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    classified_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DocumentSighting(Base):
    """Every time a source showed us a file. Lets re-runs skip what they've already seen,
    and counts duplicates (the same PDF from Drive and from email is stored once)."""

    __tablename__ = "document_sightings"
    __table_args__ = (UniqueConstraint("source", "source_ref"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(20))
    source_ref: Mapped[str] = mapped_column(String(400))
    outcome: Mapped[str] = mapped_column(String(20))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Connector(Base):
    __tablename__ = "connectors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))
    # Non-secret settings as JSON. Credentials live in the encrypted secret store.
    config: Mapped[str] = mapped_column(Text, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_summary: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DocRule(Base):
    """'Always file PDFs like this as …'. Every condition given must match."""

    __tablename__ = "doc_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100))
    match_sender: Mapped[str | None] = mapped_column(String(255), nullable=True)
    match_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    match_text: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kind: Mapped[str] = mapped_column(String(20))
    institution: Mapped[str | None] = mapped_column(String(100), nullable=True)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


STATEMENT_STATUSES = (
    "posted",
    "waiting",
    "mismatch",
    "needs_account",
    "ambiguous",
    "scan",
    "failed",
)


class StatementImport(Base):
    """The result of reading one bank or card statement: what it says, whether it adds up to the
    paisa, and what it put in the ledger. Narrations and amounts of rows aren't kept here; the
    statement itself, in the vault, is the record."""

    __tablename__ = "statement_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), unique=True
    )
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    format: Mapped[str | None] = mapped_column(String(40), nullable=True)
    format_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(4))  # bank | card
    mask: Mapped[str | None] = mapped_column(String(8), nullable=True)  # last 4 digits only
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    opening_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    closing_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    previous_balance_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_due_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    minimum_due_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    credit_limit_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    rows_found: Mapped[int] = mapped_column(Integer, default=0)
    rows_added: Mapped[int] = mapped_column(Integer, default=0)
    rows_matched: Mapped[int] = mapped_column(Integer, default=0)
    rows_ambiguous: Mapped[int] = mapped_column(Integer, default=0)
    import_id: Mapped[int | None] = mapped_column(
        ForeignKey("imports.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


# --- investments: instruments, holdings from CAS, prices ----------------------------------------

INSTRUMENT_KINDS = ("mf", "equity", "bond", "nps", "other")
ASSET_CLASSES = ("equity", "debt", "hybrid", "gold", "other")
PRICE_SOURCES = ("cas", "amfi", "mfapi", "nse", "bse", "manual", "broker")
HOLDING_SOURCES = ("cas", "broker")
# Units and prices are stored as whole numbers of millionths, so they stay exact on every
# database (SQLite has no true decimal type). Values stay in paise like the rest of the ledger.
E6 = 1_000_000


class Instrument(Base):
    """A fund, share, bond or NPS scheme, identified by its ISIN."""

    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    isin: Mapped[str] = mapped_column(String(20), unique=True)
    kind: Mapped[str] = mapped_column(String(10), default="other")
    name: Mapped[str] = mapped_column(String(200))
    amfi_code: Mapped[str | None] = mapped_column(String(12), nullable=True)
    symbol: Mapped[str | None] = mapped_column(String(40), nullable=True)
    asset_class: Mapped[str] = mapped_column(String(10), default="other")
    # How its gains are taxed (see tax/classes.py). Empty means "work it out"; "you" in
    # tax_class_source means you set it and it's never changed for you.
    tax_class: Mapped[str | None] = mapped_column(String(16), nullable=True)
    tax_class_source: Mapped[str] = mapped_column(String(4), default="auto", server_default="auto")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Holding(Base):
    """What an account held on a statement date. A CAS lists everything an account holds,
    so an account's latest holdings are the rows of its latest date."""

    __tablename__ = "holdings"
    __table_args__ = (UniqueConstraint("account_id", "instrument_id", "folio", "as_of"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    folio: Mapped[str] = mapped_column(String(40), default="")
    as_of: Mapped[date] = mapped_column(Date)
    units_e6: Mapped[int] = mapped_column(BigInteger)
    price_e6: Mapped[int] = mapped_column(BigInteger)
    value_paise: Mapped[int] = mapped_column(BigInteger)
    cost_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    # "cas": units, price and value exactly as a statement printed them.
    # "broker": units from your broker's API; the value follows market prices.
    source: Mapped[str] = mapped_column(String(10), default="cas", server_default="cas")


class Price(Base):
    """One closing price (or NAV) per instrument per day."""

    __tablename__ = "prices"
    __table_args__ = (UniqueConstraint("instrument_id", "price_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    price_date: Mapped[date] = mapped_column(Date)
    price_e6: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(10))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


INVEST_TXN_SOURCES = ("cas", "tradebook", "contract_note", "broker", "manual")
# Types hisaab writes itself, next to the ones a CAS uses (PURCHASE, REDEMPTION, SWITCH_IN…).
# Units are signed: positive in, negative out. So is the amount: what was paid for units in,
# what was received for units out.
TRADE_TYPES = ("BUY", "SELL", "BONUS", "SPLIT", "MERGER_IN", "MERGER_OUT")


class InvestmentTxn(Base):
    """A purchase, redemption, switch or dividend from a detailed CAMS/KFintech CAS, or a
    share bought or sold from a broker's tradebook or contract note."""

    __tablename__ = "investment_txns"
    __table_args__ = (
        UniqueConstraint("account_id", "dedupe_hash"),
        Index("ix_investment_txns_trade_ref", "trade_ref"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    folio: Mapped[str] = mapped_column(String(40), default="")
    txn_date: Mapped[date] = mapped_column(Date)
    type: Mapped[str] = mapped_column(String(24))
    description: Mapped[str] = mapped_column(String(200))
    units_e6: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price_e6: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    amount_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    balance_e6: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    dedupe_hash: Mapped[str] = mapped_column(String(64))
    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(16), default="cas", server_default="cas")
    # The exchange's trade number, so a tradebook and a contract note find the same trade.
    trade_ref: Mapped[str | None] = mapped_column(String(40), nullable=True)
    exchange: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Brokerage, exchange and clearing charges, SEBI fee, stamp duty and GST on them: part of
    # the cost of a buy, taken off the value of a sale. STT is kept apart: it isn't deductible.
    charges_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    stt_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class CasImport(Base):
    """The result of reading one CAS document: what came in, and any warnings to show."""

    __tablename__ = "cas_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), unique=True
    )
    file_type: Mapped[str | None] = mapped_column(String(12), nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(12))  # ok | warnings | failed
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    warnings: Mapped[str] = mapped_column(Text, default="[]")
    holdings: Mapped[int] = mapped_column(Integer, default=0)
    txns: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


# --- broker connections and the nightly sync ----------------------------------------------------

BROKER_KINDS = ("kite", "groww")
BROKER_NEEDS = ("login", "secret", "link", "subscription")
SYNC_TRIGGERS = ("schedule", "catchup", "manual", "postbox", "login", "cli")
SYNC_STATUSES = ("running", "ok", "partial", "failed", "skipped")


class BrokerConnection(Base):
    """A broker account hisaab reads holdings from. Keys and tokens live in the secret store."""

    __tablename__ = "broker_connections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))
    # The holdings account this broker's demat writes into (often the one your CAS made).
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    # Non-secret settings as JSON, e.g. the Kite app's API key.
    config: Mapped[str] = mapped_column(Text, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # A one-way hash of the broker's client id: tells two logins apart, reveals nothing.
    identity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # When the current session token stops working. Mirrors the encrypted token's expiry so
    # status pages never need to decrypt anything.
    session_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # What the person must do before the next sync can work: login | secret | link | subscription.
    needs: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_summary: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SyncRun(Base):
    """One run of the sync: what started it, and what each step did."""

    __tablename__ = "sync_runs"
    __table_args__ = (Index("ix_sync_runs_started_at", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trigger: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12), default="running")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owner: Mapped[str] = mapped_column(String(64))
    # Every step, for every connection: what counts as "tonight's sync". A Fetch now for one
    # broker, or `hisaab sync --only prices`, is a partial run.
    full: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # JSON list of {"step", "status", "text", "secs"}.
    steps: Mapped[str] = mapped_column(Text, default="[]")
    summary: Mapped[str | None] = mapped_column(String(300), nullable=True)


class Lock(Base):
    """A lease: whoever holds an unexpired row may run. Works across processes and machines."""

    __tablename__ = "locks"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64))
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# --- tax (M8) -----------------------------------------------------------------------------------

TRADE_DOC_KINDS = ("tradebook", "contract_note", "tax_pnl")
TERMS = ("short", "long")


class TradeImport(Base):
    """The result of reading one broker document: a tradebook, a contract note or a Tax P&L."""

    __tablename__ = "trade_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), unique=True
    )
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))  # ok | warnings | failed | needs_account
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    rows: Mapped[int] = mapped_column(Integer, default=0)
    added: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    # A Tax P&L's sales, as JSON, for the cross-check. Empty for trades: those become rows.
    data: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class CapitalGain(Base):
    """One closed lot: the units of one purchase that one sale used up (FIFO). Rebuilt in full
    from investment_txns whenever they change, so it's never edited by hand."""

    __tablename__ = "capital_gains"
    __table_args__ = (
        Index("ix_capital_gains_tax_year", "tax_year"),
        Index("ix_capital_gains_sell_txn_id", "sell_txn_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"))
    folio: Mapped[str] = mapped_column(String(40), default="")
    sell_txn_id: Mapped[int] = mapped_column(ForeignKey("investment_txns.id", ondelete="CASCADE"))
    # None when the units came from before the first trade hisaab knows of.
    buy_txn_id: Mapped[int | None] = mapped_column(
        ForeignKey("investment_txns.id", ondelete="SET NULL"), nullable=True
    )
    units_e6: Mapped[int] = mapped_column(BigInteger)
    buy_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    sell_date: Mapped[date] = mapped_column(Date)
    cost_paise: Mapped[int] = mapped_column(BigInteger)  # with the buy's charges
    sale_paise: Mapped[int] = mapped_column(BigInteger)  # before the sale's charges
    charges_paise: Mapped[int] = mapped_column(BigInteger, default=0)  # the sale's share
    stt_paise: Mapped[int] = mapped_column(BigInteger, default=0)  # not deducted; shown
    gain_paise: Mapped[int] = mapped_column(BigInteger)
    holding_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    term: Mapped[str] = mapped_column(String(5))
    tax_class: Mapped[str] = mapped_column(String(16))
    tax_year: Mapped[str] = mapped_column(String(7))  # "2026-27"
    rules_version: Mapped[str] = mapped_column(String(20))
    # Something to look at: "no purchase found", "intraday", "approximate cost".
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)


TAX_ENTRY_KINDS = (
    "salary_gross",
    "tds",
    "advance_tax",
    "self_assessment",
    "deduction_80c",
    "deduction_80d",
    "deduction_other",
    "other_income",
    "loss_cf_st",
    "loss_cf_lt",
)


class TaxEntry(Base):
    """A figure you give for a tax year: gross salary from Form 16, TDS, a tax payment, a
    deduction, a loss carried forward from an earlier year."""

    __tablename__ = "tax_entries"
    __table_args__ = (Index("ix_tax_entries_tax_year", "tax_year"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tax_year: Mapped[str] = mapped_column(String(7))
    kind: Mapped[str] = mapped_column(String(20))
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    # When it was paid (TDS, advance tax): decides which instalment it counts towards.
    paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="you", server_default="you")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TaxSettings(Base):
    """One row: which regime you want compared first, and your age band."""

    __tablename__ = "tax_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    regime: Mapped[str] = mapped_column(String(4), default="auto", server_default="auto")
    age_band: Mapped[str] = mapped_column(String(8), default="below60", server_default="below60")
    resident: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
