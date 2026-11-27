"""Conservative property identity, with stricter equivalence for review reuse."""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import hashlib
import json
import re
from urllib.parse import urlparse

from .extract import normalize_text, parse_price, parse_rooms, parse_neighborhood
from .review_queue import timestamp

BUMP = re.compile(r'^(?:bump|up|repost|הקפצה|מקפיץ|מקפיצה|מפרסם שוב|מפרסמת שוב)[!. ]*$', re.I)
MATCHER_VERSION = '2'


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _words(text: str) -> str:
    text = normalize_text(text)
    text = re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))', '', text)
    return ' '.join(re.findall(r'\d+(?:[.,]\d+)*|[^\W\d_]+', text, re.UNICODE))


def _city(value: str) -> str:
    value = _words(value)
    if value in {'tel aviv','tel aviv yafo','tel aviv jafo','tel aviv jaffa','telaviv',
                 'תל אביב','תל אביב יפו','תלאביב','תלאביביפו'}:
        return 'tel aviv'
    return value


def review_key(text: str) -> str:
    # Preserve word order and negation inside each sentence. Only reorder whole
    # sentences, ignore punctuation/emoji, and remove standalone bump labels.
    lines = [line for line in text.splitlines() if not BUMP.fullmatch(line.strip())]
    sentences = re.split(r'(?<!\d)[.]|[.](?!\d)|[!?;\n]+', '\n'.join(lines))
    return _hash(sorted(part for sentence in sentences if (part := _words(sentence))))


def _location(text: str) -> str:
    match = re.search(r"(?:ברחוב|ברח['׳]?|רחוב|רח['׳])\s+([^\n,;.!?]{2,45})", text)
    if match:
        value = match.group(1)
        numbered = re.match(r'(.{2,30}?\s+\d+[א-תa-z]?)\b', value)
        return _words(numbered.group(1) if numbered else value.split(' ליד ')[0].split(' דירת ')[0])
    match = re.search(r'\b(?:\d+\s+)?[a-z][a-z ]{1,35}\s+(?:street|st\.|road|rd\.)\b', text, re.I)
    return _words(match.group(0)) if match else ''


def _photos(row) -> list[str]:
    result = []
    values = json.loads(row['image_urls_json'] or '[]') if 'image_urls_json' in row.keys() else []
    if row['image_url']:
        values.append(row['image_url'])
    for value in values:
        host = (urlparse(value).hostname or '').lower()
        if host == 'fbcdn.net' or host.endswith('.fbcdn.net') or host.endswith('.yad2.co.il'):
            result.append(photo_key(value))
    return sorted(set(result))


def photo_key(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    name = parsed.path.rsplit('/', 1)[-1]
    if (host == 'fbcdn.net' or host.endswith('.fbcdn.net')) and len(name) > 15:
        return name
    if host == 'yad2.co.il' or host.endswith('.yad2.co.il'):
        # Only the asset path identifies the photo; signed query strings expire.
        return host + parsed.path
    return url


def describe(row, review=None) -> dict:
    text = row['raw_text']
    location = _location(text)
    if not location and review is not None and 'location_detail' in review.keys() and review['location_detail']:
        location = _words(review['location_detail'])
    floor = re.search(r'(?:קומה|floor)\s*[:\-]?\s*(\d+)', text, re.I)
    size = re.search(r'(\d{2,3})\s*(?:מ["״]?ר|מטר|sqm|sq\s*m)', text, re.I)
    unit = re.search(r'(?:דירה|apartment|apt|unit)\s*(?:מספר|number|no\.?|#)\s*(\d+)', text, re.I)
    return dict(text=text, body=_words(text), key=review_key(text),
                price=parse_price(text), rooms=parse_rooms(text), area=parse_neighborhood(text),
                city=_city(review['city'] or '') if review is not None and 'city' in review.keys() else '',
                location=location, floor=floor.group(1) if floor else None,
                size=size.group(1) if size else None, unit=unit.group(1) if unit else None, photos=_photos(row))


def identity_match(first: dict, second: dict) -> tuple[str, float] | None:
    if min(len(first['body']), len(second['body'])) < 30:
        return None
    if first['key'] == second['key']:
        return 'same_content', 1.0
    if min(len(first['body']), len(second['body'])) < 100:
        return None
    # Multiple identical photos plus almost identical copy can survive a small
    # correction in advertised size. Floors/units and materially different sizes
    # remain conflicts; price and broker contact alone never establish identity.
    shared_photos = len(set(first['photos']) & set(second['photos']))
    same_rooms = first['rooms'] is not None and first['rooms'] == second['rooms']
    ratio = None
    if shared_photos >= 2 and same_rooms:
        hard_conflict = any(first.get(field) is not None and second.get(field) is not None
                            and first[field] != second[field] for field in ('floor', 'unit', 'area'))
        hard_conflict |= bool(first.get('city') and second.get('city')
                              and _city(first['city']) != _city(second['city']))
        hard_conflict |= bool(first['location'] and second['location']
                              and first['location'] != second['location'])
        sizes = [float(item['size']) for item in (first, second) if item.get('size')]
        if len(sizes) == 2:
            hard_conflict |= abs(sizes[0] - sizes[1]) > max(3, min(sizes) * .05)
        if not hard_conflict:
            ratio = SequenceMatcher(None, first['body'], second['body'], autojunk=False).ratio()
            if ratio >= .90:
                return 'multiple_photos_text', round(ratio, 4)
    for field in ('rooms', 'area', 'floor', 'size', 'unit'):
        if first.get(field) is not None and second.get(field) is not None and first[field] != second[field]:
            return None
    if first.get('city') and second.get('city') and _city(first['city']) != _city(second['city']):
        return None
    a, b = first['location'], second['location']
    if not a or not b or a != b:
        return None  # Common rent, room count, or broker wording is not enough.
    ratio = SequenceMatcher(None, first['body'], second['body'], autojunk=False).ratio()
    shared_photo = bool(set(first['photos']) & set(second['photos']))
    same_rooms = first['rooms'] is not None and first['rooms'] == second['rooms']
    if shared_photo and same_rooms and ratio >= .78:
        return 'location_photo_text', round(ratio, 4)
    # Address + near-identical description, with no changes to non-rent numbers.
    def numbers(item):
        values = Counter(re.findall(r'\d+(?:[.,]\d+)*', item['body']))
        if item['price'] is not None:
            values.pop(str(item['price']), None)
        return values
    numbered_address = bool(re.search(r'\d', a))
    same_structure = all(first[field] is not None and first[field] == second[field]
                         for field in ('floor', 'size'))
    if same_rooms and numbered_address and ratio >= .94 and (numbers(first) == numbers(second) or same_structure):
        return 'address_text', round(ratio, 4)
    return None


def _anchors(item: dict) -> set[str]:
    words = item['body'].split()
    shingles = {_hash(words[i:i+5]) for i in range(max(0, len(words)-4))}
    anchors = {'review:' + item['key']}
    anchors.update('text:' + value for value in sorted(shingles)[:8])
    anchors.update('photo:' + value for value in item['photos'])
    if item['location']:
        anchors.add('location:' + item['location'])
    return anchors


def ensure_properties(conn):
    from .property_controls import ensure
    ensure(conn)
    conn.execute('CREATE TABLE IF NOT EXISTS property_metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL)')
    conn.execute("""CREATE TABLE IF NOT EXISTS properties (
        id INTEGER PRIMARY KEY, created_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS property_posts (
        listing_id INTEGER PRIMARY KEY REFERENCES listings(id), property_id INTEGER NOT NULL REFERENCES properties(id),
        text_hash TEXT NOT NULL, review_key TEXT NOT NULL, descriptor_json TEXT NOT NULL,
        method TEXT NOT NULL, score REAL NOT NULL, content_updated_at TEXT NOT NULL)""")
    conn.execute('CREATE INDEX IF NOT EXISTS idx_property_posts_property ON property_posts(property_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_property_posts_review ON property_posts(review_key)')
    conn.execute("""CREATE TABLE IF NOT EXISTS property_keys (
        listing_id INTEGER NOT NULL REFERENCES listings(id), anchor TEXT NOT NULL,
        PRIMARY KEY(listing_id,anchor))""")
    conn.execute('CREATE INDEX IF NOT EXISTS idx_property_keys_anchor ON property_keys(anchor)')
    conn.execute("""CREATE TABLE IF NOT EXISTS property_alerts (
        property_id INTEGER NOT NULL, facts_hash TEXT NOT NULL, listing_id INTEGER NOT NULL,
        alerted_at TEXT NOT NULL, PRIMARY KEY(property_id,facts_hash))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS property_review_reuse (
        listing_id INTEGER NOT NULL, text_hash TEXT NOT NULL, source_listing_id INTEGER NOT NULL,
        source_text_hash TEXT NOT NULL, reused_at TEXT NOT NULL, PRIMARY KEY(listing_id,text_hash))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS property_merges (
        from_property_id INTEGER PRIMARY KEY,to_property_id INTEGER NOT NULL,
        method TEXT NOT NULL,merged_at TEXT NOT NULL)""")


def link_post(conn, listing_id: int, review=None) -> int:
    """Called inside the capture/review transaction; keeps an auditable association."""
    row = conn.execute('SELECT * FROM listings WHERE id=?', (listing_id,)).fetchone()
    item = describe(row, review)
    old = conn.execute('SELECT * FROM property_posts WHERE listing_id=?', (listing_id,)).fetchone()
    if old and old['text_hash'] == row['text_hash'] and review is None:
        item = json.loads(old['descriptor_json'])
        item['photos'] = _photos(row)
    anchors = _anchors(item)
    markers = ','.join('?' for _ in anchors)
    candidates = conn.execute(f"""SELECT DISTINCT p.* FROM property_posts p
        JOIN property_keys k ON k.listing_id=p.listing_id
        WHERE k.anchor IN ({markers}) AND p.listing_id!=? ORDER BY p.property_id,p.listing_id""",
        (*sorted(anchors), listing_id)).fetchall()
    chosen = None
    if old:
        previous = json.loads(old['descriptor_json'])
        conflict = any(item.get(field) and previous.get(field) and item[field] != previous[field]
                       for field in ('rooms', 'area', 'floor', 'size', 'unit', 'location'))
        conflict = conflict or (item.get('city') and previous.get('city') and _city(item['city']) != _city(previous['city']))
        from .property_controls import explicitly_linked
        if not conflict or explicitly_linked(conn, listing_id, old['property_id']):
            chosen = (old['property_id'], old['method'] if old['text_hash'] == row['text_hash']
                      else 'same_post_edit', old['score'])
    if chosen is None or old:
        for candidate in candidates:
            if chosen and candidate['property_id'] >= chosen[0]:
                continue
            from .property_controls import blocked
            candidate_ids = [r[0] for r in conn.execute('SELECT listing_id FROM property_posts WHERE property_id=?', (candidate['property_id'],))]
            chosen_ids = [r[0] for r in conn.execute('SELECT listing_id FROM property_posts WHERE property_id=?', (chosen[0],))] if chosen else []
            if blocked(conn, [listing_id, *chosen_ids], candidate_ids):
                continue
            matched = identity_match(item, json.loads(candidate['descriptor_json']))
            if not matched:
                continue
            peers = conn.execute('SELECT descriptor_json FROM property_posts WHERE property_id=? AND listing_id!=?',
                                 (candidate['property_id'], listing_id)).fetchall()
            # Prevent A≈B≈C chains from merging A and C without supporting evidence.
            prior = conn.execute('SELECT descriptor_json FROM property_posts WHERE property_id=? AND listing_id!=?',
                                 (chosen[0], listing_id)).fetchall() if chosen else []
            compatible = all(identity_match(item, json.loads(peer[0])) for peer in peers)
            compatible = compatible and all(identity_match(json.loads(a[0]), json.loads(b[0]))
                                            for a in prior for b in peers)
            if compatible:
                if chosen and chosen[0] != candidate['property_id']:
                    previous_id = chosen[0]
                    conn.execute('UPDATE property_posts SET property_id=? WHERE property_id=?',
                                 (candidate['property_id'], previous_id))
                    conn.execute("""INSERT OR IGNORE INTO property_alerts
                        (property_id,facts_hash,listing_id,alerted_at)
                        SELECT ?,facts_hash,listing_id,alerted_at FROM property_alerts WHERE property_id=?""",
                        (candidate['property_id'], previous_id))
                    conn.execute('DELETE FROM property_alerts WHERE property_id=?', (previous_id,))
                    conn.execute('INSERT OR REPLACE INTO property_merges VALUES (?,?,?,?)',
                                 (previous_id, candidate['property_id'], matched[0], timestamp()))
                chosen = (candidate['property_id'], *matched)
                break
    if chosen is None:
        prop = conn.execute('INSERT INTO properties(created_at) VALUES (?)', (timestamp(),)).lastrowid
        chosen = (prop, 'new_property', 1.0)
    updated_at = old['content_updated_at'] if old and old['text_hash'] == row['text_hash'] else timestamp()
    if old is None:
        version = conn.execute('SELECT MAX(captured_at) FROM listing_versions WHERE listing_id=?', (listing_id,)).fetchone()
        updated_at = version[0] or row['created_at']
    conn.execute("""INSERT INTO property_posts
        (listing_id,property_id,text_hash,review_key,descriptor_json,method,score,content_updated_at)
        VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(listing_id) DO UPDATE SET
        property_id=excluded.property_id,text_hash=excluded.text_hash,review_key=excluded.review_key,
        descriptor_json=excluded.descriptor_json,method=excluded.method,score=excluded.score,
        content_updated_at=excluded.content_updated_at""",
        (listing_id, chosen[0], row['text_hash'], item['key'], json.dumps(item, ensure_ascii=False),
         chosen[1], chosen[2], updated_at))
    conn.execute('DELETE FROM property_keys WHERE listing_id=?', (listing_id,))
    conn.executemany('INSERT INTO property_keys(listing_id,anchor) VALUES (?,?)',
                     [(listing_id, value) for value in anchors])
    return int(chosen[0])


def sync_properties(conn):
    """Backfill missing associations and enrich candidates with existing AI locations."""
    ensure_properties(conn)
    has_reviews = conn.execute("SELECT 1 FROM sqlite_master WHERE name='ai_reviews'").fetchone()
    version = conn.execute("SELECT value FROM property_metadata WHERE key='matcher_version'").fetchone()
    condition = '' if version is None or version[0] != MATCHER_VERSION else 'WHERE p.listing_id IS NULL OR p.text_hash!=l.text_hash'
    rows = conn.execute(f"""SELECT l.id FROM listings l LEFT JOIN property_posts p ON p.listing_id=l.id
        {condition} ORDER BY l.created_at,l.id""").fetchall()
    for row in rows:
        review = conn.execute('SELECT * FROM ai_reviews WHERE listing_id=? AND text_hash=(SELECT text_hash FROM listings WHERE id=?)',
                              (row[0], row[0])).fetchone() if has_reviews else None
        link_post(conn, row[0], review)
    conn.execute("INSERT OR REPLACE INTO property_metadata(key,value) VALUES ('matcher_version',?)", (MATCHER_VERSION,))


def equivalent_review(conn, row, rubric_hash: str, screen_hash: str):
    return conn.execute("""SELECT r.* FROM property_posts target
        JOIN property_posts peer ON peer.property_id=target.property_id AND peer.review_key=target.review_key
        JOIN listings l ON l.id=peer.listing_id AND l.text_hash=peer.text_hash
        JOIN ai_reviews r ON r.listing_id=l.id AND r.text_hash=l.text_hash
        WHERE target.listing_id=? AND target.text_hash=? AND r.criteria_hash=?
          AND (r.screen_hash IS NULL OR r.screen_hash=?) ORDER BY r.reviewed_at DESC LIMIT 1""",
        (row['id'], row['text_hash'], rubric_hash, screen_hash)).fetchone()


def property_urls(conn, urls: set[str]) -> set[str]:
    if not urls:
        return urls
    markers = ','.join('?' for _ in urls)
    peers = conn.execute(f"""SELECT l.post_url FROM listings l JOIN property_posts p ON p.listing_id=l.id
        WHERE l.post_url IS NOT NULL AND p.property_id IN (
            SELECT chosen.property_id FROM property_posts chosen JOIN listings source ON source.id=chosen.listing_id
            WHERE source.post_url IN ({markers}))""", tuple(sorted(urls))).fetchall()
    return urls | {row[0] for row in peers}


def record_review_reuse(conn, row, cached):
    conn.execute("""INSERT OR REPLACE INTO property_review_reuse
        (listing_id,text_hash,source_listing_id,source_text_hash,reused_at) VALUES (?,?,?,?,?)""",
        (row['id'], row['text_hash'], cached['listing_id'], cached['text_hash'], timestamp()))


def alert_facts(row, review=None) -> str:
    if review is None:
        return _hash(dict(price=row['price_ils'], rooms=row['rooms'], area=row['neighborhood'],
                          broker=row['broker_status'], content=review_key(row['raw_text'])))
    fields = ('verdict','price_ils','rooms','neighborhood','broker','city','location_detail',
              'entry_date','arnona_monthly_ils','vaad_monthly_ils')
    facts = {field: _words(str(review[field])) if isinstance(review[field], str) else review[field]
             for field in fields}
    facts['city'] = _city(review['city'] or '')
    for fee in ('arnona','vaad'):
        if review[fee + '_monthly_ils'] is None:
            facts[fee + '_detail'] = _words(review[fee + '_detail'] or '')
    facts['tags'] = sorted(set(json.loads(review['tags_json'] or '[]')))
    return _hash(facts)


def seed_alerts(conn):
    """Import delivery history without sending or resetting any notifications."""
    has_reviews = conn.execute("SELECT 1 FROM sqlite_master WHERE name='ai_reviews'").fetchone()
    for row in conn.execute("""SELECT l.*,p.property_id FROM listings l JOIN property_posts p
        ON p.listing_id=l.id WHERE l.alerted_at IS NOT NULL AND p.text_hash=l.text_hash""").fetchall():
        review = conn.execute('SELECT * FROM ai_reviews WHERE listing_id=? AND text_hash=?',
                              (row['id'], row['text_hash'])).fetchone() if has_reviews else None
        conn.execute("""INSERT OR IGNORE INTO property_alerts
            (property_id,facts_hash,listing_id,alerted_at) VALUES (?,?,?,?)""",
            (row['property_id'], alert_facts(row, review), row['id'], row['alerted_at']))
