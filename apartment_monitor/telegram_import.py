"""Validate and persist Yad2 alerts from the configured Telegram bot."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
import base64
import re

SOURCE = 'telegram_alert'
BOT = 'aptapt_finder2_bot'
PEER_ID = '8377058283'
BOTS = {BOT: PEER_ID, 'Rent_tlv_bot': '7616626803'}  # Verified account IDs, not display names.


def yad2_url(value):
    if not isinstance(value, str): return None
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or parsed.netloc.lower() not in {'www.yad2.co.il', 'yad2.co.il'}: return None
    match = re.fullmatch(r'/realestate/(?:rent/)?item/([A-Za-z0-9_-]+)/?', parsed.path)
    return 'https://www.yad2.co.il/realestate/item/' + match[1] if match else None



def telegram_message(value):
    """Parse an internal message identity; presentation links open its bot chat."""
    match = re.fullmatch(r'urn:telegram:bot:([A-Za-z0-9_]+):message:([1-9][0-9]*)', value or '')
    return match.groups() if match and match[1] in BOTS else None


def alert_identity(item):
    bot = next((name for name, peer in BOTS.items() if peer == item.get('peer')), None)
    if not bot or (item.get('bot') and item['bot'] != bot): return None
    links = {link for value in item.get('urls', []) if (link := yad2_url(value))}
    if len(links) == 1: return bot, next(iter(links))
    # Rent_tlv_bot's free alerts omit the paid original link. Never use its plans URL as a listing.
    text = item.get('text') or ''
    if (not links and bot == 'Rent_tlv_bot' and str(item.get('id', '')).isdigit()
            and int(item['id']) > 0 and all(label in text for label in ('להשכרה', 'מחיר:', 'חדרים:'))):
        return bot, f"urn:telegram:bot:{bot}:message:{item['id']}"
    return None

def photo_data(value):
    """Only bounded JPEG bytes, never Telegram blob URLs or arbitrary data URLs."""
    if not isinstance(value, str) or not value.startswith('data:image/jpeg;base64,') or len(value) > 1100000: return None
    try: data = base64.b64decode(value.split(',', 1)[1], validate=True)
    except ValueError: return None
    return value if data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9') else None


def import_messages(conn, messages, *, days=7, now=None):
    from .store import capture
    now = now or datetime.now(timezone.utc)
    if days < 1: raise ValueError('Days must be positive')
    with conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS telegram_import_messages (
            bot TEXT NOT NULL,message_id TEXT NOT NULL,listing_id INTEGER NOT NULL,
            message_date TEXT NOT NULL,last_seen_at TEXT NOT NULL,
            PRIMARY KEY(bot,message_id,listing_id))''')
    counts = dict(messages=0, saved=0, updated=0, duplicates=0, skipped=0, older=0, photos=0)
    urls = set()
    for item in messages:
        counts['messages'] += 1
        identity = alert_identity(item)
        try:
            when = datetime.fromtimestamp(int(item['timestamp']), timezone.utc)
            valid = (identity is not None and str(item['id']).isdigit()
                     and 15 <= len(item.get('text', '').strip()) <= 29000)
        except (KeyError, TypeError, ValueError, OverflowError, OSError): valid = False
        if not valid: counts['skipped'] += 1; continue
        if when < now - timedelta(days=days): counts['older'] += 1; continue
        if when > now + timedelta(minutes=5): counts['skipped'] += 1; continue
        bot, url = identity
        existing = conn.execute('SELECT id,source FROM listings WHERE post_url=?',(url,)).fetchone()
        if existing and existing['source'] == 'yad2_feed':
            # A short alert must not replace the full direct-source record/gallery.
            with conn:
                conn.execute('INSERT OR REPLACE INTO telegram_import_messages VALUES(?,?,?,?,?)',
                             (bot,str(item['id']),existing['id'],when.isoformat(),now.isoformat()))
            counts['duplicates'] += 1
            urls.add(url)
            continue
        # Keep identity and post age separate from the time this importer ran.
        photo = photo_data(item.get('photo'))
        if telegram_message(url):
            provenance = (f'Apartment alert via Telegram @{bot}. Message {item["id"]}.\n'
                          f'Telegram chat: https://web.telegram.org/k/#@{bot}\n'
                          'Original listing URL and exact address are not provided in this free alert; premium access is advertised. Do not infer them.')
        else:
            provenance = f'Yad2 alert via Telegram @{bot}.\nListing URL: {url}'
        text = item['text'].strip() + '\n\nSource: ' + provenance + '\nOnly the alert was captured; current availability and omitted details are unverified.'
        result = capture(conn, text, url, source=SOURCE, update_existing=True, defer_match=True, image_url=photo or '')
        with conn:
            conn.execute('INSERT OR REPLACE INTO telegram_import_messages VALUES(?,?,?,?,?)',
                         (bot,str(item['id']),result.item_id,when.isoformat(),now.isoformat()))
        counts['saved' if result.inserted else 'updated' if result.updated else 'duplicates'] += 1
        counts['photos'] += bool(photo)
        urls.add(url)
    return counts, urls
