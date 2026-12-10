<div align="center">

# B2B 客户开发平台

**一站式 B2B 销售线索全生命周期管理平台**  
从客户发现、AI 分析、邮箱挖掘、开发信生成，到邮件外联发送、回复同步分类、跟进待办闭环

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10+-green)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi)](https://fastapi.tiangolo.com/)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker)](https://www.docker.com/)
[![Tests](https://img.shields.io/badge/tests-513%20passed-brightgreen)](#-测试)

</div>

---

## 产品定位

面向**外贸企业、外贸 SOHO、销售团队**的 B2B 客户开发工具。解决「找不到客户、不懂客户、联系不上、跟进乱」四大痛点：

| 痛点        | 解决方案                                                                                  |
| --------- | ------------------------------------------------------------------------------------- |
| **找不到客户** | 国家 + 关键词 → AI 扩展关键词 → 多引擎搜索（SearXNG/Tavily/SerpAPI） → 自动过滤企业官网                        |
| **不懂客户**  | 官网全文抓取 → AI 结构化分析（公司类型、采购意向、开发切入点、推荐联系职位） → 7 维规则评分                                   |
| **联系不上**  | 四级瀑布式邮箱发现：Hunter → Tomba → Prospeo → 官网抓取兜底，自动提取 info/sales/contact/procurement 等关键前缀 |
| **跟进乱**   | 开发信 AI 生成 → 人工审批 → Himalaya 半自动发送 → IMAP 回复同步 → AI 意图分类 → 自动生成待办 → 状态机跟进              |

---

## 适用人群

| 角色                  | 典型场景                                   |
| ------------------- | -------------------------------------- |
| **外贸 SOHO / 独立开发人** | 零成本跑通「搜索 → 分析 → 找邮箱 → 发开发信 → 跟进回复」全流程  |
| **外贸企业销售团队**        | 多账号隔离、权限配额管控、数据共享、标准化跟进 SOP            |
| **外贸团队负责人**         | 统一配置行业关键词/竞品/渠道信号，团队共享评分标准与 Prompt 模板库 |
| **技术型外贸人 / 二开需求**   | 代码开源、架构清晰、配置驱动、Docker 一键部署、可私有化部署      |

---

## 核心功能

### 1. 客户发现与智能分析

- **多引擎搜索**：SearXNG（自托管零成本）、Tavily、SerpAPI 运行时一键切换
- **AI 关键词扩展**：输入「industrial pumps」自动扩展为目标国家语言的采购方角色词
- **官网深度抓取**：三阶段 URL 发现（HEAD 预检 + 智能链接发现 + 异步并发 GET），Jina AI Reader 免费降级兜底
- **GLM AI 分析**：识别公司类型、买家意向评分(0-10)、价格询盘标记、开发切入点、推荐联系职位
- **7 维规则评分**（100 分制）：产品匹配 30 + 应用场景 20 + 客户类型 15 + 采购可能性 15 + 技术/业务能力 10 + 地理匹配 5 + 可信度 5
- **全行业通用**：默认不绑定行业，通过 `industry_config.json` 注入产品关键词、竞品、渠道信号即可适配任意 B2B 赛道

### 2. 瀑布式邮箱挖掘

| 级别  | 数据源            | 特点                                                       |
| --- | -------------- | -------------------------------------------------------- |
| 1   | **Hunter.io**  | 域名搜索、部门/级别筛选，免费 25 次/月                                   |
| 2   | **Tomba.io**   | 数据更丰富（领英、电话、置信度），无结果不扣费                                  |
| 3   | **Prospeo.io** | Search + Enrich，90 天内重复免费                                |
| 4   | **官网抓取兜底**     | 自动提取 info/sales/contact/procurement/project/marketing 前缀 |

- 结果自动去重（域名 + 公司名模糊匹配），按来源打标、置信度排序
- 结构化邮箱管理：来源徽章、验证状态、主邮箱星标、手动增删改、旧 JSON 一键合并

### 3. AI 智能开发信助手

- **客户事实自动加载**：公司名、国家、官网、AI 摘要、需求分析一键注入
- **场景化模板**：首封 / 跟进 / RFQ 回复 / 节日问候等预置场景
- **多语种自动检测**：130+ 国家语言映射，Auto Detect 自动匹配
- **产品关键词驱动**：结合我方产品卖点生成针对性 Subject + Body
- **可编辑预览 → 保存草稿 / 重新生成 / 提交审批** 三步走，生成不自动发送

### 4. 邮件外联闭环（Prompt 驱动 + 人工审批 + 半自动发送）

- **Prompt 模板资产化**：系统/用户模板分离、变量白名单（防注入）、版本快照不可变、L0/L1/L2 自由度分级（生产默认 L1 受控改写）
- **生成全程溯源**：客户事实快照、渲染哈希、模型版本、Guard 风险检查（长度/高危承诺/提示注入/退订合规）
- **邮件审核工作台**：待审批/全部草稿/发送记录/任务中心/禁止联系名单五大 Tab
- **发送三重保护**：幂等键防重复 + 账户每日上限 + 全局退订/退信/投诉黑名单（邮箱+域名两级）
- **Himalaya CLI 发送**：标准 SMTP/IMAP，支持 STARTTLS/隐式 TLS，凭据 Fernet 加密存储

### 5. 回复同步与 AI 分类（收发同箱闭环）

- **IMAP 增量同步**：UIDVALIDITY + 最大 UID 游标，正文/原始 MIME/附件外置对象存储
- **AI 意图分类**：规则预判退信 → LLM 结构化 JSON（rfq/interest/question/not_interested/unsubscribe/out_of_office/bounce/complaint/other） → 规则兜底
- **自动化动作**：退信/退订自动进黑名单、意向回复自动生成待办、客户状态机只升不降（已发邮件→已回复）
- **回复中心 UI**：统计看板 + 回复列表（详情/附件/标记处理）+ 待办流转 + 手动同步触发
- **周期自动同步**：默认每 30 分钟，可配置间隔

### 6. 客户状态机与跟进管理

- 状态：待联系 → 已发邮件 → 已回复 → 意向沟通 → 报价中 → 成交 / 无效线索（终态）
- 自动流转只升不降，人工可任意跳转，全程 `customer_status_history` 审计留痕
- 待办类型：询价回复 / 跟进 / 需回复 / 投诉处理，优先级 1/2/3

### 7. 多用户与权限管控

- 管理员创建/禁用用户、重置密码
- 逐用户配额：搜索深度上限、月度搜索配额、AI 分析开关、邮箱查找开关
- 用户级 API Key 隔离：LLM/搜索/邮箱/LinkedIn Key 个人加密存储，未配置自动回退服务器默认

### 8. 辅助能力

- **LinkedIn 公司页发现**：搜索引擎候选评分 + 人工确认 + 官方 Organizations Lookup API 补齐详情
- **自有邮箱发信检测**：Gmail OAuth（只读）→ 增量扫描已发送箱 → 严格主域匹配客户 → 详情页展示发信记录
- **客户地理分布地图**：Leaflet.js + MarkerCluster，城市级定位，深色/亮色自适应
- **数据同步导出/导入**：JSON 格式，支持 iCloud/Dropbox/USB 多设备同步，自动去重合并
- **三级缓存体系**：搜索缓存(30天) + 官网缓存(7天) + AI 分析缓存(内容哈希永久)
- **断点续跑**：搜索任务中断重启自动从断点继续

---

## 快速开始

### 环境要求

- Python 3.10+
- Docker（生产部署推荐）
- Windows / macOS / Linux 均可

### 零成本运行方案（推荐新手）

仅需两个免费 Key：

1. **GLM API Key**（免费） → [https://bigmodel.cn/](https://bigmodel.cn/)
2. **SearXNG 自托管**（免费，Docker 一键启动，见下文）

> 无需 Hunter/Tomba/Prospeo/SerpAPI/Tavily 付费 Key 即可跑通主流程。

### 方式一：本地开发运行（5 分钟）

```bash
# 1. 克隆项目
git clone https://github.com/tweekndd/B2B-Customer-Develop-Page-VPS-version.git
cd B2B-Customer-Develop-Page-VPS-version

# 2. 安装依赖
pip install -r requirements.txt

# 3. 启动 SearXNG（零成本搜索引擎，需已安装 Docker）
docker run -d --name searxng -p 127.0.0.1:8888:8080 searxng/searxng:latest
# 进入容器开启 JSON API：docker exec -it searxng bash → 编辑 /etc/searxng/settings.yml 在 search.formats 添加 json → docker restart searxng

# 4. 配置环境变量（仅需管理员账号 + GLM Key，其余登录后网页配置）
cp .env.example .env
# 编辑 .env，至少设置：
# ADMIN_USERNAME=admin
# ADMIN_PASSWORD=你的强密码
# GLM_API_KEY=你的GLM_key
# SEARXNG_URL=http://127.0.0.1:8888

# 5. 启动
python main.py
# → 浏览器打开 http://localhost:8000
```

> **Windows 用户**：推荐使用 Git Bash，语法与 Linux 完全一致。CMD 请用 `set KEY=value`（等号两边无空格），PowerShell 请用 `$env:KEY="value"`。

### 方式二：Docker Compose 一键部署（生产/团队共享）

```bash
# 1. 克隆与配置
git clone https://github.com/tweekndd/B2B-Customer-Develop-Page-VPS-version.git
cd B2B-Customer-Develop-Page-VPS-version
cp .env.example .env
nano .env  # 必改：SEARXNG_SECRET_KEY / SESSION_SECRET / ADMIN_PASSWORD / GLM_API_KEY

# 2. 一键启动（含 Nginx 反代 + SearXNG + 可选 PostgreSQL + Worker）
bash deploy.sh

# 3. 访问 http://你的服务器IP （经 Nginx 80 端口）
```

**服务架构**：`Internet → Nginx(80/443) → FastAPI(127.0.0.1:8000)`  
FastAPI 仅绑定回环地址，公网不可直连，必须经 Nginx 反代。

---

## 详细配置指南

### 环境变量完整表（服务器全局默认值）

| 变量                            | 必填  | 默认值                                | 说明                                     |
| ----------------------------- | --- | ---------------------------------- | -------------------------------------- |
| `ADMIN_USERNAME`              | ✅   | —                                  | 管理员用户名                                 |
| `ADMIN_PASSWORD`              | ✅   | —                                  | 管理员密码                                  |
| `SESSION_SECRET`              | ✅   | 随机生成                               | Session 加密密钥（生产必须改）                    |
| `SEARXNG_SECRET_KEY`          | ✅   | 随机生成                               | SearXNG 内部签名密钥                         |
| `GLM_API_KEY`                 | ✅   | —                                  | 智谱 GLM API Key（兼容旧 `DEEPSEEK_API_KEY`） |
| `GLM_MODEL`                   |     | `glm-4.7-flash`                    | 首选模型（免费旗舰）                             |
| `GLM_FALLBACK_MODELS`         |     | `glm-4.7-flash,glm-4-flash-250414` | 降级模型列表                                 |
| `SEARXNG_URL`                 |     | `http://127.0.0.1:8888`            | SearXNG 实例地址                           |
| `SERPAPI_API_KEY`             |     | —                                  | SerpAPI 密钥（可选）                         |
| `TAVILY_API_KEY`              |     | —                                  | Tavily 密钥（可选）                          |
| `SEARCH_ENGINE`               |     | 自动检测                               | 强制指定：`searxng`/`tavily`/`serpapi`      |
| `DATABASE_URL`                |     | SQLite                             | PostgreSQL 连接串（生产推荐）                   |
| `HUNTER_API_KEY`              |     | —                                  | Hunter.io Key（可选）                      |
| `TOMBA_API_KEY/SECRET`        |     | —                                  | Tomba.io Key/Secret（可选）                |
| `PROSPEO_API_KEY`             |     | —                                  | Prospeo.io Key（可选）                     |
| `LINKEDIN_CLIENT_ID/SECRET`   |     | —                                  | LinkedIn OAuth（可选，V5.1）                |
| `GMAIL_CLIENT_ID/SECRET`      |     | —                                  | Gmail OAuth 发信检测（可选，V5.2）              |
| `INAPP_WORKER`                |     | `1`                                | Web 内置轻量 Worker（无独立 worker 时兜底）        |
| `WORKER_POLL_SECONDS`         |     | `3`                                | Worker 轮询间隔                            |
| `HIMALAYA_BIN`                |     | 自动探测                               | himalaya 可执行路径（Docker 内置）              |
| `EMAIL_DISCOVERY_MIN_RESULTS` |     | `2`                                | 瀑布流触发下一级的最小结果数                         |
| `MAPBOX_ACCESS_TOKEN`         |     | —                                  | 地图地理编码 Token（可选）                       |

> **注意**：以上均为「服务器全局默认」。用户登录后在 **「AI 与 API 设置」** 页配置个人 Key（优先），未配置时回退环境变量。多用户共用服务器建议仅配置管理员账号与 GLM Key，其余由各用户自行填写。

### 行业适配配置（无需改代码）

编辑 `app/services/industry_config.json` 或网页 **「评分配置」** 页面：

```json
{
  "product_keywords": ["industrial pump", "submersible pump", "centrifugal pump"],
  "direct_competitors": ["competitor-brand-a", "competitor-brand-b"],
  "existing_partner_signals": ["authorized distributor of your-brand"],
  "product_mapping": {
    "Water Treatment": ["Pump A", "Pump B"],
    "Irrigation": ["Pump C"]
  }
}
```

| 字段                         | 作用                               |
| -------------------------- | -------------------------------- |
| `product_keywords`         | 并入 Product Fit 评分 + 注入 AI 提示词    |
| `direct_competitors`       | 网页命中即 `EXCLUDE` 评级               |
| `existing_partner_signals` | 命中标记为 `CHANNEL_PARTNER`，不进普通线索池  |
| `product_mapping`          | 场景关键词 → 推荐产品映射（键名按 `/`、`,` 拆分匹配） |

留空时系统完全不臆断行业，通用识别「采购/分销/转售/集成」类 B2B 客户。`country_weights.json` 默认所有国家等权（`Other=3`），可自行覆盖重点市场权重。

---

## 生产部署清单

| 项         | 建议                                                                                                       |
| --------- | -------------------------------------------------------------------------------------------------------- |
| **服务器**   | 2 核 4GB+，Ubuntu 22.04 / Debian 12，40GB+ 磁盘                                                               |
| **数据库**   | PostgreSQL（`COMPOSE_PROFILES=with-db docker compose up -d`），设置 `DB_AUTO_CREATE=0` 交由 Alembic 管理          |
| **HTTPS** | Let's Encrypt 证书 → `certs/fullchain.pem` + `privkey.pem` → `docker compose up -d --force-recreate nginx` |
| **备份**    | `bash deploy.sh db-backup`（pg_dump / SQLite，日/周/月保留，支持 GPG 加密）                                           |
| **监控**    | `/healthz` 健康检查、`SLOW_QUERY_MS=500` 慢查询日志、`logs/slow_query.log`                                          |
| **对象存储**  | 大体积原文/附件外置 `DATA_DIR/objects`（内容寻址去重），可挂载 NAS/S3                                                         |

---

## 项目结构概览

```
B2B-Customer-Develop-Page/
├── main.py                      # FastAPI 入口
├── Dockerfile                   # 多阶段构建（含 Himalaya v2.1.0）
├── docker-compose.yml           # 编排：app + searxng + db + worker + nginx
├── deploy.sh                    # 一键部署/更新/备份/恢复/迁移
├── .env.example                 # 环境变量模板
├── requirements.txt             # Python 依赖
├── alembic/                     # 数据库版本化迁移（Phase0 基线 + Phase1/2 增量）
├── app/
│   ├── api/                     # 14 个路由模块（/api 前缀）
│   ├── services/                # 40+ 业务服务模块
│   ├── models/                  # ORM 模型（按业务域拆分）
│   ├── llm/                     # LLM 统一架构（Manager/Router/Providers）
│   ├── core/                    # Database/Healthcheck/SlowQuery
│   ├── templates/               # 15 个 Jinja2 模板（中文 UI）
│   ├── static/js/               # 14 个 ES Module（SSE/动画/交互）
│   └── workers/                 # 独立 Worker（原子抢占/指数退避）
└── tests/                       # 513 个测试用例（隔离 SQLite，配置自动备份恢复）
```

---

## 数据库设计（24 表核心）

| 领域      | 表                                                                                                                                                     | 说明                           |
| ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------- |
| **客户**  | `customers`                                                                                                                                           | 主表：评分、AI 分析、跟进状态、地理编码        |
|         | `customer_emails`                                                                                                                                     | 结构化邮箱（来源/验证/主邮箱/备注，唯一事实源）    |
|         | `customer_social_profiles`                                                                                                                            | LinkedIn 候选 + 已确认主页          |
| **发现**  | `search_tasks`                                                                                                                                        | 搜索任务（断点续跑 + 日志）              |
|         | `search_cache` / `website_cache` / `analysis_cache`                                                                                                   | 三级缓存                         |
| **邮箱**  | `hunter_cache` / `tomba_cache` / `prospeo_cache` / `email_quota_log`                                                                                  | 邮箱服务缓存与配额                    |
| **外联**  | `prompt_templates` / `prompt_versions` / `generation_runs`                                                                                            | Prompt 资产与溯源                 |
|         | `mail_sender_accounts`                                                                                                                                | 外联发件账户（SMTP/IMAP 加密 + 每日上限）  |
|         | `outreach_drafts` / `outreach_send_logs`                                                                                                              | 草稿审批状态机 + 发送日志（幂等键）          |
|         | `unsubscribe_blacklist`                                                                                                                               | 全局退订/禁止联系名单                  |
| **回复**  | `mail_messages` / `mail_attachments`                                                                                                                  | 回复邮件 + 附件（对象存储外置）            |
|         | `customer_todos` / `customer_status_history`                                                                                                          | 待办 + 状态审计                    |
| **自动化** | `automation_tasks` / `automation_task_events`                                                                                                         | 任务队列 + 事件流水                  |
| **账户**  | `users` / `user_api_config`                                                                                                                           | 多用户 + 个人 API Key（Fernet 加密）  |
| **其他**  | `website_snapshots` / `analysis_runs` / `score_snapshots` / `geocode_cache` / `linkedin_oauth_tokens` / `mail_accounts` / `customer_email_activities` | 快照/历史/地理/LinkedIn/Gmail/发信记录 |

> 生产环境 **必须使用 Alembic**：`alembic upgrade head`（基线 `001_initial_schema.py`）。SQLite 开发模式 `DB_AUTO_CREATE=1` 启动自动建表/加列。

---

## 测试

```bash
# 激活虚拟环境后
pytest tests/ -v    # 513 测试，详细输出
pytest tests/ -q    # 简洁输出
pytest tests/test_X.py -v   # 单文件
```

- 测试使用独立 SQLite (`test_api.db`) 不污染生产库
- `conftest.py` 自动备份/恢复配置文件，保护生产配置
- 每个测试函数自建/自毁表，互不干扰

---

## 常见问题

**Q: 访问不了？**  
检查防火墙 `ufw allow 80 443` 与云厂商安全组。**切勿向公网开放 8000 端口**，后台只能经 Nginx 访问。

**Q: SQLite 数据会丢吗？**  
不会。Docker 命名卷持久化，`docker compose down` 不删除卷，只有 `down -v` 才会清空。

**Q: 服务器重启后服务会自启吗？**  
会。所有容器 `restart: unless-stopped`。

**Q: 如何升级 PostgreSQL schema？**  
先备份 `bash deploy.sh db-backup`，再 `alembic upgrade head`。生产建议 `DB_AUTO_CREATE=0` 显式执行迁移。

**Q: 我想二次开发/定制，从哪入手？**  

- 评分规则 → `app/services/scoring_engine.py` + `industry_config.json`
- AI 提示词 → `app/services/glm_analyzer.py` + `app/services/prompt_service.py`
- 搜索/邮箱服务 → `app/services/*_discovery.py` / `*_service.py`
- 前端交互 → `app/static/js/*.js` + `app/templates/*.html`

---

## 技术栈速览

| 层        | 技术选型                                                                                 |
| -------- | ------------------------------------------------------------------------------------ |
| **后端**   | Python 3.10+ · FastAPI · SQLAlchemy 2.0 · SQLite / PostgreSQL                        |
| **前端**   | 原生 JS (ES Modules) · Bootstrap 5 · Leaflet.js + MarkerCluster                        |
| **AI**   | 智谱 GLM (`glm-4.7-flash` 免费，自动降级链)                                                    |
| **搜索**   | SearXNG（自托管零成本）/ Tavily / SerpAPI（运行时切换）                                             |
| **邮箱发现** | Hunter + Tomba + Prospeo + 官网抓取（四级瀑布）                                                |
| **邮件外联** | Himalaya CLI v2.x · SMTP/IMAP · Fernet 加密 · Prompt 模板/版本/变量白名单 · 草稿审批状态机 · 独立 Worker |
| **爬虫**   | httpx + BeautifulSoup（异步并发）· Jina AI Reader 免费降级                                     |
| **地图**   | Leaflet.js + Mapbox Geocoding v6 / Static Tiles                                      |
| **部署**   | Docker · Docker Compose · Nginx · Let's Encrypt                                      |
| **测试**   | pytest（513 用例：纯逻辑单元 + API 集成）                                                        |
| **缓存**   | 本地 SQLite 多级缓存（搜索/官网/AI/邮箱/地理编码）                                                     |
| **认证**   | Session + bcrypt · 多用户 · 逐用户配额管控                                                     |

---



## 许可证

Apache-2.0 License 

---

<div align="center">

**让每一封开发信都有迹可循，让每一个客户都有状态可依。**

</div>
