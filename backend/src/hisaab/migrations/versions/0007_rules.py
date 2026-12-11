"""Categories and rules: the rules list, why each row has its category, transfer pairs,
category groups and four new categories.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-11
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# Snapshots, kept here (not imported) so this migration always does the same thing.
NEW_CATEGORIES = [
    ("expense", "Home & repairs"),
    ("expense", "Gadgets & electronics"),
    ("expense", "Donations & religious"),
    ("transfer", "Lent & borrowed"),
]
GROUPS = {
    "Food": ("Groceries", "Food delivery", "Dining out", "Snacks & drinks"),
    "Home": ("Rent", "Electricity & utilities", "Household help", "Home & repairs"),
    "Bills": ("Bills & recharges", "Subscriptions", "Insurance", "Loan EMI"),
    "Transport": ("Local transport", "Fuel", "Travel"),
    "Shopping": ("Shopping", "Clothes", "Gadgets & electronics"),
    "Health": ("Health", "Fitness", "Personal care"),
    "Lifestyle": ("Entertainment", "Education"),
    "Family": ("Family & gifts", "Donations & religious"),
    "Money": ("Fees & charges", "Taxes"),
    "Other": ("Other spending",),
}


def upgrade() -> None:
    op.create_table(
        "rules",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("source", sa.String(length=10), nullable=False),
        sa.Column("builtin_key", sa.String(length=60), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("field", sa.String(length=10), nullable=False),
        sa.Column("op", sa.String(length=10), nullable=False),
        sa.Column("pattern", sa.String(length=300), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=True),
        sa.Column("direction", sa.String(length=3), nullable=True),
        sa.Column("min_paise", sa.BigInteger(), nullable=True),
        sa.Column("max_paise", sa.BigInteger(), nullable=True),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("set_payee", sa.String(length=100), nullable=True),
        sa.Column("hits", sa.Integer(), nullable=False),
        sa.Column("last_hit_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_rules_account_id_accounts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_rules_category_id_categories"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rules")),
        sa.UniqueConstraint("builtin_key", name=op.f("uq_rules_builtin_key")),
    )
    with op.batch_alter_table("categories") as batch:
        batch.add_column(sa.Column("group_name", sa.String(length=40), nullable=True))
        batch.add_column(
            sa.Column("hidden", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
    with op.batch_alter_table("transactions") as batch:
        batch.add_column(sa.Column("category_source", sa.String(length=10), nullable=True))
        batch.add_column(sa.Column("rule_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("transfer_peer_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("payee_key", sa.String(length=12), nullable=True))
        batch.add_column(sa.Column("upi_remark", sa.String(length=100), nullable=True))
        batch.create_foreign_key(
            op.f("fk_transactions_rule_id_rules"), "rules", ["rule_id"], ["id"], ondelete="SET NULL"
        )
        batch.create_foreign_key(
            op.f("fk_transactions_transfer_peer_id_transactions"),
            "transactions",
            ["transfer_peer_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index("ix_transactions_payee_key", ["payee_key"], unique=False)

    categories = sa.table(
        "categories",
        sa.column("name", sa.String),
        sa.column("kind", sa.String),
        sa.column("group_name", sa.String),
        sa.column("hidden", sa.Boolean),
    )
    conn = op.get_bind()
    have = {(k, n) for k, n in conn.execute(sa.select(categories.c.kind, categories.c.name))}
    op.bulk_insert(
        categories,
        [
            {"kind": kind, "name": name, "hidden": False}
            for kind, name in NEW_CATEGORIES
            if (kind, name) not in have
        ],
    )
    for group, names in GROUPS.items():
        conn.execute(
            sa.update(categories)
            .where(categories.c.kind == "expense", categories.c.name.in_(names))
            .values(group_name=group)
        )
    # Whatever already has a category got it from you (by hand or from a CSV column).
    txns = sa.table(
        "transactions",
        sa.column("category_id", sa.Integer),
        sa.column("category_source", sa.String),
    )
    conn.execute(
        sa.update(txns).where(txns.c.category_id.is_not(None)).values(category_source="manual")
    )


def downgrade() -> None:
    with op.batch_alter_table("transactions") as batch:
        batch.drop_index("ix_transactions_payee_key")
        batch.drop_constraint(
            op.f("fk_transactions_transfer_peer_id_transactions"), type_="foreignkey"
        )
        batch.drop_constraint(op.f("fk_transactions_rule_id_rules"), type_="foreignkey")
        batch.drop_column("upi_remark")
        batch.drop_column("payee_key")
        batch.drop_column("transfer_peer_id")
        batch.drop_column("rule_id")
        batch.drop_column("category_source")
    with op.batch_alter_table("categories") as batch:
        batch.drop_column("hidden")
        batch.drop_column("group_name")
    op.drop_table("rules")
    # The four categories added here stay: rows may use them.
