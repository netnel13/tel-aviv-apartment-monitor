"""Local SQLite persistence with one record per post URL."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from .extract import ParsedListing, extract_listing, normalize_text
from .review_queue import ensure_queue, enqueue, timestamp
from . import telemetry
from .properties import sync_properties, link_post


def permalink_from_browser(url: str) -> str | None:
    """Accept only recognizable, user-opened individual Facebook-post links."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in {
        "www.facebook.com", "facebook.com", "m.facebook.com"
    }:
        return None
    path = parsed.path.rstrip("/")
    if re.search(r"/groups/[^/]+/(?:posts|permalink)/[^/]+", path, re.I):
        return urlunparse(("https", "www.facebook.com", path, "", "", ""))
    if re.search(r"/(?:posts|permalink)/[^/]+", path, re.I):
        return urlunparse(("https", "www.facebook.com", path, "", "", ""))
    if path in ("/story.php", "/permalink.php"):
        params = parse_qs(parsed.query)
        if params.get("story_fbid"):
            selected = [("story_fbid", params["story_fbid"][0])]
            if params.get("id"):
                selected.append(("id", params["id"][0]))
            return urlunparse(("https", "www.facebook.com", path, "", urlencode(selected), ""))
    return None


def image_from_browser(url: str) -> str | None:
    """Keep only HTTPS Facebook-hosted image URLs supplied by the open page."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host == "fbcdn.net" or host.endswith(".fbcdn.net") or
        host == "facebook.com" or host.endswith(".facebook.com")
    ):
        return None
    return url.strip()


@dataclass(frozen=True)
class CaptureResult:
    item_id: int
    inserted: bool
    parsed: ParsedListing
    url: str | None
    updated: bool = False
    newly_matched: bool = False


_CREATE_LISTINGS = """
CREATE TABLE IF NOT EXISTS listings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL DEFAULT 'facebook_user_capture',
  post_url TEXT,
  image_url TEXT,
  image_urls_json TEXT NOT NULL DEFAULT '[]',
  text_hash TEXT NOT NULL,
  raw_text TEXT NOT NULL,
  price_ils INTEGER,
  rooms REAL,
  neighborhood TEXT,
  broker_status TEXT NOT NULL,
  is_match INTEGER NOT NULL,
  reasons TEXT NOT NULL,
  created_at TEXT NOT NULL,
  alerted_at TEXT
)
"""

_CREATE_SCAN_RUNS = """CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_url TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    visible INTEGER NOT NULL DEFAULT 0,
    saved INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    duplicates INTEGER NOT NULL DEFAULT 0,
    older INTEGER NOT NULL DEFAULT 0,
    unknown_dates INTEGER NOT NULL DEFAULT 0,
    missing_links INTEGER NOT NULL DEFAULT 0,
    truncated INTEGER NOT NULL DEFAULT 0,
    stopped_by TEXT,
    error TEXT
)"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    with conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS yad2_import_items (
            listing_id INTEGER PRIMARY KEY,token TEXT NOT NULL UNIQUE,
            published_at TEXT,updated_at TEXT,observed_at TEXT NOT NULL)''')
        conn.execute('CREATE TABLE IF NOT EXISTS group_metadata(group_url TEXT PRIMARY KEY,name TEXT NOT NULL,updated_at TEXT NOT NULL)')
        conn.execute("""CREATE TABLE IF NOT EXISTS telegram_import_messages (
            bot TEXT NOT NULL,message_id TEXT NOT NULL,listing_id INTEGER NOT NULL,
            message_date TEXT NOT NULL,last_seen_at TEXT NOT NULL,
            PRIMARY KEY(bot,message_id,listing_id))""")
        conn.execute(_CREATE_LISTINGS)
        schema = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='listings'"
        ).fetchone()[0]
        if re.search(r"text_hash\s+TEXT\s+NOT\s+NULL\s+UNIQUE", schema, re.I):
            conn.execute("ALTER TABLE listings RENAME TO listings_old_text_unique")
            conn.execute(_CREATE_LISTINGS)
            conn.execute("""INSERT INTO listings
                (id, source, post_url, text_hash, raw_text, price_ils, rooms,
                 neighborhood, broker_status, is_match, reasons, created_at, alerted_at)
                SELECT id, source, post_url, text_hash, raw_text, price_ils, rooms,
                       neighborhood, broker_status, is_match, reasons, created_at, alerted_at
                FROM listings_old_text_unique""")
            conn.execute("DROP TABLE listings_old_text_unique")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(listings)")}
        if "image_url" not in columns:
            conn.execute("ALTER TABLE listings ADD COLUMN image_url TEXT")
        if "image_urls_json" not in columns:
            conn.execute("ALTER TABLE listings ADD COLUMN image_urls_json TEXT NOT NULL DEFAULT '[]'")
        if 'last_seen_at' not in columns:
            conn.execute('ALTER TABLE listings ADD COLUMN last_seen_at TEXT')
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_listings_post_url
            ON listings(post_url) WHERE post_url IS NOT NULL""")
        conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_listings_unlinked_hash
            ON listings(text_hash) WHERE post_url IS NULL""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_listings_text_hash ON listings(text_hash)")
        conn.execute(_CREATE_SCAN_RUNS)
        scan_columns = {row[1] for row in conn.execute('PRAGMA table_info(scan_runs)')}
        for name in ('uncertain', 'fallback_attempts', 'fallback_recovered', 'fallback_failed',
                     'wait_seconds', 'wait_timeouts', 'known_posts', 'fallback_budget_skips', 'fallback_cooldown_skips', 'ignored_image_only'):
            if name not in scan_columns:
                kind = 'REAL' if name == 'wait_seconds' else 'INTEGER'
                conn.execute(f'ALTER TABLE scan_runs ADD COLUMN {name} {kind} NOT NULL DEFAULT 0')
        for name,kind in (('metrics_version','INTEGER NOT NULL DEFAULT 0'),('run_id','TEXT')):
            if name not in scan_columns:conn.execute(f'ALTER TABLE scan_runs ADD COLUMN {name} {kind}')
        conn.execute('''CREATE TABLE IF NOT EXISTS scan_post_observations (
            scan_id INTEGER NOT NULL REFERENCES scan_runs(id), listing_id INTEGER NOT NULL REFERENCES listings(id),
            is_new INTEGER NOT NULL, PRIMARY KEY(scan_id,listing_id))''')
        conn.execute("CREATE INDEX IF NOT EXISTS idx_scan_runs_started ON scan_runs(started_at)")
        conn.execute("""CREATE TABLE IF NOT EXISTS listing_versions (
            id INTEGER PRIMARY KEY, listing_id INTEGER NOT NULL REFERENCES listings(id),
            text_hash TEXT NOT NULL, raw_text TEXT NOT NULL, captured_at TEXT NOT NULL,
            UNIQUE(listing_id,text_hash))""")
        conn.execute("""INSERT OR IGNORE INTO listing_versions(listing_id,text_hash,raw_text,captured_at)
            SELECT id,text_hash,raw_text,created_at FROM listings""")
        # Use actual capture history; AI review timestamps do not prove a post was seen.
        conn.execute('''UPDATE listings SET last_seen_at=COALESCE(
            (SELECT MAX(captured_at) FROM listing_versions v WHERE v.listing_id=listings.id),created_at)
            WHERE last_seen_at IS NULL''')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_listings_last_seen ON listings(last_seen_at)')
        ensure_queue(conn)
        sync_properties(conn)
        from .favorites import ensure
        ensure(conn)
    return conn


def record_scan_run(conn: sqlite3.Connection, group_url: str, started_at: str,
                    counts=None, error: str | None = None) -> None:
    """Keep one durable record for each group attempt, including failures."""
    fields = ("visible", "saved", "updated", "duplicates", "older", "unknown_dates",
              "missing_links", "truncated", "uncertain", "fallback_attempts",
              "fallback_recovered", "fallback_failed", "wait_seconds", "wait_timeouts",
              "known_posts", "fallback_budget_skips", "fallback_cooldown_skips", "ignored_image_only")
    values = [getattr(counts, field, 0) if counts is not None else 0 for field in fields]
    finished = datetime.now(timezone.utc).isoformat()
    with conn:
        cursor = conn.execute(f"""INSERT INTO scan_runs
            (group_url,started_at,finished_at,metrics_version,run_id,{','.join(fields)},stopped_by,error)
            VALUES ({','.join('?' for _ in range(len(fields) + 7))})""",
            (group_url, started_at, finished, int(hasattr(counts, "eligible_urls")), telemetry.run_id(),
             *values, getattr(counts, "stopped_by", None), error))
        scan_id = cursor.lastrowid
        if counts is not None:
            for url in getattr(counts,"eligible_urls",set()):
                conn.execute('INSERT OR IGNORE INTO scan_post_observations SELECT ?,id,? FROM listings WHERE post_url=?',
                             (scan_id,int(url in getattr(counts,"new_urls",set())),url))
    began=datetime.fromisoformat(started_at.replace('Z','+00:00'))
    if began.tzinfo is None:began=began.replace(tzinfo=timezone.utc)
    elapsed=(datetime.fromisoformat(finished)-began).total_seconds()
    telemetry.event('group_scan_finished',group_url=group_url,scan_id=scan_id,elapsed_seconds=round(elapsed,3),
                    status='error' if error else 'ok',error_category=telemetry.category(error) if error else None,
                    stopped_by=getattr(counts,'stopped_by',None),**dict(zip(fields,values)))


def scan_stats(conn: sqlite3.Connection, since: str):
    return conn.execute("""SELECT group_url, COUNT(*) AS runs,
        SUM(CASE WHEN error IS NULL THEN 1 ELSE 0 END) AS successful,
        SUM(visible) AS visible, SUM(saved) AS saved, SUM(updated) AS updated,
        SUM(duplicates) AS duplicates, SUM(known_posts) AS known_posts, SUM(ignored_image_only) AS ignored_image_only,
        SUM(fallback_budget_skips) AS fallback_budget_skips,
        SUM(fallback_cooldown_skips) AS fallback_cooldown_skips,
        SUM(CASE WHEN stopped_by LIKE '%scroll limit' THEN 1 ELSE 0 END) AS scroll_cap_hits, SUM(CASE WHEN stopped_by LIKE '%post limit%'
        THEN 1 ELSE 0 END) AS cap_hits, SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS failures,
        SUM(fallback_attempts) AS fallback_attempts, SUM(fallback_recovered) AS fallback_recovered,
        SUM(uncertain) AS uncertain, SUM(wait_seconds) AS wait_seconds
        FROM scan_runs WHERE started_at >= ? GROUP BY group_url ORDER BY group_url""",
        (since,)).fetchall()


def scan_daily_stats(conn: sqlite3.Connection, since: str):
    return conn.execute("""SELECT substr(started_at,1,10) AS utc_day,
        group_url, COUNT(*) AS runs, SUM(saved) AS saved
        FROM scan_runs WHERE started_at >= ?
        GROUP BY utc_day,group_url ORDER BY utc_day DESC,group_url""",
        (since,)).fetchall()


def capture(conn: sqlite3.Connection, text: str, browser_url: str = "", *,
            source: str = "facebook_user_capture", update_existing: bool = False,
            defer_match: bool = False, image_url: str = "",
            image_urls: list[str] | None = None) -> CaptureResult:
    text = text.strip()
    if len(text) < 15:
        raise ValueError("Copied text is too short. Select and copy the post body first.")
    if len(text) > 30000:
        raise ValueError("Copied text is unusually long; copy only a single post.")
    text_hash = hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()
    if source in {'telegram_yad2','telegram_alert'}:
        from .telegram_import import yad2_url, photo_data, telegram_message
        clean_url = yad2_url(browser_url) or (browser_url if telegram_message(browser_url) else None)
        if not clean_url: raise ValueError('Telegram alerts require a recognized Yad2 URL or configured Telegram message identity')
        clean_images = list(dict.fromkeys(photo for value in ([image_url] + (image_urls or [])) if (photo := photo_data(value))))[:6]
    elif source == 'yad2_feed':
        from .telegram_import import yad2_url
        from .yad2_import import image_url as yad2_image
        clean_url = yad2_url(browser_url)
        if not clean_url: raise ValueError('Direct Yad2 imports require a recognized item URL')
        clean_images = list(dict.fromkeys(photo for value in ([image_url] + (image_urls or [])) if (photo := yad2_image(value))))[:6]
    else:
        clean_url = permalink_from_browser(browser_url)
        clean_images = None
    clean_images = clean_images if clean_images is not None else list(dict.fromkeys(
        cleaned for candidate in ([image_url] + (image_urls or []))
        if (cleaned := image_from_browser(candidate))))[:6]
    clean_image = clean_images[0] if clean_images else None
    parsed = extract_listing(text)
    is_match = int(parsed.is_match and not defer_match)
    reasons = "Awaiting Codex review" if defer_match else "; ".join(parsed.reasons)
    with conn:
        seen_at = timestamp()
        if clean_url:
            old = conn.execute(
                "SELECT id, text_hash, raw_text, image_url, image_urls_json, is_match FROM listings WHERE post_url=?", (clean_url,)
            ).fetchone()
            if old is not None:
                conn.execute('UPDATE listings SET last_seen_at=? WHERE id=?', (seen_at, old['id']))
                old_images = json.loads(old["image_urls_json"] or "[]")
                merged_images = list(dict.fromkeys(
                    clean_images + old_images + ([old["image_url"]] if old["image_url"] else [])))[:6]
                if source in {'telegram_yad2','telegram_alert'} and clean_images:
                    # One alert photo is the current source image, not another gallery angle.
                    # Replacing it also avoids duplicate browser/API encodings after migration.
                    merged_images = clean_images
                images_changed = merged_images != old_images or (clean_image and clean_image != old["image_url"])
                collapsed = bool(re.search(r'(?:…|\.\.\.)\s*(?:עוד|ראה עוד|הצג עוד|See more)\s*$', text, re.I))
                if update_existing and text_hash != old['text_hash'] and not collapsed:
                    conn.execute("""INSERT OR IGNORE INTO listing_versions
                        (listing_id,text_hash,raw_text,captured_at) VALUES (?,?,?,?)""",
                        (old['id'], old['text_hash'], old['raw_text'], timestamp()))
                    conn.execute("""
                        UPDATE listings SET source=?, text_hash=?, raw_text=?, price_ils=?,
                            rooms=?, neighborhood=?, broker_status=?, is_match=?, reasons=?,
                            image_url=COALESCE(?, image_url), image_urls_json=?, alerted_at=NULL
                        WHERE id=?
                    """, (source, text_hash, text, parsed.price_ils, parsed.rooms,
                          parsed.neighborhood, parsed.broker_status, is_match,
                          reasons, clean_image, json.dumps(merged_images), old["id"]))
                    conn.execute("""INSERT OR IGNORE INTO listing_versions
                        (listing_id,text_hash,raw_text,captured_at) VALUES (?,?,?,?)""",
                        (old['id'], text_hash, text, timestamp()))
                    if source in {'facebook_group_scan', 'telegram_yad2', 'telegram_alert', 'yad2_feed'}:
                        enqueue(conn, old['id'], text_hash)
                    link_post(conn, old['id'])
                    return CaptureResult(int(old["id"]), False, parsed, clean_url,
                                         updated=True,
                                         newly_matched=bool(is_match and not old["is_match"]))
                if images_changed:
                    conn.execute("UPDATE listings SET image_url=COALESCE(?, image_url), image_urls_json=? WHERE id=?",
                                 (clean_image, json.dumps(merged_images), old["id"]))
                    link_post(conn, old['id'])
                    return CaptureResult(int(old["id"]), False, parsed, clean_url,
                                         updated=True)
                return CaptureResult(int(old["id"]), False, parsed, clean_url)
        else:
            old = conn.execute("SELECT id FROM listings WHERE text_hash=? LIMIT 1",
                               (text_hash,)).fetchone()
            if old is not None:
                conn.execute('UPDATE listings SET last_seen_at=? WHERE id=?', (seen_at, old['id']))
                return CaptureResult(int(old["id"]), False, parsed, None)
        cur = conn.execute("""
            INSERT INTO listings
             (source,post_url,image_url,image_urls_json,text_hash,raw_text,price_ils,rooms,neighborhood,
              broker_status,is_match,reasons,created_at,last_seen_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            source, clean_url, clean_image, json.dumps(clean_images), text_hash, text, parsed.price_ils, parsed.rooms,
            parsed.neighborhood, parsed.broker_status, is_match,
            reasons, seen_at, seen_at
        ))
        item_id = int(cur.lastrowid)
        conn.execute("""INSERT INTO listing_versions
            (listing_id,text_hash,raw_text,captured_at) VALUES (?,?,?,?)""",
            (item_id, text_hash, text, timestamp()))
        if source in {'facebook_group_scan', 'telegram_yad2', 'telegram_alert', 'yad2_feed'}:
            enqueue(conn, item_id, text_hash)
        link_post(conn, item_id)
    return CaptureResult(item_id, True, parsed, clean_url,
                         newly_matched=bool(is_match))


def pending_alerts(conn: sqlite3.Connection):
    return conn.execute("""
        SELECT * FROM listings WHERE is_match = 1 AND alerted_at IS NULL
        ORDER BY id ASC
    """).fetchall()


def mark_alerted(conn: sqlite3.Connection, listing_id: int) -> None:
    with conn:
        conn.execute("UPDATE listings SET alerted_at=? WHERE id=?",
                     (datetime.now(timezone.utc).isoformat(), listing_id))


def recent(conn: sqlite3.Connection, limit: int = 20):
    return conn.execute("SELECT * FROM listings ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
