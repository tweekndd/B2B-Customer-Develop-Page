"""Sync import jobs: async large-file import progress table

Revision ID: 006_sync_import_jobs
Revises: 005_sync_enhancement
Create Date: 2026-12-04

为方案 B「大文件异步任务化导入」新增进度载体表 sync_import_jobs：
一个 job 对应一个 automation_tasks(sync_import) 任务，记录上传文件位置、
阶段、进度、统计与协作式取消标志。纯新建表，不影响既有数据。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '006_sync_import_jobs'
down_revision: Union[str, None] = '005_sync_enhancement'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'sync_import_jobs',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('task_id', sa.Integer(), nullable=True),
        sa.Column('filename', sa.String(length=255), nullable=True),
        sa.Column('file_path', sa.String(length=500), nullable=False),
        sa.Column('file_size', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('source_version', sa.String(length=20), nullable=True),
        sa.Column('source_mode', sa.String(length=20), nullable=True),
        sa.Column('phase', sa.String(length=30), nullable=False, server_default='queued'),
        sa.Column('processed', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('total', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('progress_pct', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('cancel_requested', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('stats_json', sa.Text(), nullable=True),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('created_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_sync_import_jobs_id', 'sync_import_jobs', ['id'])
    op.create_index('ix_sync_import_jobs_task_id', 'sync_import_jobs', ['task_id'])
    op.create_index('ix_sync_import_jobs_phase', 'sync_import_jobs', ['phase'])
    op.create_index('ix_sync_import_jobs_created_by_user_id', 'sync_import_jobs', ['created_by_user_id'])
    op.create_index('ix_sync_import_jobs_created_at', 'sync_import_jobs', ['created_at'])
    op.create_index('ix_sync_import_jobs_finished_at', 'sync_import_jobs', ['finished_at'])


def downgrade() -> None:
    op.drop_table('sync_import_jobs')
