"""AI 伙伴问答日志模型（V7.2 新增）
仅记录检索元数据与分析标识，不保存官网原文/回答全文，避免放大敏感数据面。
"""
import datetime

from sqlalchemy import Column, Integer, String, Text, DateTime

from app.core.database import Base


class CompanionQueryLog(Base):
    """AI 伙伴每次对话的检索溯源日志。"""
    __tablename__ = "companion_query_logs"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    user_id = Column(Integer, nullable=True, index=True, comment="用户 ID（未登录为 NULL）")
    session_id = Column(String(64), nullable=True, index=True, comment="会话 ID")
    question = Column(Text, nullable=True, comment="用户问题（纯问题文本）")
    intent = Column(String(32), nullable=True, index=True, comment="意图：customer_lookup/feature_help/chitchat")
    customer_ids = Column(Text, nullable=True, comment="命中的客户 ID 列表（JSON 数组）")
    feature_ids = Column(Text, nullable=True, comment="命中的功能卡 ID 列表（JSON 数组）")
    truncated = Column(Integer, default=0, comment="证据块是否发生截断 0/1")
    retrieval_ms = Column(Integer, nullable=True, comment="检索耗时（毫秒）")
    model = Column(String(128), nullable=True, comment="本次使用的模型名")
    created_at = Column(DateTime, default=datetime.datetime.utcnow, index=True, comment="记录时间")
