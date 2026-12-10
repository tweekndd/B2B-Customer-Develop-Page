"""
全局 AI 伙伴（悬浮窗/宠物）反馈 API 测试

覆盖：
- 上下文清洗（白名单字段、长度截断、换行过滤）
- 情绪映射与兜底文案（带上下文插值，非固定话术）
- 白名单事件校验 / 限流
- AI 成功 / 失败 / 超时三条路径的响应契约（永远 200，不抛异常）
- AI 对话：会话历史累积、单条清洗、会话 ID 校验、限流、重置、失败兜底
"""
import asyncio
import json
import sys
import os
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from app.api import companion  # noqa: E402


class FakeRequest:
    """模拟带 session 的 Request，避免启动完整中间件。"""

    def __init__(self, user_id=1):
        self.session = {"user_id": user_id} if user_id is not None else {}


class _FakeChatResult:
    def __init__(self, content):
        self.content = content


def patch_llm_chat(monkeypatch, responder):
    """把 companion 的 LLM 调用替换为可控假实现。

    responder(messages, user_id) -> str | None | None（抛异常也可）
    """
    class FakeMgr:
        async def chat(self, messages, user_id=None, **kwargs):
            out = responder(messages, user_id)
            if isinstance(out, str):
                return _FakeChatResult(out)
            return out

    monkeypatch.setattr(companion, "get_llm_manager", lambda: FakeMgr())
    # 让配置检查通过（假管理器不读真实配置）
    monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid: {
        "provider": "glm", "model": "m", "base_url": "", "api_key_set": True,
        "source": "user", "model_from_user": True,
    })


# ── 纯逻辑 ──

def test_sanitize_context_whitelist_and_truncate():
    raw = {
        "company": "  Acme   GmbH\n<script>alert(1)</script> ",
        "count": 3,
        "score": 88.5,
        "country": "Germany",
        "evil": "should be dropped",
        "extra": "x" * 200,
    }
    clean = companion._sanitize_context(raw)
    assert "evil" not in clean
    assert clean["count"] == 3
    assert clean["score"] == 88.5
    assert "\n" not in clean["company"]
    assert len(clean["extra"]) <= companion.MAX_FIELD_LEN
    assert clean["company"].startswith("Acme")


def test_sanitize_context_ignores_non_dict():
    assert companion._sanitize_context(None) == {}
    assert companion._sanitize_context("bad") == {}


def test_mood_mapping():
    assert companion._mood_for("email_sent") == "happy"
    assert companion._mood_for("lead_marked_invalid") == "calm"
    assert companion._mood_for("email_found") == "excited"


def test_fallback_text_uses_context():
    a = companion._fallback_text("email_found", {"company": "Acme"})
    b = companion._fallback_text("email_found", {"company": "Globex"})
    assert "Acme" in a
    assert "Globex" in b
    assert a != b  # 带上下文，不是固定话术


def test_fallback_text_default():
    assert companion._fallback_text("unknown", {})


def test_clean_text():
    assert companion._clean_text('  "太棒了！"  ') == "太棒了！"
    assert companion._clean_text("反馈：做得好") == "做得好"
    assert companion._clean_text("第一行\n第二行") == "第一行 第二行"


# ── 限流 ──

def test_rate_limit():
    companion._rl_buckets.clear()
    key = "test-user-rl"
    for _ in range(companion._RL_MAX):
        assert companion._rate_limited(key) is False
    assert companion._rate_limited(key) is True
    companion._rl_buckets.clear()


# ── API 契约 ──

def test_react_rejects_unknown_event(monkeypatch):
    called = {"n": 0}

    async def fake_generate(*a, **k):
        called["n"] += 1
        return "不该被调用"

    monkeypatch.setattr(companion, "_generate", fake_generate)
    resp = asyncio.run(companion.companion_react(
        companion.ReactRequest(event="page_switch", context={}), FakeRequest(999)
    ))
    assert resp.text == ""
    assert resp.fallback is True
    assert called["n"] == 0


def test_react_success(monkeypatch):
    async def fake_generate(*a, **k):
        return "又发了一封邮件，真棒！"
    monkeypatch.setattr(companion, "_generate", fake_generate)
    resp = asyncio.run(companion.companion_react(
        companion.ReactRequest(event="email_marked_sent", context={"company": "Acme"}),
        FakeRequest(1001),
    ))
    assert resp.text == "又发了一封邮件，真棒！"
    assert resp.fallback is False
    assert resp.mood == "happy"


def test_react_fallback_when_ai_none(monkeypatch):
    async def fake_generate(*a, **k):
        return None
    monkeypatch.setattr(companion, "_generate", fake_generate)
    resp = asyncio.run(companion.companion_react(
        companion.ReactRequest(event="email_found", context={"company": "Acme"}),
        FakeRequest(1002),
    ))
    assert "Acme" in resp.text
    assert resp.fallback is True


def test_react_rate_limited_returns_empty(monkeypatch):
    companion._rl_buckets.clear()
    uid = 1003
    async def fake_generate(*a, **k):
        return "不该出现"
    monkeypatch.setattr(companion, "_generate", fake_generate)
    for _ in range(companion._RL_MAX):
        asyncio.run(companion.companion_react(
            companion.ReactRequest(event="email_saved", context={}), FakeRequest(uid)
        ))
    resp = asyncio.run(companion.companion_react(
        companion.ReactRequest(event="email_saved", context={}), FakeRequest(uid)
    ))
    assert resp.fallback is True
    assert resp.text == ""
    companion._rl_buckets.clear()


def test_generate_swallows_timeout(monkeypatch):
    """_generate 内部超时必须被吞掉并返回 None，不向外抛。"""
    async def fake_chat(*a, **k):
        await asyncio.sleep(10)

    class FakeManager:
        def chat(self, *a, **k):
            return fake_chat()

    monkeypatch.setattr(companion, "get_llm_manager", lambda: FakeManager())
    monkeypatch.setattr(companion, "_AI_TIMEOUT", 0.05)
    result = asyncio.run(companion._generate("email_sent", {}, 1))
    assert result is None


# ── AI 对话 ──

def test_chat_clean_message():
    raw = "你好\x00世界\n\n  多行  空格"
    cleaned = companion._clean_chat_message(raw)
    assert "\x00" not in cleaned
    assert "\n" not in cleaned
    assert "  " not in cleaned
    assert "你好" in cleaned and "世界" in cleaned
    assert len(companion._clean_chat_message("x" * 5000)) <= companion._CHAT_MAX_MSG_LEN


def test_chat_invalid_session_id(monkeypatch):
    def responder(messages, uid):
        raise AssertionError("会话非法时不应调用 LLM")
    patch_llm_chat(monkeypatch, responder)
    companion._chat_rl_buckets.clear()
    resp = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="bad id!", message="你好"), FakeRequest(2001)
    ))
    assert resp.fallback is True
    assert "会话标识" in resp.reply


def test_chat_multi_turn_history(monkeypatch):
    captured = {}

    def responder(messages, uid):
        # messages[0] 为 system，其余为历史
        captured["history"] = [dict(m) for m in messages[1:]]
        return "这是回复"

    patch_llm_chat(monkeypatch, responder)
    companion._chat_rl_buckets.clear()
    companion._chat_sessions.clear()

    r1 = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="sess-A", message="第一问"), FakeRequest(2002)
    ))
    assert r1.reply == "这是回复" and r1.fallback is False
    assert [m["role"] for m in captured["history"]] == ["user"]
    assert captured["history"][0]["content"] == "第一问"

    r2 = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="sess-A", message="第二问"), FakeRequest(2002)
    ))
    assert r2.reply == "这是回复"
    # 第二轮应带上第一轮 user + assistant
    assert [m["role"] for m in captured["history"]] == ["user", "assistant", "user"]
    assert [m["content"] for m in captured["history"]] == ["第一问", "这是回复", "第二问"]

    # 不同会话互不干扰
    asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="sess-B", message="另一会话"), FakeRequest(2002)
    ))
    assert len(captured["history"]) == 1


def test_chat_history_cap(monkeypatch):
    patch_llm_chat(monkeypatch, lambda messages, uid: "ok")
    companion._chat_rl_buckets.clear()
    companion._chat_sessions.clear()
    for i in range(companion._CHAT_MAX_TURNS + 6):
        asyncio.run(companion.companion_chat(
            companion.ChatRequest(session_id="cap-sess", message=f"m{i}"), FakeRequest(2003)
        ))
    stored = companion._chat_sessions["2003:cap-sess"]["messages"]
    assert len(stored) == companion._CHAT_MAX_TURNS


def test_chat_fallback_when_ai_none(monkeypatch):
    patch_llm_chat(monkeypatch, lambda messages, uid: None)
    companion._chat_rl_buckets.clear()
    resp = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="fb-sess", message="你好"), FakeRequest(2004)
    ))
    assert resp.fallback is True
    assert "AI 服务" in resp.reply
    # 兜底不应写入历史
    assert companion._chat_sessions["2004:fb-sess"]["messages"] == []


def test_chat_rate_limit(monkeypatch):
    patch_llm_chat(monkeypatch, lambda messages, uid: "ok")
    companion._chat_rl_buckets.clear()
    uid = 2005
    for _ in range(companion._CHAT_RL_MAX):
        r = asyncio.run(companion.companion_chat(
            companion.ChatRequest(session_id="rl-sess", message="hi"), FakeRequest(uid)
        ))
        assert r.fallback is False
    r = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="rl-sess", message="hi"), FakeRequest(uid)
    ))
    assert r.fallback is True and "太" in r.reply
    companion._chat_rl_buckets.clear()


def test_chat_reset(monkeypatch):
    patch_llm_chat(monkeypatch, lambda messages, uid: "ok")
    companion._chat_rl_buckets.clear()
    companion._chat_sessions.clear()
    asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="reset-sess", message="hi"), FakeRequest(2006)
    ))
    assert "2006:reset-sess" in companion._chat_sessions
    asyncio.run(companion.companion_chat_reset({"session_id": "reset-sess"}, FakeRequest(2006)))
    assert "2006:reset-sess" not in companion._chat_sessions


# ── 配置动态读取 / 错误原因 / 流式 ──

def test_resolve_chat_config_explicit(monkeypatch):
    """对话显式读取用户配置：模型名/接口URL/Key来源必须来自 resolve_config。"""
    from app.llm.config import LLMConfig

    cfg = LLMConfig(
        provider="glm", api_key="k123", base_url="https://my.example.com/v1/chat/completions",
        default_model="glm-4-flash-250414", fallback_models=[],
    )
    # 隔离 DB：本用例只验证主配置读取，不碰宠物专属配置表
    monkeypatch.setattr(companion, "_companion_llm_override", lambda uid, db=None: None)
    with patch.object(companion.get_llm_manager().__class__, "resolve_config_for_user", return_value=cfg):
        meta = companion._resolve_chat_config(7)
    assert meta["model"] == "glm-4-flash-250414"
    assert meta["base_url"] == "https://my.example.com/v1"
    assert meta["api_key_set"] is True
    assert meta["source"] == "user"
    assert meta["model_from_user"] is True


def test_resolve_chat_config_fallback(monkeypatch):
    """未配置用户时回退项目默认模型与环境变量 URL。"""
    from app.llm.config import LLMConfig

    cfg = LLMConfig(provider="glm", api_key="", base_url="", default_model="", fallback_models=[])
    with patch.object(companion.get_llm_manager().__class__, "resolve_config_for_user", return_value=cfg):
        meta = companion._resolve_chat_config(None)
    assert meta["api_key_set"] is False
    assert meta["source"] == "env"
    assert meta["model"]  # 有默认模型
    assert meta["model_from_user"] is False


def test_describe_llm_error_mapping():
    from app.llm import exceptions as e
    assert "401" in companion._describe_llm_error(e.LLMAuthenticationError("x"))
    assert "429" in companion._describe_llm_error(e.LLMRateLimitError("x"))
    assert "5xx" in companion._describe_llm_error(e.LLMModelUnavailableError("x"))
    assert "超时" in companion._describe_llm_error(e.LLMTimeoutError("x"))
    assert "网络" in companion._describe_llm_error(e.LLMConnectionError("x"))


def test_chat_no_key_returns_detailed_error(monkeypatch):
    meta = {"provider": "glm", "model": "m", "base_url": "", "api_key_set": False, "source": "env", "model_from_user": False}
    monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid: meta)
    companion._chat_rl_buckets.clear()
    resp = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="nokey", message="hi"), FakeRequest(3001)
    ))
    assert resp.fallback is True
    assert resp.error and "Key" in resp.error
    assert "AI 设置" in resp.reply


def test_chat_success_returns_meta(monkeypatch):
    meta = {"provider": "glm", "model": "glm-4-flash-250414", "base_url": "https://x/v1", "api_key_set": True, "source": "user", "model_from_user": True}
    patch_llm_chat(monkeypatch, lambda messages, uid: "你好")
    monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid: meta)
    companion._chat_rl_buckets.clear()
    resp = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="meta-sess", message="hi"), FakeRequest(3002)
    ))
    assert resp.fallback is False
    assert resp.meta == meta
    assert resp.error is None


def test_chat_stream_events(monkeypatch):
    """流式端点依次发出 meta / delta / done。"""
    from unittest.mock import patch as _patch

    meta = {"provider": "glm", "model": "glm-4-flash-250414", "base_url": "https://x/v1", "api_key_set": True, "source": "user", "model_from_user": True}
    monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid: meta)
    companion._chat_rl_buckets.clear()

    async def fake_stream(*a, **k):
        for p in ["你", "好", "！"]:
            yield p

    class FakeMgr:
        def chat_stream(self, *a, **k):
            return fake_stream()

    class Req:
        session = {"user_id": 3003}

    async def run():
        with _patch.object(companion, "get_llm_manager", return_value=FakeMgr()):
            resp = await companion.companion_chat_stream(
                companion.ChatRequest(session_id="stream-sess", message="hi"), Req()
            )
            chunks = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8"))
            return "".join(chunks)

    body = asyncio.run(run())
    assert "event: meta" in body
    assert body.count("event: delta") == 3
    assert "event: done" in body
    assert "glm-4-flash-250414" in body


def test_chat_stream_error_detail(monkeypatch):
    """流式出错时 error 事件带详细原因。"""
    from unittest.mock import patch as _patch
    from app.llm.exceptions import LLMAuthenticationError

    meta = {"provider": "glm", "model": "m", "base_url": "", "api_key_set": True, "source": "user", "model_from_user": True}
    monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid: meta)
    companion._chat_rl_buckets.clear()

    async def fake_stream(*a, **k):
        raise LLMAuthenticationError("bad key")
        yield ""  # make it a generator

    class FakeMgr:
        def chat_stream(self, *a, **k):
            return fake_stream()

    class Req:
        session = {"user_id": 3004}

    async def run():
        with _patch.object(companion, "get_llm_manager", return_value=FakeMgr()):
            resp = await companion.companion_chat_stream(
                companion.ChatRequest(session_id="stream-err", message="hi"), Req()
            )
            chunks = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8"))
            return "".join(chunks)

    body = asyncio.run(run())
    assert "event: error" in body
    assert "401" in body


def test_provider_chat_stream_yields_deltas():
    """Provider 层 chat_stream 正确解析 SSE delta.content（用 httpx MockTransport）。"""
    import httpx
    from app.llm.providers.openai_compatible import OpenAICompatibleProvider

    sse = (
        'data: {"choices":[{"delta":{"content":"你"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"好"}}]}\n\n'
        'data: [DONE]\n\n'
    )

    def handler(request):
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(api_key="k", base_url="https://x/v1", default_model="m")
    original = provider_module_get_client = None
    import app.llm.providers.openai_compatible as mod
    original = mod._get_shared_client
    mod._get_shared_client = lambda timeout=60: client

    async def run():
        out = []
        async for piece in provider.chat_stream([{"role": "user", "content": "hi"}], model="m"):
            out.append(piece)
        return out

    try:
        pieces = asyncio.run(run())
        assert pieces == ["你", "好"]
    finally:
        mod._get_shared_client = original
        asyncio.run(client.aclose())


def test_chat_timeout_defaults_are_relaxed():
    """免费模型场景：总超时与流式空闲超时默认值应足够宽松。"""
    assert companion._CHAT_AI_TIMEOUT >= 120, "总超时默认应至少 120 秒"
    assert companion._CHAT_STREAM_IDLE_TIMEOUT >= 60, "流式空闲超时默认应至少 60 秒"
    assert companion._CHAT_STREAM_IDLE_TIMEOUT <= companion._CHAT_AI_TIMEOUT


def _run_stream_to_body(monkeypatch, fake_stream, user_id):
    from unittest.mock import patch as _patch

    meta = {"provider": "glm", "model": "m", "base_url": "", "api_key_set": True,
            "source": "user", "model_from_user": True}
    monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid: meta)
    companion._chat_rl_buckets.clear()

    class FakeMgr:
        def chat_stream(self, *a, **k):
            return fake_stream()

    class Req:
        session = {"user_id": user_id}

    async def run():
        with _patch.object(companion, "get_llm_manager", return_value=FakeMgr()):
            resp = await companion.companion_chat_stream(
                companion.ChatRequest(session_id=f"idle-{user_id}", message="hi"), Req()
            )
            chunks = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk if isinstance(chunk, str) else chunk.decode("utf-8"))
            return "".join(chunks)

    return asyncio.run(run())


def test_chat_stream_idle_timeout_only_triggers_on_real_silence(monkeypatch):
    """持续吐字（间隔小于空闲阈值）不应被误杀；真正沉默才超时。"""
    monkeypatch.setattr(companion, "_CHAT_AI_TIMEOUT", 10.0)
    monkeypatch.setattr(companion, "_CHAT_STREAM_IDLE_TIMEOUT", 0.3)

    async def steady(*a, **k):
        for p in ["慢", "但", "在", "吐", "字"]:
            await asyncio.sleep(0.05)
            yield p

    body = _run_stream_to_body(monkeypatch, steady, 4001)
    assert "event: done" in body, "持续输出应正常完成"
    assert "event: error" not in body
    assert body.count("event: delta") == 5

    async def silent(*a, **k):
        yield "开头"
        await asyncio.sleep(0.8)  # 远超 0.3s 空闲阈值
        yield "不该出现"

    body2 = _run_stream_to_body(monkeypatch, silent, 4002)
    assert "event: error" in body2, "长时间沉默应触发超时"
    assert "超时" in body2
    assert "不该出现" not in body2


# ── AI 宠物专属 LLM 设置（独立于主系统） ──

class _DbUser:
    def __init__(self, uid=1):
        self.id = uid


def _make_mem_db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.database import Base

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    return db, engine


def test_companion_llm_config_defaults_openai(monkeypatch):
    """未配置时默认值遵循 OpenAI 格式；查询不应创建任何行。"""
    from app.llm.config import LLMConfig

    db, engine = _make_mem_db()
    try:
        # 生效回退走主配置解析，隔离真实 DB
        monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid, db=None: {
            "provider": "glm", "model": "glm-4.7-flash", "base_url": "",
            "api_key_set": False, "source": "env", "scope": "env", "model_from_user": False,
        })
        data = companion.get_companion_llm_config(db=db, user=_DbUser(1))
        assert data["defaults"] == {"provider": "openai", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"}
        assert data["config"]["configured"] is False
        assert data["independent"] is True
        # 未保存前不应存在 companion_llm 行
        from app.services import user_config as uc
        assert uc.get_user_api_config(db, 1, "companion_llm") is None
    finally:
        db.close()
        engine.dispose()


def test_companion_llm_save_is_independent_and_masked(monkeypatch):
    """保存写入 companion_llm，独立于主 llm；返回脱敏；删除后回退。"""
    from app.services import user_config as uc

    db, engine = _make_mem_db()
    try:
        monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid, db=None: {
            "provider": "openai", "model": "gpt-4o-mini", "base_url": "https://api.openai.com/v1",
            "api_key_set": True, "source": "user", "scope": "companion", "model_from_user": True,
        })
        req = companion.CompanionLLMConfigRequest(
            provider="openai", base_url="https://api.openai.com/v1",
            api_key="sk-secret-123456", model="gpt-4o-mini",
        )
        res = companion.save_companion_llm_config(req, db=db, user=_DbUser(1))
        assert res["config"]["api_key_set"] is True
        assert "sk-secret-123456" not in json.dumps(res, ensure_ascii=False)  # 不返回明文

        row = uc.get_user_api_config(db, 1, "companion_llm")
        assert row is not None
        assert row.default_model == "gpt-4o-mini"
        assert uc.decrypt_secret(row.api_key) == "sk-secret-123456"
        # 主系统 LLM 配置不受影响
        assert uc.get_user_api_config(db, 1, "llm") is None

        # 留空 Key 再保存：保留已存密钥
        req2 = companion.CompanionLLMConfigRequest(
            provider="openai", base_url="https://api.openai.com/v1", api_key="", model="gpt-4o",
        )
        res2 = companion.save_companion_llm_config(req2, db=db, user=_DbUser(1))
        assert res2["config"]["default_model"] == "gpt-4o"
        row = uc.get_user_api_config(db, 1, "companion_llm")
        assert uc.decrypt_secret(row.api_key) == "sk-secret-123456"

        res3 = companion.delete_companion_llm_config(db=db, user=_DbUser(1))
        assert res3["config"]["configured"] is False
        assert uc.get_user_api_config(db, 1, "companion_llm") is None
    finally:
        db.close()
        engine.dispose()


def test_companion_llm_override_reads_pet_row():
    """_companion_llm_override 从 companion_llm 行解析出完整配置。"""
    from app.services import user_config as uc

    db, engine = _make_mem_db()
    try:
        uc.set_user_api_config(
            db, 2, "companion_llm",
            api_key="sk-pet", base_url="https://api.openai.com/v1",
            provider="openai", default_model="gpt-4o-mini", enabled=True,
        )
        cfg = companion._companion_llm_override(2, db=db)
        assert cfg is not None
        assert cfg.api_key == "sk-pet"
        assert cfg.provider == "openai"
        assert cfg.default_model == "gpt-4o-mini"
        # 无行 / 无 user_id 时返回 None
        assert companion._companion_llm_override(999, db=db) is None
        assert companion._companion_llm_override(None) is None
    finally:
        db.close()
        engine.dispose()


def test_chat_passes_companion_config_to_manager(monkeypatch):
    """scope=companion 时，对话必须把宠物配置显式传给 LLM 管理器。"""
    from app.llm.config import LLMConfig

    pet_cfg = LLMConfig(
        provider="openai", api_key="sk-pet", base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini", fallback_models=[],
    )
    captured = {}

    class FakeMgr:
        async def chat(self, messages, user_id=None, **kwargs):
            captured["config"] = kwargs.get("config")
            return _FakeChatResult("你好")

    monkeypatch.setattr(companion, "_resolve_chat_config", lambda uid: {
        "provider": "openai", "model": "gpt-4o-mini", "base_url": "https://api.openai.com/v1",
        "api_key_set": True, "source": "user", "scope": "companion", "model_from_user": True,
    })
    monkeypatch.setattr(companion, "_companion_llm_override", lambda uid, db=None: pet_cfg)
    monkeypatch.setattr(companion, "get_llm_manager", lambda: FakeMgr())
    companion._chat_rl_buckets.clear()

    resp = asyncio.run(companion.companion_chat(
        companion.ChatRequest(session_id="pet-cfg", message="hi"), FakeRequest(4010)
    ))
    assert resp.fallback is False
    assert captured["config"] is pet_cfg
    assert captured["config"].default_model == "gpt-4o-mini"
