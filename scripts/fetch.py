#!/usr/bin/env python3
"""Fetch all source feeds, record new items, write data/pending.json.

New items are stored in data/items.json with decision null. They appear in
no published feed until a decision ("keep" or "drop") is recorded by apply.py.
"""
import hashlib
import html
import json
import re
import sys
import time
import urllib.request
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ITEMS = ROOT / "data" / "items.json"
PENDING = ROOT / "data" / "pending.json"
KEEP_DAYS = 45  # how long an item is remembered at all
UA = "Mozilla/5.0 (compatible; FeedFilter/1.0)"


def local(tag):
    return tag.rsplit("}", 1)[-1].lower()


def child_text(el, *names):
    for c in el:
        if local(c.tag) in names and (c.text or "").strip():
            return c.text.strip()
    return ""


def link_of(el):
    for c in el:
        if local(c.tag) == "link":
            if (c.text or "").strip():
                return c.text.strip()
            if c.get("href") and c.get("rel", "alternate") == "alternate":
                return c.get("href").strip()
    return ""


def parse_date(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def plain(s, limit=280):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"\s+", " ", html.unescape(s)).strip()
    return s[:limit]


def image_of(el, desc):
    for c in el.iter():
        name = local(c.tag)
        url = c.get("url") or ""
        if not url.startswith("https://"):
            continue
        kind = c.get("type") or c.get("medium") or ""
        if name == "thumbnail" or (name in ("enclosure", "content") and
                                   (kind.startswith("image") or re.search(r"\.(jpe?g|png|webp|gif)(\?|$)", url, re.I))):
            return url
    m = re.search(r'<img[^>]+src=["\'](https://[^"\']+)', desc or "")
    return html.unescape(m.group(1)) if m else ""


def parse(xml_bytes):
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        # some feeds use HTML entities such as &nbsp; that XML does not know
        text = xml_bytes.decode("utf-8", "replace")
        text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos);)([A-Za-z][A-Za-z0-9]*);",
                      lambda m: html.unescape(m.group(0)) if html.unescape(m.group(0)) != m.group(0)
                      else "", text)
        root = ET.fromstring(text.encode("utf-8"))
    out = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        title = plain(child_text(el, "title"), 400)
        link = link_of(el)
        if not title or not link.startswith("http"):
            continue
        desc = child_text(el, "description", "summary", "encoded", "content")
        date = parse_date(child_text(el, "pubdate", "date", "published", "updated"))
        out.append({"title": title, "link": link, "guid": child_text(el, "guid", "id") or link,
                    "html": desc[:20000], "summary": plain(desc), "date": date,
                    "img": image_of(el, desc)})
    return out


def og_image(url):
    """Preview image of an article page (og:image), or "" if there is none."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
        with urllib.request.urlopen(req, timeout=15) as r:
            page = r.read(400000).decode("utf-8", "replace")
    except Exception:
        return ""
    for pat in (r'<meta[^>]+property=["\']og:image(?::secure_url)?["\'][^>]*content=["\'](https://[^"\']+)',
                r'<meta[^>]+content=["\'](https://[^"\']+)["\'][^>]*property=["\']og:image["\']'):
        m = re.search(pat, page, re.I)
        if m:
            return html.unescape(m.group(1))
    return ""


def main():
    feeds = json.loads((ROOT / "feeds.json").read_text())
    items = json.loads(ITEMS.read_text()) if ITEMS.exists() else {}
    now = datetime.now(timezone.utc)
    failed, added = [], 0
    for f in feeds:
        try:
            req = urllib.request.Request(f["url"], headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=30) as r:
                entries = parse(r.read())
        except Exception as e:  # one broken feed must not stop the run
            failed.append(f"{f['slug']}: {e}")
            continue
        for e in entries:
            iid = hashlib.sha1((f["slug"] + "|" + e["guid"]).encode()).hexdigest()[:10]
            if iid in items:
                if e["img"] and not items[iid].get("img"):
                    items[iid]["img"] = e["img"]
                continue
            date = e["date"] or now
            if date < now - timedelta(days=KEEP_DAYS):
                continue
            items[iid] = {"feed": f["slug"], "title": e["title"], "link": e["link"],
                          "html": e["html"], "summary": e["summary"], "img": e["img"],
                          "date": date.isoformat(), "seen": now.isoformat(),
                          "decision": None, "reason": ""}
            added += 1
    # Feeder opens every article page to find a preview image when the feed has
    # none, one page at a time for all feeds of one host. Look the image up here
    # instead so that every item can carry one.
    hosts = {urlparse(f["url"]).netloc for f in feeds}
    looked = 0
    for it in items.values():
        if it.get("img") or it.get("img_tried") or it["decision"] == "drop":
            continue
        if urlparse(it["link"]).netloc not in hosts or looked >= 400:
            continue
        it["img"] = og_image(it["link"])
        it["img_tried"] = True
        looked += 1
        time.sleep(0.2)
    print(f"preview images looked up: {looked}")
    cutoff = (now - timedelta(days=KEEP_DAYS)).isoformat()
    items = {k: v for k, v in items.items() if v["seen"] >= cutoff}
    ITEMS.parent.mkdir(exist_ok=True)
    ITEMS.write_text(json.dumps(items, ensure_ascii=False, indent=0))
    pending = [{"id": k, "feed": v["feed"], "title": v["title"], "summary": v["summary"][:160]}
               for k, v in items.items() if v["decision"] is None]
    PENDING.write_text(json.dumps(pending, ensure_ascii=False, indent=1))
    print(f"new: {added}, pending: {len(pending)}, failed feeds: {len(failed)}")
    for line in failed:
        print("FAILED", line)
    if len(failed) == len(feeds):
        sys.exit(1)


if __name__ == "__main__":
    main()
