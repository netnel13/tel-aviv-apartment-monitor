"""Operational report and advisory group yield, without changing scan schedules."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
import html
import json

from . import telemetry


def stamp(value):
    parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def group_url(url):
    parsed=urlparse(url or '')
    parts=parsed.path.strip('/').split('/')
    if parsed.hostname in {'facebook.com','www.facebook.com','m.facebook.com'} and len(parts)>=2 and parts[0]=='groups':
        return 'https://www.facebook.com/groups/'+parts[1]
    return None


def exists(conn,table):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone() is not None


def recent_events(directory):
    result=[]
    for name in ('monitor-events.jsonl','telegram-events.jsonl'):
        path=Path(directory)/name
        if not path.exists():continue
        with path.open('rb') as stream:
            stream.seek(max(0,path.stat().st_size-65536))
            for line in stream.read().decode('utf-8',errors='replace').splitlines():
                try:
                    record=json.loads(line)
                    if isinstance(record,dict) and isinstance(record.get('timestamp'),str):
                        stamp(record['timestamp']);result.append(record)
                except ValueError:pass
    return sorted(result,key=lambda r:r.get('timestamp',''),reverse=True)


def collect(conn,*,days=7,now=None,rubric_hash=None):
    if days<1:raise ValueError('Health window must be at least one day')
    now=now or datetime.now(timezone.utc);since=now-timedelta(days=days)
    scans=[dict(r) for r in conn.execute('SELECT * FROM scan_runs')
           if since<=stamp(r['started_at'])<=now] if exists(conn,'scan_runs') else []
    groups={}
    for scan in scans:
        g=groups.setdefault(scan['group_url'],{'url':scan['group_url'],'attempts':0,'seconds':0.0,'saved':0,'errors':0,'caps':0,'measured_runs':0,'latest':scan['finished_at']})
        g['attempts']+=1;g['seconds']+=max(0,(stamp(scan['finished_at'])-stamp(scan['started_at'])).total_seconds())
        g['saved']+=scan['saved'];g['errors']+=int(bool(scan['error']))
        g['caps']+=int('limit' in (scan['stopped_by'] or ''))
        g['measured_runs']+=int(bool(scan.get('metrics_version')))
        g['latest']=max(g['latest'],scan['finished_at'])
    rows=[]
    if exists(conn,'ai_reviews') and exists(conn,'property_posts'):
        if rubric_hash is None:
            from .review import criteria_hash
            rubric_hash=criteria_hash()
        rows=[dict(r) for r in conn.execute('''SELECT l.id,l.post_url,l.created_at,l.text_hash,p.property_id,
            p.content_updated_at,a.verdict,a.deal_quality FROM listings l
            LEFT JOIN property_posts p ON p.listing_id=l.id
            LEFT JOIN ai_reviews a ON a.listing_id=l.id AND a.text_hash=l.text_hash AND a.criteria_hash=?
            WHERE l.source='facebook_group_scan' ''',(rubric_hash,))]
    by_id={r['id']:r for r in rows}
    seen=defaultdict(set);latest={};first={};presence=defaultdict(set)
    def prop(row):return row['property_id'] if row['property_id'] is not None else 'post:'+str(row['id'])
    for row in rows:
        key=prop(row);url=group_url(row['post_url'])
        if url:presence[key].add(url)
        if key not in first or (stamp(row['created_at']),row['id'])<(stamp(first[key]['created_at']),first[key]['id']):first[key]=row
        if key not in latest or (stamp(row['content_updated_at'] or row['created_at']),row['id'])>(stamp(latest[key]['content_updated_at'] or latest[key]['created_at']),latest[key]['id']):latest[key]=row
    qualified={key for key,row in latest.items() if row['verdict'] in {'match','stretch'} and row['deal_quality'] in {'strong','fair'}}
    if exists(conn,'scan_post_observations'):
        window_scans={s['id']:s for s in scans}
        for obs in conn.execute('SELECT scan_id,listing_id FROM scan_post_observations'):
            if obs['scan_id'] in window_scans and obs['listing_id'] in by_id:
                seen[window_scans[obs['scan_id']]['group_url']].add(prop(by_id[obs['listing_id']]))
    # Legacy runs have no observation ledger. Only reconstruct initial captures
    # inside a matching group's run interval; never invent repeat observations.
    for row in rows:
        url=group_url(row['post_url'])
        if url in groups and any(not s.get('metrics_version') and s['group_url']==url and
               stamp(s['started_at'])<=stamp(row['created_at'])<=stamp(s['finished_at']) for s in scans):
            seen[url].add(prop(row))
    names={group_url(r['group_url']):r['name'] for r in conn.execute('SELECT group_url,name FROM group_metadata')} if exists(conn,'group_metadata') else {}
    output=[]
    for url,g in groups.items():
        useful=seen[url]&qualified
        novel={key for key in useful if group_url(first[key]['post_url'])==url and since<=stamp(first[key]['created_at'])<=now}
        shared={key for key in useful if len(presence[key])>1}
        minutes=g['seconds']/60
        g['name']=names.get(group_url(url))
        g.update(unique_useful=len(useful),new_contribution=len(novel),shared=len(shared),
            useful_per_minute=len(useful)/minutes if minutes else None,
            contribution_per_minute=len(novel)/minutes if minutes else None,
            captured_per_minute=g['saved']/minutes if minutes else None,
            average_seconds=g['seconds']/g['attempts'],
            evidence='measured' if g['measured_runs']==g['attempts'] else 'estimated' if not g['measured_runs'] else 'mixed')
        output.append(g)
    output.sort(key=lambda g:(g['contribution_per_minute'] if g['contribution_per_minute'] is not None else -1),reverse=True)
    batches=[dict(r) for r in conn.execute('SELECT * FROM review_batch_runs') if since<=stamp(r['created_at'])<=now] if exists(conn,'review_batch_runs') else []
    queue=dict(conn.execute('SELECT status,COUNT(*) FROM review_jobs GROUP BY status').fetchall()) if exists(conn,'review_jobs') else {}
    errors=[{'timestamp':s['finished_at'],'stage':'scan','group':s['group_url'],'category':telemetry.category(s['error'])} for s in scans if s['error']]
    errors.extend({'timestamp':b['created_at'],'stage':b['stage'],'group':'AI review','category':telemetry.category(b['error'])} for b in batches if b['status']=='error')
    database=conn.execute('PRAGMA database_list').fetchone()[2]
    events=recent_events(Path(database).parent/'logs') if database else []
    errors.extend({'timestamp':e['timestamp'],'stage':e.get('event'),'group':'Application' if e.get('event')=='run_failed' else 'Telegram','category':e.get('error_category','unknown'),'http_status':e.get('http_status')}
                  for e in events if e.get('event') in {'telegram_listener_retry','telegram_alert_failed','inquiry_failed','run_failed'} and since<=stamp(e['timestamp'])<=now)
    heartbeat=next((e['timestamp'] for e in events if e.get('event')=='telegram_heartbeat'),None)
    extraction={key:sum(s.get(key,0) for s in scans) for key in ('fallback_attempts','fallback_recovered','fallback_failed','uncertain','wait_seconds')}
    measured=[s for s in scans if s.get('metrics_version')]
    for key in ('known_posts','fallback_budget_skips','fallback_cooldown_skips','ignored_image_only'):
        extraction[key]=sum(s.get(key,0) for s in measured) if measured else None
    performance=[]
    grouped=defaultdict(list)
    for batch in batches:grouped[(batch['stage'],batch['model'],batch['effort'])].append(batch)
    for (stage,model,effort),items in sorted(grouped.items()):
        performance.append({'stage':stage,'model':model,'effort':effort,'calls':len(items),
            'average_seconds':sum(b['elapsed_seconds'] for b in items)/len(items),
            'failed_calls':sum(b['status']=='error' for b in items),
            'invalid_attempts':sum(b['invalid_posts'] for b in items),
            'usage_reports':sum(b['input_tokens'] is not None for b in items),
            'input_tokens':sum(b['input_tokens'] for b in items if b['input_tokens'] is not None) if any(b['input_tokens'] is not None for b in items) else None})
    from .coverage import latest_groups,latest_imports
    return {'latest_coverage':latest_groups(conn),'latest_imports':latest_imports(conn),'extraction':extraction,'ai_performance':performance,'days':days,'generated_at':now.isoformat(),'groups':output,'scan_attempts':len(scans),
        'scan_errors':sum(bool(s['error']) for s in scans),'scan_seconds':sum(g['seconds'] for g in output),
        'ai_calls':len(batches),'ai_errors':sum(b['status']=='error' for b in batches),
        'ai_average_seconds':sum(b['elapsed_seconds'] for b in batches)/len(batches) if batches else None,
        'queue':queue,'backlog':sum(queue.get(k,0) for k in ('pending','reviewing','failed')),
        'incomplete':conn.execute('SELECT COUNT(*) FROM scan_extraction_issues').fetchone()[0] if exists(conn,'scan_extraction_issues') else 0,
        'errors':sorted(errors,key=lambda e:e['timestamp'],reverse=True)[:10],
        'telegram_heartbeat':heartbeat,'measured_runs':sum(bool(s.get('metrics_version')) for s in scans)}


def render(data):
    esc=lambda v:html.escape(str(v),quote=True)
    number=lambda v:'—' if v is None else f'{v:.2f}'
    stages={'scan':'סריקת קבוצה','screen':'סינון ראשוני','detail':'בדיקת פרטים','rescore':'הערכה מחדש',
            'telegram_listener_retry':'ניסיון חיבור חוזר לטלגרם','telegram_alert_failed':'כשל בשליחת התראה',
            'inquiry_failed':'כשל בהכנת פנייה','run_failed':'הריצה נכשלה'}
    categories={'group_access':'הקבוצה ממתינה לאישור או אינה נגישה','usage_limit':'מכסת שימוש','rate_limit':'הגבלת קצב','consumer_conflict':'חיבור מתחרה לבוט',
                'authentication':'נדרשת התחברות','access_denied':'הגישה נדחתה','security_check':'בדיקת אבטחה',
                'browser_closed':'הדפדפן נסגר','timeout':'חריגה מזמן ההמתנה','network':'שגיאת רשת',
                'validation':'תגובה לא תקינה','unexpected':'שגיאה לא צפויה','unknown':'סוג לא ידוע'}
    evidence={'measured':'מדידה ישירה','estimated':'אומדן','mixed':'מדידה ואומדן'}
    efforts={'default':'ברירת מחדל','none':'ללא','minimal':'מזערית','low':'נמוכה','medium':'בינונית','high':'גבוהה','xhigh':'גבוהה מאוד'}
    def date(value):
        return stamp(value).astimezone(ZoneInfo('Asia/Jerusalem')).strftime('%d/%m %H:%M') if value else 'לא תועד'
    def source(value):
        return {'AI review':'בדיקת AI','Application':'היישום','Telegram':'טלגרם'}.get(value,value)
    groups=[]
    for g in data['groups']:
        label=g.get('name') or 'שם הקבוצה טרם נקלט'
        identifier=g['url'].rstrip('/').split('/')[-1]
        condition=('יש לבדוק שגיאות' if g['errors'] else 'הסריקה הגיעה למגבלה' if g['caps'] else 'נדרשות מדידות נוספות' if g['attempts']<3 else 'קיימת דגימה')
        groups.append(f'''<tr><th scope="row"><a href="{esc(g['url'])}" target="_blank" rel="noopener noreferrer"><bdi>{esc(label)}</bdi> ↗</a><small><bdi>{esc(identifier)}</bdi></small><small>{g['attempts']} ניסיונות · {esc(evidence.get(g['evidence'],'אומדן'))}</small></th>
          <td>{g['saved']}</td><td>{g['unique_useful']}</td><td><strong>{number(g['useful_per_minute'])}</strong></td>
          <td>{g['new_contribution']}<small>{number(g['contribution_per_minute'])} לדקת סריקה</small></td><td><bdi dir="ltr">{g['shared']}/{g['unique_useful']}</bdi></td>
          <td>{g['average_seconds']/60:.1f} דקות</td><td>{esc(condition)}<small>{g['errors']} שגיאות · {g['caps']} סריקות שהגיעו למגבלה</small></td></tr>''')
    error_rows=''.join(f"<tr><td><bdi dir=\"ltr\">{esc(date(e['timestamp']))}</bdi></td><td>{esc(stages.get(e['stage'],e['stage']))}</td><td><bdi>{esc(source(e['group']))}</bdi></td><td>{esc(categories.get(e['category'],e['category']))}{' · HTTP '+esc(e['http_status']) if e.get('http_status') else ''}</td></tr>" for e in data['errors'])
    performance_rows=''.join(f"<tr><td>{esc(stages.get(b['stage'],b['stage']))}</td><td><bdi dir=\"ltr\">{esc('ברירת מחדל' if b['model']=='default' else b['model'])}</bdi><small>רמת חשיבה: {esc(efforts.get(b['effort'],b['effort']))}</small></td><td>{b['calls']}</td><td>{b['average_seconds']:.1f} שניות</td><td>{b['failed_calls']}</td><td>{b['invalid_attempts']}</td><td><bdi dir=\"ltr\">{b['usage_reports']}/{b['calls']}</bdi> עם נתוני שימוש</td></tr>" for b in data['ai_performance'])
    extraction=data['extraction']
    recovery=f"שוחזרו {extraction['fallback_recovered']} מתוך {extraction['fallback_attempts']} ניסיונות; {extraction['fallback_failed']} ניסיונות נכשלו. נצפו {extraction['uncertain']} פרסומים שלא ניתן היה לחלץ בביטחון."
    new_counters=('מדדי החפיפה והדילוג החדשים טרם נמדדו.' if extraction['known_posts'] is None else
        f"{extraction['known_posts']} פרסומים מוכרים; {extraction['fallback_cooldown_skips']} דילוגים בתקופת המתנה, {extraction['fallback_budget_skips']} דילוגים בגלל מכסת שחזור, {extraction['ignored_image_only']} דילוגים על תמונה בלבד. המדדים האלה כוללים רק ריצות עם התיעוד החדש.")
    heartbeat=data['telegram_heartbeat']
    age=(stamp(data['generated_at'])-stamp(heartbeat)).total_seconds() if heartbeat else None
    heartbeat_text='טרם תועד אות פעילות של מאזין הטלגרם' if age is None else ('התקבל אות פעילות לאחרונה' if age<=120 else 'אות הפעילות אינו עדכני')+' · '+date(heartbeat)
    metrics=[(data['scan_attempts'],'ניסיונות סריקת קבוצה'),(f"{data['scan_seconds']/60:.1f} דקות",'זמן סריקה בדפדפן'),(data['scan_errors'],'שגיאות סריקה'),(data['backlog'],'משימות AI שטרם הושלמו')]
    cards=''.join(f'<div class="health-metric"><strong>{esc(v)}</strong><span>{esc(label)}</span></div>' for v,label in metrics)
    from .coverage import render as render_coverage
    coverage_html=render_coverage(data.get('latest_coverage',[]),data.get('latest_imports',[]))
    return f'''{coverage_html}<div class="health-summary">{cards}</div>
    <div class="health-note"><strong>איך לקרוא את הנתונים</strong><p>נתוני {data['days']} הימים האחרונים. דירה שימושית היא התאמה או חריגה מוצדקת בדירוג גבוה או טוב. פרסומים של אותה דירה מאוחדים. המדד ״דירות שימושיות לדקת סריקה״ מחלק את מספר הדירות השימושיות השונות שנצפו בכל דקות הסריקה שתועדו, כולל ניסיונות שנכשלו. זמן ה־AI אינו נכלל.</p>
    <p><strong>תרומה חדשה</strong> נזקפת רק לקבוצה שבה הדירה נקלטה לראשונה. ״משותפות״ סופר דירות שנקלטו גם בקבוצה נוספת; אין לחבר את סיכומי הקבוצות. בדיקות AI ואיחוד כפילויות עדכניים עשויים לשנות את המדדים בדיעבד.</p>
    <p>הדירוג לפי תרומה חדשה לדקת סריקה, לצורכי השוואה בלבד. הוא אינו משנה את לוח הזמנים. סריקות שהגיעו למגבלה מספקות כיסוי חלקי. ״פרסומים שנשמרו״ סופר פרסומים חדשים שנשמרו במהלך הניסיונות, כולל השלמת היסטוריה; זה אינו מספר הפרסומים שהקבוצה מפרסמת ביום. {data['measured_runs']} מתוך {data['scan_attempts']} ניסיונות כוללים תיעוד צפייה ישיר; ניסיונות ישנים מבוססים על אומדן לפי מועד הקליטה.</p></div>
    <h3>תרומת הקבוצות</h3><div class="health-table-wrap"><table class="health-table"><thead><tr><th>קבוצה ודגימה</th><th>פרסומים שנשמרו</th><th>דירות שימושיות</th><th>דירות שימושיות לדקת סריקה</th><th>תרומה חדשה</th><th>משותפות</th><th>משך סריקה ממוצע</th><th>כיסוי ואמינות</th></tr></thead><tbody>{''.join(groups) or '<tr><td colspan="8">לא תועדו ניסיונות סריקה בתקופה הזאת.</td></tr>'}</tbody></table></div>
    <div class="health-columns"><div class="health-note"><h3>בדיקות AI וחילוץ פרסומים</h3><p>{data['ai_calls']} קריאות AI · {data['ai_errors']} קריאות נכשלו · {number(data['ai_average_seconds'])} שניות בממוצע.</p><p>{esc(recovery)}</p><p>{esc(new_counters)}</p><p>בתור: {data['queue'].get('pending',0)} בהמתנה · {data['queue'].get('reviewing',0)} בבדיקה · {data['queue'].get('failed',0)} נכשלו. נשמרו {data['incomplete']} פרסומים חלקיים לבדיקה חוזרת. פרסומים עם תמונה בלבד אינם נכללים.</p></div>
    <div class="health-note"><h3>טלגרם ויומני פעילות</h3><p>{esc(heartbeat_text)} · שעון ישראל.</p><p>תמונת מצב בעת יצירת הדוח, ולא ניטור חי. היומנים בפורמט JSONL כוללים חותמות זמן ב־UTC ומזהי ריצה; לכל שירות נשמרים עד חמישה קבצים בגודל 2 מגה־בייט. ניסיונות חוזרים ביומני מסוף ישנים לא כללו תאריכים או קטגוריות. לוח הזמנים לסריקות לא משתנה.</p></div></div>
    <details class="health-note"><summary>ביצועי קבוצות בדיקה לפי שלב ומודל</summary><div class="health-table-wrap"><table class="health-table"><thead><tr><th>שלב</th><th>מודל</th><th>קריאות</th><th>זמן ממוצע</th><th>קריאות שנכשלו</th><th>ניסיונות עם פרסומים לא תקינים או ללא תשובה</th><th>כיסוי נתוני שימוש בטוקנים</th></tr></thead><tbody>{performance_rows or '<tr><td colspan="7">לא תועדו קריאות AI.</td></tr>'}</tbody></table></div><p>ניסיונות חוזרים נספרים בנפרד. כשל עקב מכסת שימוש עשוי להשאיר פרסומים ללא תשובה גם ללא בעיה בהנחיות או בפורמט. מספר הטוקנים המדווח אינו מדד ליתרת המנוי.</p></details>
    <h3>שגיאות אחרונות שתועדו</h3><div class="health-table-wrap"><table class="health-table"><thead><tr><th>שעון ישראל</th><th>שלב</th><th>מקור</th><th>סוג השגיאה</th></tr></thead><tbody>{error_rows or '<tr><td colspan="4">לא תועדו שגיאות בתקופה הזאת.</td></tr>'}</tbody></table></div>'''
