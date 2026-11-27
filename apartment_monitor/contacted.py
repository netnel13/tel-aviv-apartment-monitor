"""Owner-reported contact status; never sends messages to advertisers."""
from .review_queue import timestamp


def ensure(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS contacted_listings (
        listing_id INTEGER PRIMARY KEY,created_at TEXT NOT NULL)''')


def dates(conn):
    result={}
    for row in conn.execute('''SELECT peer.listing_id,c.created_at FROM contacted_listings c
        JOIN property_posts p ON p.listing_id=c.listing_id
        JOIN property_posts peer ON peer.property_id=p.property_id ORDER BY c.created_at'''):
        result.setdefault(row[0],row[1])
    return result


def set_state(conn,listing_id,enabled):
    from .favorites import members
    peers=members(conn,listing_id)
    if not peers:raise ValueError('המודעה אינה קיימת במסד הנתונים')
    if enabled:
        if listing_id not in dates(conn):
            conn.execute('INSERT INTO contacted_listings VALUES (?,?)',(listing_id,timestamp()))
    else:
        conn.executemany('DELETE FROM contacted_listings WHERE listing_id=?',[(ident,) for ident in peers])


def description(date):
    from .hebrew import format_date
    from .listing_dates import parse_date
    return '✉️ סומן ״שלחתי הודעה״: '+format_date(parse_date(date))
