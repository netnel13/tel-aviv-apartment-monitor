"""Durable property favorites, shared by static reports and Telegram."""
from datetime import datetime, timedelta, timezone
import json
import os


def ensure(conn):
    from .interest import ensure as ensure_interest
    ensure_interest(conn)
    from .contacted import ensure as ensure_contacted
    ensure_contacted(conn)
    conn.execute('''CREATE TABLE IF NOT EXISTS favorites (
        listing_id INTEGER PRIMARY KEY, created_at TEXT NOT NULL,
        checked_at TEXT, check_status TEXT NOT NULL DEFAULT 'not checked', snapshot TEXT)''')
    conn.execute('CREATE TABLE IF NOT EXISTS telegram_cursor (id INTEGER PRIMARY KEY CHECK(id=1), offset INTEGER NOT NULL)')


def members(conn, listing_id):
    return [r[0] for r in conn.execute('''SELECT q.listing_id FROM property_posts p
        JOIN property_posts q ON q.property_id=p.property_id WHERE p.listing_id=?''', (listing_id,))]


def favorite_ids(conn):
    ensure(conn)
    return {i for row in conn.execute('SELECT listing_id FROM favorites') for i in members(conn, row[0])}


def urls(conn):
    ids = favorite_ids(conn)
    return {r['post_url'] for r in conn.execute('SELECT id,post_url FROM listings') if r['id'] in ids and r['post_url']}


def state(conn, listing_id):
    ensure(conn)
    ids = members(conn, listing_id)
    return [r for r in conn.execute('SELECT * FROM favorites') if r['listing_id'] in ids]


def latest(conn, listing_id):
    return conn.execute('''SELECT l.* FROM listings l JOIN property_posts p ON p.listing_id=l.id
        WHERE p.property_id=(SELECT property_id FROM property_posts WHERE listing_id=?)
        ORDER BY p.content_updated_at DESC,l.id DESC LIMIT 1''', (listing_id,)).fetchone()


def snapshot(conn, row):
    from .review import criteria_hash
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='ai_reviews'").fetchone():
        return None, None
    review = conn.execute('SELECT * FROM ai_reviews WHERE listing_id=? AND text_hash=? AND criteria_hash=?',
                         (row['id'], row['text_hash'], criteria_hash())).fetchone()
    if review is None:
        return None, None
    fields = ('verdict','price_ils','rooms','city','neighborhood','location_detail','entry_date',
              'arnona_monthly_ils','arnona_detail','vaad_monthly_ils','vaad_detail','broker','tags_json')
    facts = {k: review[k] for k in fields}
    facts['tags_json'] = sorted(json.loads(facts['tags_json']))
    from .contacts import phone_numbers
    facts['phone_numbers'] = list(phone_numbers(row['raw_text']))
    return json.dumps(facts, sort_keys=True, ensure_ascii=False), review


def set_favorite(conn, listing_id, enabled):
    ensure(conn)
    row = latest(conn, listing_id)
    if row is None:
        raise ValueError('Saved listing not found')
    old = state(conn, listing_id)
    if enabled and not old:
        baseline, _ = snapshot(conn, row)
        conn.execute('INSERT INTO favorites(listing_id,created_at,snapshot) VALUES (?,?,?)',
                     (listing_id, datetime.now(timezone.utc).isoformat(), baseline))
    elif not enabled:
        conn.executemany('DELETE FROM favorites WHERE listing_id=?', [(r['listing_id'],) for r in old])


def keyboard(listing_id, enabled=False, post_url=None, raw_text="", *, not_interested=False, contacted=False):
    from .contacts import phone_numbers, display_phone, whatsapp_url
    buttons=[]
    if post_url:
        from .post_links import original_url
        buttons.append([{'text':'לפתיחת המודעה המקורית ↗','url':original_url(post_url)}])
    buttons.append([{'text':'★ הסרה מהמועדפים' if enabled else '☆ למועדפים',
                     'callback_data':f'{"unfav" if enabled else "fav"}_{listing_id}'},
                    {'text':'ביטול ״לא מעוניין״' if not_interested else 'לא מעוניין',
                     'callback_data':f'{"restore" if not_interested else "notint"}_{listing_id}'}])
    buttons.append([{'text':'✉️ שלחתי הודעה · ביטול סימון' if contacted else '✉️ שלחתי הודעה',
                     'callback_data':f'{"uncontact" if contacted else "contact"}_{listing_id}'}])
    for number in phone_numbers(raw_text):
        buttons.append([{'text':'💬 וואטסאפ '+display_phone(number),'url':whatsapp_url(number)}])
    buttons.append([{'text':'✍️ ניסוח פנייה להעתקה','callback_data':f'inq_{listing_id}'}])
    buttons.append([{'text':'ניהול כפילויות / בדיקה','callback_data':f'duplicates_{listing_id}'}])
    return {'inline_keyboard':buttons}


def keyboard_for(conn,row):
    from .contacted import dates
    from .interest import ids
    return keyboard(row['id'],bool(state(conn,row['id'])),row['post_url'],row['raw_text'],
                    not_interested=row['id'] in ids(conn),contacted=row['id'] in dates(conn))


def check_description(conn,listing_id):
    """Checking readability is separate from AI review and actual availability."""
    row=latest(conn,listing_id)
    if row and row['source'] in {'telegram_yad2','telegram_alert','yad2_feed'}:
        return 'אין בדיקה חוזרת אוטומטית למקור הזה; יש לפתוח את המודעה ולברר זמינות'
    records=state(conn,listing_id)
    checked=max((r['checked_at'] for r in records if r['checked_at']),default=None)
    status=next((r['check_status'] for r in records if r['checked_at']==checked), 'not checked') if checked else 'not checked'
    labels={'not checked':'טרם בוצעה בדיקה חוזרת של הפרסום מאז השמירה',
            'ok':'הפרסום נקרא מחדש; זמינות הדירה עדיין לא אומתה',
            'unverified':'לא ניתן היה לקרוא את הפרסום בבדיקה האחרונה; אין להסיק שהדירה הושכרה'}
    text=labels.get(status,'מצב הבדיקה החוזרת אינו ידוע')
    if checked:
        from .hebrew import format_date
        from .listing_dates import parse_date
        text+=' · '+format_date(parse_date(checked))
    return text


def annotate(conn, rows):
    ids = favorite_ids(conn)
    username = os.environ.get('TELEGRAM_BOT_USERNAME', '').strip().lstrip('@')
    result = []
    for row in rows:
        records = state(conn, row['id']) if row['id'] in ids else []
        result.append(dict(row, favorite=row['id'] in ids, favorite_bot=username,
                           favorite_status=records[0]['check_status'] if records else '',
                           favorite_checked_at=records[0]['checked_at'] if records else None))
    return result


def refresh(conn, driver, timeout=20):
    from .scanner import _read_permalink, AccessRestricted, BrowserClosed, LoginRequired
    from .store import capture
    ensure(conn)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    due = list(conn.execute('SELECT * FROM favorites WHERE checked_at IS NULL OR checked_at<?', (cutoff,)))
    refreshed = set()
    from .interest import ids as dismissed_ids
    dismissed=dismissed_ids(conn)
    handled = set()
    for fav in due:
        row = latest(conn, fav['listing_id'])
        if row is None or row['id'] in handled or row['id'] in dismissed:
            continue
        handled.add(row['id'])
        if row['source'] in {'telegram_yad2','telegram_alert','yad2_feed'}:
            continue  # Telegram updates are imported separately; never open Yad2 through Facebook extraction.
        print(f"Refreshing favorite #{row['id']}…", flush=True)
        try:
            post = _read_permalink(driver, row['post_url'], timeout)
        except (BrowserClosed, LoginRequired, AccessRestricted):
            raise
        except Exception:
            post = None
        status = 'ok' if post else 'unverified'
        if post:
            capture(conn, post['text'], row['post_url'], source=row['source'],
                    update_existing=True, defer_match=True, image_urls=post.get('image_urls', []))
            refreshed.add(row['post_url'])
        with conn:
            for item in state(conn, row['id']):
                conn.execute('UPDATE favorites SET checked_at=?,check_status=? WHERE listing_id=?',
                             (datetime.now(timezone.utc).isoformat(), status, item['listing_id']))
        if not post:
            print('  Could not verify the post; keeping its previous availability.', flush=True)
    return refreshed


def notify_updates(conn):
    from .telegram import send_message, render_listing
    ensure(conn)
    from .interest import ids as dismissed_ids
    dismissed=dismissed_ids(conn)
    handled = set()
    for fav in list(conn.execute('SELECT * FROM favorites')):
        row = latest(conn, fav['listing_id'])
        if row is None or row['id'] in handled or row['id'] in dismissed:
            continue
        handled.add(row['id'])
        if row['source'] in {'telegram_yad2','telegram_alert'}:
            continue  # Telegram updates are imported separately; never open Yad2 through Facebook extraction.
        current, review = snapshot(conn, row)
        if current is None:
            continue  # Never announce stale AI facts while an edit awaits review.
        if fav['snapshot'] and current != fav['snapshot']:
            old, new = json.loads(fav['snapshot']), json.loads(current)
            # Adding contact support must not announce every existing favorite as edited.
            old.setdefault('phone_numbers',new['phone_numbers'])
            labels = {'verdict':'התאמה וזמינות','price_ils':'שכר דירה','rooms':'חדרים',
                      'city':'עיר','neighborhood':'שכונה','location_detail':'רחוב',
                      'entry_date':'מועד כניסה','arnona_monthly_ils':'ארנונה','arnona_detail':'פירוט ארנונה',
                      'vaad_monthly_ils':'ועד בית','vaad_detail':'פירוט ועד בית','broker':'תיווך','tags_json':'מאפיינים ובעלי חיים','phone_numbers':'טלפון'}
            changes = ', '.join(labels[k] for k in new if new[k] != old.get(k))
            if not changes:
                with conn:
                    for item in state(conn, row['id']):
                        conn.execute('UPDATE favorites SET snapshot=? WHERE listing_id=?', (current,item['listing_id']))
                continue
            details = render_listing(row, review).split('\n', 1)[1]
            message = ('★ עדכון לדירה במועדפים\nהשתנו: ' + changes + '\nמצב: ' + {'match':'מתאימה','stretch':'חריגה מוצדקת','possible':'דורשת בירור','reject':'לא מתאימה'}.get(review['verdict'],review['verdict']) +
                       '\n' + details)
            if review['verdict'] == 'reject':
                from .telegram import hebrew_value
                message += '\nסיבה: ' + hebrew_value(review['reason'],'המודעה כבר אינה מתאימה להעדפות החיפוש.')
            try:
                send_message(message, reply_markup=keyboard_for(conn,row))
            except Exception as exc:
                print(f"Favorite #{row['id']} update delivery failed: {exc}", flush=True)
                continue
        with conn:
            for item in state(conn, row['id']):
                conn.execute('UPDATE favorites SET snapshot=? WHERE listing_id=?', (current,item['listing_id']))
