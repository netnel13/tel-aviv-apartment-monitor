"""Cheap, evidence-based review diagnostics; uncertain source facts stay uncertain."""
import json
import re
from collections import defaultdict

from .review_queue import timestamp

LABELS = {
    'availability_conflict': 'המקור מסמן שהמודעה אינה זמינה אך ההערכה עדיין חיובית',
    'price_conflict': 'המחיר שנבדק שונה מהמחיר המובנה במקור',
    'rooms_conflict': 'מספר החדרים שונה מהנתון המובנה במקור',
    'address_conflict': 'הכתובת שנבדקה שונה מהכתובת המובנית במקור',
    'missing_match_price': 'סומנה התאמה ללא מחיר ידוע',
    'map_match': 'סיכום מפה אינו מספיק להתאמה מאושרת',
    'duration_check': 'משך השכירות וסאבלט דורשים אימות במקור',
    'source_prices': 'בפרסומים של הדירה מופיעים מחירים שונים',
    'source_addresses': 'בפרסומים של הדירה מופיעות כתובות שונות',
}


def ensure(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS listing_quality_checks (
        listing_id INTEGER NOT NULL, text_hash TEXT NOT NULL, code TEXT NOT NULL,
        details_json TEXT NOT NULL, detected_at TEXT NOT NULL, PRIMARY KEY(listing_id,code))''')


def _normalized(value):
    from .properties import _words
    return re.sub(r'\b(?:רחוב|street|road)\b','',_words(value or '')).strip()


def inspect_rows(rows):
    from .yad2_map import MAP_LABEL
    from .yad2_import import numeric
    rows=[dict(row) for row in rows]
    groups=defaultdict(list)
    result={row['id']:[] for row in rows}
    def issue(row,code,kind='ai',details=None):
        result[row['id']].append(dict(code=code,label=LABELS[code],kind=kind,details=details or {},
                                     reviewable=kind=='ai',blocking=kind=='ai'))
    for row in rows:
        groups[row.get('property_id') or ('post',row['id'])].append(row)
        if row.get('verdict') not in {'match','stretch','possible'}:continue
        if row.get('verdict') in {'match','stretch'} and row.get('price_ils') is None:
            issue(row,'missing_match_price')
        raw=row.get('raw_text') or ''
        from .listing_status import unavailable_evidence
        if (quote:=unavailable_evidence(raw)):
            issue(row,'availability_conflict',details=dict(evidence=quote))
        if raw.startswith(MAP_LABEL):
            issue(row,'duration_check','missing')
            if row['verdict'] in {'match','stretch'}:issue(row,'map_match')
        # These labels are written by our importer. Never regex arbitrary free
        # text for a single "correct" price when bills/roommates are mentioned.
        if row.get('source')=='yad2_feed' and 'מודעת יד2 להשכרה\n' in raw:
            fields={}
            for line in raw.split('טקסט החיפוש במקור',1)[0].splitlines():
                if ':' in line:
                    key,value=line.split(':',1);fields.setdefault(key.strip(),value.strip())
            for field,label,code in [('price_ils','מחיר חודשי מוצג','price_conflict'),('rooms','חדרים','rooms_conflict')]:
                value=numeric(fields.get(label,'').replace('₪','').strip())
                if value and row.get(field) is not None and value!=row[field]:
                    issue(row,code,details=dict(source=value,review=row[field]))
            address=fields.get('כתובת שפורסמה','')
            if address and address!='לא פורסמה' and row.get('location_detail'):
                a,b=_normalized(address),_normalized(row['location_detail'])
                comparable=bool(re.search('[א-ת]',a))==bool(re.search('[א-ת]',b))
                if comparable and a and b and a not in b and b not in a:
                    issue(row,'address_conflict',details=dict(source=address,review=row['location_detail']))
    for members in groups.values():
        prices={r['price_ils'] for r in members if r.get('price_ils') is not None}
        from .properties import _location
        addresses={_location(r['raw_text']) for r in members}
        addresses={a for a in addresses if a and re.search(r'\d',a)}
        for row in members:
            if len(prices)>1:issue(row,'source_prices','source',dict(prices=sorted(prices)))
            if len(addresses)>1:issue(row,'source_addresses','source',dict(addresses=sorted(addresses)))
    return result


def annotate(conn,rows):
    ensure(conn)
    rows=[dict(row) for row in rows]
    issues=inspect_rows(rows)
    pending={r[0] for r in conn.execute('SELECT listing_id FROM review_refresh_requests')}
    saved={(r['listing_id'],r['code']):(r['text_hash'],r['details_json']) for r in conn.execute('SELECT * FROM listing_quality_checks')}
    saved_codes=defaultdict(set)
    for ident,code in saved:saved_codes[ident].add(code)
    with conn:
        for row in rows:
            codes={item['code'] for item in issues[row['id']]}
            for code in saved_codes[row['id']]-codes:
                conn.execute('DELETE FROM listing_quality_checks WHERE listing_id=? AND code=?',(row['id'],code))
            for item in issues[row['id']]:
                details=json.dumps(item,ensure_ascii=False)
                if saved.get((row['id'],item['code']))!=(row['text_hash'],details):
                    conn.execute('INSERT OR REPLACE INTO listing_quality_checks VALUES (?,?,?,?,?)',
                        (row['id'],row['text_hash'],item['code'],details,timestamp()))
    return [dict(row,quality_issues=issues[row['id']],review_refresh_pending=row['id'] in pending) for row in rows]


def request_refresh(conn,listing_id):
    """Persist a targeted fresh extraction, retaining the old decision for context."""
    from .review_queue import enqueue
    from .review import criteria_hash
    row=conn.execute('SELECT * FROM listings WHERE id=?',(listing_id,)).fetchone()
    if row is None:raise ValueError('המודעה אינה קיימת במסד הנתונים')
    job=conn.execute('SELECT status FROM review_jobs WHERE listing_id=?',(listing_id,)).fetchone()
    if job and job['status']=='reviewing':raise ValueError('המודעה נבדקת כעת; יש להמתין לסיום הבדיקה')
    conn.execute('INSERT OR REPLACE INTO review_refresh_requests VALUES (?,?,?)',(listing_id,row['text_hash'],timestamp()))
    enqueue(conn,listing_id,row['text_hash'],criteria_hash())
    conn.execute("UPDATE review_jobs SET status='pending',stage='detail',attempts=0,last_error=NULL WHERE listing_id=?",(listing_id,))
    conn.execute("UPDATE listings SET is_match=0 WHERE id=?",(listing_id,))
    return row['post_url']


def presented_verdict(row):
    if row.get('verdict') in {'match','stretch'} and (row.get('review_refresh_pending') or
            any(item.get('blocking') for item in row.get('quality_issues',[]))):
        return 'possible'
    return row.get('verdict')
