import calendar
import hashlib
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote_plus

import feedparser
import requests

WEBHOOK_URL = os.environ["DISCORD_WEBHOOK_URL"]
SEEN_FILE = "seen_tournaments.json"
MAX_SEEN = 500
MAX_AGE_DAYS = 7
REQUEST_TIMEOUT = 15

# Replace these with your IST Gaming Society Role IDs (Right-click role -> Copy Role ID)
ROLE_IDS = {
    "BGMI": "1575190598938398983",       # Replace with @BGMI Role ID
    "Free Fire": "1575190644933132358",  # Replace with @Free Fire MAX Role ID
    "CODM": "1575190733818957865",       # Replace with @CODM Role ID
    "General": "1575190474401128570",    # Replace with @Verified Student Role ID
}

# Targeted Indian esports & college tournament search feeds
SEARCH_QUERIES = [
    "BGMI tournament India registration 2026",
    "BGMI college esports tournament India",
    "Free Fire MAX tournament India registration",
    "CODM Call of Duty Mobile tournament India registration",
    "esports tournament Delhi NCR Gurugram college fest",
]

GAME_RULES = [
    ("BGMI", ["bgmi", "battlegrounds mobile india", "krafton", "bgis", "bmps"], 0xF59E0B),
    ("Free Fire", ["free fire", "ff max", "garena"], 0xEF4444),
    ("CODM", ["codm", "call of duty mobile"], 0x10B981),
]

# Recaps and past-year articles. Whole words only, so "ends" does not match "weekends".
BLOCKLIST_RE = re.compile(
    r"\b(?:conclude[sd]|clinche[sd]|winners?|ended|ends|recap|highlights|"
    r"results|history|2019|202[0-5])\b",
    re.IGNORECASE,
)


def load_seen() -> dict:
    # A dict with None values works as a set that remembers insertion order.
    if not os.path.exists(SEEN_FILE):
        return {}
    with open(SEEN_FILE, "r", encoding="utf-8") as f:
        return dict.fromkeys(json.load(f))


def save_seen(seen: dict) -> None:
    # Same format as before (a JSON list of IDs), now pruned oldest-first.
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(list(seen)[-MAX_SEEN:], f, indent=2)


def detect_game(text: str):
    lower = text.lower()
    for game, keywords, color in GAME_RULES:
        if any(kw in lower for kw in keywords):
            return game, color
    return "General", 0x5865F2


def clean_html(raw: str, limit: int = 280) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text).replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"


def is_recent(entry) -> bool:
    parsed = entry.get("published_parsed")  # feedparser gives this in UTC
    if not parsed:
        return False  # strict: undated entries are dropped
    published = datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
    return datetime.now(timezone.utc) - published <= timedelta(days=MAX_AGE_DAYS)


def fetch_candidates():
    candidates = []
    failed = 0
    for query in SEARCH_QUERIES:
        scoped_query = (
            query
            if ("when:" in query or "after:" in query)
            else f"{query} when:7d"
        )
        rss_url = (
            f"https://news.google.com/rss/search?q={quote_plus(scoped_query)}"
            "&hl=en-IN&gl=IN&ceid=IN:en"
        )
        try:
            resp = requests.get(rss_url, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
        except requests.RequestException as exc:
            print(f"WARNING: feed failed for '{query}': {exc}")
            failed += 1
            continue
        feed = feedparser.parse(resp.content)

        fresh = []
        for entry in feed.entries:
            title = entry.get("title", "").strip()
            summary = clean_html(entry.get("summary", ""))
            if not is_recent(entry) or BLOCKLIST_RE.search(f"{title} {summary}"):
                continue
            uid = hashlib.sha256(title.lower().encode("utf-8")).hexdigest()[:16]
            fresh.append(
                {
                    "id": uid,
                    "title": title,
                    "link": entry.get("link", "").strip(),
                    "summary": summary,
                    "published": entry.get("published", "Recently announced"),
                }
            )
            if len(fresh) >= 6:
                break
        print(f"'{query}': {len(feed.entries)} entries, {len(fresh)} kept")
        candidates.extend(fresh)

    if failed == len(SEARCH_QUERIES):
        raise RuntimeError("All RSS feeds failed")
    return candidates


def post_to_discord(item: dict) -> None:
    game, color = detect_game(f"{item['title']} {item['summary']}")
    role_id = ROLE_IDS.get(game, ROLE_IDS["General"])
    ping_text = f"<@&{role_id}>" if role_id else ""

    payload = {
        "username": "IST Tournament Radar",
        "content": f"🚨 **New {game} Tournament / Event Alert!** {ping_text}",
        "embeds": [
            {
                "title": item["title"][:250],
                "url": item["link"],
                "description": item["summary"] or "Click the title link for registration & bracket details.",
                "color": color,
                "fields": [
                    {"name": "🎮 Category", "value": game, "inline": True},
                    {"name": "📅 Spotted", "value": item["published"][:40], "inline": True},
                ],
                "footer": {"text": "IST Gaming Society • Automated Radar"},
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ],
    }

    resp = requests.post(WEBHOOK_URL, json=payload, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()


def main():
    seen = load_seen()
    candidates = fetch_candidates()
    new_posts = 0

    try:
        for item in candidates:
            if item["id"] in seen:
                continue
            # Filter out noise that isn't actually tournament/registration/qualifier related
            combined = f"{item['title']} {item['summary']}".lower()
            if not any(
                word in combined
                for word in ["tournament", "register", "registration", "qualifier", "championship", "cup", "scrim", "open", "esports"]
            ):
                continue

            if new_posts:
                time.sleep(1)  # stay clear of Discord rate limits
            post_to_discord(item)
            seen[item["id"]] = None
            new_posts += 1
            if new_posts >= 5:  # Cap at 5 alerts per run to prevent channel spam
                break
    finally:
        save_seen(seen)  # keeps successful posts even if a later one fails

    print(f"Posted {new_posts} new tournament alerts.")


if __name__ == "__main__":
    main()