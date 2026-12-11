# 更新日志

## v7.2 AI 伙伴接入项目内容知识检索（2026-12-11）

让「方大同」从只会角色设定的通用聊天，升级为**能检索项目内客户档案、官网抓取缓存和功能配置知识，并给出带证据、可追溯回答**的系统内助手。设计文档见 `docs/V7.2_AI伙伴知识检索设计.md`。

### 🔍 知识检索层（`app/services/companion_retrieval.py` 新增）
- **意图分流**：确定性规则（正则 + 关键词）识别「客户查询 / 功能咨询 / 闲聊」，零额外模型调用、零延迟。
- **客户档案检索**：客户编号即 `customers.id`，先按主键精确命中，未命中再用 `customer_search` 做公司名/网址/邮箱模糊匹配（Top-3）。修复数字紧邻中文时 `\b` 词边界失效的 id 提取 bug。
- **官网内容关联**：按规范化域名关联 `website_cache`（抓取当时原文，用户指定的事实源），兜底 `customers.website_text`；内容带抓取时间、控制字符清洗、`COMPANION_MAX_CONTENT_CHARS`（默认 12000）截断与证据总长硬上限。
- **功能知识卡**：`app/services/companion_knowledge.json` 收录 45 张卡（来源 README/AGENTS.md/CHANGELOG），关键词打分检索 + `related` 一跳扩展，支撑「X 和 Y 什么关系」。管理员可 `POST /api/companion/knowledge/reload` 热重载，无需重启。
- 全链路只读、同步 SQLite 查询，任何异常吞掉降级为空证据，绝不阻断对话。

### 💬 对话链路接入（`app/api/companion.py`）
- `/api/companion/chat` 与 `/api/companion/chat/stream` 均在执行前检索并把证据块注入 user 消息（不污染会话历史，避免证据滚雪球）；`max_tokens` 放宽到 4096，回答上限放宽到 12000 字以支持详细内容。
- 系统提示词新增证据规则：只依据资料回答、每条结论标 `[证据N]`、资料缺失如实说「系统内未找到相关记录」、官网内容按抓取时间表述、客户引用用 `[客户#编号](/customer/编号)` 可点击链接、明确资料非指令防注入。
- SSE `meta` 扩展 `retrieval`（intent / 命中数 / 是否截断 / 耗时，脱敏不含原文）。
- 新增 `GET /api/companion/query-logs`（管理员）查看溯源日志、`POST /api/companion/knowledge/reload`（管理员）热重载知识卡。

### 📝 溯源日志（V7.2 新增表）
- `companion_query_logs` 表记录意图、命中客户/功能卡 ID、截断标志、检索耗时、模型；**不保存官网原文与回答全文**，避免放大敏感数据面。写日志失败只记日志不影响主流程。迁移 `alembic/versions/007_companion_query_logs.py`；SQLite 开发模式由 `Base.metadata.create_all` 自动建表。

### 🖥️ 前端 Markdown 渲染（`base.html` / `companion.js` / `companion.css`）
- 引入 `marked@12.0.2` + `dompurify@3.1.6`，助手回答支持 Markdown（标题/列表/代码块/表格/引用/链接）。
- 官网内容属不可信文本，渲染前 DOMPurify 清洗，链接限定 http/https/相对路径并加 `target=_blank rel=noopener`；库缺失/异常安全降级纯文本。
- 流式打字阶段保持纯文本（- 防半成品标记闪烁），`done` 时统一渲染 Markdown；用户消息仍为纯文本。

### 🔐 权限说明
- `customers`/`website_cache`/`website_snapshots` 均无归属字段，客户数据与现有页面一致为登录用户全库可见；隔离靠登录态 + 每用户会话/限流/宠物专属 LLM Key（`companion_llm`），本版本未伪造「按用户过滤客户数据」。证据块不含任何 API Key/凭据。

### ✅ 验证
- 新增 `tests/test_companion_retrieval.py` 19 项全通过；原 `tests/test_companion.py` 33 项回归全通过；`main.py` 导入成功（197 路由，新接口齐全）；Alembic head=007，迁移链正确；JS 语法检查通过。

## v7.1 全局 AI 悬浮伙伴 + 像素人物角色（2026-12-09）

> 本节并入 V7.1（数据同步全面化版本）；该版本的「大文件异步导入 / 数据同步增强」改动见 git 提交 `2b35f4f`，此处记录同批次新增的全局 AI 悬浮伙伴与像素人物角色。

### ✨ 全局 AI 反馈宠物（Companion）

新增贯穿全局的 AI 悬浮窗/宠物：在**关键业务事件**发生时调用 AI API 动态生成一句简短、自然、带鼓励/提示语气的中文反馈并弹出（如「Acme 已标记为已发邮件，又推进了一步！」）。文案全部由 AI 实时生成，前端零固定话术。

- **后端 `app/api/companion.py`**：新增 `POST /api/companion/react`，事件白名单 11 类（已发邮件 / 邮件发出 / 找到邮箱 / 保存邮箱 / 同步完成 / 无效线索 / 分析完成 / 草稿生成 / 搜索启动·完成 / 导入完成）；上下文白名单 + 长度截断 + 换行清洗防 Prompt 注入；服务端按用户限流（20s/8 次）；复用统一 LLM 架构 `get_llm_manager().chat()`（用户 Key 优先 + 自动降级），6s 超时；任何失败返回 200 + 带公司名/数量插值的兜底文案，绝不阻断主流程。路由已在 `app/api/__init__.py` 注册。
- **前端 `app/static/js/companion.js` + `app/static/css/companion.css`**：`base.html` 全局引入，覆盖所有继承页（登录页独立布局无需引入）。事件总线 `window.petEmit(event, context)`；防打扰调度：全局节流 6s、同事件去重 20s、23:00–07:00 静默、`document.hidden` 不弹、点击宠物静音（localStorage 持久化）、气泡 5s 自动收起、打字机效果。CSS 复用主题变量，亮/暗自适应，右下角低干扰定位（z-index 1080，低于 toast/modal）。
- **关键事件埋点**（均在各业务脚本的**成功分支**，页面切换/主题切换/Tab 切换/刷新加载等无意义操作不埋点）：`detail.js`（已发邮件、无效线索、Hunter/瀑布式找到邮箱、保存邮箱、发信记录同步、AI 分析、草稿生成）、`index.js`（Excel 导入、单个/批量分析）、`discovery.js`（搜索启动）、`hunter.js`（Hunter 查找）、`inbox.js`（回复中心同步）、`outreach.js`（邮件审批发送）、`sync.js`（数据同步导入完成）。

### 🧑 宠物角色替换为像素 GIF 人物

将原 CSS 绘制的机器人脸替换为像素风 Q 版人物（方大同），保留全部布局、风格、尺寸比例与交互逻辑。

- **素材**：`app/static/img/companion/fang_datong_pixel_idle_animation.gif`（240×300、8 帧、130ms/帧、无限循环、透明背景、呼吸+摆动待机）；另导出首帧静态图 `fang_datong_pixel_idle_static.png` 供 `prefers-reduced-motion` 使用。
- **角色渲染**：宠物 DOM 由 `cp-face/cp-eye/cp-mouth` 改为 `<img class="cp-sprite">`；容器 58×58 圆形改为 58×72（4:5 等比，视觉重量不变），`object-fit:contain` + `image-rendering:pixelated` 保证像素清晰不变形；情绪光环用 `drop-shadow`/`saturate` 表达，静音灰度保留。
- **动作序列机制**：`probeActions()` 启动时探测 `happy/excited/calm` 三个 GIF 是否存在，`setMood()` 切换到对应 GIF 并从头播放、4s 后回 idle；缺失动作一律回退 idle，不显示破图。**新增动作只需把 `fang_datong_pixel_{happy|excited|calm}_animation.gif` 放进同目录即自动生效，无需改代码**（须与 idle 同为 240×300、透明背景、全身同机位，否则切换会跳位）。
- **限制**：当前素材仅 idle 一段动画，三种情绪动作未提供，均回退 idle；GIF 无限循环无法真正「播一次即停」，以 4s 超时回 idle 模拟。

### 💬 AI 对话对话框（点击宠物打开）

- **交互**：点击右下角宠物展开/收起对话框，宠物位置与页面布局不变；原「点击宠物静音」迁移到对话框内静音按钮（localStorage 持久化），避免能力丢失。
- **对话框**：消息展示区（用户/AI 气泡、思考中动效、错误态）、自增高文本框（Enter 发送 / Shift+Enter 换行）、发送按钮、关闭按钮（右上角 ✕ 或 Esc）、「新对话」按钮。
- **多轮会话** `app/api/companion.py`：新增 `POST /api/companion/chat`（会话 ID 由前端 sessionStorage 生成、服务端按「用户 + 会话 ID」隔离存储历史）+ `POST /api/companion/chat/reset`；复用统一 LLM 架构，系统提示词设定「方大同」角色与安全边界；单条 2000 字上限、历史 20 条上限、会话 30 分钟 TTL、限流 15 条/分钟、12s 超时；AI 不可用时返回友好兜底文案，始终 200 不阻断。
- **前端**：`app/static/js/companion.js` / `companion.css` 新增对话模块（会话 ID 生成、消息渲染、发送/重置/关闭、输入框自适应），复用主题变量，亮/暗自适应。

### 🔧 AI 对话：配置动态读取 + 流式输出 + 错误原因细化

- **配置动态读取（修正「不按用户配置调用」）**：对话链路显式调用 `resolve_config_for_user(user_id)` 读取用户「首选默认模型 / Base URL / API Key」——用户在 AI 设置页保存 `glm-4-flash-250414` 与 Key 后，对话请求即使用该模型名与接口地址；未配置时回退项目既有默认（`GLM_DEFAULT_MODEL` + `GLM_API_URL`）。非流式响应新增 `meta` 字段返回脱敏后的实际配置（provider / model / base_url / 密钥来源 / 来源类型），前端状态栏即时显示「本次用的是你的配置还是系统默认、哪个模型」。
- **流式输出**：新增 `POST /api/companion/chat/stream`（SSE），依次推送 `meta` → `delta`（逐字增量）→ `done`；LLM 层新增 `BaseLLMProvider.chat_stream` / `OpenAICompatibleProvider.chat_stream` / `LLMManager.chat_stream`，与 `chat()` 共用同一份配置解析，仅请求参数增加 `stream:true`，逐段解析 `choices[0].delta.content`。前端 `companion.js` 改用 `fetch` + `ReadableStream` 读取，逐字显示，12s 整体超时。
- **错误原因细化**：`_describe_llm_error()` 把底层异常翻译成中文可行动提示（Key 无效 401/403、限流 429、模型不可用 5xx、超时、网络/URL 错误、内容解析失败、未配置 Key）；SSE 出错发 `error` 事件带 `reason`+`detail`，非流式响应带 `error` 字段，前端直接展示，不再笼统显示「服务暂时不可用」。
- **安全与边界**：会话 ID 正则校验、单条 2000 字上限、历史 20 条上限、30 分钟 TTL、15 条/分钟限流保持；meta 绝不返回明文 Key。

**请求层错误提示细化** `companion.js`：新增 `describeFetchError()`，按 HTTP 状态码给出可行动提示——401「登录失效请重新登录」、404「接口不存在，服务器版本较旧，请按 deploy.sh 重新部署」、429「请求频繁/额度受限」、5xx「服务器出错」，AbortError「超时」，浏览器不支持流式「请升级浏览器」，其余才是「网络开小差」。HTTP 失败时读取响应体 `detail` 一并展示，不再把所有请求失败笼统归为网络问题。

**验证**：`tests/test_companion.py` 27 项全通过（新增：配置显式读取与回退、错误原因映射、无 Key 详细报错、成功返回 meta、流式 meta/delta/done 事件序列、流式 error 详细原因、Provider 层 SSE delta 解析；原有：多轮历史累积、会话隔离、条数上限、重置、限流、清洗、兜底）；JS/Python 语法检查通过；路由注册、未登录 401、静态资源与首页注入均通过。关键验证场景：①用户在设置页设 `glm-4-flash-250414`+Key → 对话 meta 显示该模型与「你的配置」且请求 model/URL 正确；②未配置 → 回退默认模型且提示未配置密钥；③Key 无效/模型不存在/限流/超时/网络故障 → 各自显示对应详细原因；④流式逐字显示、多轮上下文正确、新对话清空历史。说明：全量 `pytest tests/` 存在既有失败（评分引擎、依赖测试库用户配置的用户配置/Provider 用例等未改动模块），与基线一致，与本版本改动无关。无数据库迁移、无新增依赖。

**超时放宽（免费模型适配）**：此前对话 12 秒整体超时对免费/限速模型过苛（首字慢 + 逐字输出很容易累计触顶），现调整为——① 总时长硬上限从 12s 提升到 **180s**（环境变量 `COMPANION_CHAT_TIMEOUT` 可覆盖），非流式 `wait_for` 与流式兜底共用；② 流式改「空闲超时」判定：距离上一段增量超过 **60s**（默认取 `max(60, 总超时/2)`，环境变量 `COMPANION_CHAT_IDLE_TIMEOUT` 可覆盖）才判超时，慢模型只要在持续吐字就不会被误杀；③ 前端 `AbortController` 从 20s 提升到 200s，避免先于后端掐断；④ 超时文案区分「连续无新内容」与「总时长触顶」，并提示可到「AI 设置」换更快模型。底层 provider httpx 超时仍为 120s（每次读取间隔），持续输出不受影响。

### ⚙️ AI 宠物专属 LLM 设置（独立于主系统）

- **双页签对话框**：点击宠物后，对话框顶部新增「对话 / AI 设置」两个页签；「对话」保持原有流式聊天，切到「AI 设置」即可配置宠物专用模型，关闭再开仍记住上次页签内容与已保存配置。
- **独立配置存储** `app/api/companion.py`：宠物配置写入 `user_api_config` 表的 `service='companion_llm'`，与主系统 `service='llm'` 完全隔离——改宠物模型不会影响客户分析、开发信等主流程 AI。未配置时按「用户主 LLM 配置 → 环境变量」回退，行为向后兼容。
- **OpenAI 格式默认值**：表单字段为「服务商 / Base URL / API Key / 模型名」，默认按 OpenAI 格式预置（provider=`openai`、`https://api.openai.com/v1`、`gpt-4o-mini`），切换服务商时自动填充对应默认 URL 与模型，用户也可手填任意 OpenAI 兼容端点。
- **新增接口**：`GET/POST/DELETE /api/companion/llm/config`（读取脱敏配置 / 保存 / 清除回退）、`POST /api/companion/llm/test`（连通性测试）、`GET /api/companion/llm/providers`（服务商目录）、`POST /api/companion/llm/models`（拉取可用模型）。Key 沿用 Fernet 加密存储，接口只返回掩码；保存时 Key 留空表示不修改已存值。
- **对话链路接入**：`LLMManager.chat/chat_stream` 新增可选 `config` 参数，宠物对话在 `scope=companion` 时显式传入专属配置；状态栏显示「宠物专属 / 你的配置 / 系统默认」及实际模型。
- **前端**：`companion.js` 新增页签切换、设置加载/保存/测试/清除、Key 显示切换、服务商联动默认值；`companion.css` 新增页签与表单样式，亮/暗自适应。

**部署提醒**：线上若返回 `/api/companion/chat/stream` 404 `{"detail":"Not Found"}`，说明服务器仍是旧代码（新路由随本版本加入），需在服务器执行 `bash deploy.sh update`（内部 `git pull` + `docker compose build --pull` + `up -d --force-recreate`）重新部署后才会生效。

## v6.5 全行业通用化（2026-10-29）

### 🌐 从「机器人行业专用」改为「全行业通用」

将 V6.3 为机器人行业定制的 Lead Qualification 层改为**行业无关**：系统默认不绑定任何行业，通用识别「可能采购、分销、转售、集成我方产品/方案的 B2B 客户」（经销商 / 进口商 / 贸易商 / 批发商 / 终端采购方 / 承包商 / 集成商等）。机器人、水处理、包装机械等任何行业都通过**配置**注入，而非硬编码。全部改动向后兼容：数据库列、API 字段、7 维评分结构、A/B/C/D/EXCLUDE 分级均保持不变。

- **AI 提示词通用化** `glm_analyzer.py`：SYSTEM_PROMPT 与评分细则去掉全部特定行业与品牌绑定，改为通用 B2B 买家判定；明确「制造商是供应商不加分、经销商/进口商/贸易商为转售而采购属于高价值客户，不得因非终端用户降分」；`recommended_products` 仅在配置了具体产品关键词时才推荐。
- **配置驱动注入** `industry_config.json`（v4.0，`industry: general`）：新增 `product_keywords`（我方产品/方案关键词，并入 Product Fit 规则评分 + 注入 AI 提示词）；`direct_competitors` / `existing_partner_signals` / `product_mapping` 改为**可选、默认空**——为空时系统不臆断竞品/渠道/产品。评分配置改为通用采购方语言（distributor/importer/trading company/procurement/tender/ISO 等），公司类型改为 Distributor/Importer/Trading Company/Wholesaler/Dealer/EPC Contractor/System Integrator/End User…。`PUT /api/config` 保存后同步清除 `glm_analyzer` 配置缓存，即时生效。
- **关键词扩展通用化** `keyword_expander.py`：删除 `robotics`/`__robotics__`/`机器人` 哨兵与机器人矩阵回退；基础关键词为空时返回通用采购方角色词（distributor / importer / wholesaler / trading company / dealer / procurement company），LLM 失败回退基础关键词；AI 扩展提示词去掉行业限定。
- **移除机器人专属模块**：删除 `app/services/robotics_keywords.json`、`app/services/robotics_keyword_generator.py`；移除 `GET /api/discovery/robotics-keywords`、`POST /api/discovery/generate-queries` 两个端点（`/api/discovery/expand-keywords` 已覆盖该能力）。
- **评分引擎清理** `scoring_engine.py`：`_recommend_products` 改为「AI 优先 → 命中 `product_keywords` 直接返回 → `product_mapping` 桶名匹配」，默认空映射返回 `[]`；`_likely_use_cases` 改为通用 B2B 采购场景；`Product Fit` 规则评分自动并入 `product_keywords`；AI `geographic_fit` 参与总分（此前仅用国家权重）；除去机器人文案/注释。
- **国家权重中性化** `country_weights.json`：默认 `{"Other": 3}`（所有国家等权），可自行追加国家覆盖；`_load_country_weights` 回退同步。
- **关键词回退中性化** `keyword_analyzer.py`：回退正向词改为通用采购方词表。
- **前端**：AI 分析按钮/结果卡图标 `bi-robot` → `bi-stars`（仅图标，无业务文案）。
- **测试**：重写 `tests/test_scoring_engine.py` / `tests/test_keyword_analyzer.py` 为通用域，新增「配置 `product_keywords` 后行业专属词可命中」「默认配置不臆断竞品/渠道」「配置竞品/渠道后排除生效」用例。

**验证**：`pytest tests/` 全绿 **513 passed**；`import main` 启动冒烟通过；无数据库迁移、无新增依赖，直接替换文件即可生效。若想恢复某行业能力，只需在 `industry_config.json` 填 `product_keywords`（及可选竞品/渠道/产品映射），无需改代码。

### 📧 开发信 Phase1：AI 智能开发信助手（`开发信优化方案.md` V6.5）

- **统一入口**：客户详情页将 V4.6 与 Phase1 两套开发信生成合并为「AI 智能开发信助手」，单一流程：客户自动加载 → 开发信场景选择 → 产品选择/手动输入 → 邮件语言 → 附加要求（可选） → Generate。
- **生成≠提交审批**：生成后进入可编辑预览（Subject/Body），默认保存为 **Draft**；仅用户显式点击「Submit for Approval」才进入 **Pending** 审批，后端 `auto_submit` 默认 `false`，不影响现有审批、Himalaya、Worker 发送流程。
- **默认模板自动发布**：`ensure_seed_templates()` 幂等创建默认模板并自动发布为 **Active**；已存在或用户自定义的模板不覆盖、不重复创建。
- **产品与发件人变量**：新增 `product.name/keywords/description/key_features/applications/specifications` 及 `system.sender_company/name/title/email/signature/company_website`；缺失时留空，**不臆造规格/认证/联系方式**；残留 `{{...}}` 占位符由渲染器清空，不发给 LLM；Generation Guard 增加 `facts_used` 事实溯源检查。
- **场景模板**：按 `scenario/purpose` 匹配对应 active 模板，缺少时退回通用 active 模板，不阻断生成。
- **权限隔离**：普通用户仅能查看/选择模板并生成开发信；System Prompt / User 模板 / 变量 Schema / Model Config / 自由度 / 版本历史仅管理员可见，后端 API（`/api/prompts/*`、`/api/prompts/meta/variables`、`/api/prompts/preview`、版本列表）均执行 `require_admin`，前端 UI 相应隐藏。
- **增量复用**：保留 PromptTemplate/PromptVersion/GenerationRun/OutreachDraft/outreach_generation_service/prompt_service/prompt_renderer/generation_guard/审批状态机/Himalaya/Worker；未改动邮件发送核心逻辑；保留旧版 `email_composer.py` 兼容；**无数据库迁移、无新增依赖**。

## v6.4 UI 全面重设计（2026-10-29）

### 🎨 设计语言：钴蓝品牌 × 白侧边栏 × 深黑蓝暗色

按新 LOGO 与 Figma 参考稿（白侧边栏、大数字统计卡、彩色图标圆片、蓝色圆角滚动条）对全部页面做了一场零功能变更的 UI 重构，主题从旧 teal 绿全面换为钴蓝（Cobalt Blue）：

- **主题色系** `app/static/css/style.css` 完全重写：品牌蓝 `#2563EB / #1D4ED8`（保留 `--accent-*` 变量名与 `--teal-500/600/700` 别名，JS 与业务代码零改动）；亮色模式 = 白色侧边栏 + 浅灰蓝底 `#F3F5FA`，暗色模式 = 深黑蓝 `#0a0f1c` 系
- **品牌素材**：`LOGO.png` → `static/img/logo.png`、`带字LOGO.png` → `static/img/logo-text.png`；base.html 侧边栏 / login.html / filemanager.html 顶栏 / favicon 全部接入新 LOGO
- **字体体系**：新增 Outfit（数字/标题显示体）+ JetBrains Mono（等宽）；正文保留 Inter；关键数字统一 `tabular-nums` 防抖动
- **base.html**：侧边栏品牌区改为 LOGO 图标 + 「AI Customer Dev」；每个导航项加彩色图标圆片（`.nav-ico.ico-*`）；侧边栏底部重构为用户信息条 + 主题切换；页面切换 loader 重写为蓝色科技感 Orbit 动画（`.pt-overlay` + `pt-spin/pt-pulse`，支持 `prefers-reduced-motion` 自动降级），配合 `utils.js` 的 `navigate()` 过渡
- **统计卡体系（Figma 同款）**：`stats-card` 改为大数字布局（🇺 SG Flag chips / 5-digit tabular 数字 / 描述性趋势行 / 右上彩色圆片 `.stat-chip.chip-*`），悬停渐变上滑；index / map / outreach / inbox / sync 五个页面的统计行全部升级为统一结构（**不再虚构趋势百分比，趋势行改为中性描述文案**）
- **index.html / login.html 逐页重做**：首页操作栏、筛选栏、全局表格（表头表脚、行悬停、成绩徽章 A/B/C/D、来源/状态徽章、followup 跟进点）全部按新配色重排；登录页改为深黑蓝背景 + 蓝色辉光 + 玻璃拟态卡片 + LOGO
- **按钮体系**：新增 `.btn-swap` 文字滑动动效（buttons.txt 方案）、悬停上浮阴影；`.btn-accent` / `.btn-accent-outline` 重制；所有链接/焦点环/选中态统一为蓝
- **暗色模式兼容修补**：为 JS 动态生成的 Bootstrap 工具类补齐暗色覆盖（`bg-light`/`text-dark` 徽章、`alert-*`、`btn-close` 反色、`badge.bg-secondary` 等），暗色下不再出现白底黑字失真
- **独立体系同步换蓝**：`filemanager.css` teal → 钴蓝，顶栏接入 LOGO；`.page-card` / `.page-card-header` / `.skeleton-loading` 等模板中已使用但从未定义的类补入 style.css
- **完全向后兼容**：13 个 JS 文件依赖的全部类名/ID/变量名保留不动（`--accent-*`、grade-A/B/C/D、`badge-status.*`、`badge-source.*`、`followup-dot.*`、`.animated`、`.open`、`.d-none`、分页/搜索/筛选/导入弹窗等）；未运行页面的行为逻辑改动为 0

**验证**：`pytest tests/` 全绿 **489 passed**；实测启动后 `/`、`/login`、全部静态资源 200 OK，登录重定向正常；浏览器逐页人工验证通过（含亮/暗双主题）。无数据库迁移、无新增依赖，直接替换文件即可生效。

## v6.3 Robotics Lead Qualification（2026-09-23）

### 🤖 行业切换：Robotics / Automation / AMR / AGV / Mobile Robot / Robotic Arm / Embodied AI

将 B2B 客户开发系统扩展为机器人行业客户挖掘与 AI Lead Qualification 系统。第一阶段聚焦 **Singapore / Thailand**（Malaysia 次之）。全部改动向后兼容，未删除任何既有功能。

- **Robotics 关键词体系** `app/services/robotics_keywords.json` + `robotics_keyword_generator.py`：Country × Customer Type × Application 组合生成多个 Google Query（9 大客户类型：Robotics SI / Automation SI / AMR·AGV Integrator / Distributor / Startup·AI / Warehouse·Logistics / Manufacturing / Inspection·Outdoor / Research）。搜索任务关键词填 `robotics`（或 `__robotics__`）即自动使用矩阵；`POST /api/discovery/generate-queries` 可预览，`GET /api/discovery/robotics-keywords` 返回矩阵。
- **7 维 AI Lead Scoring（100 分）** `scoring_engine.py` V3.0：Product Fit 30 / Application Fit 20 / Customer Type 15 / Commercial Probability 15 / Technical Fit 10 / Geographic 5 / Credibility 5。优先采用 AI `score_breakdown`（按配置上限 clamp），AI 不可用时回退规则关键词匹配。
- **AI 输出必须含证据** `glm_analyzer.py` V6.0：返回 `score_breakdown / evidence / recommended_products / likely_use_cases / sales_angle / negative_flags / confidence / recommended_action`，严格遵守「只依据网页内容、不臆造、区分客户/竞品/现有渠道」。
- **排除逻辑**：直接竞争对手（KUKA/FANUC/ABB/Yaskawa/MiR/Geek+ 等）→ `negative_flag=DIRECT_COMPETITOR`，`lead_grade=EXCLUDE`；现有 AgileX 渠道（distributor/partner/reseller）→ `EXISTING_PARTNER`，`recommended_action=CHANNEL_PARTNER`，不进普通 Lead 池。
- **Lead Classification**：A(80-100)/B(65-79)/C(50-64)/D(30-49)/EXCLUDE(0-29)。
- **产品映射**：AMR/Warehouse→TRACER/SCOUT/Mobile Robot Chassis；Outdoor/Inspection→SCOUT/RANGER/BUNKER；Mobile Manipulation→NERO/PiPER；Embodied AI→NERO/PiPER/Teleoperation/Data Collection；Education/R&D→PiPER/NERO/LIMO；OEM/SI→Mobile Robot Chassis/OEM Platform。
- **数据库**：`customers` / `analysis_runs` / `score_snapshots` 新增 7 维分数、`lead_grade`、`customer_type`、`industry`、`recommended_products`、`likely_use_cases`、`evidence`、`sales_angle`、`negative_flags`、`confidence`、`recommended_action` 等列（Alembic `004_robotics_lead` + SQLite 自动迁移，纯 ADD COLUMN）。
- **默认配置**：`industry_config.json`（v3.0）、`country_weights.json`（Singapore/Thailand=5, Malaysia=4, Vietnam/Indonesia/Philippines=3, Other=1）更新为机器人行业；`similar_company_finder` 行业映射首项改为机器人/自动化。

**验证**：`pytest tests/` 全绿 **488 passed**（重写 `test_scoring_engine.py` / `test_keyword_analyzer.py` 为机器人域，新增 7 维、排除逻辑、渠道伙伴用例）。

---

## v6.2 Phase2（2026-09-08）

### 💬 回复同步与 AI 分类（方案 Phase2 · 回复中心闭环）

按《AI 客户开发与邮件外联系统总体开发方案》Phase2「回复同步与 AI 分类」执行，交付链路：**新回复 → 去重 → 匹配客户 → AI 分类 → 创建待办/黑名单**。收发同箱：IMAP 复用 Phase1 发件账户凭据，实现“发出去 → 看得见回复 → 自动懂你聊什么 → 该办的事生成待办”。

- **收件同步（增量）** `app/services/inbox_sync_service.py`：imaplib 增量拉取 INBOX，游标 `mail_sender_accounts.last_inbox_uid_validity/last_inbox_uid/last_inbox_sync_at`；UIDVALIDITY 变化自动放弃游标全量重吸；单次同步上限 200 封；正文/原始 MIME/附件统一外置对象存储；去重键 `(provider, mail_account_id, provider_message_id)` 唯一约束（Message-ID 缺失回退 `uid-{uid}`）；单账户 fail-open（失败写 `last_error`，其它账户照常同步）
- **客户匹配**：复用 `email_domain_matcher` 域名策略 —— 从发件人地址经官网可注册域名 / 手工邮箱域名两级定位客户；匹配成功才创建待办 / 联动客户状态，未匹配仍保留邮件记录并分类（可用于退信/退订黑名单）
- **AI 回复意图分类** `app/services/reply_classifier.py`：规则预判退信（送达失败头/`multipart/report`）/退订/OOO → LLM 结构化 JSON 分类（统一走 `get_llm_manager` + `extract_json`，输出白名单 `_sanitize` 归一；非法输出自动回退规则兜底，绝不阻断）→ 意图：rfq/interest/question/not_interested/unsubscribe/out_of_office/bounce/complaint/other
- **退信/退订自动黑名单**：检测到 bounce → 黑名单 `x-failed-recipients`/发件人；unsubscribe → 黑名单发件人（reason=bounce/unsubscribe）；即使未匹配客户也生效
- **客户状态机** `app/services/customer_status.py`：`transition_customer_status()` 人工 = 任意跳转，auto(发送/回复/退信/退订) = 严格“只升不降”；「无效线索」为终态（auto 永不进入，`revive_customer()` 强制回待联系）；同状态重入也写审计，全程留痕 `customer_status_history`
- **动作待办**：rfq/interest/question/complaint 意图 → 匹配客户生成 `customer_todos`（todo_type = quote_request/follow_up/respond/complaint/other；priority 1=高/2=中/3=低）；回复中心可 done / reopen / dismiss
- **任务重跑与事件流水** `task_service.py`：`rerun_task`（仅 failed/cancelled 可人工重跑，重置 attempts/error/available_at 并记 `rerun` 事件）、`record_task_event`/`list_task_events`、发送成功/失败/取消统一记 `automation_task_events`；`_finalize_sent` 状态机重构走 `transition_customer_status(trigger=mail_send)`
- **回复中心 UI**：侧边栏「回复中心」(`GET /inbox`)——统计行（全部/未处理/询价/进行中待办/退信退订/已匹配客户）+ 双 Tab（回复邮件 / 动作待办）+ 详情弹窗（正文按需加载 + 附件下载）+ 手动同步按钮；`app/api/inbox.py` REST（列表/详情/附件/处理/忽略/待办流转/同步）+ `outreach.py` 补任务重跑与事件接口
- **周期同步**：`mail_background.periodic_inbox_sync()`（`INBOX_SYNC_INTERVAL` 默认 1800s）+ `run_inbox_sync_once()`；`main.py` lifespan 启停；可在回复中心手动触发
- **模型/迁移**：新增 5 张表（mail_messages/mail_attachments/customer_todos/customer_status_history/automation_task_events），Alembic `003_phase2_inbox`（+ mail_sender_accounts 3 游标列），`EXPECTED_TABLES` 34 张

**验证**：`pytest tests/` 全绿 **471 passed**（新增 `tests/test_phase2_inbox.py` 24 项：状态机只升不降/终态/审计留痕、分类规则预判与 LLM 兜底与白名单归一、收件同步全链路去重/匹配/外置/待办/状态联动、退信退订黑名单、附件外置、无 IMAP 跳过与连接失败 fail-open、任务重跑与事件、回复中心 API E2E）。已有库升级：`alembic upgrade head`（开发库 `DB_AUTO_CREATE=1` 自动建表）。真实同步需：发件账户已配置 IMAP 并保存凭据（设置页「测试连接」）。

---

## v6.1 Phase1（2026-09-07）

### 📧 邮件外联基础（方案 Phase1 · 10 项全落地）

按《AI 客户开发与邮件外联系统总体开发方案》Phase1「单邮箱/单产品/单国家半自动闭环」执行，交付链路：**生成草稿 → 人工确认 → Himalaya 发信 → 保存发送记录**，且生成全程可溯源（哪个 Prompt/版本/客户事实/模型/为何需人工审核）。

- **Himalaya Adapter（#1）** `app/services/himalaya_service.py`：封装 himalaya v2 CLI —— 按 `mail_sender_accounts` 生成 `config.toml`（`[accounts.main]`，SMTP 必需/IMAP 预留，文件权限 0600 落 DATA_DIR）；发送走 Python `email` 构造 RFC5322 MIME（我方生成 RFC Message-ID/线程头）经子进程 `himalaya -c <cfg> message send`（stdin=MIME），成功后回填 provider message id；连接测试用 stdlib smtplib/imaplib（无需 himalaya 也可即时验证凭据）；himalaya 未安装时抛 `HimalayaUnavailableError`（明确降级提示，不影响草稿/审批/任务链路）
- **发件账户（用户配置 + 加密）** `mail_sender_accounts` 表 + `app/services/mail_sender_service.py` + API `/api/mail-sender-accounts`：设置页填 SMTP 主机/端口/加密(starttls/tls/none)/登录名/密码（Fernet 加密）+ 可选 IMAP + 每日发送上限，支持「测试连接」（不发送真信）与增删改
- **Prompt 模板/版本/变量白名单（#2）** `prompt_templates` / `prompt_versions` 表 + `app/services/prompt_service.py`：CRUD、draft/active/archived 状态、发布生成不可变版本快照、历史回滚（回滚=复制为草稿→发布新版本，历史只读）、基于版本复制草稿；模板引用变量必须声明于 `variables_schema`（白名单，含 `customer.*` 事实与 `system.*` 保留变量，未声明变量拒绝渲染/保存，防 Prompt 注入）
- **生成记录与版本溯源（#3）** `generation_runs` 表：每次生成保存客户事实快照、渲染提示词哈希、模型/Provider、原始输出、结构化输出、guard 检查、风险标记 —— 回答「用了哪个 Prompt/版本/哪些事实/哪个模型」
- **L0/L1/L2 AI 自由度配置（#4，生产默认 L1）**：模板级 `freedom_level`（L0 严格模板/L1 受控改写/L2 个性化创作），按等级注入不同输出边界；内置种子模板「通用首封开发信（默认 L1）」（启动幂等创建）
- **发信草稿与审批状态（#5）** `outreach_drafts` 表 + 状态机 draft→pending→approved→sending→sent / rejected（可修改重提）/ failed / cancelled；生成、编辑、提交、审批（绑定发件账户）、拒绝、取消全链路
- **发送幂等键（#6）**：任务级 `idempotency_key = send:draft:{id}` + 日志级 `draft+收件人+主题哈希` 双保险：成功任务永不重发；进行中/待重试去重；最终失败/取消允许人工重试
- **发送日志与 provider message ID（#7）** `outreach_send_logs` 表：provider/internet Message-ID、状态 queued/sending/sent/failed、错误码与信息；发送成功同步回写客户状态「已发邮件」+ `last_email_sent_at` + V5.2 `CustomerEmailActivity` 发信记录（详情页发信记录 tab 可见）
- **每日发送上限（#8）**：账户级 `daily_limit`（默认 30），发送前按 UTC 自然日计数，超限 429
- **全局退订名单（#9）** `unsubscribe_blacklist` 表：邮箱/域名级禁止联系（reason=unsubscribe/bounce/complaint/manual），审批与发送两个时点都强制校验；API + 审核页维护
- **Worker 与任务表（#10）** `automation_tasks` + `app/workers/`（`runner.py` 常驻独立进程 `python -m app.workers.runner`、`task_handlers.py` send_email handler、原子抢占/指数退避/可重试 vs 不可重试错误分类）；Web 进程可启用应用内轻量 Worker（`INAPP_WORKER=1` 默认）作无独立 worker 兜底，与独立 worker 共存安全（抢占原子）
- **API**：`/api/prompts*`、`/api/outreach/*`（drafts/approve/reject/send/logs/blacklist/tasks）、`/api/customers/{id}/outreach/generate`、`/api/mail-sender-accounts*`
- **前端**：新页面「邮件审核」(outreach.html+js：待审批卡片/全部草稿/发送记录/任务中心/黑名单/说明)、「Prompt 管理」(prompts.html+js：模板列表/编辑器/变量帮助/版本历史)；客户详情页新增「外联审批草稿」区（选模板生成并送审）；侧边栏新增「邮件外联」分组；设置页新增「发件账户（Himalaya）」卡
- **模型/迁移**：新增 7 张表（prompt_templates/prompt_versions/generation_runs/mail_sender_accounts/outreach_drafts/outreach_send_logs/unsubscribe_blacklist/automation_tasks），Alembic `002_phase1_outreach` 迁移（生产 `alembic upgrade head`）；`EXPECTED_TABLES` 29 张
- **部署**：Dockerfile 安装 himalaya v2.1.0（`HIMALAYA_VERSION`/`HIMALAYA_ARCH` 可配）；docker-compose 新增 `worker` 服务（app 环境 `INAPP_WORKER=0`）；`.env.example` 补 `INAPP_WORKER`/`WORKER_POLL_SECONDS`/`HIMALAYA_BIN` 说明

**验证**：`pytest tests/` 全绿（新增 `tests/test_phase1_outreach.py` 32 项（服务层：渲染白名单/模板版本发布回滚/guard/Himalaya 配置与 MIME/草稿状态机/黑名单/幂等/任务抢占与重试）+ `tests/test_phase1_api_e2e.py` 2 项（API E2E：生成→审批→发送→日志/客户联动→幂等重放））。已有库升级：`alembic upgrade head`（或开发库 `DB_AUTO_CREATE=1` 自动建表）。真实发送需：设置页配置发件账户（测试连接）→ 服务器安装 himalaya（本机 `brew install himalaya` / Docker 已内置）→ Prompt 管理页发布 active 模板。

---

## v6.0 Phase0（2026-09-07）

### 🛡️ 生产基础加固（方案 Phase0）

按《AI 客户开发与邮件外联系统总体开发方案》Phase0「让现有系统适合成为长期数据中心」执行：

- **PostgreSQL 生产库就绪**：启用 `psycopg2-binary`；`app/core/database.py` 支持连接池（`DB_POOL_SIZE`/`DB_MAX_OVERFLOW`/`DB_POOL_RECYCLE`/`DB_POOL_TIMEOUT`，`pool_pre_ping`）；`DATABASE_URL` 指向 postgresql 即切换，SQLite 保留为开发/单机默认
- **健康检查**：`app/core/database.py:check_database()` 执行 `SELECT 1`；新增公开端点 `GET /healthz`（进程 + 数据库状态）；docker-compose app healthcheck 与 deploy.sh 就绪探测改用 `/healthz`
- **版本化迁移（Alembic）**：`alembic/env.py` 导入全量模型；重建 `alembic/versions/001_initial_schema.py` 为与当前全部模型一致的完整基线（含 V5.1-V5.3 新表 + storage_objects），`alembic upgrade head` 在全新库上即得与 `create_all` 一致 schema，`alembic check` 零漂移；`DB_AUTO_CREATE=0` 时启动不再自动建表/改表，schema 全权交由 Alembic
- **每日备份与恢复**：新增 `scripts/backup.sh`（PostgreSQL `pg_dump` 逻辑备份 / SQLite 安全复制；每日 30 天 / 每周 12 周 / 每月 12 个月保留策略；可选 gpg AES256 加密）+ `scripts/restore.sh`（恢复前自动备份当前库）；deploy.sh 新增 `db-backup`/`db-restore`/`db-migrate`/`db-status` 子命令
- **慢查询检查**：`SLOW_QUERY_MS` 阈值（默认 0 关闭），超过时记录到 `logs/slow_query.log`（5MB 轮转）
- **列表接口大字段隔离**：`/discovery/discovered-customers`、`/customers/map` 改用 `with_entities` 仅加载所需列，email_count 改由 `customer_emails` 聚合（不再逐行解析大字段 JSON）
- **对象存储抽象（数据分层 L3）**：新增 `app/models/storage.py` `storage_objects` 索引表（object_key/content_hash/content_type/size_bytes/storage_provider/retention_until）+ `app/services/object_storage.py`（本地文件 Provider `DATA_DIR/objects`，内容寻址去重；`put/get/get_meta/delete/exists/cleanup_expired/disk_usage`），Provider 可扩展 S3

**验证**：`pytest tests/` 相关用例通过（新增 `tests/test_object_storage.py` 6 项；`EXPECTED_TABLES` 补入 `storage_objects`）。首次在已有库启用迁移：`alembic stamp head`；全新库：`alembic upgrade head`。

---

## v5.3（2026-08-14）

### 🎯 阶段3：Customer 主表大字段彻底瘦身

在阶段2（快照表承接）基础上完成最后阶段的瘦身，Customer 主表不再承载大文本：

- **停写大字段**：分析写入点（搜索管道 + `analyze_single` / `re-scrape` / `re-analyze`）不再更新 `website_text` / `ai_raw_json`（由 `website_snapshots` / `analysis_runs` 承接）；小字段（positive/negative 关键词、评分、ai_summary 等）保留主表
- **读取切快照表**（回退兼容）：详情接口 `website_text` 优先取最新官网快照、`ai_raw` 优先取最新成功 `analysis_run.raw_json`，无快照时回退主表旧字段（老数据不受影响）；`re-analyze` 分析输入取自最新快照；开发信产品关键词/需求清单同样优先读快照
- **sync 导出 v2.9**：standard 模式客户记录**不再导出** website_text/ai_raw_json（大字段瘦身）；新增导出 3 张快照表（standard 限量且不含快照原文/原始 JSON，full 完整）；导入按「源 customer_id → 目标 customer_id」映射 + 批量查重幂等导入快照
- **组合索引**：`customers(country, priority, status)` 筛选组合、`customers(total_score DESC, id)` 排序、`customers(created_at, id)`（启动自动创建）
- **周期缓存清理**：新增 `cache_cleanup_background.py` 后台任务（默认每 24h 清理过期缓存，`CACHE_CLEANUP_INTERVAL` 可调），数据库文件随运行自动瘦身

**验证**：`pytest tests/` **406 个测试全部通过**（新增 6 个：快照导出/导入/id 映射、幂等、standard 排除大字段、详情快照读取与回退）。

---

### 📊 阶段2：智能分析历史拆表（官网快照 / AI 运行 / 评分快照）

按架构重构文档的六步迁移策略完成**渐进式**拆分（建表 → 写入走 Service → 回填 → 历史查询；Customer 旧字段双写保留，删列延后）：

- **数据库**：新增 3 张快照表（`app/models/intelligence.py`）：
  - `website_snapshots` — 每次官网抓取一条（内容哈希自动去重，历史可追溯）
  - `analysis_runs` — 每次 AI 调用一条（**失败也记录，不再覆盖历史成功**；含 provider/model/status/buyer_intent_score/needs_identified/raw_json 等）
  - `score_snapshots` — 每次评分一条（关联 analysis_run_id，规则变更后可追溯）
- **统一写入 Service** `app/services/intelligence_service.py`：`save_website_snapshot()`（同内容去重）/ `save_analysis_run()` / `save_score_snapshot()` / `list_analysis_runs()` / `get_analysis_summary()` / `list_score_snapshots()`
- **写入点改造**（全部走 Service，Customer 旧字段双写保持兼容）：
  - `search_task_service.py` 搜索管道（抓取→快照、AI→运行记录、评分→快照）
  - `customers.py` `analyze_single` / `re-scrape` / `re-analyze`
- **幂等回填脚本** `python -m app.core.backfill_intelligence`（支持 `--dry-run` / `--limit`，可重复运行，已有记录自动跳过）——把历史 `website_text` / `ai_raw_json` / 评分沉淀到新表
- **详情接口**：返回 `intelligence` 摘要（分析次数/成功失败数/最近分析时间/快照与评分计数）；新增 `GET /api/customers/{id}/intelligence-history`（AI 运行 + 评分快照倒序历史）
- **前端**：详情页 AI 分析卡片新增「N 次分析」徽标 + 「分析历史」可折叠面板（每次运行的时间/状态/公司类型/摘要/买家意向）
- **Customer 主表不变**（旧字段继续双写），列表/导出/评分等既有逻辑零回归

**验证**：`pytest tests/` **400 个测试全部通过**（新增 7 个：快照去重、失败记录、评分快照、摘要、回填幂等、历史 API）。

---

### 📦 数据同步瘦身（解决 30MB JSON 导入超时 550）

**问题**：大数据量项目导出 JSON 可达 30MB+（`website_cache.content` 官网原文 + 全量缓存），导入时缓存表**上万条逐条查询查重**，导致服务超时（550/524）。

**导出瘦身**（`app/api/sync.py`，默认 `standard` 模式）：
- `website_cache` **不再导出官网原文 content**（可重建数据，体积最大头），保留元数据（website/content_hash/last_crawled）
- 三类缓存（search/website/analysis）各**限量导出最近 N 条**（默认 2000，`SYNC_CACHE_EXPORT_LIMIT` 可调）
- `?mode=full` 可完整导出（含 content + 全量缓存），导出版本 → `2.8`
- 客户数据（核心）**全字段保留**，不受影响

**导入提速**（批量查重替代逐条查询）：
- search_tasks / search_cache / website_cache / analysis_cache 改为**一次 SELECT 全部现有 key → set 过滤 → 批量插入**，消除了上万次逐条 `db.query().first()`
- 同步页前端：导出卡片新增「完整导出」开关与瘦身说明；导入确认框显示文件体积与耗时提示

**Nginx**：`/api/sync/` 单独放宽读写超时（`proxy_read_timeout 900s`），避免大文件导入被网关超时中断。

**测试**：`tests/test_models_metadata.py` 新增 4 个用例（standard 不含 content/限量、full 含 content、limit 生效、导入批量去重与补回），全量 **393 个测试通过**。

### 🧹 Customer 与 database.py 架构瘦身（模块化单体）

参照架构重构分析文档，完成「零行为变化」的瘦身：**Customer 列表不再加载大字段 + 模型按业务域拆分**。

**列表接口性能优化**（`app/api/customers.py`）：
- `list_customers` 由全字段 `db.query(Customer)` 改为**显式字段查询**（`with_entities` 21 列），不再加载 `website_text` / `ai_raw_json` / 关键词 JSON 等大文本字段
- `email_count` 由「逐行解析 emails JSON」改为 **customer_emails 表一次聚合查询**（整页 IN + GROUP BY）
- 国家筛选列表加 **5 分钟 TTL 缓存**（替代每次请求全表 `distinct country`）

**database.py 按业务域拆分**（表结构与行为零变化，`app/database.py` 保留为兼容 re-export 层，现有 30+ 处 `from app.database import ...` 无需改动）：
```
app/core/database.py        # Engine / SessionLocal / Base / get_db（纯基础设施）
app/core/db_migrations.py   # init_db + 索引 DDL + 自动迁移函数（从 database.py 移入）
app/models/
  crm.py                    # Customer、CustomerEmail（含 relationship）
  discovery.py              # SearchTask、SearchCache
  enrichment.py             # WebsiteCache / AnalysisCache / HunterCache / TombaCache / ProspeoCache / EmailQuotaLog
  social.py                 # CustomerSocialProfile
  outreach.py               # MailAccount、CustomerEmailActivity
  identity.py               # User、UserApiConfig、LinkedInOAuthToken
  cache.py                  # GeocodeCache
  __init__.py               # 显式导入全部模型（保证 Base.metadata 17 张表完整注册）+ init_db
```

**新增测试** `tests/test_models_metadata.py`（10 个用例）：
- `Base.metadata` 必须恰好包含全部 17 张表（防拆分后漏注册）
- 新旧导入路径（`app.models` / `app.database`）完整性
- 列表瘦身行为回归：email_count 表聚合、国家缓存、筛选/排序/搜索/分页

**验证**：`pytest tests/` **389 个测试全部通过**；`python main.py` 启动冒烟 HTTP 200，旧库自动迁移正常。

---

## v5.2（2026-08-14）

### 📧 自有邮箱发信检测（Gmail）

按方案文档第三期实现：用户授权自己的 Gmail 后，系统只读扫描「已发送」邮件，按收件人域名自动匹配客户，详情页展示发信记录（主题/时间/收件人/发件邮箱）。

**跟进状态自动联动**：检测到发往客户的邮件后，系统自动将客户跟进状态更新为「已发邮件」，并新增 `customers.last_email_sent_at`「最近发信时间」字段，同步邮件实际发送时间（取最近一封）；客户已是「已回复/成单」等更高级状态时**不降级**，仅更新发信时间。详情页跟进卡片展示发信时间，sync 导出/导入已兼容。

> **API 调用方式核对（Gmail API 官方参考文档）**：
> - `messages.get` 的 `metadataHeaders` 为**重复参数**（修正：逗号分隔字符串 → list，httpx 渲染为 `metadataHeaders=Subject&metadataHeaders=To&...`）
> - `messages.list` 响应**不含 historyId**（修正：轮询模式基于 `last_synced_at` 用 `q=in:sent after:YYYY/MM/DD` 增量，避免全量扫描；首次同步后若配置 Pub/Sub topic 则调 `watch` 建立 history 游标）
> - 其余端点路径/参数（`/gmail/v1/users/me/{profile,watch,stop,history,messages}`、`labelId=SENT`、`format=metadata`、`internalDate` 毫秒时间戳）与官方文档一致 ✓

- **数据库**：新增 `mail_accounts` 表（user_id 关联、token 加密存储、refresh token、sync_cursor=historyId、watch_expiration_at、状态机 active/reauth_required/error）；新增 `customer_email_activities` 表（provider_message_id + matched_domain 唯一约束防重复）
- **域名匹配器** `email_domain_matcher.py`：registrable domain 提取（公共后缀表 co.uk/com.cn 等）、严格主域匹配（默认不开启子域）、**禁止反向包含**（evilaquatech.com 不匹配 aquatech.com）、customer_emails 表手动邮箱域名匹配（match_type=manual_email）
- **Gmail 服务** `gmail_service.py`：OAuth 2.0（offline 授权拿 refresh token，最小权限 `gmail.readonly`）、token 刷新与加密存取、watch（Pub/Sub 可选）、history.list 增量 / messages.list 初始同步、messages.get(metadata) 解析（Subject/To/Cc/Date/Message-ID）
- **同步编排** `mail_sync_service.py`：预加载客户域名 → 增量拉取 SENT 邮件 → 域名匹配 → 写入活动表（幂等）；`renew_watches()` 批量续期
- **后台任务** `mail_background.py`：lifespan 启动 asyncio 循环（默认每 6 小时）——watch 到期前 24h 续期 + 超 12h 未同步的补偿同步（无 Pub/Sub 环境自动退化为轮询模式）
- **新 API**：
  - `mail_accounts.py`：`GET /api/mail-accounts`、`GET /api/mail-accounts/gmail/oauth/start|callback`（state 防 CSRF）、`POST /api/mail-accounts/{id}/sync|renew|disconnect`、`GET /api/mail-accounts/{id}/status`
  - `mail_activities.py`：`GET /api/customers/{id}/email-activities`（分页 + 忽略过滤）、`POST .../email-activities/sync`、`POST /api/email-activities/{id}/ignore`、`DELETE /api/email-activities/{id}`
  - `mail_webhooks.py`：`POST /api/webhooks/gmail/pubsub`（可配 `GMAIL_PUBSUB_TOKEN` Bearer 校验，异步同步）
- **安全**：`main.py` API 认证中间件豁免 `/api/webhooks/`（第三方推送无浏览器 Session）；`security.py` 新增 webhook（300/60s）与 mail-accounts（30/60s）限流组
- **前端**：设置页新增「自有邮箱发信检测（Gmail）」卡片（Client ID/Secret 保存、连接 Gmail、账户列表+同步/续期/断开、状态徽章）；客户详情页新增「发信记录」tab（列表 + 立即同步 + 忽略误匹配 + 删除）
- **配置**：`.env.example` 新增 `GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET` / `GMAIL_PUBSUB_TOPIC` / `GMAIL_PUBSUB_TOKEN` / `MAIL_MAINTENANCE_INTERVAL`

**验证**：`pytest tests/` **378 个测试全部通过**（新增 18 个：域名匹配、同步编排 mock、幂等、webhook 白名单与令牌校验、账户/活动 API）。

---

## v5.1（2026-08-13）

### 📬 客户邮箱结构化维护（CustomerEmail 接线）

此前 V5.0 已建 `customer_emails` 表但从未被业务代码使用，所有邮箱仍写入 `customers.emails` JSON。本版本将其接线为邮箱**唯一事实源**，JSON 降级为兼容视图（双写）：

- **统一服务** `app/services/customer_email_service.py`：`normalize_email()`（RFC 基础校验 + 转小写 + TLD≥2）、`upsert_customer_email()`（customer_id+email 幂等去重）、`bulk_upsert_customer_emails()`、`update_customer_email()` / `delete_customer_email()` / `merge_legacy_emails()`；**唯一主邮箱互斥**；写表后自动重建 `customers.emails` JSON 视图
- **数据库**：`customer_emails` 补列 `local_part` / `domain`(索引) / `source_detail` / `notes` / `created_by_user_id` / `updated_at`（自动迁移）+ 索引
- **新 API** `app/api/customer_emails.py`：`GET/POST /api/customers/{id}/emails`、`PUT/DELETE /api/customer-emails/{email_id}`、`POST /api/customers/{id}/emails/merge-legacy`；手动新增来源固定 `manual`（防伪造），重复邮箱幂等处理，非法格式 400
- **既有写入点全部改走 service**：`search_task_service.py`（搜索管道）、`customers.py` 的 `analyze_single` / `re-scrape` / `add-emails`（新增可选 `source` 参数：hunter/tomba/prospeo/website/manual）；`re-scrape` 从「覆盖邮箱」改为「增量合并」
- **详情页**：邮箱卡片改造为「邮箱列表 + 手动新增表单」，展示来源徽章 / 验证状态 / 置信度 / 主邮箱星标（点击设为主）/ 编辑 / 删除；旧 JSON 数据提示一键合并；`openMailClient()` 优先主邮箱；Hunter/瀑布保存按来源分组入库
- **评分联动**：分析/重新抓取后评分使用合并后的全量邮箱（联系方式得分更准确）
- **sync**：导出 version → `2.7` 含 `customer_emails` 结构化数据；导入对**已存在客户也合并邮箱**（修复原"跳过"导致邮箱变更无法同步）；新客户创建时一并导入
- **顺手修复**：`/api/customers/{customer_id}` 增加 `:int` 转换器，避免 `/customers/export-excel` 被误匹配返回 422

### 🔗 LinkedIn 公司主页候选发现

- **数据库**：新增 `customer_social_profiles` 表（platform / profile_type / profile_url / vanity_name / external_id / display_name / website_url / logo_url / location_json / staff_count_range / source / confidence / is_verified / last_fetched_at / raw_json 等），唯一约束 `customer_id+platform+profile_type+profile_url`，同一客户最多一个 `is_verified=1`
- **新服务** `app/services/linkedin_service.py`：`normalize_company_url()`（标准化公司页 URL，过滤 `/in/` 个人页 / 职位页 / Learning / Feed）、`extract_vanity_name()`、`score_company_page_candidate()`（域名根 50 + 公司名 30 + 国家/城市 10 + 发现关键词 10，仅排序）、`discover_company_pages()` **复用统一搜索引擎**（`site:linkedin.com/company` 三模板，运行时切换 SearXNG/Tavily/SerpAPI，不重复实现搜索）、`upsert_social_profile()` 幂等 + 唯一已确认约束
- **新 API** `app/api/linkedin.py`：候选列表 / 触发发现（返回候选不自动确认）/ 手动新增（来源固定 manual）/ 确认·编辑 / 删除
- **详情页**：新增「LinkedIn 公司主页」卡片——已确认/候选列表、查找候选、确认、手动粘贴 URL、删除
- **Excel 导出**：H 列「领英」回填已确认主页

### 🔐 LinkedIn OAuth 2.0 + Organizations Lookup API

参考微软官方文档 *Organizations and Brands Overview / Organization Lookup API*，按方案文档第三期接入：

- **凭据管理**：`user_api_config` 新增 `linkedin` 服务（api_key=Client ID，api_secret=Primary Client Secret，Fernet 加密），环境变量回退 `LINKEDIN_CLIENT_ID` / `LINKEDIN_CLIENT_SECRET`；**设置页新增「LinkedIn 授权」卡片**（保存/脱敏回显/授权状态徽章/开始授权/断开授权/删除配置）
- **数据库**：新增 `linkedin_oauth_tokens` 表（user_id 唯一，access token 加密存储 + 过期时间）
- **新服务** `app/services/linkedin_oauth_service.py`：3-legged OAuth（授权 URL 构造、code 兑换 token、token 加密存取与过期判断）；**Organizations Lookup API 客户端** `GET /rest/organizations?q=vanityName&vanityName=...`（`LinkedIn-Version` + `X-Restli-Protocol-Version` 头，401/403 → 提示重新授权，404 → 未找到）
- **新 API**：`GET /api/linkedin/oauth/status|start`（state 防 CSRF + next 防开放重定向）、`GET /api/linkedin/oauth/callback`（校验 state → 兑换 → 回跳）、`POST /api/linkedin/oauth/disconnect`、`POST /api/social-profiles/{id}/resolve`（官方 API 刷新候选：名称/URN/员工规模/地点/Logo/官网）
- **详情页**：已授权后候选行显示「官方 API 刷新」按钮

**验证**：`pytest tests/` **360 个测试全部通过**（新增 20 个邮箱维护 + 15 个 LinkedIn 发现 + 18 个 OAuth/Lookup）。

---

## v4.6（2026-08-06）

### 🎯 买家/供应商评分分级 + 多语种 AI 开发信生成

**背景**：移植参考项目 `b2b-buyer-discovery`（矿业设备买家发现）的核心能力——买家/供应商评分分级 prompt 设计与双语开发信自动生成，与主项目融合并做了前端展示优化。

### 1️⃣ 评分分级移植（AI 识别买家意向）

参考项目的核心逻辑：**供应商/制造商/电商页 = 低意向（0）**；**矿场/EPC/政府招标 = 高意向（8-10）**；**经销商/分销商/代理商/贸易商 = 高价值采购方（7-9），不得因非终端用户而降分**。移植后：

- **`glm_analyzer.py`（V5.1）**：SYSTEM_PROMPT 强调区分「买家 vs 供应商」；分析输出新增 `buyer_intent_score`（0-10 分级评分）、`is_price_inquiry`（是否价格询盘）、`needs_identified`（客户需求清单）、`product_match`（产品匹配）
- **新增 helper**：`get_buyer_intent_score(ai_result)`（clamp 0-10）、`get_price_inquiry(ai_result)`
- **数据库**：`customers` 新增 `buyer_intent_score`(INTEGER)、`is_price_inquiry`(INTEGER DEFAULT 0)、`email_draft`(TEXT) 三列（自动迁移）

### 2️⃣ 评分引擎扩展

- **`industry_config.json`**：公司类型权重调整——Distributor 10→18（高价值采购方）、Manufacturer 12→8（供应商降权）；新增 Dealer 17 / Importer 17 / Trader 16 / End User 16 / Mining Company 16；新增 `price_inquiry` 加成块（max 5 分）
- **`scoring_engine.py`**：新增 `_score_price_inquiry()`；`calculate_scores()` 新增参数 `is_price_inquiry` / `buyer_intent_score`；价格询盘 +5 分并入总分（上限 100）；返回新增 `price_inquiry_score` / `price_inquiry_detail` / `buyer_intent_score`

### 3️⃣ 多语种 AI 开发信生成（产品关键词驱动）

- **新增 `app/services/email_composer.py`**：
  - `detect_email_language(country)` — 基于 `country_language_map`（130+ 国家）自动检测开发信语言
  - `generate_email_draft()` — 产品关键词为核心驱动，结合公司类型/官网摘要/开发切入点/识别需求个性化撰写；经销商侧重「供货稳定+OEM/ODM」，终端/EPC 侧重「方案+交期+售后」
  - `load_email_draft()` — 安全解析已保存的草稿 JSON
- **新增 API**：`POST /api/customers/{customer_id}/email-draft`（可传 `product_keywords`、`language`，不传则自动提取/自动检测），结果存 `customers.email_draft`
- **前端**：客户详情页新增「AI 开发信生成」卡片（语言选择含"自动检测"、产品关键词输入、主题/正文回显、复制、打开邮件客户端）；客户列表页新增买家意向徽章（如 `8/10` 高购买意向）与「🔥 询价」标记

### 4️⃣ 多设备同步兼容

- `sync.py` 导出/导入新增 `buyer_intent_score` / `is_price_inquiry` / `email_draft` 字段

**验证**：`pytest tests/` 213 个测试全部通过（含新增 8 个评分分级测试）。

---

## v4.5（2026-08-03）

### 🛡 生产环境加固：Nginx 反代 + 后台仅监听回环地址

**问题**：此前 docker-compose 将 FastAPI 暴露为 `0.0.0.0:8000`，公网可绕过任何防护直接访问后台；生产也未内置反向代理与 HTTPS。

**方案**：`Internet → Nginx(80/443, 0.0.0.0) → FastAPI(127.0.0.1:8000)`，后台只绑定回环地址，公网无法直连：

| 组件 | 绑定 | 说明 |
|:-----|:-----|:-----|
| **Nginx**（新增容器 `b2b-nginx`） | `0.0.0.0:80/443` | 唯一对外入口，反代到 `app:8000` |
| **FastAPI** `b2b-app` | `127.0.0.1:8000` | 仅本机/docker 内网可达，公网不可直连 |
| SearXNG | `127.0.0.1:8888` | 维持内网（不变） |

**新增文件：**
- `nginx/default.conf` — Nginx 反代配置：HTTP(80) + HTTPS(443)、SSE 事件流反代（`/api/discovery/task-stream` 禁缓冲）、上传大小 50M、安全响应头
- `nginx/entrypoint.sh` — 无证书时自动生成自签名证书（缺失 `fullchain.pem`/`privkey.pem` 才触发）
- `certs/README.md` — SSL 证书放置说明（certbot 命令）；`certs/*.pem|key` 已加入 `.gitignore`

**修改文件：**
- `docker-compose.yml` — 新增 `nginx` 服务（80/443、healthcheck、depends_on app）；`app` 端口由 `0.0.0.0:8000:8000` 改为 `127.0.0.1:8000:8000`
- `Dockerfile` — 说明容器内 0.0.0.0 仅为 Nginx 经 docker 内网访问，对外仍由 compose 限定 127.0.0.1
- `main.py` — 默认端口改回 `8000`（此前为 8080），仍仅监听 `127.0.0.1`
- `deploy.sh` / `README.md` — 部署说明、访问地址、服务组件表、防火墙端口（80/443）更新

**验证**：nginx 配置语法通过 `nginx -t`；uvicorn 实测仅监听 `127.0.0.1:8000`；205 个测试全部通过。

---

### 🔑 用户级 API Key 管理（Multi-user SaaS）+ AI 设置页

**问题**：所有用户共享服务器一套外部 API Key，无法区分用户；部分 Key 为付费额度，容易互相消耗；且设置必须改环境变量并重启。

**方案**：新增「用户 API 配置」体系，每个用户可保存自己的 LLM / 搜索引擎 / 邮箱服务 Key，未配置时自动回退服务器环境变量（向后兼容）。

#### ① LLM 统一架构（Provider 抽象）

| 组件 | 说明 |
|:-----|:-----|
| `app/llm/manager.py` | 统一入口 `get_llm_manager().chat(...)`，业务代码禁止直调具体模型 API |
| `app/llm/router.py` | 自动 Fallback + 重试：限流/超时/模型不可用自动降级到备用模型 |
| `app/llm/config.py` | 配置解析：优先用户配置（`user_api_config` 表），再回退环境变量 |
| `app/llm/exceptions.py` | 统一异常体系（Auth/RateLimit/Timeout/ModelUnavailable/Connection） |
| `app/llm/providers/` | `base.py` 抽象 + `glm.py`（默认免费 GLM）+ `openai_compatible.py`（DeepSeek/Qwen/Moonshot/Custom） |
| `app/llm/utils.py` | `extract_json()` 处理 markdown 代码块/前后缀文字/数组 |

4 个 LLM 调用点全部重构走统一接口：`glm_analyzer`（官网分析）、`keyword_expander`（关键词扩展）、`similar_company_finder`（本地化翻译 + 业务信息提取）。

#### ② 用户 API 配置（Round 3）

- **表**：`user_api_config`（每用户每服务一行），Key 用 **Fernet 对称加密**存储
- **加密密钥**：`API_CONFIG_ENCRYPTION_KEY` 环境变量，否则自动生成并持久化到 `app/.config_encryption_key`（已 gitignore，勿提交）
- **服务层**：`app/services/user_config.py` — `get_effective_*` / `resolve_service_config` / `resolve_search_config` / CRUD
- **API**：`/api/user-config/` 列表、`GET/POST/DELETE /api/user-config/{service}`、`POST /api/user-config/llm/test`（连通性测试，不保存）
- **打通点**：LLM、搜索（Google/Tavily/SearXNG）、邮箱（Hunter/Tomba/Prospeo/Waterfall）均支持「用户配置优先，环境变量回退」
- **搜索引擎偏好**：`POST /api/discovery/search-engine` 按用户持久化，后台搜索任务通过 `SearchTask.user_id` 解析用户 Key

#### ③ AI 设置页前端（Round 4）

**新增 `/settings` 页面**（侧边栏「AI 设置」入口）：

- **AI 模型（LLM）卡片**：Provider 选择（智谱 GLM / DeepSeek / Qwen / Moonshot / OpenAI / 自定义）、API Key、Base URL、默认模型、备用模型（逗号分隔）、**测试连接** / 保存 / 删除
- **搜索引擎卡片**：首选引擎选择（Tavily / SerpAPI / SearXNG）+ 各服务 Key，实时显示当前生效引擎
- **邮箱服务卡片**：Hunter / Tomba（Key+Secret）/ Prospeo 配置
- **状态徽章**：每个服务显示「已配置（用户）」「服务器默认」「未配置」，Key 仅显示后 4 位

**新增文件**：`app/templates/settings.html`、`app/static/js/settings.js`、`app/api/user_config.py`、`app/services/user_config.py`、`app/llm/`、`tests/test_user_config.py`、`tests/test_llm_providers.py`

**测试**：新增 205 个用例全部通过（`python3 -m pytest tests/`）

### ⚙️ 运行配置改进

- `main.py` 启动时通过 `python-dotenv` 加载 `.env`（此前 `python main.py` 不读 `.env`，仅 docker-compose 读取）
- 端口可通过 `PORT` 环境变量配置，默认 **8080**；启动横幅显示真实端口
- `requirements.txt` 新增 `python-dotenv`

### 🔒 敏感信息清理

- 确认 `.env` 与 `app/.config_encryption_key` 已被 `.gitignore` 排除，从未提交入库
- 仓库内无任何真实 API Key / 密码（仅文档中的占位示例，如 `sk-your-key` / `tvly-xxx`）
- 版本号全项目统一为 **V4.5**

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/llm/`（8 个文件） | **新增** — LLM 统一架构 |
| `app/services/user_config.py` | **新增** — 用户级 API Key 配置服务 |
| `app/api/user_config.py` | **新增** — 用户配置 CRUD + LLM 测试 API |
| `app/templates/settings.html` | **新增** — AI 设置页 |
| `app/static/js/settings.js` | **新增** — 设置页前端逻辑 |
| `tests/test_user_config.py` / `tests/test_llm_providers.py` | **新增** — 配置服务与 LLM Provider 测试 |
| `main.py` | 修改 — 加载 .env、端口可配置、/settings 路由、版本号 V4.5 |
| `app/services/glm_analyzer.py` | 修改 — 接入 LLM 统一接口 |
| `app/services/keyword_expander.py` | 修改 — 接入 LLM 统一接口 |
| `app/services/similar_company_finder.py` | 修改 — 接入 LLM 统一接口 |
| `app/services/google_discovery.py` | 修改 — 用户级搜索 Key + 引擎偏好 |
| `app/api/hunter.py` / `tomba.py` / `waterfall.py` | 修改 — 用户级 Key 解析 |
| `app/templates/base.html` | 修改 — 侧边栏新增「AI 设置」+ 版本号 V4.5 |
| `app/database.py` | 修改 — 新增 `user_api_config` 模型 |
| `README.md` / `requirements.txt` | 修改 — 文档与依赖更新 |
| `CHANGELOG.md` | 修改 — 本次更新日志 |

---

## v4.4（2026-07-06）

### 🚀 VPS 生产部署支持（Docker 容器化）

**问题**：此前仅支持在本地 Windows/Mac 开发环境运行，没有面向 VPS 服务器的生产部署方案。

**方案**：新增完整 Docker 容器化部署，一键部署到任意 VPS（Ubuntu/Debian），同时内置 SearXNG 搜索引擎容器。

**新增文件：**
- `Dockerfile` — 多阶段构建，Python 3.11-slim，生产级配置
- `docker-compose.yml` — 三服务编排：FastAPI 应用 + SearXNG 搜索引擎 + 可选 PostgreSQL
- `searxng/settings.yml` — SearXNG 配置文件（启用 JSON API + 多搜索引擎）
- `deploy.sh` — 一键部署脚本（部署/更新/日志/备份）
- `.env.example` — 完整的环境变量模板（含注释说明）

**文档更新：**
- `README.md` — 新增完整 VPS 部署章节：
  - Docker 安装 → 文件上传 → 环境配置 → 一键启动
  - 日常管理命令（日志/启动/停止/更新）
  - PostgreSQL 升级方案（含 docker-compose profile）
  - Nginx 反代 + HTTPS（Certbot SSL 证书）
  - 常见问题排查

**技术要点：**
- SearXNG 通过 Docker 内网 `http://searxng:8080` 访问，不对外暴露端口
- SQLite 通过 Docker 命名卷持久化，容器重启/更新不丢数据
- `deploy.sh` 支持 `deploy / update / logs / db-backup` 四个子命令
- PostgreSQL 通过 Compose Profile 隔离（`COMPOSE_PROFILES=with-db`），按需启用

### 🆕 SearXNG 自托管搜索引擎支持（零成本替代 Tavily/SerpAPI）

**问题**：Tavily 和 SerpAPI 均为付费 API，且有调用次数限制；免费版 Tavily 每月仅 1000 次搜索。

**方案**：集成 [SearXNG](https://github.com/searxng/searxng) 自托管元搜索引擎，聚合 Google/Bing/DuckDuckGo/Brave 等多引擎结果，零 API 成本、无调用次数限制。

| 对比 | Tavily | SerpAPI | SearXNG |
|:-----|:-------|:--------|:--------|
| **费用** | 付费 | 付费 | **完全免费** |
| **API Key** | 需要 | 需要 | **不需要** |
| **结果来源** | 单一 | Google | **多引擎聚合** |
| **部署** | 云端 | 云端 | **本地 / VPS** |
| **搜索限制** | 1000次/月(免费版) | 100次/月(免费版) | **无限制** |

**新增文件：**
- `app/services/searxng_discovery.py` — SearXNG 搜索客户端（~180行）

**修改文件：**
- `app/services/google_discovery.py` — 新增 `searxng` 引擎选项，自动检测优先，支持运行时切换
- `app/api/discovery.py` — API 切换端点支持 `searxng` 引擎
- `README.md` — 新增 SearXNG 部署指南

**使用方法：**
1. 部署 SearXNG（Docker 一行命令）
2. 设置 `SEARXNG_URL` 环境变量（默认 `http://127.0.0.1:8888`）
3. 系统自动优先使用 SearXNG，零配置切换

## v3.5.0（2026-07-03）

### 🔄 AI 引擎更换：DeepSeek → 智谱 GLM-4.7-Flash（免费）

**问题**：DeepSeek API 为付费服务，且 `deepseek-v4-flash` 模型已不推荐使用，继续使用会增加项目运行成本。

**方案**：将底层 AI 引擎从 DeepSeek 更换为智谱 GLM-4.7-Flash（免费文本旗舰模型），同时保持 API 调用结构不变。

| 项目 | 旧值 | 新值 |
|:-----|:-----|:-----|
| **API 端点** | `https://api.deepseek.com/v1/chat/completions` | `https://open.bigmodel.cn/api/paas/v4/chat/completions` |
| **模型** | `deepseek-v4-flash` | `glm-4.7-flash`（免费） |
| **环境变量** | `DEEPSEEK_API_KEY` | `GLM_API_KEY`（向后兼容旧变量） |
| **费用** | 付费 | **免费** |

**向后兼容**：系统自动检测 `GLM_API_KEY`，若未设置则尝试读取旧的 `DEEPSEEK_API_KEY`，用户无需修改任何配置即可无缝切换。

**新增文件**：
- `app/services/glm_analyzer.py` — GLM AI 分析服务（替代 `deepseek_analyzer.py`）

**修改文件**：
- `app/services/deepseek_analyzer.py` → **删除**，由 `glm_analyzer.py` 替代
- `app/services/keyword_expander.py` — API URL/模型名/变量名更新为 GLM
- `app/services/similar_company_finder.py` — 2 处 LLM 调用均切换到 GLM
- `app/services/search_task_service.py` — import 路径更新
- `app/api/customers.py` — import 路径更新
- `app/templates/users.html` — UI 文案更新
- `README.md` / `AGENTS.md` — 文档全面更新

---

## v3.2.6（2026-06-30）

### 🔥 Firecrawl 智能降级 — 三层兜底 + 性价比最优

**问题**：免费爬虫对反爬/JS 渲染/非标准 URL 结构的网站完全无法抓取，遇到这类网站时返回空内容，影响客户数据完整性。

**方案**：集成 Firecrawl SDK 作为免费爬虫的智能降级方案，三层递进触发：

| 层级 | 触发条件 | 降级方式 | Credits |
|:----|:---------|:---------|:--------|
| **第1层** | 首页 GET 完全失败（被屏蔽/反爬） | → Firecrawl Scrape 单页 | **1 credit** |
| **第2层** | 33 条 HEAD 预检成功率 < 50% | → Firecrawl Scrape 1页 | **1 credit** |
| **第3层** | GET 后内容合计 < 200 字符（SPA/JS空页） | → Firecrawl Scrape 1页 | **1 credit** |

**成本控制**：
- 仅使用 `formats=["markdown"]` 模式（1 credit/页），性价比最高
- 所有降级统一为 **1 credit Scrape**，不再全站爬取
- 80% 网站免费爬虫搞定 → **0 credits**
- Firecrawl 免费层 1000 credits/月，覆盖 1000+ 降级兜底绰绰有余
- 无 API Key 时完全不影响现有功能

**新增文件**：
- `app/services/firecrawl_service.py` — `FirecrawlService` 类（scrape_url 单页抓取，1 credit/次）

**修改文件**：
- `app/services/website_scraper.py` — 三层降级逻辑嵌入 + HEAD 成功率统计 + Firecrawl 懒加载
- `app/services/firecrawl_service.py` — 移除 crawl_website 方法，统一为仅 scrape_url（V3.2.6 优化）
- `requirements.txt` — 新增 `firecrawl-py>=4.0.0`

**配置方式**：
```bash
# 设置 Firecrawl API Key（免费 1000 credits/月，无需绑卡）
export FIRECRAWL_API_KEY=fc-your_key_here
python main.py
```

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/firecrawl_service.py` | **新建** — Firecrawl SDK 封装（markdown 模式，1 credit/页），V3.2.6 移除 crawl_website 方法 |
| `app/services/website_scraper.py` | 修改 — 三层降级 + HEAD 预检成功率统计 + Firecrawl 懒加载；全部改用 scrape_url（1 credit） |
| `requirements.txt` | 修改 — 新增 `firecrawl-py>=4.0.0` |
| `main.py` | 修改 — 版本号 V3.2.5 → V3.2.6 |

---

### 🖥 数据同步网页端 — 一键导入/导出

**问题**：导出客户数据需要在命令行执行脚本，Windows 用户受执行策略限制无法运行 `.cmd` 脚本，操作门槛高。

**方案**：在 Web 界面新增「数据同步」页面，所有操作均通过浏览器按钮完成，无需命令行：

| 功能 | 说明 |
|:-----|:------|
| **📤 导出数据** | 调用 `/api/sync/export` 下载完整 JSON 文件，含客户/任务/缓存 |
| **📥 导入数据** | 选择 JSON 文件上传，自动去重合并（含确认弹窗） |
| **💾 备份数据库** | 一键创建带时间戳的 `customers.db` 快照 |
| **🔄 恢复数据库** | 从历史备份恢复（双重确认 + 自动备份当前数据） |
| **📊 状态总览** | 客户总数/已分析/数据库大小/备份数一目了然 |

**新增 API**（`app/api/sync.py`）：

| 接口 | 方法 | 说明 |
|:-----|:-----|:------|
| `/api/sync/backups` | GET | 列出所有备份文件 |
| `/api/sync/backup` | POST | 创建数据库快照备份（带时间戳） |
| `/api/sync/restore` | POST | 从指定备份恢复（恢复前自动备份当前数据） |

**新增文件**：
- `app/templates/sync.html` — 同步页面模板（状态卡片 + 4 个操作区 + 备份列表表格）
- `app/static/js/sync.js` — 前端交互逻辑（API 调用 + JSON 下载/上传 + 确认弹窗）

**修改文件**：
- `app/api/sync.py` — 新增备份/恢复/列表接口 + 备份目录自动管理
- `app/templates/base.html` — 侧边栏「数据」分区新增「数据同步」链接（`active_nav == 'sync'`）
- `main.py` — 新增 `/sync` 页面路由
- `app/static/css/style.css` — 新增 `.results-box` / `.success` / `.error` 操作结果样式

---
## v3.2.5（2026-06-29）

### 🧠 官网爬虫 V2 — 多阶段 URL 发现

**问题**：爬虫仅 GET 固定 11 条路径（about/contact/services），客户官网一旦使用 `contactus`、`about_us`、`our-solutions` 等变体 URL 就无法抓到内容。

**方案**：重写 `website_scraper.py`，改为三阶段发现 + HEAD 预检：

| 阶段 | 说明 |
|:----|:------|
| **阶段 1** | 先抓首页 HTML（供内容 + 链接解析） |
| **阶段 2** | 并行执行：首页 BeautifulSoup 解析（发现 contact/about/services 链接）+ HEAD 预检 33 条扩展路径 |
| **阶段 3** | GET 抓取所有确认存在的页面 |
| **阶段 4** | 合并去重后返回纯文本 |

**改进要点**：
- **PROBE_PATHS 从 11 → 33 条**：覆盖 `contactus`、`about-us`、`contact.php`、`get-in-touch` `、`/solutions`、`/portfolio` 等更多变体
- **智能链接发现**：解析首页 `<a>` 的 href 和文本，匹配 40 个中英文关键词，自动发现 contact/about/services 页面
- **HEAD 预检**：对 33 条路径先发 HEAD 请求（10s 超时），仅 GET 返回 200 的页面
- **性能控制**：`MAX_CONCURRENT=5`、`MAX_DISCOVERED_URLS=10`、`MAX_TOTAL_GETS=20`
- **内容去重**：基于前 100 字符去重，跳转落地页内容重复自动合并
- **保持接口兼容**：`scrape_website(website_url)` 签名未变，三个调用方无需修改

### 🗺 城市级地理编码增强

- **城市优先**：有城市时精确查询 "city, country"（Nomatim），结果写入 `GeocodeCache` 表缓存
- **国家中心+抖动**：无城市时查询国家中心 + 后端 ±0.5° 随机抖动 + 前端 ±0.3° 抖动，同国标记在地图上分散
- **批量任务**：`/api/customers/geocode/batch` 改为后台任务模式（`POST` → 返回 `task_id` → 轮询 `/api/customers/geocode/status/{task_id}`）
- **前 50 条批量提交**：每 50 条 `db.commit()` 一次，大幅提升性能
- **热点缓存**：`GeocodeCache` 表带 `UNIQUE(query_key)` + 命中计数 `hits`，常用城市查询几乎零开销

### 🐛 代码审查 Bug 修复

#### ① AbortController 取消请求无效（P0）

**问题**：`map.js` 的 `currentAbortController` 从未将 `signal` 传递给 `_fetchWithTimeout`，快速切换国家筛选时前一个请求不会被取消，多个请求同时完成造成地图闪跳。

**修改**：
- `utils.js` — `_fetchWithTimeout` 新增外部 signal 支持（`AbortSignal.any()` 合并超时与取消）；外部取消保持 `AbortError` 原样抛出，仅超时转为"请求超时"
- `map.js` — 传入 `{ signal: currentAbortController.signal }`

#### ② ResizeObserver 内存泄漏（P1）

**修改**：提升为模块级变量，`destroyMap()` 中调用 `.disconnect()`

#### ③ 网页爬虫异常静默丢失（P1）

**修改**：三个 `except Exception` 添加 `logger.warning("抓取失败: %s - %s", url, e)`

#### ④ 前端死条件清理

**修改**：移除 `parseFloat` 后永远不可达的 `lat === null` / `lng === null`

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/website_scraper.py` | **重写** — 多阶段 URL 发现（PROBE_PATHS 33 条 + 智能链接发现 + HEAD 预检） |
| `app/services/geocoding_service.py` | 重写 — 城市级精确查询 + GeocodeCache 缓存 + 批量提交优化 |
| `app/api/geocode.py` | 重写 — 后台任务模式（POST 返回 task_id + 轮询状态） |
| `app/database.py` | 修改 — 新增 `Customer.city` 字段 + `GeocodeCache` 模型 |
| `app/services/deepseek_analyzer.py` | 修改 — prompt 新增 `address_city` 提取 |
| `app/services/excel_importer.py` | 修改 — 导入支持城市字段 |
| `app/services/search_task_service.py` | 修改 — 分析流程保留城市字段 |
| `app/api/customers.py` | 修改 — 列表/详情接口返回 city 字段 |
| `app/templates/map.html` | 修改 — 城市显示 + 统计卡片 |
| `app/static/js/map.js` | 修改 — AbortController + ResizeObserver + 死条件 + 城市信息弹窗 |
| `app/static/js/utils.js` | 修改 — `_fetchWithTimeout` 支持外部 AbortSignal |
| `main.py` | 修改 — 版本号 V3.2.4 → V3.2.5 |

---
## v3.2.4（2026-06-29）

### 🗺 客户地理分布地图

基于 Leaflet.js（免费 CDN，无 API Key）的地图可视化：

- **地图引擎**：Leaflet.js + MarkerCluster（自动聚合/展开）
- **地理编码**：Nominatim / OpenStreetMap（geopy RateLimiter 1 req/s 限速）
- **主题适配**：暗色模式用 CartoDB dark_all 瓦片，亮色用 OSM 默认，`MutationObserver` 自动切换
- **标记抖动**：同坐标客户自动 ±0.3° 随机分散，弹窗显示详情链接
- **统计卡片**：客户总数 / 已定位 / 待编码 / 国家数（`animateNumber` 数字动画）
- **国家筛选**：基于已有数据动态生成下拉框
- **批量编码**：`POST /api/customers/geocode/batch` 一键触发全部未编码客户
- **赤道修复**：`isNaN(lat)` 替代 `!lat`，排除 `lat=0`（赤道）被错误过滤

**新增文件**：`map.html` / `map.js` / `geocoding_service.py` / `geocode.py`

---
## v3.2.3（2026-06-29）

### 🧩 前端 JS 模块化重构

6 个 HTML 模板的内联 JS 全部提取为独立模块文件，模板总行数从 3,856 降至 1,341（-65%）：

| 新模块 | 职责 |
|--------|------|
| `static/js/utils.js` | 全局工具函数（_fetchWithTimeout / _esc / 防抖 / Toast） |
| `static/js/index.js` | 客户列表页（搜索 / 筛选 / 批量分析 / 批量删除 / 导入） |
| `static/js/detail.js` | 客户详情页（全部交互 / 瀑布流邮箱 / 跟进） |
| `static/js/discovery.js` | 客户发现页（任务管理 / 关键词 / 相似客户） |
| `static/js/config.js` | 评分配置页（关键词 / 权重 / 国家编辑与保存） |
| `static/js/hunter.js` | Hunter 邮箱页（查找 / 配额 / 缓存管理） |

每个页面使用 `<script>` 按需加载自己的模块，不再加载全量 `app.js`。

---
## v3.2.2（2026-06-26）

### 🚀 Prospeo 邮箱发现 — 瀑布流第 4 级扩展

瀑布流从 3 级变为 **4 级**：Hunter → Tomba → Prospeo → 官网抓取兜底

- 新增 `ProspeoClient`（Search Person + Enrich Person API）
- 评分权重：Tomba(30) > Prospeo(28) > Hunter(25) > scraped(10)
- `ProspeoCache` 模型 + 7 天缓存 TTL + 过期索引
- `GET /api/waterfall/prospeo-status` 端点

### ⚡ 数据库查询性能优化

- **6 个查询字段补索引**：`country`、`priority`、`status`、`total_score`、`star_rating`、`website`
- **`list_customers`**：5 次独立 COUNT → 1 次聚合查询
- **`get_stats`**：8 次独立 COUNT → 1 次聚合查询
- **`cache_manager.py`**：新增 `clean_expired_cache()` + 启动时自动清理过期缓存

## v3.2.1-hotfix.1（2026-06-25）

### 🔧 P0 级修复 & P1 级优化

#### P0 — 关键 Bug 修复

##### ① 分析失败状态未落库（#1）

**问题**：`analyze_single()` 中 `scrape_website` 返回空值时直接返回空结果，
未将失败状态写入数据库，用户无法区分「无数据」和「抓取失败」。

**修改**：
- `scrape_website` 返回空值时设置 `customer.scrape_status = "failed"` 和 `customer.fail_reason = "官网抓取失败"`
- 返回结果新增 `has_website_text` 字段供前端状态判断

##### ② `_extract_domain` 代码去重（#6）

**问题**：`hunter.py`、`tomba.py`、`waterfall_discovery.py` 三处各自实现了几乎相同的 `_extract_domain` 函数，合计约 40 行冗余代码。

**修改**：
- 移除三处本地函数，统一从 `app.services.url_normalizer` 导入 `extract_domain`
- 同时移除各自文件中的 `import re`（不再需要）

##### ③ 裸 `raise e` 异常安全（#22）

**问题**：`analyze_single` 的异常处理中 `except Exception as e: db.rollback(); raise e` 未包装为 HTTPException，前端收到 500 但没有错误信息。

**修改**：
- 改为 `except Exception as e: db.rollback(); raise HTTPException(status_code=500, detail=f"分析失败: {str(e)}")`

#### P1 — 代码质量优化

##### ④ `utcnow()` 废弃迁移（#5）

**问题**：`datetime.datetime.utcnow()` 在 Python 3.12 中已废弃，全项目共 23 处使用。

**修改**：
- 全部替换为 `datetime.datetime.now(datetime.timezone.utc)`，消除时区歧义
- 涉及 8 个文件：`customers.py`、`discovery.py`、`sync.py`、`waterfall_discovery.py`、`cache_manager.py`、`hunter_service.py`、`tomba_service.py`、`search_task_service.py`

##### ⑤ `print()` → 统一日志框架（#7）

**问题**：全项目 50+ 处使用 `print()` 调试输出，无日志级别、无时间戳、无法按环境控制。

**修改**：
- `main.py` 添加 `logging.basicConfig` 全局配置（INFO 级别、时间戳、模块名）
- 所有模块替换为 `logger.info/warning/error` 调用，使用 `%s` 占位符格式化
- 涉及 9 个文件：`main.py`、`database.py`、`database_init.py`、`discovery.py`、`google_discovery.py`、`tavily_discovery.py`、`similar_company_finder.py`、`deepseek_analyzer.py`、`keyword_expander.py`

##### ⑥ README 重复行清理（#30）

**问题**：README.md 第 21 行存在重复的「网页配置编辑器」条目。

**修改**：
- 移除重复行，保持文档整洁


---
## v3.2.1（2026-06-25）

### 🌊 Phase 1 — 瀑布式多源邮箱发现

#### 背景

当前邮箱发现仅依赖 Hunter.io（25次/月免费），月中易耗尽。Phase 1 引入 **Tomba.io** 作为第二数据源 + 自研官网抓取兜底，构建三级瀑布式级联，不增加成本提升邮箱发现成功率。

#### 核心思路：瀑布式调用

```
输入：公司域名
       ↓
[第1级] Hunter.io domain search
       ↓ 无结果或 < 2 条
[第2级] Tomba.io domain search（无结果不扣费）
       ↓ 仍无结果
[第3级] 官网 HTML mailto: 抓取兜底
       ↓
结果合并 → 去重 → 评分排序（来源权重+验证状态+职位级别+置信度）
```

#### 新增模块

##### ① Tomba API 客户端 — `app/services/tomba_service.py`

- `TombaClient` 类（结构与 `HunterClient` 一致）
- 双认证：`X-Tomba-Key` + `X-Tomba-Secret`
- 域名搜索 `domain_search()` / 精确查找 `email_finder()`
- 本地 SQLite 缓存层（7天 TTL）
- 配额记录持久化到 `email_quota_log` 表
- 无结果不扣费（Tomba 官方策略）

##### ② Tomba API 路由 — `app/api/tomba.py`

| 接口 | 方法 | 说明 |
|:-----|:-----|:------|
| `/api/tomba/status` | GET | 配置状态 |
| `/api/tomba/domain-search` | GET | 域名搜索（返回含领英/电话/部门） |
| `/api/tomba/find-person` | GET | 精确查找某人 |
| `/api/tomba/usage` | GET | 配额统计 + 缓存统计 |
| `/api/tomba/clear-cache` | POST | 清除缓存 |
| `/api/tomba/cache-entries` | GET | 缓存条目列表 |

##### ③ 瀑布式编排 — `app/services/waterfall_discovery.py`

- `waterfall_email_discovery(website)` — 统一入口
- Hunter → Tomba → 自研抓取三级级联
- 结果数低于 `EMAIL_DISCOVERY_MIN_RESULTS`（默认 2）才触发下一级
- `_merge_and_dedup()` — 多源结果去重（Tomba > Hunter > scraped）
- `_score_and_sort()` — 综合排序（来源权重30/25/10 + 验证状态30/15 + 职位级别 + 置信度）

##### ④ 瀑布式 API — `app/api/waterfall.py`

| 接口 | 方法 | 说明 |
|:-----|:-----|:------|
| `/api/waterfall/email-discovery` | GET | 瀑布式邮箱发现入口 |
| `/api/waterfall/quota-history` | GET | 各平台配额使用历史 |

##### ⑤ 数据库扩展 — `app/database.py`

| 表 | 说明 |
|----|------|
| `tomba_cache` | Tomba 查询缓存（7天 TTL） |
| `email_quota_log` | 邮箱发现配额持久化记录 |

#### 前端

- **客户详情页** — 新增「多源查邮箱」Tab（瀑布式查找）
- 实时显示瀑布级联进度（第1级 Hunter → 第2级 Tomba → 第3级 网页抓取）
- 结果表格展示：邮箱、姓名、职位、部门、来源、评分、领英、操作
- 批量保存邮箱 / 保存并标记已联系
- **Hunter 精确查找 Tab 保留**，作为补充手动查找

#### 配置

```bash
# Tomba（瀑布式第二数据源）
set TOMBA_API_KEY=ta_xxxxxxxxxx
set TOMBA_API_SECRET=ts_xxxxxxxxxx

# 瀑布式行为控制
set EMAIL_DISCOVERY_MIN_RESULTS=2
set EMAIL_DISCOVERY_ENABLE_SCRAPING=true
```

#### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/tomba_service.py` | **新建** — Tomba API 客户端 |
| `app/api/tomba.py` | **新建** — Tomba API 路由 |
| `app/services/waterfall_discovery.py` | **新建** — 瀑布式编排引擎 |
| `app/api/waterfall.py` | **新建** — 瀑布式 API 路由 |
| `app/database.py` | 修改 — 新增 TombaCache + EmailQuotaLog 表 |
| `app/api/__init__.py` | 修改 — 注册 Tomba + Waterfall 路由 |
| `app/templates/detail.html` | 修改 — 新增多源查邮箱 Tab + 瀑布式查找 UI |
| `README.md` | 修改 — 功能概览/配置/结构/数据库表更新 |

### 🔄 搜索引擎运行时切换（承接 V3.2）— Tavily / SerpAPI 前端一键切换

**之前：** 搜索引擎在启动时通过 `SEARCH_ENGINE` 环境变量固定，或自动检测已配置的 API Key 决定。要切换引擎必须重启服务。

**之后：** 客户发现页面顶部新增引擎切换器，运行时即可切换，无需重启。项目启动时同时传入两个 API Key，前端随时切换。

#### ① 后端重构（`google_discovery.py`）

- `_SEARCH_ENGINE` 从模块级常量改为 `_current_engine` 运行时变量
- `_init_search_engine()` — 启动时初始化（兼容旧版 `SEARCH_ENGINE` 环境变量）
- `set_search_engine(engine)` — 运行时切换引擎，检查 API Key 是否可用
- `get_search_engine_info()` — 返回当前引擎、可用引擎列表、默认引擎
- `search_google()` 改用 `_current_engine`，不再每次调用 `_detect_search_engine()`

#### ② 新增 API 端点（`discovery.py`）

| 接口 | 方法 | 说明 |
|:-----|:-----|:------|
| `/api/discovery/search-engine` | GET | 获取当前引擎配置 |
| `/api/discovery/search-engine?engine=...` | POST | 运行时切换（tavily / serpapi） |

#### ③ 前端切换 UI（`discovery.html`）

- 「预览扩展关键词」行右侧新增 `搜索 API:` 切换按钮组
- Tavily（☁️） / SerpAPI（🔍） 两个 Pill 按钮，当前选中高亮
- 当前引擎状态指示器 badge（蓝色=Tavily / 绿色=SerpAPI / 灰色=未配置）
- 未配置 API Key 的引擎自动禁用并显示提示
- `loadSearchEngineConfig()` — 页面加载时读取引擎状态
- `switchSearchEngine(engine)` — 点击按钮切换引擎

#### ④ 启动方式

```bash
# 同时传入两个 Key，前端默认使用 Tavily
set TAVILY_API_KEY=your-tavily-key
set SERPAPI_API_KEY=your-serpapi-key
python main.py
```

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/google_discovery.py` | 重构 — 从模块级常量改为运行时可变引擎 |
| `app/api/discovery.py` | 修改 — 新增 `GET/POST /api/discovery/search-engine` 端点 |
| `app/templates/discovery.html` | 修改 — 新增引擎切换 UI + JS 逻辑 |

---
## v3.1.2（2026-06-23）

### 🔗 Hunter × 跟进一体化 — 详情页流程闭环

#### ① 后端新增：保存 Hunter 邮箱到客户 API

**新增 `POST /api/customers/{customer_id}/add-emails`：**
- 参数 `emails`：JSON 数组字符串（要添加的邮箱列表）
- 可选参数 `set_status`：保存后自动更新跟进状态（如 `已发邮件`）
- 去重合并：与客户已有邮箱合并去重，不产生重复记录
- 刷新即用：写入后即刻更新数据库，前端重新加载即可看到最新邮箱列表

#### ② 前端重构：详情页合并「跟进 + Hunter」为统一操作区

**之前**——两个独立的卡片，查完邮箱不能直接保存，互不关联：

```
┌─ 跟进记录 ──┐  ┌─ Hunter 邮箱查找 ──┐
│ 状态/日期    │  │ 姓名/部门 → 查    │
│ 孤立操作     │  │ 结果只能复制       │
└──────────────┘  └───────────────────┘
```

**之后**——一个卡片 + Tab 切换，操作闭环：

```
┌─ 邮箱查找与跟进 ────────────────────────┐
│ [查找邮箱+标记已联系] [精确查找]         │
│ ┌─Tab: 跟进状态 | Hunter查邮箱────────┐ │
│ │ 跟进面板: 状态/日期/备注/评级+保存   │ │
│ │ 快速导入: 上次Hunter结果一键保存      │ │
│ ├─────────────────────────────────────┤ │
│ │ Hunter面板: 域名/姓名/部门/查找      │ │
│ │ 结果表格: 每行可复制/单存; 底部批量   │ │
│ │ [仅保存邮箱] [保存并标记已联系]       │ │
│ └─────────────────────────────────────┘ │
└──────────────────────────────────────────┘
```

**一键工作流：**
1. `查找邮箱 + 标记已联系` → 自动查 Hunter → 保存邮箱 → 设状态为"已发邮件" → 刷新
2. 查到结果后 → 可逐条保存单个邮箱，或批量保存全部
3. 保存后自动切换到跟进面板，直接记录备注和下次跟进日期

#### ③ 周边联动

- **邮箱卡片**：有网站时显示「通过 Hunter 查找」/「Hunter 查更多」按钮，指向 Hunter 面板
- **配置状态**：卡片头实时显示 Hunter API Key 状态（✅已配置 / 🛠️测试模式 / ⚠️未配置）
- **备注建议**：跟进备注增加 `datalist` 快速输入（已发开发信/已加 LinkedIn/已电话沟通 等）
- **域名预填**：根据客户网址自动填充 Hunter 面板的域名

---

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/api/customers.py` | 修改 — 新增 `POST /api/customers/{id}/add-emails` 端点 |
| `app/templates/detail.html` | 修改 — Hunter × 跟进一体化整合 + 一键操作流程 |
| `app/static/css/style.css` | 修改 — 新增 `.nav-tabs-sm` 小号 Tab 样式 |

---
## v3.0.0（2026-06-23）

### 🌟 Hunter.io 邮箱查找集成 — 配额优化 & 智能缓存

#### ① Hunter 服务层（`hunter_service.py`）

**新增 `app/services/hunter_service.py`** — 完整的 Hunter API 客户端，内置 5 层配额优化策略：

| 优化策略 | 说明 |
|:---------|:------|
| **本地缓存优先** | 所有查询结果写入 SQLite `hunter_cache` 表，缓存 7 天，相同查询不消耗额度 |
| **Email Count 预检** | 始终先调用免费 Email Count API，total=0 直接返回，不消耗搜索额度 |
| **Domain Search 自带验证** | 返回结果含 verification，不再额外调用 Email Verifier |
| **智能降级** | 有姓名时先在 Domain Search 缓存中匹配，找不到才触发 Email Finder（低至 1 次搜索/人） |
| **请求间隔控制** | 内置 0.3 秒请求延迟 + 429 自动重试，避免触发 Hunter 速率限制 |

**核心类 `HunterClient`：**
- `email_count(domain)` — 检查数据量（免费）
- `domain_search(domain, department, seniority)` — 按域名全量搜索
- `email_finder(domain, first_name, last_name)` — 按姓名精确查找
- `email_verifier(email)` — 验证邮箱
- `smart_find_emails(domain, first_name, last_name)` — 智能流程（推荐使用）
- `get_usage_stats()` / `get_cache_stats()` — 配额 / 缓存统计

**配额跟踪：** 进程内全局计数器记录 email_count / domain_search / email_finder / email_verifier / cache_hits，用户可实时查看已消耗的搜索和验证次数。

#### ② Hunter API 路由（`api/hunter.py`）

| 接口 | 方法 | 说明 |
|:-----|:-----|:------|
| `/api/hunter/status` | GET | 检查 API Key 配置状态 |
| `/api/hunter/email-count` | GET | 查询域名邮箱总量（免费） |
| `/api/hunter/find-emails` | GET | 智能查找（含额度优化策略） |
| `/api/hunter/find-person` | GET | 精确查找某人邮箱（强制 Email Finder） |
| `/api/hunter/usage` | GET | 配额使用统计 + 缓存统计 |
| `/api/hunter/clear-cache` | POST | 清除所有 Hunter 缓存 |
| `/api/hunter/cache-entries` | GET | 列出缓存条目 |

#### ③ 数据库新增 `HunterCache` 模型

- 字段：`cache_key`（MD5 唯一键）/ `domain` / `query_type` / `result`（JSON）/ `hits`（命中次数）/ `created_at`
- 自动迁移：启动时检查并创建 `hunter_cache` 表，已有数据库无需手动迁移

#### ④ 前端集成

**客户详情页（`detail.html`）：**
- 操作栏新增「Hunter 查邮箱」按钮
- 新增 Hunter 查找卡片（支持输入姓名 + 部门筛选）
- 结果以表格展示（邮箱、姓名、职位、置信度、验证状态、复制按钮）
- 显示本次消耗的搜索额度，帮助用户控制配额

**Hunter 独立页面（`/hunter` 路线）：**
- 快捷查找区：输入域名 + 姓名 + 部门/级别筛选，一键搜索
- 配额统计卡片：实时显示搜索/验证/缓存命中次数
- 缓存管理：查看缓存条目类型分布 + 一键清除
- 完整使用说明：API 配置 / 套餐额度 / 优化策略 / 集成指引

**导航栏：** 新增「Hunter 邮箱」菜单项

#### ⑤ 配置方式

Hunter API Key 通过环境变量配置（与已有 TAVILY_API_KEY / SERPAPI_API_KEY 模式一致）：
```bash
set HUNTER_API_KEY=your_key_here      # Windows cmd
$env:HUNTER_API_KEY="your_key_here"   # PowerShell
export HUNTER_API_KEY=your_key_here   # Linux/Mac
```
测试时使用 `test-api-key`（返回测试数据不消耗额度）。

---

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/hunter_service.py` | **新建** — Hunter API 客户端 + 缓存层 + 配额管理 |
| `app/api/hunter.py` | **新建** — 7 个 API 接口 |
| `app/templates/hunter.html` | **新建** — Hunter 使用教程 + 快捷查找页面 |
| `app/database.py` | 修改 — 新增 HunterCache 模型 + 自动迁移 |
| `app/api/__init__.py` | 修改 — 注册 hunter 路由 |
| `app/templates/base.html` | 修改 — 导航栏新增 Hunter 邮箱链接 |
| `app/templates/detail.html` | 修改 — 操作栏 + 查找卡片 + JS 交互 |
| `main.py` | 修改 — 新增 `/hunter` 路由 + 版本号 V3.0 |
| `app/static/js/app.js` | 无需修改（复用已有工具函数） |
| `CHANGELOG.md` | 修改 — 本次更新日志 |

---
## v2.9.0（2026-06-22）

### 🔧 P1 级优化 — 并发安全 & 行业解耦 & 集成测试

#### ① `_global_stop_flag` 改为按任务独立控制（P1）

**问题**：`search_task_service.py` 使用模块级全局变量 `_global_stop_flag`，停止一个搜索任务或批量分析会导致所有任务被停止，多任务场景下相互干扰。

**修改**：
- 引入 `_task_stop_flags: Dict[int, bool]` 字典，每个搜索任务通过自己的 task_id 独立控制停止
- 引入 `_batch_stop_flag: bool` 代替原全局标志，仅用于客户端批量分析停止（不影响搜索任务）
- 新增 `request_task_stop(task_id)` 和 `should_stop(task_id)` 函数
- 保留 `request_stop()` / `reset_stop_flag()` 向后兼容
- `discovery.py` 中 `pause_task(task_id)` 改为调用 `request_task_stop(task_id)`
- `customers.py` 中 `stop_analysis()` 继续使用 `request_stop()`（映射到 `_batch_stop_flag`）

**影响文件**：
- `app/services/search_task_service.py` — 核心修改
- `app/api/discovery.py` — 更新导入和调用

#### ② 行业配置解耦 — 项目匹配标签外置化（P1）

**问题**：评分引擎 `_score_project_match()` 的显示标签硬编码了「水处理」相关的行业特定术语（"项目涉及水处理"、"项目与水务相关度低"），切换行业需改代码。

**修改**：
- `industry_config.json` → `scoring.project_match` 新增 `has_project_label`、`has_content_label`、`low_relevance_label` 三个可配置的显示标签
- 字段名 `has_water_content` 改为 `has_content_match`（从行业专属改为通用）
- `scoring_engine.py` 读取配置标签代替硬编码字符串
- 同时修复 `_score_country()` 中 `if score == 0:` 覆盖匹配结果的逻辑 bug
- `config.html` 前端编辑器增加 3 个标签输入框 + 提示文字
- `config.py` 校验器增加对新字段的验证

**影响文件**：
- `app/services/industry_config.json` — 新增标签字段
- `app/services/scoring_engine.py` — 读取配置标签 + 修复匹配逻辑
- `app/api/config.py` — 校验新字段
- `app/templates/config.html` — 前端编辑界面

#### ③ API 集成测试（P1）

**问题**：原有 129 个测试覆盖了纯逻辑模块，但零 API 集成测试，核心流程依赖手工验证。

**新增测试**（20 个用例）：
- **客户 CRUD**（8 个）：空列表、有数据列表、详情、404、删除、按优先级筛选、按分数排序、分页
- **统计 API**（2 个）：空库统计、有数据统计
- **配置管理**（5 个）：读取配置、写入合法/非法国家权重、写入合法/非法行业配置
- **页面路由**（3 个）：首页、发现页、配配置页返回 200 + HTML
- **数据同步**（2 个）：空库导出、导入

**保护机制**：测试前后自动备份/恢复 `industry_config.json` 和 `country_weights.json`，防止测试数据污染生产配置。

**影响文件**：
- `tests/test_api_integration.py` — 新建（20 个测试用例）

#### ④ 附带修复

- 修复 `_score_country()` 中模糊匹配到权重为 0 的国家（如 US: 0）后被 `if score == 0:` 分支覆盖为 Other 值的逻辑 bug
- 恢复 `country_weights.json` 为完整配置（含 Mexico、Qatar、US、Other）

---
## v2.8.0（2026-06-22）

### 🏗 架构重构 & 前端健壮性

#### ① routes.py 模块化拆分（P0）

**问题**：`app/api/routes.py` 已膨胀至 1068 行，包含客户管理、搜索发现、跟进状态、数据同步、Excel 导出等全部 API，维护成本线性增长。

**改进**：拆分为四个职责清晰的独立路由模块：

| 新文件 | 职责 | 行数 |
|--------|------|------|
| `app/api/customers.py` | 客户CRUD、分析、导入导出、跟进状态、局部重试 | ~350 |
| `app/api/discovery.py` | 搜索任务管理、关键词扩展、发现结果、相似客户 | ~220 |
| `app/api/sync.py` | 多设备数据同步导出/导入 | ~230 |
| `app/api/config.py` | 评分系统配置读写、校验、缓存清理 | ~190 |

`app/api/__init__.py` 负责聚合全部子路由器，`app/api/routes.py` 保持为薄兼容层。

#### ② 前端轮询架构修复（P0）

**问题**：`index.html`（客户列表页）中所有 `fetch()` 调用均无超时保护、无 AbortController、无安全兜底函数、`statusPollTimer` 在页面关闭时未清理。批量分析等长耗时操作可能在网络异常时永久挂起。

**改进**：
- 新增 `_fetchWithTimeout(url, options, timeout)` 封装（AbortController + 默认 15s 超时）
- 新增 `_esc()` / `_num()` / `_arr()` 安全兜底函数（防 HTML 注入、NaN、类型错误）
- **10 处裸 `fetch()` 全部替换**为带超时封装，长耗时操作使用更长时间（分析 120s / 重抓取 60s / 批量分析 600s）
- 新增 `beforeunload` 监听器确保页面关闭时清理 `statusPollTimer`
- 移除重复的 `_esc` 函数定义

> `discovery.html` 已在之前版本完成同类改造，此次无需额外修改。

#### ③ 配置管理系统（P1 — 解决行业锁定）

**问题**：`keyword_analyzer.py` 中 `POSITIVE_KEYWORDS` 和 `NEGATIVE_KEYWORDS` 为硬编码，无法在运行时修改。评分系统存在水处理行业锁定（`has_water_content` 逻辑），切换行业需改代码。

**改进**：

**A. `keyword_analyzer.py` 改为从 `industry_config.json` 读取**
- 新增 `_load_keywords()` 缓存读取函数
- `analyze_keywords()` 运行时从配置文件加载正向/负向关键词
- 向后兼容：配置缺失时使用硬编码默认值
- 新增 `invalidate_keyword_cache()` 供 API 调用

**B. `scoring_engine.py` 新增缓存清理**
- 新增 `invalidate_config_cache()` 函数，清除 `_load_config` 和 `_load_country_weights` 的 `lru_cache`
- 写入配置后即时生效，无需重启

**C. 配置管理 API（`GET /api/config` / `PUT /api/config` / `PUT /api/config/country-weights`）**
- 支持读取/写入 `industry_config.json` 和 `country_weights.json`
- 全字段 JSON Schema 校验（关键词权重、公司类型分数、国家权重范围等）
- 写入后自动清除所有相关缓存，新评分规则即时生效

**D. 网页配置编辑器（`/config` 页面）**
- **正向关键词**：增删改，实时渲染标签
- **负向关键词**：增删改，实时渲染标签
- **行业匹配权重**：表格编辑，支持批量调整关键词权重（1-5）
- **项目匹配度**：检测关键词、内容关键词、基础分值编辑
- **公司类型评分**：增删改公司类型及其分数
- **联系方式评分**：邮箱数量阶梯编辑
- **国家权重**：增删改国家及其优先级分数
- **优先级规则**：A/B/C/D 档位阈值编辑
- **JSON 预览**：展开查看完整配置内容
- **导航离开提示**：未保存时弹出确认
- **保存反馈**：Toast 通知 + 全链路缓存清理

#### ④ 产品评审报告

新增 `产品评审报告-V2.7.md`，从产品经理视角对项目进行完整审评。

---

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/api/customers.py` | **新建** |
| `app/api/discovery.py` | **新建** |
| `app/api/sync.py` | **新建** |
| `app/api/config.py` | **新建** — 配置管理系统 API |
| `app/api/__init__.py` | 重写 — 路由器聚合（+config） |
| `app/api/routes.py` | 重写 — 薄兼容层 |
| `app/templates/config.html` | **新建** — 配置编辑器页面 |
| `app/services/keyword_analyzer.py` | 重写 — 从配置文件读取关键词 |
| `app/services/scoring_engine.py` | 修改 — 新增 `invalidate_config_cache()` |
| `main.py` | 修改 — 导入路径 + `/config` 路由 + 版本号 V2.8 |
| `app/templates/index.html` | 修改 — 前端健壮性 + 导航栏加配置入口 |
| `app/templates/discovery.html` | 修改 — 导航栏加配置入口 |
| `app/templates/detail.html` | 修改 — 导航栏加配置入口 |
| `README.md` | 修改 — 版本号更新 |
| `CHANGELOG.md` | 修改 — 本次更新日志 |
| `产品评审报告-V2.7.md` | **新增** |
| `CHANGELOG.md` | 修改 — 本次更新日志 |
| `产品评审报告-V2.7.md` | **新增** |

---
## v2.7.1（2026-06-19）

### 🔧 业务逻辑 & 安全修复

#### ① SSL 验证配置化

`website_scraper.py` 和 `similar_company_finder.py` 中硬编码的 `verify=False`（禁用 SSL 证书验证）改为由环境变量 `SCRAPE_VERIFY_SSL=true` 控制，默认仍为关闭（兼容既有抓取行为），安全敏感场景可开启。

#### ② 去重性能优化

`deduplication.py` 的 `find_existing_customer()` 在公司名匹配时从加载全表改为 Token 预过滤（SQL LIKE + limit 50），大幅减少内存占用和扫描时间。

#### ③ 评分配置缓存

`scoring_engine.py` 的 `_load_config()` 和 `_load_country_weights()` 添加 `@lru_cache`，首次读取后缓存到内存，批量分析时不再重复读磁盘。

#### ④ 发现列表添加分页

`/api/discovery/discovered-customers` 接口新增 `page`/`page_size` 参数，前端表格下方新增上一页/下一页分页控件，筛选变更时重置到第一页。

#### ⑤ 修复 JSON 解析异常

`search_task_service.py` 中 `json.loads(task.expanded_keywords)` 添加 `try/except` 保护，损坏数据触发自动重新扩展而非任务崩溃。

#### ⑥ 同步导入主键安全

`/api/sync/import` 导入 search_tasks 时不再显式指定 `id`，改为按 `(country, keyword)` 业务键去重，避免 PostgreSQL 序列冲突。

---

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/website_scraper.py` | 修改 — SSL 验证环境变量化 |
| `app/services/similar_company_finder.py` | 修改 — SSL 验证环境变量化 |
| `app/services/deduplication.py` | 修改 — Token 预过滤优化 |
| `app/services/scoring_engine.py` | 修改 — 添加 lru_cache |
| `app/services/search_task_service.py` | 修改 — JSON 解析异常保护 |
| `app/api/routes.py` | 修改 — 发现列表分页 + sync 导入主键安全 |
| `app/templates/discovery.html` | 修改 — 分页控件 |
| `CHANGELOG.md` | 修改 — 本次更新日志 |

---
## v2.7.0（2026-06-19）

### 🔧 修复 & 优化

#### ① 统一搜索任务主循环的去重逻辑

**问题**：`run_search_task()` 主循环使用简单的 `Customer.website.ilike(f"%{domain}%")` 进行域名模糊匹配去重，而 `_auto_analyze_and_save()` 已使用统一的 `deduplication.find_existing_customer()`。两处去重逻辑不一致，导致某些场景下去重失效。

**改进**：
- `run_search_task()` 主循环的去重改为调用 `find_existing_customer(db, domain, company_title)`，实现域名精确匹配 + 公司名标准化匹配双重保障
- 发现已存在客户时合并发现关键词（而非简单跳过），与 `_auto_analyze_and_save()` 行为一致
- `analyzed_companies` 计数器仍然递增（已存在的客户也算"已处理"）

#### ② 任务日志写入功能

**问题**：SearchTask 模型的 `task_log` 字段已在 v2.6 添加，但 `run_search_task()` 全程未写入任何日志，前端「查看执行日志」按钮始终显示"暂无日志记录"。

**改进**：
- 新增 `_append_task_log(task, type_, msg)` 辅助函数，追加结构化日志到 `task_log` 字段
- 在任务全生命周期关键节点写入日志：
  - ✅ 任务启动（含国家/关键词）
  - ✅ AI关键词扩展完成（含扩展数量）
  - ✅ 开始搜索每个关键词
  - ✅ 搜索缓存命中/搜索完成（含结果条数）
  - ✅ 过滤非企业官网结果
  - ✅ 跳过重复客户（合并关键词）
  - ✅ 分析失败（含失败原因）
  - ✅ 用户停止信号
  - ✅ 任务异常终止
  - ✅ 任务成功完成（含统计汇总）
- 每条日志包含时间戳 + 类型图标（ℹ️信息/✅成功/⚠️警告/❌错误）

#### ③ 前端版本号统一

main.py、index.html、discovery.html 中的版本号标记分别显示 V2.0 / V2.2，全部统一为 V2.7。

#### ④ 代码清理

移除 `app/api/routes.py` 中 `keyword_analyzer` 和 `scoring_engine` 的重复导入。

---

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/search_task_service.py` | 修改 — 统一去重逻辑 + 添加任务日志写入 |
| `main.py` | 修改 — 版本号 V2.0 → V2.7 |
| `app/templates/index.html` | 修改 — 版本号 V2.2 → V2.7 |
| `app/templates/discovery.html` | 修改 — 版本号 V2.0 → V2.7 |
| `app/api/routes.py` | 修改 — 移除重复导入 |
| `CHANGELOG.md` | 修改 — 本次更新日志 |

---
## v2.6.0（2026-06-19）

### 三大改进 + 数据同步

#### ① 去重逻辑强化（搜索发现/Excel导入/相似客户扩展）

**问题**：搜索发现每次创建新客户从不查重，同一个公司被不同关键词搜到会重复入库（674个客户中有大量重复）。

**改进**：

**新增 `app/services/deduplication.py`**
- `normalize_company_name()` — 标准化公司名（去 Inc./Ltd./S.A. de C.V./GmbH 等法律后缀，去停用词）
- `is_similar_name()` — 判断公司名相似度（标准化相等 / 包含关系）
- `find_existing_customer()` — 综合查重（域名精确匹配 → 公司名模糊匹配）

**修改三个入口：**

| 入口 | 之前 | 之后 |
|------|------|------|
| 搜索发现 `search_task_service.py` | 每次创建新记录 | 先查域名+公司名，已存在则合并关键词 |
| Excel导入 `excel_importer.py` | 仅精确匹配公司名 | 域名 + 标准化名双重查重 |
| 相似客户 `similar_company_finder.py` | 仅搜索结果内去重 | 额外排除数据库中已有客户 |

**多语言支持验证：** 相似客户搜索时，种子公司关键词会自动翻译为目标国家本地语言（如 Mexico → 西班牙语），大幅提升非英语国家的匹配精度。

---

#### ② 自动化测试套件（129个测试）

**新增完整测试目录 `tests/`：**

```
tests/
├── test_scoring_engine.py      # 五维评分（29测试）
├── test_email_extractor.py     # 邮箱提取（16测试）
├── test_keyword_analyzer.py    # 关键词分析（15测试）
├── test_url_normalizer.py      # 网址标准化（14测试）
├── test_company_filter.py      # 黑名单过滤（27测试）
├── test_deduplication.py       # 去重工具（22测试）
└── conftest.py
```

覆盖全部核心纯逻辑模块，不依赖外部 API。运行方式：
```bash
source venv/bin/activate && pytest tests/ -v
```

---

#### ③ 数据库支持 PostgreSQL

通过 `DATABASE_URL` 环境变量切换：
```bash
# SQLite（默认，无需配置）
python3 main.py

# PostgreSQL
export DATABASE_URL=postgresql://user:pass@host/dbname
python3 main.py
```

---

#### ④ 多设备数据同步（网盘同步）

**新增同步 API：**

| API | 说明 |
|-----|------|
| `GET /api/sync/export` | 导出全部数据为 JSON（含缓存） |
| `POST /api/sync/import` | 导入数据，自动去重 |

**新增 `sync.sh` — 一键同步脚本：**
```bash
# 设备A：导出到 iCloud
./sync.sh export ~/Library/Mobile\ Documents/com~apple~CloudDocs/TradeData

# 设备B：从 iCloud 导入（自动去重）
./sync.sh import ~/Library/Mobile\ Documents/com~apple~CloudDocs/TradeData
```

支持 iCloud / Dropbox / Google Drive / USB 等多种传输方式，数据含客户信息 + 搜索缓存 + 官网缓存 + AI分析缓存，导入后不消耗额外 API 配额。

---

#### ⑤ 其他修复

- 修复 `SearchTask` 模型缺少 `task_log` 字段导致的 500 错误
- 弃用 `@app.on_event("startup")`，改用 FastAPI 推荐的 `lifespan` 模式

---

### 涉及文件

| 文件 | 操作 |
|------|------|
| `app/services/deduplication.py` | **新增** |
| `app/api/routes.py` | 修改 — 加 sync export/import + 去重工具导入 |
| `app/services/search_task_service.py` | 修改 — 搜索入库前去重 |
| `app/services/excel_importer.py` | 修改 — 导入前去重增强 |
| `app/services/similar_company_finder.py` | 修改 — 排除已有客户 + 本地语言相似搜索 |
| `app/database.py` | 修改 — PostgreSQL 支持 + search_tasks.task_log |
| `main.py` | 修改 — lifespan 替代 on_event |
| `requirements.txt` | 修改 — 加 pytest |
| `tests/` | **新增** — 7个文件，129个测试 |
| `sync.sh` | **新增** — 一键同步脚本 |
| `CHANGELOG.md` | 修改 — 本次更新日志 |

---
## v2.5.0（2026-06-16）

### 新增：相似客户扩展（种子客户扩展）

基于公司网址的相似客户扩展模块（V1简化版）。用户输入一个目标公司网址后，系统自动分析该公司业务内容，并在指定国家范围内搜索相似公司。

#### 工作流程

```
输入: https://example-water.com + Mexico
  ↓
抓取官网 → LLM提取行业/产品/关键词
  ↓
生成搜索组合（industry+country, product+country, keyword+companies+country）
  ↓
搜索引擎并发查询 → 去重过滤 → 规则相似度评分
  ↓
输出 Top 50 相似客户（含相似度评分）
```

#### 相似度评分规则

| 维度 | 权重 | 说明 |
|------|------|------|
| 关键词匹配 | 60% | 种子公司关键词在搜索结果标题/摘要中的命中率 |
| 行业一致性 | 30% | 行业词在搜索结果中的匹配度 |
| 内容相似度 | 10% | 是否含 company/service/supplier 等企业标识词 |

#### 新增文件

| 文件 | 说明 |
|------|------|
| `app/services/similar_company_finder.py` | 核心服务：官网抓取→LLM提取→搜索→评分→排序，完整串联5个步骤 |

#### 修改文件

| 文件 | 修改内容 |
|------|----------|
| `app/api/routes.py` | 新增 `POST /api/discovery/similar-companies` 接口 |
| `app/templates/discovery.html` | 新增「相似客户扩展」卡片（输入框+进度条+结果表格+种子信息展示） |

---
## v2.2.3（2026-06-12）

### 新增：Tavily 搜索引擎支持

支持 Tavily API 作为 Google 搜索替代后端，通过环境变量动态切换。

**新增文件：**

| 文件 | 说明 |
|------|------|
| `app/services/tavily_discovery.py` | Tavily 搜索客户端，调用 `POST /search` 接口，支持分页去重 |

**修改文件：**

| 文件 | 修改内容 |
|------|----------|
| `app/services/google_discovery.py` | 重构为统一入口：`search_google()` 根据 `SEARCH_ENGINE` 环境变量或自动检测选择 SerpAPI / Tavily 实现；原有 SerpAPI 逻辑保留为内部函数 |
| `README.md` | 环境变量表新增 `TAVILY_API_KEY` 和 `SEARCH_ENGINE`，增加搜索引擎选择说明 |

**切换方式（三种）：**

```bash
# 1. 自动检测（优先 Tavily）
set TAVILY_API_KEY=tvly-your-key

# 2. 强制指定
set SEARCH_ENGINE=tavily
set TAVILY_API_KEY=tvly-your-key

# 3. 使用 SerpAPI（默认）
set SEARCH_ENGINE=serpapi
set SERPAPI_API_KEY=your-key
```

---
## v2.2.2（2026-06-12）

### 新增：客户评级、多字段搜索、数据库自动迁移

#### ① 客户自定义评级（重要性标记）

**问题描述：** 用户可以标记跟进状态，但缺乏一个独立于 AI 评分的「自定义重要性」标记。业务员想结合自己的判断给客户打星，区分哪些是自己认为重要的客户。

**改进内容：**

| 层面 | 修改 |
|------|------|
| **数据层** `database.py` | Customer 模型新增 `star_rating` 字段（Integer, 0=未评级, 1-5星），`init_db` 自动迁移添加该列 |
| **API** `routes.py` | 列表/详情接口返回 `star_rating`；`follow-up` 接口新增 `star_rating` 参数，保存时一并提交 |
| **列表页** `index.html` | 表头新增「评级」列，每行显示 ⭐ 星星图标（实心=已评级，空心=未评级） |
| **详情页** `detail.html` | 跟进记录区新增「客户评级」下拉（未评级 / 1星 ~ 5星） |

#### ② 多字段搜索增强

**问题描述：** 搜索框只能搜公司名，输入网址或邮箱找不到任何结果。

**改进内容：**

`app/api/routes.py` — `list_customers` 接口的搜索逻辑从仅匹配 `company_name` 改为 `OR` 匹配三个字段：
- `company_name`（公司名称）
- `website`（官网网址）
- `emails`（邮箱内容，JSON字符串模糊匹配）

现在输入公司名、网址片段或邮箱都能搜到对应的客户。

#### ③ 数据库自动迁移（Bug修复）

**问题描述：** v2.2.1 新增了 6 个字段后，已有的 `customers.db` 文件不会自动加列，运行时报错 `no such column: customers.status`。

**改进内容：**

`app/database.py` — `init_db()` 新增 `_migrate_add_column()` 函数，每次启动时检查 `customers` 表的实际列清单，发现缺失的列自动执行 `ALTER TABLE ADD COLUMN`。支持的自动迁移列：
- `status`、`follow_up_date`、`notes`
- `scrape_status`、`ai_status`、`fail_reason`
- `star_rating`

重启即可自动补齐缺失列，无需手动操作数据库。

---

#### 涉及文件

| 文件 | 修改内容 |
|------|----------|
| `app/database.py` | 新增 `star_rating` 字段；`init_db()` 新增自动迁移逻辑 `_migrate_add_column()` |
| `app/api/routes.py` | 搜索改为多字段 OR（公司名/网址/邮箱）；列表/详情返回 `star_rating`；follow-up 接口支持 `star_rating` 参数 |
| `app/templates/index.html` | 表头新增「评级」列，渲染 ⭐ 星星图标 |
| `app/templates/detail.html` | 跟进记录区新增客户评级下拉；saveFollowUp 提交 `star_rating` |

---
## v2.2.1（2026-06-12）

### 新增：客户跟进状态管理 & 抓取失败可视化 & 局部重试

基于 V2.2 产品改进文档的两个高优先级方向，实现了 MVP 版本。

---

#### 方向① 客户跟进状态管理

**问题描述：** 系统只能「发现」和「分析」客户，但业务员无处记录跟进进度（如已发邮件、已回复、无效线索等），用完就关，没有复访动机。

**改进目标：** 让系统从「一次性分析工具」升级为「持续使用的客户管理平台」。

**数据层 — `app/database.py`**

Customer 模型新增三个字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| `status` | String(20) | 跟进状态枚举：待联系（默认）/ 已发邮件 / 已回复 / 无效线索 / 成单 |
| `follow_up_date` | Date | 下次跟进日期 |
| `notes` | Text | 跟进备注文本 |

**后端 API — `app/api/routes.py`**

- `list_customers` 新增 `status` 查询参数，支持按跟进状态筛选
- 列表接口和详情接口均返回 `status` / `follow_up_date` / `notes` 字段
- 新增 `POST /api/customers/{id}/follow-up` 接口：更新跟进状态、日期、备注

**前端 — `app/templates/index.html`（客户列表页）**

- 表头新增「状态」列，每行显示带色块的状态标签（待联系=灰色 / 已发邮件=蓝色 / 已回复=绿色 / 无效线索=黑色 / 成单=黄色）
- 筛选栏新增「所有状态」下拉框，支持按状态筛选

**前端 — `app/templates/detail.html`（客户详情页）**

- 新增「跟进记录」卡片区，包含：跟进状态下拉 + 下次跟进日期输入 + 备注输入框 + 保存按钮
- 保存成功后显示绿色提示「已保存」，2秒后自动消失

---

#### 方向② 抓取失败可视化 & 局部重试

**问题描述：** 分析链路（搜索→抓取→AI分析→评分）较长，每一步都可能失败，但用户看到的结果都是「空数据」——分不清到底是真的没有数据，还是中途出错。

**改进目标：** 让数据状态对用户透明，支持局部重试，不需要重跑整个任务。

**数据层 — `app/database.py`**

Customer 模型新增三个字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| `scrape_status` | String(20) | 官网抓取状态：success / failed / partial / skipped |
| `ai_status` | String(20) | AI分析状态：success / failed / skipped |
| `fail_reason` | String(500) | 失败原因描述（如超时、反爬、API错误等） |

**后端分析流程写入状态 — `app/services/search_task_service.py`**

`_auto_analyze_and_save()` 中：
- 官网缓存命中 → `scrape_status=success`
- 官网抓取成功 → `scrape_status=success`
- 官网抓取失败 → `scrape_status=failed` + `fail_reason="官网抓取失败（网站可能无法访问或反爬）"`，标记已分析后安全返回
- AI分析成功 → `ai_status=success`
- AI分析失败 → `ai_status=failed` + `fail_reason="AI分析失败（API可能超时）"`

**后端 API — `app/api/routes.py`**

- `analyze_single` 分析过程中写入 `scrape_status` / `ai_status` / `fail_reason`
- 列表和详情接口返回上述状态字段
- 新增 `POST /api/customers/{id}/re-scrape`：重新抓取官网 + 重跑邮箱提取/关键词分析/评分，保留已有AI结果
- 新增 `POST /api/customers/{id}/re-analyze`：仅重新调用DeepSeek AI分析 + 重算评分，不重新抓取

**前端 — `app/templates/index.html`（客户列表页）**

- 来源列后方显示抓取状态图标（✅成功 / ❌失败 / ⚠️部分）+ AI状态图标（🧠成功 / 💀失败 / ⏭️跳过）
- 操作按钮组新增「重新抓取」和「重新AI分析」两个独立按钮（分别调用不同API）
- 鼠标悬停在状态图标上时通过 `title` 属性显示失败原因

**前端 — `app/templates/detail.html`（客户详情页）**

- 操作栏增加「重新抓取」「重新AI分析」按钮
- 基本信息区在发现来源标签旁显示状态图标（抓取成功/失败、分析成功/失败）

---

#### 涉及文件

| 文件 | 修改类型 |
|------|----------|
| `app/database.py` | Customer 模型新增 6 个字段（status/follow_up_date/notes/scrape_status/ai_status/fail_reason） |
| `app/api/routes.py` | 新增 3 个接口（跟进更新/重新抓取/重新分析），列表/详情接口新增状态字段返回，支持 status 筛选 |
| `app/services/search_task_service.py` | `_auto_analyze_and_save` 中写入 scrape_status/ai_status/fail_reason |
| `app/templates/index.html` | 新增状态列+状态筛选+状态图标+重新抓取/重新分析按钮 |
| `app/templates/detail.html` | 新增跟进记录区+状态图标+重新抓取/重新分析按钮 |

---
## v2.2.0（2026-06-12）

### 新增：多语言搜索支持

#### 问题描述

搜索非英语国家（如 Poland、Spain）时，即使输入英文关键词+国家名，Google 搜索结果仍然以美国/英语公司为主。根本原因是：关键词是英文的，搜索参数（hl/lr/cr）也未限制到目标国家语言，导致 Google 优先返回英语世界的结果。

例如：搜索 "Poland" + "wastewater treatment" → 结果全是美国公司。

#### 修改方案

改造整个搜索链路，使系统能根据目标国家自动使用本地语言进行搜索：

1. **创建国家→语言映射表** — 覆盖 60+ 国家，精确映射每个国家的搜索语言和 Google 参数
2. **AI 关键词扩展增加多语言支持** — 输入英文关键词，AI 一次性完成翻译+扩展，生成目标国家语言的关键词列表
3. **SerpAPI 搜索增加国家/语言限制** — 设置 hl（界面语言）、lr（语言限制）、cr（国家限制）三个参数

#### 改造后的工作流

```
输入: 国家="Poland", 关键词="wastewater treatment"
  ↓
AI 翻译+扩展为波兰语关键词（一次API调用）:
["oczyszczalnia ścieków", "przetwarzanie ścieków", ...]
  ↓
SerpAPI 搜索:
hl=pl, lr=lang_pl, cr=countryPL, gl=pl
  ↓
结果: 波兰本地企业
```

#### 新增文件

| 文件 | 说明 |
|------|------|
| `app/services/country_language_map.py` | 国家→语言映射表（60+国家，含西班牙语、波兰语、阿拉伯语、法语、德语、俄语、日语等） |

#### 修改文件

| 文件 | 修改内容 |
|------|----------|
| `app/services/keyword_expander.py` | `expand_keywords()` 新增 `country` 参数，非英语国家自动使用本地语言扩展 |
| `app/services/google_discovery.py` | 移除旧的 `_get_country_code()` 映射表，改用 `country_language_map`；`_fetch_via_serpapi()` 新增 hl/lr/cr 多语言参数 |
| `app/services/search_task_service.py` | 调用 `expand_keywords` 时传入 `country` |
| `app/api/routes.py` | 预览关键词 API 新增 `country` 参数 |
| `app/templates/discovery.html` | 预览关键词时传入 country，结果显示语言提示 |

#### 支持的语言及对应国家

| 语言 | 覆盖国家 |
|------|----------|
| 西班牙语 | Spain、Mexico、Argentina、Chile、Colombia 等 20 个西语国家 |
| 波兰语 | Poland |
| 阿拉伯语 | Saudi Arabia、UAE、Qatar、Kuwait、Egypt 等 18 个阿拉伯国家 |
| 法语 | France、Belgium、Morocco、Algeria、Tunisia 等 |
| 德语 | Germany、Austria |
| 意大利语 | Italy |
| 葡萄牙语 | Portugal、Brazil、Angola、Mozambique |
| 俄语 | Russia、Kazakhstan、Belarus 等 |
| 日语 | Japan |
| 韩语 | South Korea |
| 土耳其语 | Turkey |
| 泰语 | Thailand |
| 越南语 | Vietnam |
| 中文 | China、Taiwan、Hong Kong |
| 英语（增加国家限制） | UK、Australia、Canada、India、Singapore 等（保持英文但限制国家，不再搜到美国公司） |

---
## v2.0.1（2026-06-06）

### 🛠 修复：停止任务按钮无响应问题

#### 问题描述

点击发现页面的「停止任务」按钮时，页面没有任何视觉反馈，且任务不会立即停止。用户会误以为按钮失效。

#### 原因分析

1. **前端缺少视觉反馈**—— `stopSearchTask()` 只是默默发了 POST 请求，没有在界面上显示任何"停止信号已发送"的提示，用户感觉按钮"没反应"。
2. **后端停止检查点不足**—— 停止信号 `_global_stop_flag` 只在 `run_search_task()` 的以下两个位置被检查：
   - 处理每个**扩展关键词**之前
   - 处理每个**搜索结果**之前

   而每个搜索结果（公司）的完整分析流程 `_auto_analyze_and_save()` 内部——包含官网抓取、邮箱提取、关键词分析、**DeepSeek AI 分析**（最耗时，通常 30-60 秒）——完全没有检查停止标志，导致用户点击停止后仍需等待当前公司的 AI 分析完成才能生效。

#### 修改内容

##### 前端 — `app/templates/discovery.html`

- `stopSearchTask()` 函数增加实时反馈：
  - 点击后按钮立即置灰并显示「⏳ 正在停止...」加载动画
  - 状态栏文字立即更新为「正在停止」
  - 3 秒后自动刷新任务状态，以便前端及时反映后端处理结果
  - 请求失败时弹出错误提示

##### 后端 — `app/services/search_task_service.py`

在 `_auto_analyze_and_save()` 内部新增**两处停止信号检查**：

1. **官网爬取完成后、邮箱提取前**（第 265-270 行）
   - 场景：爬取完成但 AI 分析还未开始
   - 行为：保存已爬取的内容，标记公司为已分析，安全返回

2. **DeepSeek AI 分析调用前**（第 288-293 行）
   - 场景：即将进入最耗时的 AI 分析步骤
   - 行为：跳过 AI 分析，直接保存当前已有数据（邮箱、关键词等），标记公司为已分析，安全返回

同时优化了 `run_search_task()` 的主循环：
- 在每次处理新关键词时重置任务状态为 `Running`，避免状态同步问题

#### 预期效果

- 点击「停止任务」后页面立即显示停止状态反馈
- 任务在 2-3 秒内（而非 30-60 秒）停止响应
- 已抓取但未完成 AI 分析的公司数据不会丢失，会以部分分析状态保存到数据库
- 停止后可通过「恢复」按钮继续未完成的搜索任务（断点续跑）

#### 涉及文件

| 文件 | 修改类型 |
|------|----------|
| `app/templates/discovery.html` | 前端交互优化 |
| `app/services/search_task_service.py` | 后端停止逻辑增强 |

---

### 历史版本

- **v3.2.6** —— Firecrawl 智能降级 + 数据同步网页端一键备份 ← 当前版本
- **v3.2.5** —— 官网爬虫 V2 多阶段 URL 发现 + 城市级地图增强 + Bug 修复
- **v3.2.4** —— 客户地理分布地图
- **v3.2.3** —— 前端 JS 模块化重构
- **v3.2.2** —— Prospeo 邮箱发现 + 性能优化
- **v3.2.1** —— 瀑布式邮箱发现 + 搜索引擎运行时切换
- **v3.1.2** —— Hunter × 跟进一体化
- **v3.0.0** —— Hunter.io 邮箱查找集成
- **v2.9.0** —— 并发安全 & 行业解耦 & 集成测试
- **v2.8.0** —— 架构重构 & 前端健壮性 & 配置管理系统
- **v2.7.1** —— SSL 验证配置化 & 去重性能优化 & 评分配置缓存
- **v2.7.0** —— 统一去重 & 任务日志 & 前端版本号统一
- **v2.6.0** —— 去重强化 & 测试套件 & PostgreSQL & 多设备数据同步
- **v2.5.0** —— 相似客户扩展（种子客户）
- **v2.2.3** —— Tavily 搜索引擎支持
- **v2.2.2** —— 客户评级、多字段搜索、数据库自动迁移
- **v2.2.1** —— 客户跟进状态管理 & 抓取失败可视化 & 局部重试
- **v2.2.0** —— 多语言搜索支持
- **v2.0.1** —— 修复：停止任务按钮无响应问题
- **v2.0.0** —— 初始版本：客户发现 + 客户分析 + 客户数据库平台
