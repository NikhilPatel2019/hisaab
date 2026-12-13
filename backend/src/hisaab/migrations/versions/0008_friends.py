"""A "Friends" category, in the Family group: money to and from friends that you don't expect
back (splitting a bill, a treat, a gift). Money you do expect back stays "Lent & borrowed".

Only adds the category: no row, rule or category you already have is touched.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

KIND, NAME, GROUP = "expense", "Friends", "Family"

categories = sa.table(
    "categories",
    sa.column("id", sa.Integer),
    sa.column("name", sa.String),
    sa.column("kind", sa.String),
    sa.column("group_name", sa.String),
    sa.column("hidden", sa.Boolean),
)


def upgrade() -> None:
    conn = op.get_bind()
    have = conn.scalar(
        sa.select(categories.c.id).where(categories.c.kind == KIND, categories.c.name == NAME)
    )
    if have is None:
        op.bulk_insert(
            categories, [{"kind": KIND, "name": NAME, "group_name": GROUP, "hidden": False}]
        )


def downgrade() -> None:
    # Rows in it go back to "not sorted yet" (the foreign key is ON DELETE SET NULL), and so
    # would rules pointing at it, so only remove it while nothing uses it.
    conn = op.get_bind()
    cid = conn.scalar(
        sa.select(categories.c.id).where(categories.c.kind == KIND, categories.c.name == NAME)
    )
    if cid is None:
        return
    used = conn.scalar(
        sa.text(
            "SELECT (SELECT COUNT(*) FROM transactions WHERE category_id = :c)"
            " + (SELECT COUNT(*) FROM rules WHERE category_id = :c)"
        ),
        {"c": cid},
    )
    if not used:
        conn.execute(sa.delete(categories).where(categories.c.id == cid))
