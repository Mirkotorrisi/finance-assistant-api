"""Add amazon_orders and amazon_order_items: orders read from the confirmation emails

A Google Apps Script forwards Amazon's order-confirmation emails to the gateway's webhook; the model reads each into
an order with its products and their categories, stored here and tied to the bank movement that paid it. Idempotent
like the previous migrations (a fresh database already has the tables from ``create_all``).

Revision ID: i3c4d5e6f7a8
Revises: h2b3c4d5e6f7
Create Date: 2026-12-08 17:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'i3c4d5e6f7a8'
down_revision: Union[str, Sequence[str], None] = 'h2b3c4d5e6f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "amazon_orders" not in tables:
        op.create_table(
            "amazon_orders",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=False),
            sa.Column("order_number", sa.String(length=40), nullable=True),
            sa.Column("order_date", sa.Date(), nullable=True),
            sa.Column("total", sa.Float(), nullable=True),
            sa.Column("currency", sa.String(length=3), nullable=False, server_default="EUR"),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="unmatched"),
            sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("transactions.id"), nullable=True),
            sa.Column("match_source", sa.String(length=16), nullable=True),
            sa.Column("candidate_transaction_ids", sa.JSON(), nullable=True),
            sa.Column("category", sa.String(length=100), nullable=True),
            sa.Column("source", sa.String(length=16), nullable=False, server_default="email"),
            sa.Column("email_kind", sa.String(length=24), nullable=True),
            sa.Column("thread_id", sa.String(length=128), nullable=True),
            sa.Column("message_id", sa.String(length=128), nullable=True),
            sa.Column("subject", sa.String(length=300), nullable=True),
            sa.Column("sender", sa.String(length=200), nullable=True),
            sa.Column("received_at", sa.DateTime(), nullable=True),
            sa.Column("summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("email_text", sa.Text(), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_amazon_orders_workspace_id", "amazon_orders", ["workspace_id"])
        op.create_index("ix_amazon_orders_order_number", "amazon_orders", ["order_number"])
        op.create_index("ix_amazon_orders_order_date", "amazon_orders", ["order_date"])
        op.create_index("ix_amazon_orders_status", "amazon_orders", ["status"])
        op.create_index("ix_amazon_orders_transaction_id", "amazon_orders", ["transaction_id"])
        op.create_index("ix_amazon_orders_message_id", "amazon_orders", ["message_id"])
        op.create_index(
            "uix_amazon_orders_workspace_order_number",
            "amazon_orders",
            ["workspace_id", "order_number"],
            unique=True,
            sqlite_where=sa.text("order_number IS NOT NULL"),
            postgresql_where=sa.text("order_number IS NOT NULL"),
        )
    if "amazon_order_items" not in tables:
        op.create_table(
            "amazon_order_items",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=False),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("amazon_orders.id"), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("name", sa.String(length=300), nullable=False),
            sa.Column("quantity", sa.Float(), nullable=False, server_default="1"),
            sa.Column("unit_price", sa.Float(), nullable=True),
            sa.Column("line_total", sa.Float(), nullable=True),
            sa.Column("category", sa.String(length=100), nullable=True),
            sa.Column("confidence", sa.Float(), nullable=True),
            sa.Column("category_source", sa.String(length=16), nullable=False, server_default="ai"),
        )
        op.create_index("ix_amazon_order_items_workspace_id", "amazon_order_items", ["workspace_id"])
        op.create_index("ix_amazon_order_items_order_id", "amazon_order_items", ["order_id"])


def downgrade() -> None:
    op.drop_table("amazon_order_items")
    op.drop_table("amazon_orders")
