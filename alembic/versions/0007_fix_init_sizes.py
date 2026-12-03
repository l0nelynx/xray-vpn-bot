"""Fix integer sizes for Postgres compatibility (INT to BIGINT)

Revision ID: 0007_fix_int_sizes
Revises: 0006_postgres_compat
Create Date: 2026-05-14
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "0007_fix_int_sizes"
down_revision = "0006_postgres_compat"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Widen the users primary key and vip field to accommodate large values.
    with op.batch_alter_table("users") as batch:
        batch.alter_column("id",
                           existing_type=sa.Integer(),
                           type_=sa.BigInteger(),
                           existing_nullable=False)
        batch.alter_column("vip",
                           existing_type=sa.Integer(),
                           type_=sa.BigInteger(),
                           existing_nullable=True)

    # 2. Widen the support_tickets primary key and its foreign key to users.
    with op.batch_alter_table("support_tickets") as batch:
        batch.alter_column("id",
                           existing_type=sa.Integer(),
                           type_=sa.BigInteger(),
                           existing_nullable=False)
        batch.alter_column("user_id",
                           existing_type=sa.Integer(),
                           type_=sa.BigInteger(),
                           existing_nullable=False)

    # 3. Widen the support_messages foreign key to support_tickets.
    # Migration 0006 already uses BigInteger for the message id.
    with op.batch_alter_table("support_messages") as batch:
        batch.alter_column("ticket_id",
                           existing_type=sa.Integer(),
                           type_=sa.BigInteger(),
                           existing_nullable=False)

    with op.batch_alter_table("support_users") as batch:
        batch.alter_column("user_id",
                           existing_type=sa.Integer(),
                           type_=sa.BigInteger(),
                           existing_nullable=False)

    # 4. Widen the tariff_plans foreign key to external profiles if present.
    # Check that the column exists before altering it.
    bind = op.get_bind()
    insp = sa.inspect(bind)
    columns = [c["name"] for c in insp.get_columns("tariff_plans")]

    if "squad_profile_id" in columns:
        with op.batch_alter_table("tariff_plans") as batch:
            batch.alter_column("squad_profile_id",
                               existing_type=sa.Integer(),
                               type_=sa.BigInteger(),
                               existing_nullable=True)



def downgrade() -> None:
    # Reverting to Integer can fail if existing values exceed its range.
    with op.batch_alter_table("support_messages") as batch:
        batch.alter_column("ticket_id",
                           existing_type=sa.BigInteger(),
                           type_=sa.Integer(),
                           existing_nullable=False)

    with op.batch_alter_table("support_tickets") as batch:
        batch.alter_column("user_id",
                           existing_type=sa.BigInteger(),
                           type_=sa.Integer(),
                           existing_nullable=False)
        batch.alter_column("id",
                           existing_type=sa.BigInteger(),
                           type_=sa.Integer(),
                           existing_nullable=False)

    with op.batch_alter_table("users") as batch:
        batch.alter_column("vip",
                           existing_type=sa.BigInteger(),
                           type_=sa.Integer(),
                           existing_nullable=True)
        batch.alter_column("id",
                           existing_type=sa.BigInteger(),
                           type_=sa.Integer(),
                           existing_nullable=False)
    with op.batch_alter_table("support_users") as batch:
        batch.alter_column("user_id",
                           existing_type=sa.BigInteger(),
                           type_=sa.Integer(),
                           existing_nullable=False)
