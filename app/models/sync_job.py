"""数据同步导入任务模型（V7.1：方案 B 异步任务化）

sync_import_jobs —— 大文件导入的进度/阶段/统计载体。

设计要点：
- 一个 SyncImportJob 对应一个 automation_tasks 任务（task_type=sync_import），
  任务队列负责调度/抢占/重试，本表负责细粒度的阶段与进度展示。
- 上传文件流式落盘到共享卷（data-volume:/app/data/sync_imports），Web 与 Worker
  容器均可访问；导入完成后可清理。
- cancel_requested 为协作式取消标志：task_service.cancel_task() 拒绝取消 running
  任务，故由前端写此标志，Worker 在分批间隙检查并主动中止。
"""
import datetime

from sqlalchemy import Column, Integer, String, Text, DateTime

from app.core.database import Base

# 阶段常量（对应前端进度条步骤）
PHASE_QUEUED = "queued"
PHASE_PARSING = "parsing"
PHASE_CUSTOMERS = "customers"
PHASE_CACHE = "cache"
PHASE_SNAPSHOTS = "snapshots"
PHASE_RELATIONS = "relations"
PHASE_DONE = "done"
PHASE_FAILED = "failed"
PHASE_CANCELLED = "cancelled"

PHASES = (
    PHASE_QUEUED, PHASE_PARSING, PHASE_CUSTOMERS, PHASE_CACHE,
    PHASE_SNAPSHOTS, PHASE_RELATIONS, PHASE_DONE, PHASE_FAILED, PHASE_CANCELLED,
)


class SyncImportJob(Base):
    """异步数据导入任务进度记录"""
    __tablename__ = "sync_import_jobs"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    task_id = Column(Integer, nullable=True, index=True, comment="关联 automation_tasks.id")
    filename = Column(String(255), nullable=True, comment="原始文件名")
    file_path = Column(String(500), nullable=False, comment="上传文件落盘路径（共享卷）")
    file_size = Column(Integer, nullable=False, default=0, comment="文件字节数")
    source_version = Column(String(20), nullable=True, comment="导出 JSON 的 version 字段")
    source_mode = Column(String(20), nullable=True, comment="导出 JSON 的 mode 字段")

    phase = Column(String(30), nullable=False, default=PHASE_QUEUED, index=True,
                   comment="当前阶段: queued/parsing/customers/cache/snapshots/relations/done/failed/cancelled")
    processed = Column(Integer, nullable=False, default=0, comment="当前阶段已处理条数")
    total = Column(Integer, nullable=False, default=0, comment="当前阶段总条数（可动态更新）")
    progress_pct = Column(Integer, nullable=False, default=0, comment="总体进度百分比 0-100")

    cancel_requested = Column(Integer, nullable=False, default=0,
                              comment="协作式取消标志：1=Worker 在分批间隙主动中止")
    stats_json = Column(Text, nullable=True, comment="各数据块导入统计 JSON")
    error_message = Column(Text, nullable=True, comment="失败原因")

    created_by_user_id = Column(Integer, nullable=True, index=True, comment="发起人 users.id")
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow,
                        onupdate=datetime.datetime.utcnow)
    finished_at = Column(DateTime, nullable=True, index=True)


PHASE_LABELS = {
    PHASE_QUEUED: "排队中",
    PHASE_PARSING: "解析文件",
    PHASE_CUSTOMERS: "导入客户与邮箱",
    PHASE_CACHE: "导入搜索与缓存",
    PHASE_SNAPSHOTS: "导入分析快照",
    PHASE_RELATIONS: "导入跟进关联数据",
    PHASE_DONE: "完成",
    PHASE_FAILED: "失败",
    PHASE_CANCELLED: "已取消",
}
