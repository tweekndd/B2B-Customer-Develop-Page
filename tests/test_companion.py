"""
全局 AI 伙伴（悬浮窗/宠物）反馈 API 测试

覆盖：
- 上下文清洗（白名单字段、长度截断、换行过滤）
- 情绪映射与兜底文案（带上下文插值，非固定话术）
- 白名单事件校验 / 限流
- AI 成功 / 失败 / 超时三条路径的响应契约（永远 200，不抛异常）
"""
import asyncio
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from app.api import companion  # noqa: E402


class FakeRequest:
    """模拟带 session 的 Request，避免启动完整中间件。"""

    def __init__(self, user_id=1):
        self.session = {"user_id": user_id} if user_id is not None else {}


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
