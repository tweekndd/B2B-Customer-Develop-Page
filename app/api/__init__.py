"""
API 路由聚合模块（V2.8 重构）
将单体 routes.py 拆分为 customers / discovery / sync / config 四个独立模块，
通过此文件组合为统一路由器，保持对外接口不变。
"""
from fastapi import APIRouter

# 统一的 /api 前缀路由器（main.py 通过此对象注册所有 API）
router = APIRouter(prefix="/api")

# 导入各子模块的路由器
from app.api.customers import router as _customers  # noqa: E402
from app.api.discovery import router as _discovery  # noqa: E402
from app.api.sync import router as _sync            # noqa: E402
from app.api.sync_import import router as _sync_import  # noqa: E402 V7.1 方案 B
from app.api.config import router as _config        # noqa: E402
from app.api.hunter import router as _hunter        # noqa: E402
from app.api.tomba import router as _tomba          # noqa: E402
from app.api.waterfall import router as _waterfall  # noqa: E402
from app.api.geocode import router as _geocode      # noqa: E402
from app.api.auth import router as _auth            # noqa: E402
from app.api.users import router as _users          # noqa: E402
from app.api.user_config import router as _user_config  # noqa: E402
from app.api.customer_emails import router as _customer_emails  # noqa: E402
from app.api.linkedin import router as _linkedin  # noqa: E402
from app.api.mail_accounts import router as _mail_accounts  # noqa: E402
from app.api.mail_activities import router as _mail_activities  # noqa: E402
from app.api.mail_webhooks import router as _mail_webhooks  # noqa: E402
# Phase1（邮件外联基础）新增
from app.api.prompts import router as _prompts  # noqa: E402
from app.api.outreach import router as _outreach  # noqa: E402
from app.api.mail_sender_accounts import router as _mail_sender_accounts  # noqa: E402
# Phase2（回复同步与 AI 分类）新增
from app.api.inbox import router as _inbox  # noqa: E402
# 全局 AI 伙伴（悬浮窗/宠物）反馈
from app.api.companion import router as _companion  # noqa: E402

# 合并路由（子路由器无 prefix，由顶层 /api 统一提供）
# auth 和 users 无路径冲突，放在最前面
router.include_router(_auth)
router.include_router(_geocode)
router.include_router(_users)
router.include_router(_user_config)
router.include_router(_customer_emails)
router.include_router(_linkedin)
router.include_router(_mail_accounts)
router.include_router(_mail_activities)
router.include_router(_mail_webhooks)
router.include_router(_mail_sender_accounts)
router.include_router(_prompts)
router.include_router(_outreach)
router.include_router(_inbox)
router.include_router(_companion)
router.include_router(_customers)
router.include_router(_discovery)
router.include_router(_sync)
router.include_router(_sync_import)
router.include_router(_config)
router.include_router(_hunter)
router.include_router(_tomba)
router.include_router(_waterfall)

