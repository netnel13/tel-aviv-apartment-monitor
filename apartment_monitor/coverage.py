"""Explain why collection stopped without claiming a complete Facebook feed."""
import html

LABELS = {
    'known_posts': 'הגיעה לפרסומים מוכרים',
    'age_cutoff': 'הגיעה לגבול התאריך',
    'capped': 'נעצרה במגבלה — ייתכן שנותרו פרסומים',
    'stalled': 'הטעינה נעצרה — הכיסוי אינו ודאי',
    'skipped': 'הקבוצה לא הייתה נגישה',
    'failed': 'הסריקה נכשלה או הופסקה',
    'unknown': 'סיבת העצירה לא תועדה',
    'pending': 'טרם נסרקה',
}


def outcome(stopped_by=None, error=None):
    text = (stopped_by or '').lower()
    if error:
        from .telemetry import category
        return 'skipped' if category(error) == 'group_access' else 'failed'
    if 'previously saved posts' in text: return 'known_posts'
    if 'cutoff' in text: return 'age_cutoff'
    if 'limit' in text: return 'capped'
    if 'no new posts' in text or 'did not move' in text or 'loading timeout' in text: return 'stalled'
    return 'unknown'


def latest_groups(conn):
    names = {row['group_url'].rstrip('/'): row['name'] for row in conn.execute('SELECT * FROM group_metadata')}
    latest = {}
    for row in conn.execute('SELECT * FROM scan_runs ORDER BY id'):
        latest[row['group_url'].rstrip('/')] = dict(row)
    # Include planned groups not reached in the latest combined run. This makes
    # browser closures visible instead of silently showing an older success.
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_runs'").fetchone():
        run = conn.execute('SELECT * FROM collection_runs ORDER BY started_at DESC,rowid DESC LIMIT 1').fetchone()
        if run:
            for step in conn.execute("SELECT * FROM collection_steps WHERE run_id=? AND kind='facebook'", (run['id'],)):
                key = step['key'].rstrip('/')
                if step['status'] in {'pending','running'}:
                    latest[key] = dict(group_url=key, finished_at=step['started_at'] or run['started_at'],
                                       stopped_by='', error=None, planned_state=step['status'])
    result = []
    for key,row in latest.items():
        state = row.get('planned_state')
        code = ('pending' if state == 'pending' else 'failed') if state else outcome(row.get('stopped_by'),row.get('error'))
        result.append(dict(row, coverage=code, name=names.get(key) or key.split('/')[-1]))
    return sorted(result,key=lambda row:(row['coverage'] in {'known_posts','age_cutoff'},row['name']))


def latest_imports(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='collection_runs'").fetchone():return []
    run=conn.execute('SELECT id FROM collection_runs ORDER BY started_at DESC,rowid DESC LIMIT 1').fetchone()
    if not run:return []
    return [dict(row) for row in conn.execute("SELECT * FROM collection_steps WHERE run_id=? AND kind='yad2'",(run['id'],))]


def render(rows,imports=()):
    if not rows and not imports: return ''
    e = lambda v: html.escape(str(v or ''),quote=True)
    from .hebrew import format_date
    from .listing_dates import parse_date
    content = ''.join(f'<tr><th><a href="{e(r["group_url"])}" target="_blank" rel="noopener"><bdi>{e(r["name"])}</bdi></a></th>'
        f'<td>{LABELS[r["coverage"]]}</td><td>{e(format_date(parse_date(r["finished_at"])))}</td>'
        f'<td><bdi>{e(r.get("stopped_by"))}</bdi></td></tr>' for r in rows)
    counts = {code:sum(r['coverage']==code for r in rows) for code in LABELS}
    summary = f"{counts['known_posts']} הגיעו לפרסומים מוכרים · {counts['age_cutoff']} לגבול התאריך · {counts['capped']} נעצרו במגבלה · {counts['stalled']} עם טעינה לא ודאית · {counts['skipped']} לא נגישות · {counts['failed']} הופסקו/נכשלו · {counts['pending']} טרם נסרקו"
    import json
    source_notes=[]
    for source in imports:
        import_summary=json.loads(source.get('summary_json') or '{}')
        label={'pending':'טרם נאסף','running':'האיסוף הופסק או עדיין מתבצע','failed':'האיסוף נכשל','done':'האיסוף הסתיים'}.get(source['status'],source['status'])
        source_notes.append('<p><strong>יד2:</strong> '+e(label)+(' · הגיעה מגבלת 200 רשומות; הכיסוי עשוי להיות חלקי.' if import_summary.get('capped') else '')+(' · '+e(source.get('error')) if source.get('error') else '')+'</p>')
    return '<div class="health-note">'+''.join(source_notes)+'<h3>כיסוי הסריקה האחרונה בכל קבוצה</h3><p>'+summary+'</p><p>הגעה לפרסומים מוכרים או לגבול תאריך היא נקודת עצירה, לא הבטחה לכיסוי מלא. פייסבוק עשויה לשנות את סדר הפרסומים. אין שינוי אוטומטי במכסות או בתדירות.</p><div class="health-table-wrap"><table class="health-table"><thead><tr><th>קבוצה</th><th>תוצאת הכיסוי</th><th>מועד הניסיון</th><th>סיבת העצירה שנרשמה</th></tr></thead><tbody>'+content+'</tbody></table></div></div>'


def note(conn):
    rows=latest_groups(conn)
    imports=latest_imports(conn)
    failed=any(row['status'] in {'pending','running','failed'} for row in imports)
    counts={code:sum(row['coverage']==code for row in rows) for code in LABELS}
    partial=sum(counts[code] for code in ('capped','stalled','failed','pending','unknown'))
    note=(f'כיסוי פייסבוק: {partial} קבוצות עם כיסוי חלקי או לא ודאי, {counts["skipped"]} לא נגישות. פירוט הסיבות והמועדים בעמוד מצב המערכת והקבוצות.'
            if partial or counts['skipped'] else '')
    if failed:note+=' איסוף יד2 טרם הושלם; מוצגות גם מודעות שנשמרו קודם.'
    return note or None
