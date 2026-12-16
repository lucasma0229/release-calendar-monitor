"""Read Sneaker News release cards without borrowing facts from nearby shoes."""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

SN_HOSTS = {"sneakernews.com", "www.sneakernews.com"}
ARTICLE_PATH = re.compile(r"/\d{4}/\d{2}/\d{2}/[\w-]+/?", re.ASCII)
RECHECK_BATCH = 4
RECHECK_HOURS = 12
KEEP_DAYS = 90
MAX_TRACKED = 400


@dataclass(frozen=True)
class SNCard:
    url: str
    name: str
    sku: str
    region: str
    release_date: str | None
    price: str | None

    @property
    def key(self):
        return f"{self.sku}|{self.region}" if self.sku else f"review|{self.url}"

    def facts(self):
        return {"date": self.release_date, "price": self.price}


def article_url(url, base="https://sneakernews.com/"):
    try:
        parsed = urlsplit(urljoin(base, url))
        if (parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in SN_HOSTS
                or not ARTICLE_PATH.fullmatch(parsed.path)):
            return None
        return f"https://sneakernews.com{parsed.path.rstrip('/')}/"
    except ValueError:
        return None


def discover_articles(html, base):
    soup = BeautifulSoup(html, "html.parser")
    roots = soup.select("main, #main-content") or [soup]
    return list(dict.fromkeys(
        url for root in roots for anchor in root.select("a[href]")
        if (url := article_url(anchor["href"], base))
    ))


def iso_date(value):
    if not value:
        return None
    value = " ".join(value.split())
    candidates = [("%b %d, %Y", value), ("%B %d, %Y", value)]
    if m := re.match(r"^(\d{1,2}/\d{1,2}/\d{4})(?:\s|$)", value):
        candidates.append(("%m/%d/%Y", m[1]))
    for fmt, candidate in candidates:
        try:
            return datetime.strptime(candidate, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def text(node):
    return node.get_text(" ", strip=True) if node else ""


def labeled_fields(row):
    result = {}
    for label in row.select(".prod-cat-subtitle span"):
        key = text(label).strip(":").upper()
        value = label.find_next_sibling("strong")
        if value and key in {"SKU", "RETAIL PRICE", "RELEASE DATE"}:
            result[key] = text(value)
    return result


def parse_sn(html, url):
    """Return None for an unrecognized page; a valid article may need manual review."""
    url = article_url(url)
    if not url:
        return None
    soup = BeautifulSoup(html, "html.parser")
    body = soup.select_one(".sneaker-post-content")
    if not body:
        return None
    for node in body.select("aside, .related-posts, script, style"):
        node.decompose()
    rows = []
    for row in body.select(".sn-prod-cnt .prod-cat-row"):
        name = text(row.select_one(".prod-row-header h2"))
        fields = labeled_fields(row)
        sku = re.sub(r"[–—]", "-", fields.get("SKU", "")).upper()
        if (not name or sku in {"UNKNOWN", "TBD", "TBA", "NONE"}
                or not re.fullmatch(r"(?=[A-Z0-9-]*[0-9])[A-Z0-9][A-Z0-9-]{4,19}", sku)):
            continue
        price = fields.get("RETAIL PRICE", "").replace(" ", "")
        if not re.fullmatch(r"(?:US\$|CA\$|A\$|HK\$|\$|€|£|¥)\d+(?:,\d{3})*(?:\.\d{2})?", price):
            price = None
        card_date = iso_date(fields.get("RELEASE DATE"))
        localities = []
        for heading in row.select("h4.cntry-title"):
            date_node = heading.select_one(".cntry-date")
            raw = text(heading)
            date_text = text(date_node)
            region = raw.removesuffix(date_text).strip() if date_text else raw.strip()
            if re.fullmatch(r"[A-Za-z]{2,3}", region):
                localities.append((region.upper(), iso_date(date_text)))
        regions = {region for region, _ in localities}
        for region, local_date in localities or [("Unknown", None)]:
            release_date = local_date or (card_date if len(regions) <= 1 else None)
            # A card retail price is not evidence of the same price in every market.
            region_price = price if len(regions) <= 1 or (
                region == "US" and price and price.startswith("US$")) else None
            rows.append(SNCard(url, name, sku, region, release_date, region_price))
    if not rows:
        main = soup.select_one("#main-content") or soup
        heading = text(main.select_one("h1"))
        if heading:
            rows.append(SNCard(url, heading, "", "Unknown", None, None))
    return list(dict.fromkeys(rows))


def chosen_cards(cards):
    """Do not publish conflicting versions of a regional record in the same run."""
    groups = {}
    for card in cards:
        groups.setdefault(card.key, []).append(card)
    chosen, conflicts = [], []
    for key, group in groups.items():
        # Grouping and matching values are independent of headline/URL changes.
        dates = {c.release_date for c in group if c.release_date}
        prices = {c.price for c in group if c.price}
        if len(dates) > 1 or len(prices) > 1:
            conflicts.append(key)
            continue
        # Prefer a single record with the most evidence; never invent a merged card.
        chosen.append(max(group, key=lambda c: bool(c.release_date) + bool(c.price)))
    return chosen, conflicts


def plan_reads(discovered, tracked, now, limit):
    due = sorted((k for k, v in tracked.items() if v["next"] <= now.isoformat()
                  and v["until"] >= now.date().isoformat()), key=lambda k: tracked[k]["next"])
    fresh = [url for url in discovered if url not in tracked]
    return list(dict.fromkeys([*due[:RECHECK_BATCH], *fresh[:limit]]))


def refresh_track(tracked, url, cards, now):
    previous = tracked.get(url, {})
    first = date.fromisoformat(previous.get("first", now.date().isoformat()))
    horizon = first + timedelta(days=KEEP_DAYS)
    for card in cards:
        if card.release_date:
            horizon = max(horizon, date.fromisoformat(card.release_date) + timedelta(days=14))
    tracked[url] = {
        "first": first.isoformat(),
        "next": (now + timedelta(hours=RECHECK_HOURS)).isoformat(),
        "until": max(horizon.isoformat(), previous.get("until", "")),
    }


def compact_tracked(tracked, now):
    current = ((k, v) for k, v in tracked.items() if v["until"] >= now.date().isoformat())
    return dict(sorted(current, key=lambda p: (p[1]["until"], p[1]["next"]), reverse=True)[:MAX_TRACKED])


def change_kind(previous, card, legacy_seen=False):
    """A blank parse must not replace, or alert on the loss of, known data."""
    if previous is None:
        return "baseline" if legacy_seen else "new"
    changes = any(value and value != previous.get(field) for field, value in card.facts().items())
    return "updated" if changes else None


def remember(previous, card, now):
    return {
        "url": card.url, "ts": now.isoformat(),
        **{field: value or (previous or {}).get(field) for field, value in card.facts().items()},
    }
