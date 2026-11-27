"""Rolling report selection and the latest scan's newly captured source posts."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json


def window_urls(conn, *, days=7, limit=None, now=None):
    if days < 1 or (limit is not None and limit < 1):
        raise ValueError('Report days and an optional limit must be positive')
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=days)).isoformat()
    query = """SELECT post_url FROM (
        SELECT l.*, CASE WHEN source IN ('telegram_yad2','telegram_alert') THEN
            COALESCE((SELECT MAX(message_date) FROM telegram_import_messages t WHERE t.listing_id=l.id),created_at)
            ELSE COALESCE(last_seen_at,created_at) END AS observed_at
        FROM listings l WHERE source IN ('facebook_group_scan','telegram_yad2','telegram_alert','yad2_feed')
        AND post_url IS NOT NULL)
        WHERE julianday(observed_at) >= julianday(?)
        ORDER BY julianday(observed_at) DESC,id DESC"""
    params = [cutoff]
    if limit is not None:
        query += ' LIMIT ?'
        params.append(limit)
    return {row[0] for row in conn.execute(query, params)}


def _ensure_context(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS report_context (
        id INTEGER PRIMARY KEY CHECK(id=1),started_at TEXT NOT NULL,
        finished_at TEXT NOT NULL,new_urls_json TEXT NOT NULL)''')


def remember_scan(conn, *, started_at, new_urls):
    with conn:
        _ensure_context(conn)
        conn.execute('''INSERT OR REPLACE INTO report_context VALUES (1,?,?,?)''',
                     (started_at, datetime.now(timezone.utc).isoformat(), json.dumps(sorted(new_urls))))


def latest_new_urls(conn):
    with conn:
        _ensure_context(conn)
        row = conn.execute('SELECT new_urls_json FROM report_context WHERE id=1').fetchone()
    if row:
        return set(json.loads(row[0]))
    # Migration fallback: old history recorded groups, without a whole-cycle ID.
    # The latest successful group is the only scan window we can identify reliably.
    scan = conn.execute('''SELECT started_at,finished_at FROM scan_runs
        WHERE error IS NULL ORDER BY id DESC LIMIT 1''').fetchone()
    if scan is None:
        return set()
    return {row[0] for row in conn.execute('''SELECT post_url FROM listings
        WHERE source='facebook_group_scan' AND post_url IS NOT NULL
          AND julianday(created_at) BETWEEN julianday(?) AND julianday(?)''', tuple(scan))}
