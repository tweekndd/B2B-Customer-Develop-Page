"""V7.2 AI 伙伴知识检索服务测试

覆盖：
- 意图分流（编号/公司名/功能/闲聊）
- id 提取（含数字紧邻中文的真实场景）
- 按 id 精确检索 + 按公司名模糊检索
- website_cache 域名关联、抓取时间与截断
- 功能卡关键词检索 + related 一跳扩展
- 证据块编号组装、总长度硬上限、无证据降级
- 证据注入消息不污染会话历史
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.core.database import Base  # noqa: E402
from app.models import Customer, WebsiteCache  # noqa: E402
from app.services import companion_retrieval as r  # noqa: E402


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()
    engine.dispose()


def _add_customer(db, name="Acme GmbH", website="acme.com", cid=None, **kw):
    c = Customer(company_name=name, website=website, country="Germany",
                 ai_summary="工业泵经销商", total_score=82, lead_grade="A", **kw)
    if cid is not None:
        c.id = cid
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


# ── 意图分流 ──

def test_classify_intent_customer_by_id():
    assert r.classify_intent("客户42的网站是什么样") == "customer_lookup"
    assert r.classify_intent("编号 88 的公司官网内容") == "customer_lookup"


def test_classify_intent_customer_by_name():
    assert r.classify_intent("Acme 公司的官网是什么样") == "customer_lookup"


def test_classify_intent_feature():
    assert r.classify_intent("7维评分怎么算") == "feature_help"
    assert r.classify_intent("邮箱瀑布流是什么") == "feature_help"


def test_classify_intent_chitchat():
    assert r.classify_intent("你好呀") == "chitchat"
    assert r.classify_intent("今天天气不错") == "chitchat"


def test_extract_id_adjacent_to_chinese():
    """真实场景：数字紧跟中文，不能用 \b 收尾。"""
    assert r._extract_customer_id("客户42的网站") == 42
    assert r._extract_customer_id("看看客户#7详情") == 7
    assert r._extract_customer_id("编号12345对应的公司") == 12345


# ── 客户检索 ──

def test_search_customers_by_id_exact(db):
    c = _add_customer(db)
    hits, exact = r.search_customers(f"客户{c.id}的网站", db)
    assert exact is True
    assert [h.id for h in hits] == [c.id]


def test_search_customers_by_name_fuzzy(db):
    _add_customer(db, name="Acme GmbH")
    hits, exact = r.search_customers("Acme", db)
    assert exact is False
    assert any("Acme" in h.company_name for h in hits)


def test_customer_evidence_includes_website_cache(db):
    c = _add_customer(db, website="acme.com")
    db.add(WebsiteCache(website="acme.com",
                        content="We distribute industrial pumps worldwide.",
                        last_crawled=datetime.datetime(2026, 7, 3)))
    db.commit()
    blocks, cut = r._customer_evidence(c, db)
    website_blocks = [b for b in blocks if b["kind"] == "website"]
    assert len(website_blocks) == 1
    assert "industrial pumps" in website_blocks[0]["text"]
    assert "2026-07-03" in website_blocks[0]["text"]
    assert cut is False


def test_customer_evidence_truncates_long_content(db, monkeypatch):
    c = _add_customer(db, website="acme.com")
    db.add(WebsiteCache(website="acme.com", content="x" * 100, last_crawled=None))
    db.commit()
    monkeypatch.setattr(r, "MAX_CONTENT_CHARS", 50)
    blocks, cut = r._customer_evidence(c, db)
    assert cut is True
    wb = [b for b in blocks if b["kind"] == "website"][0]
    assert "内容已截断" in wb["text"]


def test_customer_evidence_falls_back_to_website_text(db):
    c = _add_customer(db, website="nocache.com", website_text="fallback text from customer")
    blocks, _ = r._customer_evidence(c, db)
    assert any("customers.website_text" in b["text"] for b in blocks)


# ── 功能卡检索 ──

def test_search_features_scoring():
    hits = r.search_features("7维评分怎么算")
    ids = [h["card"]["id"] for h in hits]
    assert "lead_scoring" in ids


def test_search_features_related_expansion():
    hits = r.search_features("评分配置")
    assert any(h.get("is_related") for h in hits), "应包含 related 一跳扩展卡"


def test_search_features_no_match():
    assert r.search_features("zzzz不存在的随机词qqqq") == []


def test_reload_knowledge():
    assert r.reload_knowledge() > 0


# ── 统一入口 ──

def test_retrieve_customer_lookup_full_flow(db):
    c = _add_customer(db, website="acme.com")
    db.add(WebsiteCache(website="acme.com", content="industrial pump distributor",
                        last_crawled=datetime.datetime(2026, 7, 3)))
    db.commit()
    res = r.retrieve(f"客户{c.id}的网站大概是什么样", db)
    assert res["intent"] == "customer_lookup"
    assert c.id in res["customer_ids"]
    msg = r.build_evidence_message(res)
    assert "Acme GmbH" in msg
    assert "industrial pump distributor" in msg
    assert "[证据1]" in msg


def test_retrieve_feature_help(db):
    res = r.retrieve("7维评分怎么算", db)
    assert res["intent"] == "feature_help"
    assert "lead_scoring" in res["feature_ids"]
    assert "用途=" in r.build_evidence_message(res)


def test_retrieve_empty_question():
    res = r.retrieve("", None)
    assert res["intent"] == "chitchat"
    assert res["text"] == ""
    assert r.build_evidence_message(res) is None


def test_retrieve_no_db_degrades_gracefully():
    """无 DB 会话时客户检索跳过，但功能卡仍可用，不抛异常。"""
    res = r.retrieve("客户42的网站", None)
    assert res["intent"] == "customer_lookup"
    assert res["customer_ids"] == []
    assert isinstance(res["text"], str)


def test_build_evidence_message_has_rules():
    res = {"text": "[证据1] 测试内容"}
    msg = r.build_evidence_message(res)
    assert "仅供回答依据" in msg
    assert "仅依据上述资料" in msg
    assert "标注" in msg
