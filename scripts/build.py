#!/usr/bin/env python3
"""Record decisions for the pending items and rebuild the published feeds.

Usage: build.py [--decide]
  --decide  every id in data/pending.json counts as reviewed: ids listed in
            data/drops.json ({"id": "reason"}) become "drop", all others "keep".
Without --decide only the feeds are rebuilt from the stored decisions.
Undecided items are never published.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DOCS = ROOT / "docs"
BASE = "https://phaneronao3.github.io/rss"
FEED_DAYS = 21
FEED_MAX = 150
DROPPED_DAYS = 7


def cdata(s):
    return "<![CDATA[" + (s or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


def rss(title, link, desc, entries):
    now = format_datetime(datetime.now(timezone.utc))
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<rss version="2.0">', "<channel>",
           f"<title>{escape(title)}</title>", f"<link>{escape(link)}</link>",
           f"<description>{escape(desc)}</description>", f"<lastBuildDate>{now}</lastBuildDate>"]
    for e in entries:
        # every item carries an image, otherwise Feeder fetches the article page
        img = e.get("img") or f"{BASE}/img/placeholder.png"
        ext = img.split("?")[0].rsplit(".", 1)[-1].lower()
        mime = {"png": "image/png", "webp": "image/webp", "gif": "image/gif"}.get(ext, "image/jpeg")
        enc = [f'<enclosure url={quoteattr(img)} length="0" type="{mime}"/>'] if img else []
        out += ["<item>", f"<title>{escape(e['title'])}</title>", f"<link>{escape(e['link'])}</link>",
                f"<guid isPermaLink=\"false\">{escape(e['id'])}</guid>",
                f"<pubDate>{format_datetime(datetime.fromisoformat(e['date']))}</pubDate>",
                f"<description>{cdata(e['html'])}</description>", *enc, "</item>"]
    out += ["</channel>", "</rss>", ""]
    return "\n".join(out)


def main():
    feeds = json.loads((ROOT / "feeds.json").read_text())
    items = json.loads((DATA / "items.json").read_text())
    if "--decide" in sys.argv:
        pending = json.loads((DATA / "pending.json").read_text())
        drops_file = DATA / "drops.json"
        drops = json.loads(drops_file.read_text()) if drops_file.exists() else {}
        unknown = [i for i in drops if i not in items]
        if unknown:
            sys.exit(f"drops.json has unknown ids: {unknown[:5]}")
        for p in pending:
            it = items[p["id"]]
            it["decision"] = "drop" if p["id"] in drops else "keep"
            it["reason"] = drops.get(p["id"], "")
        (DATA / "items.json").write_text(json.dumps(items, ensure_ascii=False, indent=0))
        (DATA / "pending.json").write_text("[]\n")
        if drops_file.exists():
            drops_file.unlink()
        print(f"decided {len(pending)}: {len(drops)} dropped")

    now = datetime.now(timezone.utc)
    names = {f["slug"]: f["title"] for f in feeds}
    rows = sorted(({"id": k, **v} for k, v in items.items()), key=lambda e: e["date"], reverse=True)
    (DOCS / "f").mkdir(parents=True, exist_ok=True)
    (DOCS / ".nojekyll").write_text("")
    cutoff = (now - timedelta(days=FEED_DAYS)).isoformat()
    for f in feeds:
        kept = [e for e in rows if e["feed"] == f["slug"] and e["decision"] == "keep" and e["date"] >= cutoff]
        (DOCS / "f" / f"{f['slug']}.xml").write_text(
            rss(f["title"], f["url"], f"{f['title']} (gefiltert)", kept[:FEED_MAX]))
    dcut = (now - timedelta(days=DROPPED_DAYS)).isoformat()
    dropped = []
    for e in rows:
        if e["decision"] == "drop" and e["seen"] >= dcut:
            dropped.append({**e, "title": f"[{names.get(e['feed'], e['feed'])}] {e['title']}",
                            "html": f"<p><b>Aussortiert:</b> {escape(e['reason'])}</p>"})
    # The dropped articles are deliberately not a feed: a reader app would mix
    # them into its overview. They are only listed on a page opened on purpose.
    rows_html = "".join(
        f'<li><a href="{escape(e["link"], {chr(34): "&quot;"})}">{escape(e["title"])}</a>'
        f' <small>({escape(e["reason"])})</small></li>' for e in dropped[:400])
    (DOCS / "aussortiert.html").write_text(
        '<!DOCTYPE html><html lang="de"><meta charset="utf-8"><meta name="robots" content="noindex">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Aussortierte Artikel</title><body style=\"font-family:sans-serif;max-width:45em;margin:2em auto;padding:0 1em\">"
        f"<h1>Aussortierte Artikel</h1><p>Letzte {DROPPED_DAYS} Tage, mit Grund.</p><ul>{rows_html}</ul></body></html>\n")
    (DOCS / "aussortiert.xml").write_text(
        rss("Aussortiert (eingestellt)", BASE, "Dieser Feed wird nicht mehr befüllt", []))

    cats = {}
    for f in feeds:
        cats.setdefault(f["category"], []).append(f)
    o = ['<?xml version="1.0" encoding="UTF-8"?>',
         '<opml version="1.1" xmlns:feeder="https://nononsenseapps.com/feeder">',
         "<head><title>Feeder (gefiltert)</title></head>", "<body>"]
    for cat, fs in cats.items():
        o.append(f"<outline title={quoteattr(cat)} text={quoteattr(cat)}>")
        for f in fs:
            full = "false" if f.get("fullText") is False else "true"
            o.append(f'<outline feeder:notify="false" feeder:fullTextByDefault="{full}" feeder:fetchOgImages="true" '
                     f"title={quoteattr(f['title'])} text={quoteattr(f['title'])} type=\"rss\" "
                     f"xmlUrl=\"{BASE}/f/{f['slug']}.xml\"/>")
        o.append("</outline>")
    o += ["</body>", "</opml>", ""]
    (DOCS / "feeder.opml").write_text("\n".join(o))

    stamp = now.strftime("%Y-%m-%d %H:%M UTC")
    n_keep = sum(1 for e in rows if e["decision"] == "keep")
    n_drop = sum(1 for e in rows if e["decision"] == "drop")
    lis = "".join(f'<li><a href="f/{f["slug"]}.xml">{escape(f["title"])}</a></li>' for f in feeds)
    (DOCS / "index.html").write_text(
        '<!DOCTYPE html><html lang="de"><meta charset="utf-8"><meta name="robots" content="noindex">'
        "<title>Gefilterte Feeds</title><body style=\"font-family:sans-serif;max-width:40em;margin:2em auto\">"
        f"<h1>Gefilterte Feeds</h1><p>Stand: {stamp}. Behalten: {n_keep}, aussortiert: {n_drop}.</p>"
        '<p><a href="feeder.opml">OPML für Feeder</a> · <a href="aussortiert.html">Aussortierte Artikel</a></p>'
        f"<ul>{lis}</ul></body></html>\n")
    print(f"built {len(feeds)} feeds, kept {n_keep}, dropped {n_drop}")


if __name__ == "__main__":
    main()
