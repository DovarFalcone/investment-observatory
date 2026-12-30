import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import feedparser
import httpx

from app.config import settings
from app.domain.relevance import NewsSubject, is_relevant
from app.domain.types import NewsArticle
from app.providers.base import NewsProvider

MAX_ARTICLES = 20


class GoogleRssNewsProvider(NewsProvider):
    """Headline/link adapter; article bodies are never copied into the app."""

    name = "google_rss"
    base_url = "https://news.google.com/rss/search"

    @staticmethod
    def _query(subject: NewsSubject) -> str:
        """Quote every name: unquoted words match any page that contains one of them."""
        # One and two letter tickers match everything, so those rely on the company name.
        tickers = [symbol for symbol in subject.symbols if len(symbol) > 2]
        names = " OR ".join(f'"{term}"' for term in (*tickers, *subject.terms))
        return f"({names}) {'ETF' if subject.is_fund else 'stock'} when:7d"

    def recent(self, subject: NewsSubject) -> list[NewsArticle]:
        query = self._query(subject)
        for attempt in (1, 2):
            try:
                response = httpx.get(
                    self.base_url,
                    params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
                    headers={"User-Agent": settings.user_agent},
                    timeout=settings.http_timeout_seconds,
                    follow_redirects=True,
                )
                response.raise_for_status()
            except httpx.HTTPError:
                if attempt == 2:
                    return []
                time.sleep(2)
                continue

            parsed = feedparser.parse(response.content)
            if parsed.entries:
                break
            if attempt == 2:
                return []
            time.sleep(2)

        articles: list[NewsArticle] = []
        for entry in parsed.entries:
            title = str(entry.get("title", "")).strip()
            if not is_relevant(title, subject):
                continue
            published_at = self._published_at(entry)
            articles.append(
                NewsArticle(
                    url=str(entry.get("link", "")),
                    title=title,
                    publisher=self._publisher(entry),
                    published_at=published_at,
                    excerpt=None,
                    security_symbol=subject.symbols[0],
                    source=self.name,
                )
            )
        return [article for article in articles if article.url][:MAX_ARTICLES]

    @staticmethod
    def _published_at(entry: dict) -> datetime | None:
        value = entry.get("published") or entry.get("updated")
        if not value:
            return None
        try:
            return parsedate_to_datetime(value).astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _publisher(entry: dict) -> str | None:
        source = entry.get("source")
        if isinstance(source, dict):
            return source.get("title")
        return None
