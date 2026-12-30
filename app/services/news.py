
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.db.models import NewsItem, NewsSecurityLink, Security
from app.domain.news import news_group_key
from app.domain.relevance import NewsSubject, is_relevant, news_subject
from app.providers.registry import news_provider


@dataclass(frozen=True)
class NewsGroup:
    representative: NewsItem
    article_count: int
    source_count: int


def same_company_listings(db: Session, security: Security) -> list[Security]:
    """The security and its other listings (for example a foreign receipt), which share news."""
    return list(
        db.scalars(
            select(Security)
            .where(Security.name == security.name, Security.asset_type == security.asset_type)
            .order_by(Security.id)
        ).all()
    )


def subject_for(listings: list[Security]) -> NewsSubject:
    return news_subject(
        [listing.canonical_symbol for listing in listings],
        listings[0].name,
        settings.configured_news_aliases,
        is_fund=listings[0].asset_type.lower() == "etf",
    )


def _link(db: Session, item: NewsItem, listings: list[Security]) -> int:
    linked = set(
        db.scalars(
            select(NewsSecurityLink.security_id).where(NewsSecurityLink.news_id == item.id)
        ).all()
    )
    missing = [listing for listing in listings if listing.id not in linked]
    for listing in missing:
        db.add(NewsSecurityLink(news_id=item.id, security_id=listing.id, relevance="named"))
    return len(missing)


def sync_news_for_security(db: Session, security: Security) -> int:
    """Fetch recent headlines and link them to every listing of the same company."""
    listings = same_company_listings(db, security)
    articles = news_provider().recent(subject_for(listings))
    inserted = 0
    for article in articles:
        existing = db.scalar(select(NewsItem).where(NewsItem.canonical_url == article.url))
        if existing is None:
            existing = NewsItem(
                canonical_url=article.url,
                title=article.title,
                publisher=article.publisher,
                published_at=article.published_at,
                excerpt=article.excerpt,
                source=article.source,
                group_key=news_group_key(article.title),
            )
            db.add(existing)
            db.flush()
            inserted += 1
        _link(db, existing, listings)
    db.commit()
    return inserted


@dataclass(frozen=True)
class RelinkResult:
    symbols: tuple[str, ...]
    removed: int
    added: int
    kept: int


def relink_stored_news(db: Session) -> list[RelinkResult]:
    """Apply the current relevance rules to stored links. The caller commits or rolls back.

    Only links change: headlines stay stored, and unlinked ones are no longer shown.
    """
    results: list[RelinkResult] = []
    seen: set[int] = set()
    for security in db.scalars(select(Security).order_by(Security.id)).all():
        if security.id in seen:
            continue
        listings = same_company_listings(db, security)
        seen.update(listing.id for listing in listings)
        subject = subject_for(listings)
        links = db.scalars(
            select(NewsSecurityLink)
            .options(joinedload(NewsSecurityLink.news_item))
            .where(NewsSecurityLink.security_id.in_([listing.id for listing in listings]))
        ).all()
        relevant: dict[int, NewsItem] = {}
        removed = 0
        for link in links:
            if is_relevant(link.news_item.title, subject):
                relevant[link.news_id] = link.news_item
            else:
                db.delete(link)
                removed += 1
        db.flush()
        added = sum(_link(db, item, listings) for item in relevant.values())
        db.flush()
        results.append(RelinkResult(subject.symbols, removed, added, len(links) - removed))
    return results


def recent_news(
    db: Session,
    security_id: int | None = None,
    limit: int = 12,
    hours: int = 72,
) -> list[NewsGroup]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = (
        select(NewsItem)
        .where(NewsItem.published_at.is_(None) | (NewsItem.published_at >= cutoff))
        .order_by(NewsItem.published_at.desc().nullslast(), NewsItem.id.desc())
        .limit(max(limit * 4, 24))
    )
    if security_id is not None:
        query = query.join(NewsItem.security_links).where(NewsSecurityLink.security_id == security_id)
    else:
        query = query.where(NewsItem.security_links.any())
    articles = list(db.scalars(query).unique().all())
    grouped: dict[str, list[NewsItem]] = {}
    for article in articles:
        key = article.group_key or f"article:{article.id}"
        grouped.setdefault(key, []).append(article)

    summaries: list[NewsGroup] = []
    for group in grouped.values():
        group.sort(
            key=lambda article: (
                article.published_at is not None,
                article.published_at.timestamp() if article.published_at else float("-inf"),
                article.id,
            ),
            reverse=True,
        )
        sources = {article.publisher or article.source for article in group}
        summaries.append(
            NewsGroup(
                representative=group[0],
                article_count=len(group),
                source_count=len(sources),
            )
        )
    summaries.sort(
        key=lambda summary: (
            summary.representative.published_at is not None,
            summary.representative.published_at.timestamp()
            if summary.representative.published_at
            else float("-inf"),
            summary.representative.id,
        ),
        reverse=True,
    )
    return summaries[:limit]
