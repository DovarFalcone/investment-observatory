from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.db.models import Base, NewsItem, NewsSecurityLink, Security
from app.domain.relevance import core_name, is_relevant, news_subject, parse_aliases
from app.domain.types import NewsArticle
from app.providers.google_rss import GoogleRssNewsProvider
from app.services import news

ALIASES = parse_aliases("EXWM=EWMC|Example Widget; bad ;EMPTY=")


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_core_name_and_aliases() -> None:
    assert core_name("Example Widgets, Inc.") == "Example Widgets"
    assert core_name("Example Partners L.P.") == "Example Partners"
    assert core_name("Company") == "Company"
    assert ALIASES == {"EXWM": ("EWMC", "Example Widget")}


@pytest.mark.parametrize(
    ("symbols", "name", "title", "expected"),
    [
        (["EXWM"], "Example Widget Manufacturing Company Limited", "EWMC sales jump - Wire", True),
        (["EXWM"], "Example Widget Manufacturing Company Limited", "Other Widget Company Limited (OWC34.SA) quote - Wire", False),
        (["ABCD"], "Acme Inc.", "Acme's profit rises - Wire", True),
        (["ABCD"], "Acme Inc.", "Acmeville council meets - Wire", False),
        (["ABCD"], "Acme Inc.", "Rival gains - Acme News", False),
        (["ABCD"], "Acme Inc.", "ABCDX fund update - Wire", False),
        (["XYZ-B"], "Unmentioned Corp", "XYZ.A declares dividend - Wire", True),
        (["Q"], "Unmentioned Corp", "Q rally (NYSE:Q) - Wire", True),
        (["Q"], "Unmentioned Corp", "Fund buys $Q shares - Wire", True),
        (["Q"], "Unmentioned Corp", "Plan Q is ready - Wire", False),
    ],
)
def test_is_relevant(symbols, name, title, expected) -> None:
    assert is_relevant(title, news_subject(symbols, name, ALIASES)) is expected


def test_google_rss_quotes_names_and_drops_unrelated(monkeypatch) -> None:
    items = "".join(
        f"<item><title>{title}</title><link>https://example.test/{n}</link></item>"
        for n, title in enumerate(["Micro Other Inc quote - Wire", "Acme wins order - Wire"])
    )
    queries = []

    def fake_get(url, params, **kwargs):
        queries.append(params["q"])
        body = f"<rss version='2.0'><channel>{items}</channel></rss>"
        return httpx.Response(200, request=httpx.Request("GET", url), text=body)

    monkeypatch.setattr(httpx, "get", fake_get)
    articles = GoogleRssNewsProvider().recent(news_subject(["ABCD", "Q"], "Acme Inc.", {}))
    assert queries == ['("ABCD" OR "Acme") stock when:7d']
    assert [article.title for article in articles] == ["Acme wins order - Wire"]


def test_sync_links_every_listing_of_the_company(db, monkeypatch) -> None:
    db.add_all(
        [
            Security(canonical_symbol="ABCD", name="Acme Inc."),
            Security(canonical_symbol="ABCD34.SA", name="Acme Inc."),
            Security(canonical_symbol="ZZZZ", name="Zed Inc."),
        ]
    )
    db.commit()
    article = NewsArticle("https://example.test/a", "Acme wins", "Wire", None, None, "ABCD", "rss")

    class FakeProvider:
        def recent(self, subject):
            assert subject.symbols == ("ABCD", "ABCD34.SA")
            return [article]

    monkeypatch.setattr(news, "news_provider", FakeProvider)
    receipt = db.scalar(select(Security).where(Security.canonical_symbol == "ABCD34.SA"))
    assert news.sync_news_for_security(db, receipt) == 1
    assert news.sync_news_for_security(db, receipt) == 0
    assert len(db.scalars(select(NewsSecurityLink)).all()) == 2


def test_relink_removes_unrelated_shares_the_rest_and_hides_orphans(db) -> None:
    main = Security(canonical_symbol="ABCD", name="Acme Inc.")
    receipt = Security(canonical_symbol="ABCD34.SA", name="Acme Inc.")
    now = datetime.now(timezone.utc)
    good = NewsItem(canonical_url="u1", title="Acme wins - Wire", source="rss", published_at=now)
    wrong = NewsItem(canonical_url="u2", title="Other loses - Wire", source="rss", published_at=now)
    db.add_all(
        [
            NewsSecurityLink(news_item=good, security=main),
            NewsSecurityLink(news_item=wrong, security=receipt),
        ]
    )
    db.commit()

    (result,) = news.relink_stored_news(db)
    db.commit()
    assert (result.kept, result.removed, result.added) == (1, 1, 1)
    assert [g.representative.title for g in news.recent_news(db, receipt.id)] == ["Acme wins - Wire"]
    assert [g.representative.title for g in news.recent_news(db)] == ["Acme wins - Wire"]
    assert len(db.scalars(select(NewsItem)).all()) == 2
