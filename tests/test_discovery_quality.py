import asyncio

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, Customer, SearchTask
from app.services import search_task_service as discovery
from app.services.company_filter import filter_search_results
from app.services.glm_analyzer import verified_company_name
from app.services.google_discovery import _search_via_serpapi


def run_async(coroutine):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coroutine)
    finally:
        loop.close()


def test_editorial_page_does_not_exclude_company_domain():
    results = [
        {"website": "https://acme.example/de/stellenangebote/engineer", "title": "Engineer"},
        {"website": "https://acme.example/news/new-product", "title": "New product"},
        {"website": "https://acme.example/products/pumps", "title": "Pump products"},
        {"website": "https://local.reuters.com/features", "title": "Feature"},
    ]
    assert filter_search_results(results) == [results[2]]


def test_company_name_requires_quote_from_website():
    website_text = "Official website of Acme Pump GmbH.\nWe supply industrial pumps."
    result = {"company_name": "Acme Pump GmbH", "company_name_evidence": "Official website of Acme Pump GmbH."}
    assert verified_company_name(result, website_text) == "Acme Pump GmbH"
    assert verified_company_name({**result, "company_name": "Another company"}, website_text) == ""
    assert verified_company_name(result, "Unrelated page") == ""
    footer = "© 2026 Acme Pump GmbH. All rights reserved."
    footer_result = {**result, "company_name_evidence": footer}
    assert verified_company_name(footer_result, "Product details " * 500 + "\n" + footer) == "Acme Pump GmbH"


def test_serpapi_honors_depth_beyond_first_fifty_results(monkeypatch):
    offsets = []

    async def fetch(query, country, hl, lr, cr, start, **kwargs):
        offsets.append(start)
        return [{"website": f"https://company{i}.example"} for i in range(start, start + 10)]

    monkeypatch.setenv("SERPAPI_API_KEY", "stub")
    monkeypatch.setattr("app.services.google_discovery._fetch_serpapi", fetch)
    monkeypatch.setattr("app.services.google_discovery.SEARCH_INTERVAL", 0)
    results = run_async(_search_via_serpapi("pumps", "Germany", 65, api_key="stub"))
    assert len(results) == 65
    assert offsets == list(range(0, 70, 10))


def test_task_filters_deduplicates_and_saves_evidenced_names(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    open_db = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(discovery, "SessionLocal", open_db)
    monkeypatch.setattr(discovery, "get_search_config", lambda *args: {"engine": "serpapi"})
    queried = []
    scraped = []

    async def expand(*args, **kwargs):
        return ["pumps"]

    async def search(*, keyword, **kwargs):
        queried.append(keyword)
        return [
            {"website": "https://acme.example/news/launch", "title": "Launch"},
            {"website": "https://acme.example/products", "title": "Same search title"},
            {"website": "https://www.acme.example/about", "title": "About"},
            {"website": "https://other.example/products", "title": "Same search title"},
        ]

    async def scrape(website):
        scraped.append(website)
        return "Official website of Acme Pumps GmbH." if "acme" in website else "Our industrial products"

    async def analyze(website_text, **kwargs):
        return {"company_name": "Acme Pumps GmbH", "company_name_evidence": "Official website of Acme Pumps GmbH."}

    monkeypatch.setattr(discovery, "expand_keywords", expand)
    monkeypatch.setattr(discovery, "search_google", search)
    monkeypatch.setattr(discovery, "scrape_website", scrape)
    monkeypatch.setattr(discovery, "analyze_company", analyze)
    with open_db() as db:
        task = SearchTask(country="Germany", keyword="pumps", search_depth=60, status="Pending")
        db.add(task)
        db.commit()
        task_id = task.id

    run_async(discovery.run_search_task(task_id))

    with open_db() as db:
        task = db.get(SearchTask, task_id)
        assert task.status == "Completed"
        assert task.found_websites == task.new_companies == 2
        assert {customer.company_name for customer in db.query(Customer)} == {"Acme Pumps GmbH", "other.example"}
    assert len(scraped) == 2
    assert len(queried) == 6  # Initial query + one bounded pass of five buyer angles.
