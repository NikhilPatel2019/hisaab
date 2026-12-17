"""Recurring payments: series hisaab suggests from the ledger (SIPs, rent, subscriptions,
salary), the payee keys each is paid to, and which rows are payments of which series.

Only adds tables and one empty column: no row, rule or category you already have is touched.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "recurring_series",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("direction", sa.String(length=3), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("account_id", sa.Integer(), nullable=True),
        sa.Column("rhythm", sa.String(length=12), nullable=False),
        sa.Column("every_days", sa.Integer(), nullable=True),
        sa.Column("day_of_month", sa.Integer(), nullable=True),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
        sa.Column("amount_min_paise", sa.BigInteger(), nullable=False),
        sa.Column("amount_max_paise", sa.BigInteger(), nullable=False),
        sa.Column("varies", sa.Boolean(), nullable=False),
        sa.Column("first_paid_on", sa.Date(), nullable=True),
        sa.Column("next_due_on", sa.Date(), nullable=True),
        sa.Column("last_paid_on", sa.Date(), nullable=True),
        sa.Column("last_amount_paise", sa.BigInteger(), nullable=True),
        sa.Column("flag", sa.String(length=14), nullable=True),
        sa.Column("continues_from_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_recurring_series_account_id_accounts"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_recurring_series_category_id_categories"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["continues_from_id"],
            ["recurring_series.id"],
            name=op.f("fk_recurring_series_continues_from_id_recurring_series"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recurring_series")),
    )
    op.create_table(
        "recurring_keys",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("series_id", sa.Integer(), nullable=False),
        sa.Column("payee_key", sa.String(length=12), nullable=False),
        sa.ForeignKeyConstraint(
            ["series_id"],
            ["recurring_series.id"],
            name=op.f("fk_recurring_keys_series_id_recurring_series"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recurring_keys")),
        sa.UniqueConstraint(
            "series_id", "payee_key", name=op.f("uq_recurring_keys_series_id_payee_key")
        ),
    )
    op.create_index("ix_recurring_keys_payee_key", "recurring_keys", ["payee_key"], unique=False)
    with op.batch_alter_table("transactions") as batch:
        batch.add_column(sa.Column("recurring_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            op.f("fk_transactions_recurring_id_recurring_series"),
            "recurring_series",
            ["recurring_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index("ix_transactions_recurring_id", ["recurring_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("transactions") as batch:
        # The foreign key first: MySQL won't drop an index a foreign key still uses.
        batch.drop_constraint(
            op.f("fk_transactions_recurring_id_recurring_series"), type_="foreignkey"
        )
        batch.drop_index("ix_transactions_recurring_id")
        batch.drop_column("recurring_id")
    op.drop_index("ix_recurring_keys_payee_key", table_name="recurring_keys")
    op.drop_table("recurring_keys")
    op.drop_table("recurring_series")
