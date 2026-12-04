"""Sync enhancement: customer updated_at timestamp

Revision ID: 005_sync_enhancement
Revises: 004_robotics_lead
Create Date: 2026-12-04

为跨设备数据同步「谁新听谁的」冲突判定增加时间戳：
  customers.updated_at —— 客户手工维护数据（跟进状态/备注/评级/邮箱草稿等）
  的最后变更时间。

存量行 backfill 为 created_at / analyzed_at / last_email_sent_at 中最晚者，
保证旧库升级后每条记录都有可比较的时间戳。全部为 ADD COLUMN，向后兼容。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '005_sync_enhancement'
down_revision: Union[str, None] = '004_robotics_lead'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("customers", schema=None) as batch_op:
        batch_op.add_column(sa.Column(
            "updated_at", sa.DateTime(), nullable=True,
            comment="手工维护数据最后变更时间（同步冲突判定用）",
        ))

    # 存量行 backfill（与 app/core/db_migrations.py 保持一致）
    op.execute(sa.text(
        "UPDATE customers SET updated_at = COALESCE("
        "  (SELECT MAX(t) FROM (SELECT last_email_sent_at AS t UNION ALL "
        "                       SELECT analyzed_at UNION ALL SELECT created_at)), "
        "  created_at, CURRENT_TIMESTAMP) "
        "WHERE updated_at IS NULL"
    ))


def downgrade() -> None:
    with op.batch_alter_table("customers", schema=None) as batch_op:
        batch_op.drop_column("updated_at")
