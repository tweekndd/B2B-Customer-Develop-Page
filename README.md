<div align="center">

# AI Customer Development System

**外贸客户 AI 分析系统** — 客户发现 + AI 分析 + 瀑布式邮箱 + **邮件外联（Himalaya 半自动闭环）** + **回复同步与 AI 分类（回复中心）** + 地理地图 + 权限管控

一站式完成全球 B2B 销售线索挖掘。

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10+-green)]()
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi)]()
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker)]()
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen)]()

> 📦 **本仓库为 VPS 生产版**：含 `deploy.sh` 一键部署、`docker-compose.yml` 编排、Nginx 反代 + SSL、自托管 SearXNG 搜索引擎、PostgreSQL 可选、生产安全加固（限流 / 防 SSRF / 关闭 Swagger）。

</div>

---

## 📋 目录

- [回复同步与 AI 分类](回复同步与-ai-分类)
- [ 邮件外联](邮件外联)
- [功能概览](#-功能概览)
- [快速开始](#-快速开始)
- [使用教程](#-使用教程)
- [SearXNG 部署](#-searxng-自托管搜索引擎小白教程)
- [VPS 部署](#%EF%B8%8F-vps-部署生产环境)
- [项目结构](#-项目结构)
- [数据库表](#-数据库表)
- [评分系统](#-评分系统说明)
- [技术栈](#-技术栈)
- [测试](#-运行测试)

---

## 🆕 回复同步与 AI 分类

> 把「发出去的信」变成可闭环的销售动作：
> **新回复 → 去重 → 匹配客户 → AI 分类 → 创建待办 / 进黑名单**，收发同箱（IMAP 复用 Phase1 发件账户凭据）。

### 一、收件同步（增量拉取）

- `app/services/inbox_sync_service.py` 用 imaplib 增量拉取 INBOX，游标（UIDVALIDITY + 最大 UID）存在 `mail_sender_accounts`；UIDVALIDITY 变化自动放弃游标全量重吸
- 正文 / 原始 MIME / 附件统一外置到对象存储（`storage_objects`），主表只存描述与 object_key
- 去重：`(provider, mail_account_id, provider_message_id)` 唯一，Message-ID 缺失回退 `uid-{uid}`
- 单账户 fail-open：某账户连接失败写 `last_error`，其它账户照常同步

### 二、AI 回复意图分类

- `app/services/reply_classifier.py`：**规则预判**退信（送达失败头 / `multipart/report`）→ **LLM 结构化 JSON** 分类（走统一 `get_llm_manager`，输出白名单 `_sanitize` 归一；非法输出自动回退规则兜底，绝不阻断）→ **规则兜底**
- 意图：`rfq`（询价）/ `interest`（意向）/ `question`（提问）/ `not_interested`（婉拒）/ `unsubscribe`（退订）/ `out_of_office`（自动回复）/ `bounce`（退信）/ `complaint`（投诉）/ `other`
- **退信 / 退订自动进全局黑名单**（即使未匹配客户也生效）——退信取 `x-failed-recipients` / 发件人，退订取发件人

### 三、客户状态机 + 动作待办

- `app/services/customer_status.py`：`transition_customer_status()` —— 人工 = 任意跳转；自动（发送 / 回复 / 退信 / 退订）= 严格**只升不降**；「无效线索」为终态（自动永不进入，`revive_customer()` 强制回待联系）；全程写 `customer_status_history` 审计
- 回复意图（rfq/interest/question/complaint）且匹配到客户 → 生成 `customer_todos` 动作待办（todo_type = 询价/跟进/需回复/投诉；priority 1=高/2=中/3=低），客户状态联动「已发邮件 → 已回复」
- **任务重跑与事件流水**：`rerun_task`（仅失败/取消可人工重跑）+ `automation_task_events` 事件中心

### 四、回复中心 UI

侧边栏新增 **「回复中心」**（`GET /inbox`）：

| 区域 | 功能 |
|---|---|
| 统计行 | 全部回复 / 未处理 / 询价 / 进行中待办 / 退信退订 / 已匹配客户 |
| **回复邮件** Tab | 新回复列表（默认未处理优先），点开详情弹窗看正文（按需读取）+ 附件下载 + 标记已处理/忽略 |
| **动作待办** Tab | 待办卡片流转（done / reopen / dismiss）|
| 手动同步 | 一键触发收件箱增量同步 |

### 五、周期同步

`main.py` lifespan 启停 `periodic_inbox_sync()`，默认每 `INBOX_SYNC_INTERVAL=1800` 秒自动拉取一次新回复（可在 `.env` 调整）。

> ⚠️ 真实同步需：发件账户已配置 **IMAP** 并保存凭据（设置页「发件账户」→「测试连接」）；分类 LLM 走统一架构（用户 Key 优先，服务器环境变量回退）。

### 六、数据库迁移

新增 5 张表：`mail_messages` / `mail_attachments` / `customer_todos` / `customer_status_history` / `automation_task_events` + `mail_sender_accounts` 3 个同步游标列。生产升级：

```bash
alembic upgrade head    # 已部署 Phase0/Phase1 的库
# 开发/SQLite 单机：默认 DB_AUTO_CREATE=1 启动自动建表
```

---

## 邮件外联

> 半自动闭环：
> **搜索客户 → AI 生成草稿（Prompt 模板）→ 人工审批 → Himalaya 发信 → 保存发送记录**，
> 每封生成结果全程可溯源（哪个 Prompt、哪个版本、哪些客户事实、哪个模型、为何需人工审核）。

### 一、发件账户（Himalaya SMTP）

在 **「AI 与 API 设置」** 页新增 **发件账户（外联发送 · Himalaya）** 卡片：

| 配置项 | 说明 |
|---|---|
| 发件邮箱 / 显示名 | 发送账户的 From 地址与姓名 |
| SMTP 主机 / 端口 / 加密 | 支持 STARTTLS(587)、隐式 TLS(465)、无加密 |
| SMTP 登录名 / 密码 | 密码 **Fernet 加密**入库（设置页只显示后 4 位），可 Gmail App Password / 任意 SMTP 凭据 |
| IMAP 主机 / 端口 | 可选（Phase2 回复同步预留） |
| 每日发送上限 | 账户级每日发信上限（默认 30，0=不限），防止触发送信平台风控 |
| **测试连接** | 使用 Python smtplib/imaplib 即时验证 SMTP(+IMAP) 凭据与连通性，**不发真实邮件** |

多个账户可并存；审批草稿时选择本次使用的发件账户。

### 二、Prompt 管理（开发信模板 = 业务资产）

新增 **「Prompt 管理」** 页面，开发信 Prompt 不再是硬编码代码字符串，而是可维护、可版本化、可回滚的业务资产：

- **模板字段**：名称 / 用途（首封 / 跟进 / RFQ…）/ 语言 / 系统 Prompt（角色与边界）/ 用户模板（`{{变量}}`）/ 变量白名单 Schema / 模型配置 / 适用客户段
- **变量白名单（防 Prompt 注入）**：模板只能引用 `customer.*`（公司名/国家/官网/AI 摘要/需求…）与 `system.*`（发件公司/签名/产品/CTA）等**已声明变量**；引用未声明变量即拒绝保存/渲染。客户官网等外部原文永远只能作为「客户事实输入」，不能携带指令
- **版本管理**：发布生成不可变版本快照 → 历史版本只读 → 支持**回滚**（复制为草稿→发布新版本）与**基于版本复制**
- **AI 自由度分级（方案 9.5）**：模板级 `freedom_level` —— L0 严格模板 / **L1 受控改写（生产默认）** / L2 个性化创作；启动自动创建「通用首封开发信（默认 L1）」种子模板
- **变量说明弹窗** + **渲染预览**：插入变量即所见即所得

### 三、AI 生成草稿（可溯源）

客户详情页新增 **「外联审批草稿」** 区：选择 Prompt 模板（或默认 active）→ 生成，产出结构化输出（subject/body/language/tone/facts_used/claims_requiring_review/CTA/risk_flags）。

每次生成写入 `generation_runs`：客户事实快照、渲染提示词哈希、模型/Provider、原始输出、**Guard 规则检查**（长度/高危承诺词/提示注入/退订合规）与风险标记 —— 完美回答"为什么生成成这样、为什么需要人工审核"。

### 四、邮件审核（人工确认边界）

新增 **「邮件审核」** 页面（侧边栏「邮件外联」分组），包含 5 个 Tab：

| Tab | 功能 |
|---|---|
| **待审批** | 审批卡片流：查看正文/风险标记/溯源 → 批准并发送 / 拒绝（填原因）/ 仅保存修改 |
| 全部草稿 | 按状态筛选（draft/pending/approved/sent/rejected/failed/cancelled） |
| 发送记录 | 收件人/主题/状态/Message-ID/发送时间/错误 |
| 任务中心 | Worker 任务队列（类型/状态/尝试次数/错误），可取消 |
| 禁止联系名单 | **全局退订名单**维护：邮箱/域名两级，原因=退订/退信/投诉/人工 |

草稿状态机：`draft → pending → approved → sending → sent`，或 `rejected`（修改后可重提）/ `cancelled`。

### 五、发送安全三重保护

1. **幂等键**：任务级 `send:draft:{id}` + 日志级收件人+主题哈希 —— 重复点击/Worker 重跑**永不重复发信**（成功任务直接返回已发送）；
2. **每日发送上限**：审批与发送两时点校验，超限返回 429；
3. **全局退订名单**：审批与发送两时点强制检查邮箱与主域名，命中即拦截。

发送成功后自动：保存 `outreach_send_logs`（provider/internet Message-ID、状态）→ 草稿置为 sent → **客户状态联动「已发邮件」** + 回填最近发信时间 → 写入 V5.2 发信记录（详情页「发信记录」可见）。

### 六、Worker 与任务队列

- 新增 `automation_tasks` 表与 `app/workers/`：独立 Worker `python -m app.workers.runner`（docker-compose 已内置 `worker` 服务），支持**原子抢占**（并发安全）、指数退避、可重试（网络/限流/临时 SMTP）与不可重试（认证失败/黑名单）错误分类
- **无独立 Worker 也能跑**：Web 进程默认内置轻量 Worker（`INAPP_WORKER=1`，compose 部署独立 worker 时自动关闭），审批后「发送」即时同步兜底执行

### 七、数据库迁移

新增 7 张表：`prompt_templates` / `prompt_versions` / `generation_runs` / `mail_sender_accounts` / `outreach_drafts` / `outreach_send_logs` / `unsubscribe_blacklist` + `automation_tasks`。生产升级：

```bash
alembic upgrade head    # 已部署 Phase0 的库
# 开发/SQLite 单机：默认 DB_AUTO_CREATE=1 启动自动建表
```

### 八、如何开始使用

```text
1. 服务器安装 himalaya：Docker 镜像已内置（v2.1.0）；本机 brew install himalaya
2. 「AI 与 API 设置」→ 发件账户：填 SMTP 凭据 →「测试连接」→ 保存
3. 「Prompt 管理」→ 发布一个 active 模板（或用内置种子模板）
4. 客户详情页 → 选模板 →「生成外联草稿并送审」
5. 「邮件审核」→ 待审批 Tab → 检查正文/风险/溯源 → 选择发件账户 → 批准并发送
6. 客户详情页「发信记录」查看结果；退订/投诉客户加入「禁止联系名单」
```

> ⚠️ 首次发信、正式报价等关键动作**默认必须人工审批**（方案 9.2 人工确认边界）——AI 只负责生成与分类，永远不自动发信。

---

## 🚀 功能概览

自动通过 SearXNG（自托管无限制）/ Tavily / SerpAPI 发现潜在客户 → AI 分析客户官网 → 规则引擎评分 → Hunter/Tomba/Prospeo 瀑布式查找关键联系人邮箱 → 生成开发切入点，一站式完成。爬虫降级使用 Jina AI Reader（`r.jina.ai`）**完全免费、无需 API Key**。搜索引擎可选 SearXNG 自托管零成本方案。多用户共享数据库，支持管理员对每个用户的搜索配额、搜索深度、AI 分析权限、邮箱查找权限进行精细化管控。

| 功能 | 说明 |
|------|------|
| **客户发现** | 输入国家 + 关键词 → AI 扩展关键词 → SearXNG/Tavily/SerpAPI 搜索 → 自动过滤企业官网 |
| **Excel 导入** | 上传含 Company Name / Website / Country 三列的 Excel 文件 |
| **官网抓取 V2** | 三阶段 URL 发现（33 条 HEAD 预检 + 智能链接发现 + 异步并发 GET），Jina AI Reader 免费降级兜底 |
| **Reader 爬虫降级** | 三层降级统一使用免费的 r.jina.ai API，零成本无需 API Key。支持 JS 渲染兜底，可自托管 Docker 镜像 |
| **邮箱提取** | 自动提取 info / sales / contact / procurement / project / marketing 前缀邮箱 |
| **关键词分析** | 正向/负向关键词命中统计（通用采购方词表，从配置文件加载，可运行时编辑，不绑定行业） |
| **全行业通用 V6.5** | 系统默认不绑定任何行业；`industry_config.json` 可选注入 `product_keywords`（我方产品/方案）、竞品名单、现有渠道信号、场景→产品映射，任何行业直接可用 |
| **GLM AI 分析** | 识别公司类型、分析原因、生成开发切入点和推荐联系职位，支持模型自动降级 |
| **买家/供应商分级 V4.6** | AI 买家意向评分(0-10)：同类产品制造商=低分，明确采购/招标/项目需求=高分，经销商/进口商/贸易商=高价值采购方（7-9），不因非终端用户降分 |
| **多语种开发信 V4.6** | 产品关键词驱动的 AI 开发信自动生成，按国家自动检测语言（130+ 国家），一键复制/打开邮件客户端 |
| **AI 智能开发信助手 V6.5** | 统一入口：客户自动加载 → 场景/产品/语言选择 → Generate → 可编辑 Subject/Body → Save Draft / Regenerate / Submit for Approval，生成默认不自动提交审批 |
| **AI 与 API 设置页 V4.6** | 网页上配置 LLM/搜索引擎/邮箱 API Key（无需环境变量），多 Provider 支持 + 测试连接，Key 加密存储、按用户隔离、自动回退服务器默认 |
| **规则评分引擎** | 7 维 100 分制：产品匹配(30) + 应用场景(20) + 客户类型(15) + 采购可能性(15) + 技术/业务能力(10) + 地理匹配(5) + 可信度(5)，可运行时配置；AI 不可用时自动回退规则关键词 |
| **Hunter 邮箱查找** | Hunter.io API，支持域名搜索、姓名精确查找、部门/级别筛选，5 层配额优化策略 |
| **Tomba 邮箱查找** | Tomba.io API，返回数据更丰富（含领英、电话、部门、置信度评分），无结果不扣费 |
| **Prospeo 邮箱发现** | Prospeo.io Search + Enrich API，瀑布流第 3 级，90 天内重复免费 |
| **瀑布式邮箱发现** | 四级级联：Hunter → Tomba → Prospeo → 官网抓取兜底，自动按结果数量决定是否触发下一级 |
| **邮箱结构化维护 V5.1** | `customer_emails` 表为邮箱唯一事实源：手动新增/编辑/删除/设主邮箱，来源与验证状态徽章，旧 JSON 一键合并，全链路双写兼容 |
| **LinkedIn 公司页发现 V5.1** | 搜索引擎候选发现（`site:linkedin.com/company`，复用运行时切换引擎）→ 候选评分 → 人工确认，支持手动粘贴 URL |
| **LinkedIn 官方 API V5.1** | OAuth 2.0 授权（设置页配置 Client ID / Secret）→ Organizations Lookup API（`?q=vanityName`）刷新组织详情：名称/Logo/地点/员工规模/官网 |
| **自有邮箱发信检测 V5.2** | 授权 Gmail（只读 `gmail.readonly`，最小权限）→ 增量扫描已发送邮件 → 严格主域匹配客户（防反向包含）→ 详情页展示发信记录（主题/时间/收件人/发件邮箱），支持 Pub/Sub 推送 + 轮询补偿双模式 |
| **外联发件账户 V6.1（Phase1）** | 设置页配置 Himalaya SMTP 发件账户（主机/端口/加密/登录名/密码 Fernet 加密存储，支持测试连接不发信）+ 可选 IMAP（Phase2 回复同步预留）+ 账户每日发送上限 |
| **Prompt 模板管理 V6.1（Phase1）** | 可编辑/复制/发布/回滚的开发信 Prompt 业务资产：系统 Prompt + 用户模板 + **变量白名单**（未声明变量拒绝渲染，防注入）+ 不可变版本快照 + L0/L1/L2 AI 自由度（生产默认 L1）+ 内置默认模板 |
| **生成溯源 V6.1（Phase1）** | 每次开发信生成保存客户事实快照/渲染哈希/模型/Guard 检查/风险标记 → 可回答「用了哪个 Prompt、哪个版本、哪些事实、哪个模型、为何需人工审核」 |
| **邮件审核 V6.1（Phase1）** | 外联草稿审批闭环：详情页生成 → 提交人工审批 → 审核页确认（绑定发件账户）→ Worker/Himalaya 发送 → 发送记录；含全局禁止联系名单（退订/退信/投诉）与草稿幂等键防重复发送 |
| **自动化任务 V6.1（Phase1）** | `automation_tasks` 任务表 + 独立 Worker（`python -m app.workers.runner`，原子抢占 + 指数退避 + 可重试/不可重试错误分类）；Web 进程可用 `INAPP_WORKER=1` 兜底（无独立 Worker 环境也能发送） |
| **主表大字段瘦身 V5.3** | `website_text` / `ai_raw_json` 停止写入主表，由快照表承接并展示历史版本；sync 导出 standard 模式排除大字段 + 快照表同步；组合索引 + 周期缓存清理 |
| **相似客户扩展** | 输入公司网址 + 目标国家，自动搜索相似客户，支持多语言本地化搜索 |
| **客户地理分布地图** | Leaflet.js 地图可视化：城市级定位 + MarkerCluster 聚合 + 暗色/亮色主题自适应 |
| **智能去重** | 域名 + 标准化公司名双重去重，自动合并重复发现的关键词 |
| **三级缓存** | 搜索缓存(30天) + 官网缓存(7天) + AI 分析缓存(内容哈希) |
| **断点续跑** | 搜索任务意外中断后，重新启动自动从断点继续 |
| **用户系统 V4.5** | 多用户登录 + 角色管理（admin/user），管理员可创建/删除用户 |
| **权限控制 V4.5** | 逐用户管理：搜索深度上限、搜索配额、AI 分析开关、邮箱查找开关 |
| **批量分析** | 一键分析所有未分析客户 |
| **数据同步** | 多设备间同步数据（Google Drive / AirDrop / iCloud / USB），自动去重合并 |
| **搜索引擎切换** | 运行时一键切换 SearXNG（免费）/ Tavily / SerpAPI，无需重启 |
| **GLM 模型降级** | 首选模型超时/限流/空内容时自动降级到备用模型（`glm-4.7-flash` → `glm-4-flash-250414`） |

---

## ⚡ 快速开始

### 环境要求

- Python 3.10+
- Windows / macOS / Linux

> **Windows 用户**：从 [python.org](https://www.python.org/downloads/) 下载安装时，**务必勾选** ✅ **Add Python to PATH**，否则 `python` 命令无法在 CMD 中识别。
> 安装后在 CMD / PowerShell 中运行 `python --version` 验证。

### 1. 安装依赖

```bash
git clone https://github.com/tweekndd/B2B-Customer-Develop-Page-VPS-version.git
cd B2B-Customer-Develop-Page-VPS-version
pip install -r requirements.txt
```

### 2. 获取 API Key

| 服务 | 用途 | 费用 | 获取地址 |
|------|------|------|----------|
| **GLM API** | AI 分析 & 关键词扩展 | ✅ 免费 | https://bigmodel.cn/ |
| **SearXNG** | 搜索引擎（自托管） | ✅ 免费 | Docker 一键部署，见下方教程 |
| **Tavily** | 搜索引擎（可选） | 付费 | https://tavily.com/ |
| **SerpAPI** | 搜索引擎（可选） | 付费 | https://serpapi.com/ |
| **Hunter.io** | 邮箱查找（可选） | 免费层 25次/月 | https://hunter.io/ |
| **Tomba.io** | 邮箱查找（可选） | 免费层 25次/月 | https://tomba.io/ |
| **Prospeo.io** | 邮箱查找（可选） | 免费层积分制 | https://prospeo.io/ |

> **零成本运行方案**：只需配置 GLM API（免费）+ SearXNG 自托管（免费）→ 零 API 费用。
> 旧 `DEEPSEEK_API_KEY` 环境变量自动兼容。

> 💡 **API Key 无需配置环境变量**：登录后导航栏 → **「AI 与 API 设置」** 页面，即可在网页上填写你的 LLM / 搜索引擎 / 邮箱服务 Key。每个用户独立保存（Fernet 加密、仅自己可见、页面只显示后 4 位），未配置的服务自动回退服务器环境变量。也支持运行时「测试连接」与切换 Provider（GLM / DeepSeek / Qwen / Moonshot / OpenAI / 自定义兼容接口）。

### 3. 启动系统

只需设置管理员账号（其余 Key 均可登录后在设置页配置）：

<details open>
<summary><b>🐚 Linux / macOS (bash/zsh)</b></summary>

```bash
export ADMIN_USERNAME=admin
export ADMIN_PASSWORD=your-secure-password
# 其余 API Key（GLM / Tavily / SerpAPI / Hunter / Tomba / Prospeo）
# 均可登录后到「AI 与 API 设置」页面填写，无需在此配置

python main.py
```

> 每次打开新终端都要重新设置，建议写入 `~/.bashrc` 或使用 `.env` 文件。
</details>

<details>
<summary><b>🪟 Windows (CMD)</b></summary>

```cmd
set ADMIN_USERNAME=admin
set ADMIN_PASSWORD=your-secure-password
REM 其余 API Key 登录后到「AI 与 API 设置」页面填写即可

python main.py
```

> **注意**：CMD 使用 `set` 而非 `export`，`set` 后**不能有空格**（`set KEY=value` ✅，`set KEY = value` ❌）。
> 每次打开新 CMD 窗口都需要重新设置。
</details>

<details>
<summary><b>🪟 Windows (PowerShell)</b></summary>

```powershell
$env:ADMIN_USERNAME="admin"
$env:ADMIN_PASSWORD="your-secure-password"
# 其余 API Key 登录后到「AI 与 API 设置」页面填写即可

python main.py
```

> **注意**：PowerShell 使用 `$env:` 前缀 + `"双引号"` 包裹值，与 CMD 完全不同。
> 每次打开新 PowerShell 窗口都需要重新设置。
</details>

<details>
<summary><b>🪟 Windows (Git Bash)</b></summary>

```bash
# Git Bash 中使用 export（与 Linux 语法一致）
export ADMIN_USERNAME=admin
export ADMIN_PASSWORD=your-secure-password

python main.py
```

> Git Bash 的语法与 Linux/macOS 完全相同，推荐 Windows 用户使用。
</details>

### 4. 使用 `.env` 文件（推荐，所有平台通用）

将 `.env.example` 复制为 `.env`，填写配置后即可自动加载，**无需每次手动设置环境变量**：

```bash
cp .env.example .env
# 然后用记事本/VSCode 编辑 .env 文件
```

> `.env` 中的 Key 作为**服务器全局默认**（所有用户回退值）。仅需管理员账号时也可完全跳过，登录后由各用户在设置页配置自己的 Key。

### 5. 访问系统

启动成功后，浏览器打开 **http://localhost:8000** → 自动跳转登录页，使用管理员账号登录。

登录后建议先进入 **「AI 与 API 设置」** 页配置：
- **AI 模型（LLM）**：选择 Provider、填 Key、设默认模型与备用降级模型 → 保存后可「测试连接」
- **邮箱查找服务**：Hunter / Tomba / Prospeo 三选一或全配（瀑布式发现）
- **搜索引擎**：Tavily / SerpAPI / SearXNG，并设置首选引擎

配置完成后即可在「客户发现」页开始搜索客户。

### 6. 完整环境变量表（服务器全局默认值）

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `ADMIN_USERNAME` | — | 管理员用户名（必须） |
| `ADMIN_PASSWORD` | — | 管理员密码（必须） |
| `SESSION_SECRET` | `customer-analyzer-session-secret-change-me` | Session 加密密钥 |
| `GLM_API_KEY` | — | 智谱 GLM API Key（也兼容 `DEEPSEEK_API_KEY`） |
| `GLM_MODEL` | `glm-4.7-flash` | 首选模型（免费文本旗舰） |
| `GLM_FALLBACK_MODELS` | `glm-4.7-flash,glm-4-flash-250414` | 模型降级列表 |
| `SEARXNG_URL` | `http://127.0.0.1:8888` | SearXNG 实例地址（推荐，零成本） |
| `SERPAPI_API_KEY` | — | SerpAPI 密钥 |
| `TAVILY_API_KEY` | — | Tavily 密钥 |
| `SEARCH_ENGINE` | 自动检测 | 强制指定搜索引擎 `searxng`/`serpapi`/`tavily` |
| `DATABASE_URL` | SQLite | PostgreSQL 连接字符串 |
| `HUNTER_API_KEY` | — | Hunter.io API Key |
| `TOMBA_API_KEY` | — | Tomba.io API Key |
| `TOMBA_API_SECRET` | — | Tomba.io API Secret |
| `PROSPEO_API_KEY` | — | Prospeo.io API Key |
| `LINKEDIN_CLIENT_ID` | — | LinkedIn Developer App Client ID（V5.1，OAuth 用） |
| `LINKEDIN_CLIENT_SECRET` | — | LinkedIn App Primary Client Secret（V5.1） |
| `LINKEDIN_API_VERSION` | `202607` | LinkedIn-Version 请求头（Organizations Lookup API） |
| `GMAIL_CLIENT_ID` | — | Google Cloud OAuth Client ID（V5.2 发信检测） |
| `GMAIL_CLIENT_SECRET` | — | Google Cloud OAuth Client Secret（V5.2） |
| `GMAIL_PUBSUB_TOPIC` | — | 可选：Gmail watch Pub/Sub topic（未配置时自动退化为轮询同步） |
| `GMAIL_PUBSUB_TOKEN` | — | 可选：Pub/Sub push Bearer 令牌校验 |
| `MAIL_MAINTENANCE_INTERVAL` | `21600` | 发信检测后台维护间隔秒（watch 续期 + 补偿同步） |
| `INAPP_WORKER` | `1` | Phase1：Web 进程内置轻量 Worker 消费自动化任务（无独立 worker 进程的兜底；docker-compose 部署独立 `worker` 服务时自动设为 0） |
| `WORKER_POLL_SECONDS` | `3` | 独立/内置 Worker 轮询间隔秒 |
| `HIMALAYA_BIN` | 自动探测 | himalaya 可执行文件路径（Docker 镜像已内置，本机 brew install himalaya 后自动发现） |
| `READER_BASE_URL` | `https://r.jina.ai` | Jina AI Reader API 地址 |
| `FIRECRAWL_API_KEY` | — | （可选旧版兜底） |
| `MAPBOX_ACCESS_TOKEN` | — | 地理分布：Mapbox 永久地理编码及底图的服务器默认 Token，可在 AI 设置中按用户覆盖 |
| `EMAIL_DISCOVERY_MIN_RESULTS` | `2` | 瀑布流结果低于此值触发下一级 |
| `SCRAPE_VERIFY_SSL` | `false` | 爬虫是否验证 SSL 证书 |

> **搜索引擎选择说明**：支持 SearXNG/SerpAPI/Tavily 三种后端。启动时自动检测：优先 SearXNG（有 `SEARXNG_URL`）→ 其次 Tavily → 最后 SerpAPI。运行时可通过客户发现页面一键切换，无需重启。
>
> **这些环境变量均为「服务器全局默认值」**：各用户可登录后在 **「AI 与 API 设置」** 页面配置自己的 Key（优先），未配置时自动回退到以下环境变量。多用户共用服务器时，建议只在设置页让每个用户填自己的 Key，避免共享账号配额。
>
> **Windows 环境变量注意事项**：
> - **CMD**：使用 `set KEY=value`，等号两边**不能有空格**
> - **PowerShell**：使用 `$env:KEY="value"`，值必须用**双引号**包裹
> - **Git Bash**：语法与 Linux 完全一致（`export KEY=value`）
> - **`.env` 文件**：所有平台通用，推荐使用（从 `.env.example` 复制）

---

## 📖 使用教程

### 用户管理与权限设置（V4.0+）

1. **首次启动**：设置 `ADMIN_USERNAME` / `ADMIN_PASSWORD`，自动创建管理员
2. **用户管理**（管理员专属）：新增用户、修改密码、启用/禁用、删除用户
3. **权限设置**（V4.5，逐用户管控）：
   - 搜索深度、搜索配额上限
   - AI 分析开关、邮箱查找开关
   - 管理员不受任何限制

### 手动导入客户

上传含 Company Name / Website / Country 三列的 `.xlsx` 文件 → 列表中点 ⚡ 单个分析或「批量分析」→ 查看评分和优先级。

### 搜索发现客户

1. 导航栏 → **客户发现**
2. 填写国家（如 Germany）、关键词（任意行业，如 industrial pumps / packaging machine / solar inverter）、搜索深度
3. 可选切换搜索引擎
4. 点击 **Start Search** → 系统自动完成全流程（关键词为空时会使用通用采购方角色词：distributor / importer / wholesaler / trading company 等）
5. **客户列表** 页查看结果

### 客户详情页

点击客户名称进入详情，查看：
- 评分明细 · 提取邮箱 · 关键词分析 · AI 分析结果 · 开发建议 · 官网原文
- 瀑布式邮箱发现（多源级联查找）
- 跟进状态管理 + 客户评级
- **买家意向徽章**：AI 给出买家意向评分（0-10），供应商/制造商=低分，矿场/EPC/经销商/贸易商=高分，高意向客户标注「🔥 询价」

#### AI 智能开发信助手（V6.5 Phase1）

详情页 → 「AI 智能开发信助手」卡片：
1. 客户信息自动加载（公司名、国家、官网等，无需重复填写）。
2. 选择开发信场景（默认「首次开发信」）、产品（预设或手动输入）、产品关键词、邮件语言（Auto Detect / 英语 / 西语 / …）及附加要求（可选）。
3. 点击 **Generate Email** → AI 结合客户事实与产品信息生成 Subject + Body，进入**可编辑预览**。
4. 用户可修改主题/正文，点击 **Save Draft** 保存草稿，或点击 **Regenerate** 重新生成；**仅点击「Submit for Approval」才进入 Pending 人工审批**，生成本身不自动提交。
5. 草稿进入「邮件审核」页，由人工确认后走现有 Himalaya/Worker 发送流程。

> 生成默认仅保存为 Draft，不会自动进入 Pending。旧版 `email_composer.py`（V4.6）保留以兼容其他页面/接口，不做删除。

#### 邮箱联系人维护（V5.1）

详情页 → 「邮箱联系人」卡片：
- **手动新增邮箱**：输入邮箱地址（可选备注、设为主要），来源固定为 `manual`
- 每条邮箱展示**来源徽章**（官网/Hunter/Tomba/Prospeo/手动）、**验证状态**、置信度、主邮箱星标
- 点击 ⭐ 设为**主要邮箱**（同一客户唯一）、✏️ 编辑、🗑️ 删除
- 旧版 JSON 邮箱数据未合并时显示黄色提示，一键**合并旧邮箱**（幂等）
- Hunter/瀑布式查到的邮箱保存时自动按来源分组入库

#### LinkedIn 公司主页（V5.1）

详情页 → 「LinkedIn 公司主页」卡片：
- 点击 **查找候选** → 系统用 `site:linkedin.com/company` 查询自动发现候选主页（自动过滤个人页），按置信度排序展示，**不自动确认**
- 点击候选行 **确认** 按钮 → 标记为该客户已确认主页（同一客户唯一）
- 也可**手动粘贴** LinkedIn 公司页 URL 保存
- 完成 OAuth 授权后，候选行出现 **官方 API 刷新** 按钮 → 调用 Organizations Lookup API 补齐组织名称/Logo/地点/员工规模/官网
- Excel 导出 H 列「领英」自动回填已确认主页

#### 发信记录（V5.2）

详情页 → 「发信记录」tab：
1. 设置页完成 Gmail 授权（只读权限，仅扫描**已发送**邮件）
2. 点击 **立即同步** → 系统增量拉取已发送邮件，按**收件人域名严格匹配**客户官网主域（`evilabc.com` 不会误匹配 `abc.com`；客户邮箱表中已存邮箱也可匹配）
3. 列表展示：主题、发件邮箱、收件人、发送时间、匹配类型徽章（域名匹配 / 已存邮箱匹配）
4. 误匹配可 **忽略**（默认隐藏）或 **删除** 记录（不影响邮箱原邮件）
5. 已配置 `GMAIL_PUBSUB_TOPIC` 时实时推送；未配置时后台每 6 小时轮询补偿同步（不会漏检测）

### AI 与 API 设置页（V4.6）

导航栏 → **AI 与 API 设置**（需登录）：
- **AI 模型**：选择 Provider（GLM / DeepSeek / Qwen / Moonshot / OpenAI / 自定义兼容接口）、填 API Key、设置默认模型与备用降级模型，支持「测试连接」
- **邮箱服务**：Hunter / Tomba / Prospeo 的 Key 配置
- **搜索引擎**：Tavily / SerpAPI / SearXNG 的 Key 或 URL，并设置首选引擎
- **LinkedIn 授权（V5.1）**：在 [LinkedIn Developer Portal](https://www.linkedin.com/developers/apps) 创建 App → 填写 **Client ID** 与 **Primary Client Secret** → 保存后点击 **开始授权** → LinkedIn 授权页确认 → 自动回跳。需在 LinkedIn App 的 Redirect URLs 中添加 `https://你的域名/api/linkedin/oauth/callback`
- **Gmail 发信检测（V5.2）**：在 [Google Cloud Console](https://console.cloud.google.com/apis/credentials) 创建 OAuth 2.0 Client（Web 应用）→ 填写 **Client ID / Client Secret** → 点击 **连接 Gmail** → Google 授权页确认 → 自动回跳。回调地址：`https://你的域名/api/mail-accounts/oauth/callback/gmail`；已连接账户可手动「立即同步」或依赖后台轮询（每 6 小时，可配 `MAIL_MAINTENANCE_INTERVAL`）
- Key **加密存储**（Fernet），仅本人可见，页面只显示后 4 位；未配置的服务自动回退服务器环境变量

### 客户地理分布地图

导航栏 → **地图**：Leaflet.js 免费地图，城市级定位，MarkerCluster 聚合，深色/亮色自动适配。

---

## 🔍 SearXNG 自托管搜索引擎（小白教程）

### 一句话

SearXNG 是一个在你电脑上运行的"搜索中转站"，替你向 Google/Bing 等引擎发请求，**无需 API Key、零成本、无搜索次数限制**。

### 一键启动（需安装 Docker）

**Windows (CMD / PowerShell / Git Bash 通用):**
```bash
docker run -d --name searxng -p 127.0.0.1:8888:8080 searxng/searxng:latest
```

> 📥 **安装 Docker Desktop (Windows / Mac)**：https://docs.docker.com/desktop/setup/install/windows-install/
> - Windows 用户安装后启动 **Docker Desktop**，等待底部状态栏出现小鲸鱼图标 ✅
> - 然后在 **CMD / PowerShell / Git Bash** 中运行上述命令

### 启用 JSON API（必须）

使用项目自带的配置（推荐，`docker-compose` 自动加载），或手动编辑：

<details>
<summary><b>🐧 Linux / Mac 进入容器编辑</b></summary>

```bash
docker exec -it searxng bash
apt-get update && apt-get install -y nano
nano /etc/searxng/settings.yml
# 在 search.formats 中添加:
#   - json
# Ctrl+X → Y → 回车保存
docker restart searxng
```
</details>

<details>
<summary><b>🪟 Windows (PowerShell) 进入容器编辑</b></summary>

```powershell
# PowerShell 中进入容器
docker exec -it searxng bash
apt-get update && apt-get install -y nano
nano /etc/searxng/settings.yml
# 在 search.formats 中添加:
#   - json
# Ctrl+X → Y → 回车保存
docker restart searxng
```
</details>

### 验证

<details>
<summary><b>🐧 Linux / Mac</b></summary>

```bash
curl "http://127.0.0.1:8888/search?q=test&format=json"
```
</details>

<details>
<summary><b>🪟 Windows (CMD / PowerShell)</b></summary>

```powershell
# PowerShell (推荐)
curl.exe "http://127.0.0.1:8888/search?q=test&format=json"

# CMD（Windows 10 1803+ 自带 curl）
curl "http://127.0.0.1:8888/search?q=test&format=json"
```

> 💡 PowerShell 的 `curl` 是 `Invoke-WebRequest` 别名，需用 `curl.exe` 调用真正的 curl。
> 如果都没有 curl，直接浏览器打开 `http://127.0.0.1:8888/search?q=test&format=json` 也能验证。
</details>

正常应返回带 `"results"` 的 JSON 文本 ✅

### 日常维护

| 操作 | 命令 |
|------|------|
| 启动 | `docker start searxng` |
| 停止 | `docker stop searxng` |
| 查看状态 | `docker ps` |
| 更新 | `docker pull searxng/searxng:latest && docker restart searxng` |
| 重装 | `docker rm -f searxng` 然后重新 `docker run` |

> **没有 Docker？** 可临时使用公共实例 `SEARXNG_URL=https://searx.be` 测试（可能限流）。

---

## 🖥️ VPS 部署（生产环境）

> 把系统部署到公网服务器，团队 7×24 共享使用。

### 推荐配置

| 配置项 | 最低 | 推荐 |
|--------|------|------|
| CPU | 1核 | 2核+ |
| 内存 | 2GB | 4GB |
| 硬盘 | 20GB | 40GB+ |
| 系统 | Ubuntu 22.04 / Debian 12 | — |

### 一键部署

```bash
# 1. 安装 Docker
curl -fsSL https://get.docker.com | bash

# 2. 克隆项目
cd /opt
git clone https://github.com/tweekndd/B2B-Customer-Develop-Page-VPS-version.git
cd B2B-Customer-Develop-Page-VPS-version

# 3. 配置环境变量
cp .env.example .env
nano .env   # 至少修改 SEARXNG_SECRET_KEY / SESSION_SECRET / ADMIN_PASSWORD / GLM_API_KEY

# 4. 一键启动
bash deploy.sh
```

访问 **http://你的服务器IP**（经 Nginx 80 端口）→ 用管理员账号登录。

> **安全架构**：`Internet → Nginx(80/443, 0.0.0.0) → FastAPI(127.0.0.1:8000)`。
> FastAPI 应用只绑定宿主机回环地址 `127.0.0.1:8000`，公网无法直接访问后台，必须经 Nginx 反代。

### 服务组件

| 组件 | 容器名 | 端口 | 说明 |
|------|--------|------|------|
| Nginx 反代 | `b2b-nginx` | `80 / 443`（对外） | 唯一公网入口 |
| FastAPI 应用 | `b2b-app` | `127.0.0.1:8000`（仅本机/内网） | 公网不可直连 |
| **Worker（Phase1）** | `b2b-worker` | 无（内网） | 消费自动化任务（邮件外联发送等），与 app 共享数据库与 himalaya 配置卷 |
| SearXNG 引擎 | `searxng` | `8888`（内网） | 不对外暴露 |
| PostgreSQL | `b2b-db` | `5432`（可选） | 默认 SQLite |

### 日常管理

```bash
docker compose ps          # 查看状态
docker compose logs -f nginx # 查看反代日志
docker compose logs -f app  # 查看应用日志
docker compose up -d        # 启动所有服务
docker compose down         # 停止
bash deploy.sh update       # 更新代码
bash deploy.sh db-backup    # 备份数据库
```

### SSL 证书（HTTPS）

项目已内置 Nginx 反代，默认监听 80/443：

```bash
# 1. 准备证书（无证书时启动会自动生成自签名，生产请用 certbot）
sudo certbot certonly --standalone -d your-domain.com
sudo cp /etc/letsencrypt/live/your-domain.com/fullchain.pem ./certs/
sudo cp /etc/letsencrypt/live/your-domain.com/privkey.pem ./certs/
sudo chmod 644 ./certs/fullchain.pem && sudo chmod 600 ./certs/privkey.pem

# 2. 重启 Nginx 生效
docker compose up -d --force-recreate nginx
```

证书配置位于 `nginx/default.conf`，代理目标 `http://app:8000`（docker 内网）。

> **注意**：`certs/` 下的 `*.pem / *.key` 已加入 `.gitignore`，私钥切勿提交。
> 如需在服务器上安装独立 Nginx（非容器），可参考下方配置。

```nginx
# /etc/nginx/sites-available/b2b
server {
    listen 80;
    server_name your-domain.com;
    client_max_body_size 10M;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
    location /api/discovery/task-stream {
        proxy_pass http://127.0.0.1:8000;
        proxy_buffering off;   # SSE 实时推送必需
        proxy_read_timeout 3600s;
    }
}
```

```bash
ln -s /etc/nginx/sites-available/b2b /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d your-domain.com   # 免费 SSL 证书
```

### PostgreSQL 升级（生产推荐）

```bash
# 在 .env 中设置
DATABASE_URL=postgresql://b2b:密码@db:5432/b2b_customers

# 通过 profile 启动
COMPOSE_PROFILES=with-db docker compose up -d
```

### 常见问题

**Q: 访问不了？** 检查防火墙：`ufw allow 80`、`ufw allow 443`，同时检查云服务商安全组。
**提示**：请勿向公网开放 `8000` 端口，后台只应通过 Nginx(80/443) 访问。

**Q: SQLite 数据会丢吗？** 不会。Docker 命名卷持久化，`docker compose down` 不删除卷，只有 `down -v` 才会。

**Q: 服务器重启后？** 自动启动（`restart: unless-stopped`）。

---

## 📁 项目结构

```
AI-Trade-Customer-Analyzer/
├── main.py                           # FastAPI 主入口 (V4.6)
├── Dockerfile                        # Docker 镜像构建
├── docker-compose.yml                # 编排：app + searxng + db
├── deploy.sh                         # 一键部署脚本
├── .env.example                      # 环境变量模板
├── requirements.txt                  # Python 依赖
├── website/                          # 界面截图（项目介绍页使用）
├── searxng/
│   └── settings.yml                  # SearXNG 配置
├── app/
│   ├── core/
│   │   ├── database.py                 # Engine/Session/Base（V5.3 拆出）
│   │   ├── db_migrations.py            # init_db + 自动迁移（V5.3 拆出）
│   │   └── backfill_intelligence.py    # 智能分析快照回填脚本（V5.3，幂等）
│   ├── models/                         # ORM 模型（V5.3 按业务域拆分）
│   │   ├── crm.py                      # Customer / CustomerEmail
│   │   ├── intelligence.py             # WebsiteSnapshot / AnalysisRun / ScoreSnapshot（V5.3）
│   │   ├── discovery.py                # SearchTask / SearchCache
│   │   ├── enrichment.py               # 抓取/AI/邮箱缓存 + 配额日志
│   │   ├── social.py                   # CustomerSocialProfile
│   │   ├── outreach.py                 # MailAccount / CustomerEmailActivity
│   │   ├── identity.py                 # User / UserApiConfig / LinkedInOAuthToken
│   │   └── cache.py                    # GeocodeCache
│   ├── database.py                     # 兼容层（re-export，V5.3 保留旧导入路径）
│   ├── auth.py                         # 认证与权限 (V4.6)
│   ├── api/
│   │   ├── customers.py              # 客户 CRUD / 分析 / 导入导出 / 开发信
│   │   ├── discovery.py              # 搜索任务 / 关键词扩展 / 相似客户
│   │   ├── sync.py                   # 数据同步 / 备份恢复
│   │   ├── config.py                 # 评分系统配置
│   │   ├── user_config.py            # 用户级 API Key 配置（V4.6）
│   │   ├── customer_emails.py        # 邮箱维护（V5.1）
│   │   ├── linkedin.py               # LinkedIn 发现 + OAuth + Lookup（V5.1）
│   │   ├── mail_accounts.py          # 邮箱账户绑定/同步/断开（V5.2）
│   │   ├── mail_activities.py        # 发信记录列表/忽略/删除（V5.2）
│   │   ├── mail_webhooks.py          # Gmail Pub/Sub Webhook（V5.2）
│   │   ├── hunter.py / tomba.py / waterfall.py  # 邮箱查找
│   │   ├── users.py                  # 用户管理
│   │   └── geocode.py                # 地理编码
│   ├── services/
│   │   ├── glm_analyzer.py           # GLM AI 分析（含模型降级 + 买家意向评分）
│   │   ├── email_composer.py         # AI 开发信生成（V4.6，多语种）
│   │   ├── customer_email_service.py # 邮箱结构化统一服务（V5.1）
│   │   ├── linkedin_service.py       # LinkedIn 公司页候选发现（V5.1）
│   │   ├── linkedin_oauth_service.py # LinkedIn OAuth + Lookup API（V5.1）
│   │   ├── intelligence_service.py     # 快照/AI运行/评分历史（V5.3）
│   │   ├── gmail_service.py            # Gmail OAuth/watch/history/解析（V5.2）
│   │   ├── mail_sync_service.py      # 发信检测同步编排（V5.2）
│   │   ├── mail_account_service.py   # 邮箱账户绑定/状态（V5.2）
│   │   ├── email_domain_matcher.py   # 域名匹配器（V5.2）
│   │   ├── mail_background.py        # watch 续期 + 补偿同步（V5.2）
│   │   ├── user_config.py            # 用户级 API Key 服务层（加密存储）
│   │   ├── google_discovery.py       # 搜索引擎（运行时切换）
│   │   ├── searxng_discovery.py      # SearXNG 搜索客户端
│   │   ├── website_scraper.py        # 官网抓取 V2
│   │   ├── scoring_engine.py         # 规则评分引擎
│   │   ├── hunter_service.py         # Hunter API 客户端
│   │   ├── tomba_service.py          # Tomba API 客户端
│   │   ├── prospeo_service.py        # Prospeo API 客户端
│   │   ├── waterfall_discovery.py    # 瀑布式邮箱编排
│   │   ├── geocoding_service.py      # 地理编码
│   │   ├── firecrawl_service.py      # 爬虫降级兜底
│   │   ├── cache_manager.py          # 缓存管理
│   │   ├── deduplication.py          # 智能去重
│   │   └── ...                       # 更多服务
│   ├── llm/                           # LLM 统一架构 (V5.0)
│   │   ├── manager.py                 # 统一入口（Provider 工厂 + 配置解析）
│   │   ├── router.py                  # 自动 Fallback + 重试
│   │   ├── config.py                  # 配置解析（环境变量 / 用户配置）
│   │   ├── exceptions.py / utils.py   # 统一异常体系 / JSON 提取
│   │   └── providers/
│   │       ├── glm.py                 # 智谱 GLM Provider
│   │       └── openai_compatible.py   # OpenAI 兼容 Provider（DeepSeek/Qwen/Moonshot/自定义）
│   ├── static/js/                    # JS 模块（含 settings.js 设置页）
│   ├── templates/                    # HTML 模板（含 settings.html / filemanager.html）
│   └── filemanager.py                # VPS 文件管理器（仅管理员）
└── tests/                            # 513 个测试用例
```

---

## 🗄️ 数据库表

| 表名 | 说明 |
|------|------|
| `customers` | 客户数据（评分、AI 分析、跟进状态、地理编码） |
| `search_tasks` | 搜索任务（断点续跑 + 任务日志） |
| `search_cache` | 搜索结果缓存（30天） |
| `website_cache` | 官网抓取缓存（7天，内容哈希） |
| `analysis_cache` | AI 分析缓存（内容哈希比对） |
| `hunter_cache` | Hunter 查询缓存（7天，命中计数） |
| `tomba_cache` | Tomba 查询缓存（7天） |
| `prospeo_cache` | Prospeo 缓存（7天，含 person_id） |
| `email_quota_log` | 邮箱发现配额日志 |
| `geocode_cache` | 地理编码缓存（唯一键 + 命中计数） |
| `users` | 用户表（密码哈希 / 角色 / 权限 / 配额） |
| `user_api_config` | 用户级 API Key（LLM/搜索/邮箱/LinkedIn，Fernet 加密存储） |
| `customer_emails` | 结构化邮箱（V5.0 表 / V5.1 接线为唯一事实源：来源/验证/主邮箱/备注） |
| `customer_social_profiles` | 社交主页（V5.1：LinkedIn 候选 + 已确认，唯一确认约束） |
| `linkedin_oauth_tokens` | LinkedIn OAuth token（V5.1：user_id 唯一，加密存储 + 过期时间） |
| `mail_accounts` | 自有邮箱账户（V5.2：Gmail token/refresh/游标/状态，加密存储） |
| `customer_email_activities` | 客户发信记录（V5.2：域名匹配结果，幂等唯一约束） |
| `website_snapshots` | 官网抓取快照（V5.3：内容哈希去重，历史可追溯） |
| `analysis_runs` | AI 分析运行记录（V5.3：失败也记录，不覆盖历史成功） |
| `score_snapshots` | 评分快照（V5.3：规则变更后可追溯，关联分析运行） |
| `prompt_templates` | Prompt 模板（V6.1 Phase1：名称/用途/语言/系统+用户模板/变量白名单/自由度/状态） |
| `prompt_versions` | Prompt 版本不可变快照（V6.1：发布生成、可回滚/复制，历史只读） |
| `generation_runs` | AI 生成运行记录（V6.1：客户事实快照/渲染哈希/模型/Guard/风险标记） |
| `mail_sender_accounts` | 外联发件账户（V6.1：SMTP/IMAP 凭据 Fernet 加密 + 每日上限 + 测试状态） |
| `outreach_drafts` | 外联草稿与审批（V6.1：draft/pending/approved/sent/rejected 状态机 + 溯源） |
| `outreach_send_logs` | 发送日志（V6.1：幂等键唯一 + provider/internet Message-ID + 状态） |
| `unsubscribe_blacklist` | 全局退订/禁止联系名单（V6.1：邮箱+域名两级） |
| `automation_tasks` | 自动化任务队列（V6.1：原子抢占/指数退避/重试分类） |

> **用户级 API Key**：`user_api_config` 表按「用户 + 服务」唯一存储各用户自己的 Key，加密密钥来自 `API_CONFIG_ENCRYPTION_KEY` 环境变量（未设置时自动生成并持久化到 `app/.config_encryption_key`，该文件已被 gitignore）。

---

## ⚙️ 评分系统说明（V6.5 全行业通用）

规则评分引擎，AI 仅负责信息提取，评分由程序计算。系统**默认不绑定任何行业**，通用识别「可能采购、分销、转售、集成我方产品/方案的 B2B 客户」：

| 维度 | 满分 | 说明 |
|------|------|------|
| 产品匹配 Product Fit | 30 | 与我方产品/方案相关的采购、分销、转售、集成或批量应用（配置 `product_keywords` 后自动并入判定） |
| 应用场景 Application Fit | 20 | 采购/应用/项目场景：经销网络、进口转售、工程供货、招标采购、售后备件等 |
| 客户类型 Customer Type | 15 | Distributor / Importer / Trading Company / Wholesaler / Dealer / EPC / System Integrator 等「为转售或项目而采购」主体最高；终端次之；媒体/招聘/咨询=0 |
| 采购可能性 Commercial Probability | 15 | RFQ / tender / bid / procurement / purchase order / distributor program 等商业信号 |
| 技术/业务能力 | 10 | ISO/CE 认证、质量管理、工程团队、OEM/ODM、售后、出口物流等 |
| 地理匹配 Geographic Fit | 5 | 优先采用 AI 评分，否则按 `country_weights.json`（默认等权 `Other=3`） |
| 可信度 Credibility | 5 | 官网/案例/客户/认证/办公地点等证据 |

**优先级**：A(80-100) / B(65-79) / C(50-64) / D(30-49) / EXCLUDE(0-29)

**AI 输出与证据**：AI 返回 `score_breakdown`（7 维明细）、`evidence`（必填证据）、`recommended_products`、`likely_use_cases`、`sales_angle`、`negative_flags`、`confidence`、`recommended_action`，严格只依据网页内容、不臆造。

**买家意向评分（V4.6）**：AI 同步输出 0-10 分（存于 `buyer_intent_score`，不并入总分）——同类产品制造商=低分，明确采购/招标/项目需求=高分，经销商/进口商/贸易商=高价值采购方（7-9 分），并标记 `is_price_inquiry`（价格询盘）。详情页与列表页以徽章展示。

### 如何适配你自己的行业（无需改代码）

编辑 `app/services/industry_config.json`（或网页 **「评分配置」** 页面），全部为可选配置：

```json
{
    "product_keywords": ["industrial pump", "submersible pump"],
    "direct_competitors": ["competitor-brand"],
    "existing_partner_signals": ["your-brand authorized distributor"],
    "product_mapping": {"Water Treatment": ["Pump A", "Pump B"]}
}
```

- `product_keywords`：你的产品/方案关键词，会并入 Product Fit 规则评分并注入 AI 提示词；
- `direct_competitors`：竞品名单，网页命中即 `EXCLUDE`；`existing_partner_signals`：现有渠道 → `CHANNEL_PARTNER`；
- `product_mapping`：场景 → 产品映射（键名按 `/`、`,` 拆分匹配网页文本）；
- 以上留空时，系统完全不臆断行业、竞品或产品。`country_weights.json` 默认 `{"Other": 3}`（所有国家等权），可自行覆盖。

---

## 🛠️ 技术栈

| 领域 | 技术 |
|------|------|
| **后端** | Python 3.10+ · FastAPI · SQLAlchemy · SQLite / PostgreSQL |
| **前端** | JavaScript (ES Modules) · Bootstrap 5 · Leaflet.js |
| **AI** | 智谱 GLM (`glm-4.7-flash`，免费，支持自动降级) |
| **搜索** | SearXNG（免费自托管）/ Tavily / SerpAPI（运行时切换） |
| **邮箱发现** | Hunter.io + Tomba.io + Prospeo.io + 官网抓取（四级瀑布） |
| **邮件外联（Phase1）** | Himalaya CLI (v2.x) 收发 · SMTP/IMAP 凭据 Fernet 加密 · Prompt 模板/版本/变量白名单 · 草稿审批状态机 · 幂等/每日上限/退订名单 · 独立 Worker（`app/workers/`） |
| **爬虫** | httpx + BeautifulSoup（异步并发）· Jina AI Reader 免费降级 |
| **地图** | Leaflet.js + MarkerCluster + Mapbox Geocoding v6 / Static Tiles API |
| **部署** | Docker · Docker Compose · Nginx · Let's Encrypt |
| **测试** | pytest（513 测试用例：纯逻辑单元 + API 集成） |
| **缓存** | 本地 SQLite 多级缓存（搜索 / 官网 / AI 分析 / 邮箱 / 地理编码） |
| **认证** | Session + bcrypt · 多用户 · 逐用户配额管控 |

---

## 🧪 运行测试

```bash
source venv/bin/activate
pytest tests/ -v     # 513 测试，详细输出
pytest tests/ -q     # 简洁输出
```

---

<div align="center">

**© 2026 AI Customer Development System** · Apache-2.0 License · [GitHub](https://github.com/tweekndd/B2B-Customer-Develop-Page-VPS-version)

</div>







