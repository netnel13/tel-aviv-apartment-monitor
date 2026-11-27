"""Stable post identities and durable, bounded retry state for incomplete cards."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from urllib.parse import parse_qs, urlparse

from .store import permalink_from_browser


def post_id(url):
    canonical = permalink_from_browser(url)
    if not canonical:
        return None
    parsed = urlparse(canonical)
    match = re.search(r'/(?:posts|permalink)/([^/]+)$', parsed.path)
    if match:
        return match[1]
    return parse_qs(parsed.query).get('story_fbid', [None])[0]


def ensure(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS scan_extraction_issues (
        post_id TEXT PRIMARY KEY, group_url TEXT NOT NULL, post_url TEXT NOT NULL,
        raw_text TEXT NOT NULL, issue TEXT NOT NULL, content_hash TEXT NOT NULL,
        last_seen_at TEXT NOT NULL, last_attempt_at TEXT, retry_after TEXT)''')
    columns = {row[1] for row in conn.execute('PRAGMA table_info(scan_extraction_issues)')}
    if 'image_urls_json' not in columns:
        conn.execute("ALTER TABLE scan_extraction_issues ADD COLUMN image_urls_json TEXT NOT NULL DEFAULT '[]'")
    conn.execute('''CREATE TABLE IF NOT EXISTS scan_ignored_posts (
        post_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL, last_seen_at TEXT NOT NULL)''')
    # Old image-only recovery candidates are now skips, not pending work.
    conn.execute("INSERT OR IGNORE INTO scan_ignored_posts SELECT post_id,content_hash,last_seen_at FROM scan_extraction_issues WHERE issue='image_only'")
    conn.execute("DELETE FROM scan_extraction_issues WHERE issue='image_only'")
    conn.commit()


def fingerprint(post):
    content = [post.get('text',''),post.get('extraction_method'),bool(post.get('truncated'))]
    return hashlib.sha256(json.dumps(content,ensure_ascii=False).encode()).hexdigest()


def cooling_down(conn, url, post):
    row = conn.execute('SELECT content_hash,retry_after FROM scan_extraction_issues WHERE post_id=?',
                       (post_id(url),)).fetchone()
    return bool(row and row['content_hash'] == fingerprint(post) and row['retry_after']
                and row['retry_after'] > datetime.now(timezone.utc).isoformat())


def record_issue(conn, group, url, post, issue, *, failed=False):
    now = datetime.now(timezone.utc)
    identifier = post_id(url)
    content_hash = fingerprint(post)
    with conn:
        old = conn.execute('SELECT * FROM scan_extraction_issues WHERE post_id=?',(identifier,)).fetchone()
        same = old and old['content_hash'] == content_hash
        images = post.get('image_urls') or (json.loads(old['image_urls_json']) if same else [])
        attempted = now.isoformat() if failed else old['last_attempt_at'] if same else None
        retry = (now + timedelta(hours=24)).isoformat() if failed else old['retry_after'] if same else None
        conn.execute('''INSERT INTO scan_extraction_issues
            (post_id,group_url,post_url,raw_text,issue,content_hash,last_seen_at,last_attempt_at,retry_after,image_urls_json)
            VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(post_id) DO UPDATE SET group_url=excluded.group_url,post_url=excluded.post_url,
            raw_text=excluded.raw_text,issue=excluded.issue,content_hash=excluded.content_hash,
            last_seen_at=excluded.last_seen_at,last_attempt_at=excluded.last_attempt_at,retry_after=excluded.retry_after,
            image_urls_json=excluded.image_urls_json''',
            (identifier,group,url,str(post.get('text',''))[:30000],issue,content_hash,now.isoformat(),attempted,retry,json.dumps(images)))


def resolved(conn, url):
    with conn:
        conn.execute('DELETE FROM scan_extraction_issues WHERE post_id=?',(post_id(url),))
        conn.execute('DELETE FROM scan_ignored_posts WHERE post_id=?',(post_id(url),))


def ignored(conn, url, post):
    row=conn.execute('SELECT content_hash FROM scan_ignored_posts WHERE post_id=?',(post_id(url),)).fetchone()
    return bool(row and row['content_hash']==fingerprint(post))


def ignore_image_only(conn, url, post):
    with conn:
        conn.execute('INSERT INTO scan_ignored_posts VALUES(?,?,?) ON CONFLICT(post_id) DO UPDATE SET content_hash=excluded.content_hash,last_seen_at=excluded.last_seen_at',
                     (post_id(url),fingerprint(post),datetime.now(timezone.utc).isoformat()))
        conn.execute('DELETE FROM scan_extraction_issues WHERE post_id=?',(post_id(url),))
