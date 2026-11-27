"""Owner decisions about duplicate apartments, independent of automatic matching."""
import json
from .review_queue import timestamp


def ensure(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS property_decisions (
        first_id INTEGER NOT NULL, second_id INTEGER NOT NULL,
        decision TEXT NOT NULL CHECK(decision IN ('same','different')),
        updated_at TEXT NOT NULL, PRIMARY KEY(first_id,second_id),CHECK(first_id<second_id))''')
    conn.execute('''CREATE TABLE IF NOT EXISTS property_decision_history (
        id INTEGER PRIMARY KEY, action TEXT NOT NULL, listing_ids_json TEXT NOT NULL,
        created_at TEXT NOT NULL)''')


def blocked(conn, first_ids, second_ids):
    first,second=set(first_ids),set(second_ids)
    return any((row['first_id'] in first and row['second_id'] in second) or
               (row['second_id'] in first and row['first_id'] in second)
               for row in conn.execute("SELECT first_id,second_id FROM property_decisions WHERE decision='different'"))


def explicitly_linked(conn, listing_id, property_id):
    peers={r[0] for r in conn.execute('SELECT listing_id FROM property_posts WHERE property_id=?',(property_id,))}
    return any((r['first_id']==listing_id and r['second_id'] in peers) or
               (r['second_id']==listing_id and r['first_id'] in peers)
               for r in conn.execute("SELECT first_id,second_id FROM property_decisions WHERE decision='same'"))


def _members(conn, listing_id):
    ids=[r[0] for r in conn.execute('''SELECT p.listing_id FROM property_posts p WHERE p.property_id=
        (SELECT property_id FROM property_posts WHERE listing_id=?)''',(listing_id,))]
    if not ids: raise ValueError('המודעה אינה קיימת במסד הנתונים')
    return ids


def _decision(conn, first, second, decision):
    if first==second:return
    a,b=sorted((first,second))
    conn.execute('INSERT OR REPLACE INTO property_decisions VALUES (?,?,?,?)',(a,b,decision,timestamp()))


def merge(conn, first_id, second_id):
    """An explicit merge supersedes previous separation of the chosen groups."""
    ensure(conn)
    first,second=_members(conn,first_id),_members(conn,second_id)
    if set(first)==set(second):return False
    target=conn.execute('SELECT property_id FROM property_posts WHERE listing_id=?',(first_id,)).fetchone()[0]
    previous=conn.execute('SELECT property_id FROM property_posts WHERE listing_id=?',(second_id,)).fetchone()[0]
    for a in first:
        for b in second:_decision(conn,a,b,'same')
    conn.execute("UPDATE property_posts SET property_id=?,method='manual_same',score=1 WHERE property_id=?",(target,previous))
    conn.execute('''INSERT OR IGNORE INTO property_alerts SELECT ?,facts_hash,listing_id,alerted_at
        FROM property_alerts WHERE property_id=?''',(target,previous))
    conn.execute('DELETE FROM property_alerts WHERE property_id=?',(previous,))
    conn.execute('INSERT OR REPLACE INTO property_merges VALUES (?,?,?,?)',(previous,target,'manual_same',timestamp()))
    conn.execute('INSERT INTO property_decision_history(action,listing_ids_json,created_at) VALUES (?,?,?)',
                 ('merge',json.dumps([first_id,second_id]),timestamp()))
    return True


def separate(conn, listing_id):
    """Detach one source post, blocking it against every member of its old group."""
    ensure(conn)
    peers=_members(conn,listing_id)
    if len(peers)==1:return False
    previous=conn.execute('SELECT property_id FROM property_posts WHERE listing_id=?',(listing_id,)).fetchone()[0]
    target=conn.execute('INSERT INTO properties(created_at) VALUES (?)',(timestamp(),)).lastrowid
    for other in peers:
        _decision(conn,listing_id,other,'different')
    conn.execute("UPDATE property_posts SET property_id=?,method='manual_different',score=1 WHERE listing_id=?",(target,listing_id))
    conn.execute('UPDATE property_alerts SET property_id=? WHERE property_id=? AND listing_id=?',(target,previous,listing_id))
    conn.execute('INSERT INTO property_decision_history(action,listing_ids_json,created_at) VALUES (?,?,?)',
                 ('separate',json.dumps([listing_id,*[p for p in peers if p!=listing_id]]),timestamp()))
    return True


def describe(conn, listing_id):
    row=conn.execute('SELECT * FROM listings WHERE id=?',(listing_id,)).fetchone()
    if row is None:raise ValueError('המודעה אינה קיימת במסד הנתונים')
    title=' '.join(row['raw_text'].split())[:180]
    return f'#{listing_id} · {title}\n{row["post_url"]}'
