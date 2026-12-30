"""Decide whether a headline is about a security.

News search engines return loosely related pages, so every headline is checked here before
it is stored against a security: it must name the ticker, the company, or a configured alias.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

# Trailing words that belong to the legal name but are rarely used in headlines.
_LEGAL_SUFFIXES = {
    "ag", "co", "company", "corp", "corporation", "group", "holding", "holdings", "inc",
    "incorporated", "limited", "llc", "lp", "ltd", "nv", "plc", "sa", "se", "the",
}  # fmt: skip
_CLASS_SHARE = re.compile(r"^([A-Z]{2,})[-.]([A-Z])$")
_SHORT_TICKER = 2


@dataclass(frozen=True)
class NewsSubject:
    """What a set of listings of one company or fund is called in the news."""

    symbols: tuple[str, ...]
    name: str
    aliases: tuple[str, ...] = ()
    is_fund: bool = False

    @property
    def terms(self) -> tuple[str, ...]:
        """Names to look for: configured aliases replace the name derived from the listing."""
        return self.aliases or (core_name(self.name),)


def core_name(name: str) -> str:
    """'Example Widgets, Inc.' -> 'Example Widgets'."""
    words = name.replace(",", " ").split()
    while len(words) > 1 and words[-1].replace(".", "").lower() in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def parse_aliases(value: str) -> dict[str, tuple[str, ...]]:
    """Parse 'SYM=First name|Second name;OTHER=Name' into {symbol: names}."""
    aliases: dict[str, tuple[str, ...]] = {}
    for entry in value.split(";"):
        symbol, separator, names = entry.partition("=")
        terms = tuple(term.strip() for term in names.split("|") if term.strip())
        if separator and symbol.strip() and terms:
            aliases[symbol.strip().upper()] = terms
    return aliases


def news_subject(
    symbols: Iterable[str],
    name: str,
    aliases: Mapping[str, tuple[str, ...]],
    is_fund: bool = False,
) -> NewsSubject:
    symbols = tuple(symbols)
    terms = dict.fromkeys(term for symbol in symbols for term in aliases.get(symbol.upper(), ()))
    return NewsSubject(symbols=symbols, name=name, aliases=tuple(terms), is_fund=is_fund)


def _ticker_pattern(symbol: str) -> str:
    class_share = _CLASS_SHARE.match(symbol)
    if class_share:  # XYZ-B is also written XYZ.B, XYZ/B or XYZB, and news covers all classes
        return rf"{class_share[1]}[-./ ]?[A-C]"
    return re.escape(symbol)


def is_relevant(title: str, subject: NewsSubject) -> bool:
    """True when the headline (without its ' - Publisher' suffix) names the subject."""
    headline = title.rsplit(" - ", 1)[0]
    for symbol in subject.symbols:
        ticker = _ticker_pattern(symbol)
        # A one or two letter ticker is too common on its own: require (X), $X or EXCHANGE:X.
        pattern = (
            rf"(?:\(|\$|[A-Z]:\s?){ticker}(?![\w.])"
            if len(symbol) <= _SHORT_TICKER
            else rf"(?<![\w.]){ticker}(?!\w)"
        )
        if re.search(pattern, headline):
            return True
    return any(
        re.search(rf"(?<!\w){re.escape(term)}(?!\w)", headline, re.IGNORECASE)
        for term in subject.terms
    )
