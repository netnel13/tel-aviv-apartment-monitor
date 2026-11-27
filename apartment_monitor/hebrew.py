"""Hebrew presentation labels and a shared, persisted translation-only cache."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3

TEXT_FIELDS = ('reason','fit_summary','city','location_detail','entry_date','arnona_detail','vaad_detail')
LABELS = {
    'Not interested':'לא מעוניין',
    'Balcony':'מרפסת','Pets welcome':'מותר בעלי חיים','No pets':'ללא בעלי חיים','Safe room':'ממ״ד',
    'Parking':'חניה','Elevator':'מעלית','Furnished':'מרוהטת','Garden':'גינה','Roof terrace':'מרפסת גג',
    'Storage':'מחסן','Air conditioning':'מיזוג','Renovated':'משופצת','Available now':'כניסה מיידית','Accessible':'נגישה',
    'Broker':'תיווך','No broker':'ללא תיווך','Broker unclear':'תיווך לא צוין',
    'Facebook':'פייסבוק','Telegram':'טלגרם','Yad2':'יד2',
    'Old North':'הצפון הישן','New North':'הצפון החדש','Lev HaIr':'לב העיר','Florentin':'פלורנטין',
    'Kerem HaTeimanim':'כרם התימנים','Neve Tzedek':'נווה צדק','Shapira':'שפירא','Hatikva':'התקווה','Jaffa':'יפו',
    'Area not stated':'האזור טרם זוהה','Other area':'אזור אחר','Other':'אזור אחר','Unknown':'לא ידוע',
    'Central Tel Aviv':'מרכז תל אביב (אזור כללי)','North Tel Aviv':'צפון תל אביב (אזור כללי)',
    'Bavli':'בבלי','Yad Eliyahu':'יד אליהו',
    'AI assessment':'הערכת AI','ok':'המקור זמין','not checked':'טרם נבדקה','unverified':'הזמינות לא אומתה',
    'Strong fit':'התאמה גבוהה','Fair fit':'התאמה טובה','Needs checking':'דורש בירור','Weak fit':'התאמה נמוכה',
    'Tel Aviv-Yafo':'תל אביב-יפו','Tel Aviv-Yaffo':'תל אביב-יפו','Tel Aviv':'תל אביב',
    'Tel Aviv–Yafo':'תל אביב-יפו','Tel Aviv–Jaffa':'תל אביב-יפו','Tel Aviv-Yafo (Jaffa)':'תל אביב-יפו',
    'Immediate':'מיידית','Flexible':'גמישה','Not stated':'לא צוין',
}


def label(value):
    value = str(value or '')
    if value.startswith('Telegram · '): return 'טלגרם · ' + value[len('Telegram · '):]
    return LABELS.get(value,value)


def cache_path():
    root=os.environ.get('APARTMENT_MONITOR_DATA_DIR','').strip()
    directory=Path(root).expanduser() if root else Path.home()/'Library/Application Support/TelAvivApartmentMonitor'
    return directory/'presentation-he.sqlite3'


def connect_cache():
    path=cache_path();path.parent.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(path);conn.row_factory=sqlite3.Row;conn.execute('PRAGMA busy_timeout=5000')
    conn.execute('''CREATE TABLE IF NOT EXISTS translations (
        source_hash TEXT PRIMARY KEY,source_text TEXT NOT NULL,text_he TEXT NOT NULL,created_at TEXT NOT NULL)''')
    conn.commit();return conn


def load_translations():
    path=cache_path()
    if not path.exists():return {}
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
        return dict(conn.execute('SELECT source_text,text_he FROM translations'))


def localize_row(row, translations):
    result=dict(row)
    for field in TEXT_FIELDS:
        value=result.get(field)
        if isinstance(value,str):result[field]=translations.get(value.strip(),label(value))
    return result


def source_hash(text):return hashlib.sha256(text.encode('utf-8')).hexdigest()


def needs_translation(text):
    return isinstance(text,str) and bool(re.search('[A-Za-z]',text)) and label(text.strip())==text.strip()


def translation_error(source,text):
    if not isinstance(text,str) or not text.strip() or len(text)>max(1500,len(source)*4):return 'invalid_text'
    if not re.search('[א-ת]',text):return 'not_hebrew'
    def numbers(value):return sorted(token.replace(',','') for token in re.findall(r'\d+(?:[.,]\d+)*',value))
    if numbers(source)!=numbers(text):return 'numbers_changed'
    return None


def format_date(value):
    from zoneinfo import ZoneInfo
    value=value.astimezone(ZoneInfo('Asia/Jerusalem'))
    months=('ינואר','פברואר','מרץ','אפריל','מאי','יוני','יולי','אוגוסט','ספטמבר','אוקטובר','נובמבר','דצמבר')
    return f'{value.day} ב{months[value.month-1]} {value.year}, {value:%H:%M}'
