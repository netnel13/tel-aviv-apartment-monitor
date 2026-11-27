"""Durable owner dismissals, shared by Telegram and generated reports."""
from .review_queue import timestamp


def ensure(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS uninterested_listings (
        listing_id INTEGER PRIMARY KEY,created_at TEXT NOT NULL)''')


def ids(conn):
    return {r[0] for r in conn.execute('''SELECT peer.listing_id FROM uninterested_listings u
        JOIN property_posts p ON p.listing_id=u.listing_id
        JOIN property_posts peer ON peer.property_id=p.property_id''')}


def set_state(conn,listing_id,enabled):
    peers=[r[0] for r in conn.execute('''SELECT peer.listing_id FROM property_posts p
        JOIN property_posts peer ON peer.property_id=p.property_id WHERE p.listing_id=?''',(listing_id,))]
    if not peers:raise ValueError('המודעה אינה קיימת במסד הנתונים')
    if enabled:
        conn.execute('INSERT OR IGNORE INTO uninterested_listings VALUES (?,?)',(listing_id,timestamp()))
    else:
        conn.executemany('DELETE FROM uninterested_listings WHERE listing_id=?',[(ident,) for ident in peers])


def annotate(conn,rows):
    dismissed=ids(conn)
    return [dict(row,not_interested=row['id'] in dismissed) for row in rows]
