"""Начальная схема: тендеры и история изменений статуса.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


# Тип ENUM объявлен здесь один раз и переиспользуется в обеих таблицах.
# create_type=False — иначе alembic попытается создать тип дважды (по разу
# на каждую таблицу) и вторая попытка упадёт с "type already exists".
# Тип создаётся явной командой в upgrade() ниже.
tender_status = postgresql.ENUM(
    "draft", "active", "won", "lost", name="tender_status", create_type=False
)


def upgrade() -> None:
    tender_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "tenders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("customer", sa.String(length=300), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("status", tender_status, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount >= 0", name="ck_tenders_amount_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tenders_status", "tenders", ["status"])

    op.create_table(
        "tender_status_changes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tender_id", sa.Integer(), nullable=False),
        # from_status допускает NULL — это запись о создании тендера,
        # у которой нет предыдущего состояния.
        sa.Column("from_status", tender_status, nullable=True),
        sa.Column("to_status", tender_status, nullable=False),
        sa.Column("changed_by", sa.String(length=150), nullable=False),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["tender_id"], ["tenders.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_status_changes_tender_time",
        "tender_status_changes",
        ["tender_id", "changed_at"],
    )


def downgrade() -> None:
    # Порядок обратный: сначала таблица со ссылкой, потом та, на которую
    # ссылаются, и только затем тип — иначе PostgreSQL откажет, потому что
    # объект ещё используется.
    op.drop_index("ix_status_changes_tender_time", table_name="tender_status_changes")
    op.drop_table("tender_status_changes")
    op.drop_index("ix_tenders_status", table_name="tenders")
    op.drop_table("tenders")
    tender_status.drop(op.get_bind(), checkfirst=True)
