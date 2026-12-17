"""Tax and capital gains: trades from a broker's tradebook and contract notes, a tax class per
instrument, closed lots (capital gains), figures you give for a tax year, and tax settings.

Adds columns and tables only: every row you already have stays as it is. Existing fund
transactions are marked as coming from a CAS.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("investment_txns") as batch:
        batch.add_column(
            sa.Column("source", sa.String(length=16), server_default="cas", nullable=False)
        )
        batch.add_column(sa.Column("trade_ref", sa.String(length=40), nullable=True))
        batch.add_column(sa.Column("exchange", sa.String(length=8), nullable=True))
        batch.add_column(sa.Column("charges_paise", sa.BigInteger(), nullable=True))
        batch.add_column(sa.Column("stt_paise", sa.BigInteger(), nullable=True))
        batch.create_index("ix_investment_txns_trade_ref", ["trade_ref"], unique=False)
    with op.batch_alter_table("instruments") as batch:
        batch.add_column(sa.Column("tax_class", sa.String(length=16), nullable=True))
        batch.add_column(
            sa.Column(
                "tax_class_source", sa.String(length=4), server_default="auto", nullable=False
            )
        )

    op.create_table(
        "trade_imports",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("message", sa.String(length=500), nullable=True),
        sa.Column("rows", sa.Integer(), nullable=False),
        sa.Column("added", sa.Integer(), nullable=False),
        sa.Column("updated", sa.Integer(), nullable=False),
        sa.Column("data", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_trade_imports_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trade_imports")),
        sa.UniqueConstraint("document_id", name=op.f("uq_trade_imports_document_id")),
    )
    op.create_table(
        "capital_gains",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("folio", sa.String(length=40), nullable=False),
        sa.Column("sell_txn_id", sa.Integer(), nullable=False),
        sa.Column("buy_txn_id", sa.Integer(), nullable=True),
        sa.Column("units_e6", sa.BigInteger(), nullable=False),
        sa.Column("buy_date", sa.Date(), nullable=True),
        sa.Column("sell_date", sa.Date(), nullable=False),
        sa.Column("cost_paise", sa.BigInteger(), nullable=False),
        sa.Column("sale_paise", sa.BigInteger(), nullable=False),
        sa.Column("charges_paise", sa.BigInteger(), nullable=False),
        sa.Column("stt_paise", sa.BigInteger(), nullable=False),
        sa.Column("gain_paise", sa.BigInteger(), nullable=False),
        sa.Column("holding_days", sa.Integer(), nullable=True),
        sa.Column("term", sa.String(length=5), nullable=False),
        sa.Column("tax_class", sa.String(length=16), nullable=False),
        sa.Column("tax_year", sa.String(length=7), nullable=False),
        sa.Column("rules_version", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_capital_gains_account_id_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["instrument_id"],
            ["instruments.id"],
            name=op.f("fk_capital_gains_instrument_id_instruments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["sell_txn_id"],
            ["investment_txns.id"],
            name=op.f("fk_capital_gains_sell_txn_id_investment_txns"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["buy_txn_id"],
            ["investment_txns.id"],
            name=op.f("fk_capital_gains_buy_txn_id_investment_txns"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_capital_gains")),
    )
    op.create_index("ix_capital_gains_tax_year", "capital_gains", ["tax_year"], unique=False)
    op.create_index("ix_capital_gains_sell_txn_id", "capital_gains", ["sell_txn_id"], unique=False)
    op.create_table(
        "tax_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tax_year", sa.String(length=7), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=True),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("source", sa.String(length=20), server_default="you", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tax_entries")),
    )
    op.create_index("ix_tax_entries_tax_year", "tax_entries", ["tax_year"], unique=False)
    op.create_table(
        "tax_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("regime", sa.String(length=4), server_default="auto", nullable=False),
        sa.Column("age_band", sa.String(length=8), server_default="below60", nullable=False),
        sa.Column("resident", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tax_settings")),
    )


def downgrade() -> None:
    op.drop_table("tax_settings")
    op.drop_index("ix_tax_entries_tax_year", table_name="tax_entries")
    op.drop_table("tax_entries")
    # The table goes with its foreign keys and indexes, so MySQL has nothing to complain about.
    op.drop_table("capital_gains")
    op.drop_table("trade_imports")
    with op.batch_alter_table("instruments") as batch:
        batch.drop_column("tax_class_source")
        batch.drop_column("tax_class")
    with op.batch_alter_table("investment_txns") as batch:
        batch.drop_index("ix_investment_txns_trade_ref")
        batch.drop_column("stt_paise")
        batch.drop_column("charges_paise")
        batch.drop_column("exchange")
        batch.drop_column("trade_ref")
        batch.drop_column("source")
