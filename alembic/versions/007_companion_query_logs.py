"""AI 伙伴问答日志表（V7.2 知识检索）

Revision ID: 007_companion_query_logs
Revises: 006_sync_import_jobs
Create Date: 2026-12-11

为 V7.2「AI 伙伴接入项目内容知识检索」新增溯源日志表 companion_query_logs：
仅记录检索元数据（意图/命中客户 ID/命中功能卡 ID/耗时/模型），
不保存官网原文与回答全文，避免放大敏感数据面。纯新建表，不影响既有数据。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '007_companion_query_logs'
down_revision: Union[str, None] = '006_sync_import_jobs'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'companion_query_logs',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('session_id', sa.String(length=64), nullable=True),
        sa.Column('question', sa.Text(), nullable=True),
        sa.Column('intent', sa.String(length=32), nullable=True),
        sa.Column('customer_ids', sa.Text(), nullable=True),
        sa.Column('feature_ids', sa.Text(), nullable=True),
        sa.Column('truncated', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('retrieval_ms', sa.Integer(), nullable=True),
        sa.Column('model', sa.String(length=128), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_companion_query_logs_id', 'companion_query_logs', ['id'])
    op.create_index('ix_companion_query_logs_user_id', 'companion_query_logs', ['user_id'])
    op.create_index('ix_companion_query_logs_session_id', 'companion_query_logs', ['session_id'])
    op.create_index('ix_companion_query_logs_intent', 'companion_query_logs', ['intent'])
    op.create_index('ix_companion_query_logs_created_at', 'companion_query_logs', ['created_at'])


def downgrade() -> None:
    op.drop_table('companion_query_logs')
