import hashlib
import html
import json
import os
import re
import time
from calendar import timegm
from datetime import datetime, timezone
from urllib.parse import urljoin
import feedparser
import requests

FB_PAGE_ID = os.environ["FB_PAGE_ID"]
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"]
DAILY_POST_LIMIT = int(os.environ.get("DAILY_POST_LIMIT", "4"))
MAX_AGE_HOURS = float(os.environ.get("MAX_AGE_HOURS", "2"))

TARGET_SOURCES = [
    {"name": "iKon.mn", "base": "https://ikon.mn", "rss": ["https://ikon.mn/rss", "https://ikon.mn/rss/politics"]},
    {"name": "Zarig.mn", "base": "https://zarig.mn", "rss": ["https://zarig.mn/rss", "https://zarig.mn/feed"]},
    {"name": "News.mn", "base": "https://news.mn", "rss": ["https://news.mn/rss", "https://news.mn/feed"]},
    {"name": "GoGo.mn", "base": "https://gogo.mn", "rss": ["https://gogo.mn/rss", "https://gogo.mn/feed"]},
    {"name": "Eguur.mn", "base": "https://eguur.mn", "rss": ["https://eguur.mn/rss", "https://eguur.mn/feed"]},
    {"name": "iToim.mn", "base": "https://itoim.mn", "rss": ["https://itoim.mn/rss", "https://itoim.mn/feed"]},
    {"name": "Polit.mn", "base": "https://polit.mn", "rss": ["https://polit.mn/rss", "https://polit.mn/feed"]},
    {"name": "Zuv.mn", "base": "https://zuv.mn", "rss": ["https://zuv.mn/rss", "https://zuv.mn/feed"]},
    {"name": "Medee.mn", "base": "https://medee.mn", "rss": ["https://medee.mn/rss", "https://medee.mn/feed"]},
    {"name": "Mass.mn", "base": "https://mass.mn", "rss": ["https://mass.mn/rss", "https://mass.mn/feed"]},
]

POLITICS_KEYWORDS = [
    "уих", "засгийн газар", "ерөнхий сайд", "ерөнхийлөгч", "сайд", "яам",
    "төсөв", "хууль", "тогтоол", "сонгууль", "нам", "ман", "ан", "хүн",
    "нитх", "засаг дарга", "атг", "үхц", "сэx", "бодлого", "томилгоо",
    "хэлэлцүүлэг", "татварын", "засаглал", "парламент", "байнгын хороо", "чуулган"
]

EXCLUDE_KEYWORDS = [
    "зөвлөгөө", "зүгээр л", "гоо сайхан", "зурхай", "цаг агаар",
    "хоол", "жороор", "спорт", "тоглолт", "кино", "дуучин", "мода"
]

TOPIC_CLUSTERS = {
    "tusuv": ["төсөв", "хөрөнгө оруулалт", "зээл", "өр", "татварын"],
    "zasgiin_gazar": ["засгийн газар", "ерөнхий сайд", "сайд", "яам", "томилгоо"],
    "uih_huuli": ["уих", "хууль", "тогтоол", "байнгын хороо", "чуулган", "парламент"],
    "nam_songuuli": ["нам", "ман", "ан", "хүн", "сонгууль", "сэx", "нэр дэвшигч"],
    "huuli_hyanalt": ["атг", "үхц", "шүүх", "прокурор", "авлига", "хэрэг"],
    "niislel": ["нитх", "хотын дарга", "нийслэл", "түгжрэл", "утаа"],
}

SEEN_FILE = "seen.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; OdriinUlsTorBot/1.0)"}


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def clean_html(text: str) -> str:
    unquoted = html.unescape(text or "")
    no_tags = re.sub(r"<[^>]+>", " ", unquoted)
    return re.sub(r"\s+", " ", no_tags).strip()


def smart_excerpt(text: str, limit: int = 240) -> str:
    cleaned = clean_html(text)
    if not cleaned:
        return ""
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit].rsplit(" ", 1)[0].strip()
    return (cut or cleaned[:limit].strip()) + "..."


def entry_timestamp(entry) -> float | None:
    for attr in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed_time = getattr(entry, attr, None)
        if parsed_time:
            try:
                return float(timegm(parsed_time))
            except Exception:
                pass
    return None


def is_within_last_hours(ts: float | None, hours: float = MAX_AGE_HOURS) -> bool:
    # Огнооны мэдээлэлгүй RSS entry байвал хуучин мэдээ оруулахгүйн тулд алгасна
    if ts is None:
        return False
    age_seconds = time.time() - ts
    return 0 <= age_seconds <= hours * 3600


def is_domestic_politics(title: str, summary: str) -> bool:
    combined = normalize_text(f"{title} {summary}")
    if any(bad in combined for bad in EXCLUDE_KEYWORDS):
        return False
    return any(kw in combined for kw in POLITICS_KEYWORDS)


def detect_cluster(title: str, summary: str) -> str:
    combined = normalize_text(f"{title} {summary}")
    for cluster, words in TOPIC_CLUSTERS.items():
        if any(w in combined for w in words):
            return cluster
    words = [w for w in re.findall(r"[а-яөүёa-z0-9]{4,}", combined)]
    return "_".join(words[:2]) if words else "general"


def today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def load_seen() -> dict:
    if not os.path.exists(SEEN_FILE):
        return {"posted_links": [], "posted_topics": [], "date": today_str(), "count": 0}
    with open(SEEN_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("posted_links", [])
    data.setdefault("posted_topics", [])
    if data.get("date") != today_str():
        data["date"] = today_str()
        data["count"] = 0
    return data


def save_seen(data: dict) -> None:
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def extract_image_from_entry(entry, base_url: str) -> str:
    for media in getattr(entry, "media_content", []) or []:
        if media.get("url"):
            return urljoin(base_url, media["url"])
    for thumb in getattr(entry, "media_thumbnail", []) or []:
        if thumb.get("url"):
            return urljoin(base_url, thumb["url"])
    for enc in getattr(entry, "enclosures", []) or []:
        if enc.get("href") and "image" in (enc.get("type") or "image"):
            return urljoin(base_url, enc["href"])
    return ""


def extract_og_image(page_url: str) -> str:
    if not page_url:
        return ""
    try:
        resp = requests.get(page_url, headers=HEADERS, timeout=12)
        if resp.status_code != 200:
            return ""
        m = re.search(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            resp.text,
            flags=re.I,
        )
        if m and m.group(1):
            return urljoin(page_url, m.group(1).strip())
    except Exception:
        return ""
    return ""


def fetch_from_rss(rss_urls: list[str], base_url: str) -> list[dict]:
    found = []
    for rss_url in rss_urls:
        try:
            resp = requests.get(rss_url, headers=HEADERS, timeout=15)
            if resp.status_code != 200 or not resp.text.strip():
                continue
            parsed = feedparser.parse(resp.text)
            if not parsed.entries:
                continue
            for entry in parsed.entries[:30]:
                ts = entry_timestamp(entry)
                if not is_within_last_hours(ts, MAX_AGE_HOURS):
                    continue
                title = clean_html(entry.get("title", ""))
                summary = smart_excerpt(entry.get("summary", entry.get("description", "")), 240)
                link = (entry.get("link") or "").strip()
                image_url = extract_image_from_entry(entry, base_url)
                if title and link:
                    found.append({
                        "title": title,
                        "summary": summary,
                        "link": link,
                        "image_url": image_url,
                        "ts": ts,
                    })
            if found:
                break
        except Exception:
            continue
    return found


def fetch_from_html_links(base_url: str) -> list[dict]:
    found = []
    seen_local = set()
    try:
        resp = requests.get(base_url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return []
        for href, raw_text in re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', resp.text, flags=re.I | re.S):
            text = clean_html(raw_text)
            if len(text) < 18 or len(text) > 180:
                continue
            full_url = urljoin(base_url, href)
            if not full_url.startswith(base_url) or full_url in seen_local:
                continue
            seen_local.add(full_url)
            found.append({"title": text, "summary": "", "link": full_url, "image_url": "", "ts": None})
            if len(found) >= 35:
                break
    except Exception:
        return []
    return found


def collect_items() -> list[dict]:
    raw_items = []
    cluster_sources = {}

    for src in TARGET_SOURCES:
        entries = fetch_from_rss(src["rss"], src["base"])
        if not entries:
            entries = [e for e in fetch_from_html_links(src["base"]) if e.get("ts") is not None]

        for entry in entries:
            title = entry["title"]
            summary = entry["summary"]
            link = entry["link"]
            if not is_domestic_politics(title, summary):
                continue

            cluster = detect_cluster(title, summary)
            cluster_sources.setdefault(cluster, set()).add(src["name"])

            raw_items.append({
                "title": title,
                "summary": summary,
                "link": link,
                "image_url": entry.get("image_url", ""),
                "source": src["name"],
                "cluster": cluster,
                "ts": entry.get("ts") or 0.0,
            })

    for item in raw_items:
        item["viral_score"] = len(cluster_sources.get(item["cluster"], {item["source"]}))

    raw_items.sort(key=lambda x: (x["viral_score"], x["ts"]), reverse=True)
    return raw_items


def build_post_message(item: dict) -> str:
    lines = [
        "ӨДРИЙН УЛС ТӨР | ШУУРХАЙ ТОЙМ",
        "",
        f"📌 {item['title']}",
    ]
    if item["summary"]:
        lines.extend(["", item["summary"]])
    lines.extend([
        "",
        f"Эх сурвалж: {item['source']}",
        f"Дэлгэрэнгүй: {item['link']}",
        "",
        "#ӨдрийнУлсТөр #Монгол #УлсТөр #Бодлого",
    ])
    return "\n".join(lines)


def publish_to_facebook(message: str, link: str, image_url: str = "") -> None:
    resolved_image = image_url or extract_og_image(link)

    if resolved_image:
        try:
            img_resp = requests.get(resolved_image, headers=HEADERS, timeout=20)
            img_resp.raise_for_status()
            if len(img_resp.content) > 2000:
                photo_url = f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/photos"
                full_msg = f"{message}\n\n🔗 {link}" if link not in message else message
                resp = requests.post(
                    photo_url,
                    data={"caption": full_msg, "access_token": FB_PAGE_TOKEN},
                    files={"source": ("news.jpg", img_resp.content, "image/jpeg")},
                    timeout=30,
                )
                resp.raise_for_status()
                return
        except Exception:
            pass

    feed_url = f"https://graph.facebook.com/v21.0/{FB_PAGE_ID}/feed"
    payload = {
        "message": message,
        "link": link,
        "access_token": FB_PAGE_TOKEN,
    }
    resp = requests.post(feed_url, data=payload, timeout=30)
    resp.raise_for_status()


def main() -> None:
    seen = load_seen()
    if seen["count"] >= DAILY_POST_LIMIT:
        print(f"Өдрийн хязгаар ({DAILY_POST_LIMIT}) гүйцсэн байна.")
        return

    items = collect_items()
    posted_links = set(seen["posted_links"])
    posted_topics = set(seen["posted_topics"])
    published_this_run = 0

    for item in items:
        if seen["count"] >= DAILY_POST_LIMIT or published_this_run >= 1:
            break

        link_hash = hashlib.sha256(item["link"].encode("utf-8")).hexdigest()
        topic_key = f"{today_str()}:{item['cluster']}"

        if link_hash in posted_links or topic_key in posted_topics:
            continue

        message = build_post_message(item)
        publish_to_facebook(message, item["link"], item.get("image_url", ""))

        posted_links.add(link_hash)
        posted_topics.add(topic_key)
        seen["count"] += 1
        published_this_run += 1
        print(f"Нийтэллээ (sources={item['viral_score']}): {item['title']} [{item['source']}]")

    seen["posted_links"] = list(posted_links)[-1000:]
    seen["posted_topics"] = list(posted_topics)[-500:]
    save_seen(seen)


if __name__ == "__main__":
    main()
