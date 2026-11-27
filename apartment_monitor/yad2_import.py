"""Bounded direct Yad2 feed import, adapted from netnel13/real-estate-finder-bot.

The feed is an undocumented site route. Never interpret a failed/challenge response
as an empty search or as evidence that saved apartments are unavailable.
"""
from datetime import datetime,timezone
import json
import re
from pathlib import Path
import shutil
import subprocess
from urllib.error import HTTPError,URLError
from urllib.parse import urlencode,urlsplit
from urllib.request import Request,urlopen
from zoneinfo import ZoneInfo

from .telegram_import import yad2_url

FEED_URL='https://www.yad2.co.il/api/pre-load/getFeedIndex/realestate/rent'
SOURCE='yad2_feed'
MAX_BYTES=8_000_000


class FeedError(RuntimeError): pass


def image_url(value):
    if not isinstance(value,str):return None
    p=urlsplit(value)
    if p.scheme!='https' or p.netloc.lower() not in {'img.yad2.co.il','images.yad2.co.il','assets.yad2.co.il'}:return None
    return value if p.path and len(value)<4000 else None


def numeric(value):
    if isinstance(value,bool):return None
    if isinstance(value,(int,float)):return value
    if not isinstance(value,str):return None
    match=re.fullmatch(r'\s*(-?\d[\d,]*(?:\.\d+)?)\s*(?:₪|מ["״]ר|sqm)?\s*',value)
    return float(match[1].replace(',','')) if match else None


def date_value(value):
    if not isinstance(value,str):return None
    try:
        result=datetime.fromisoformat(value.replace('Z','+00:00'))
        if result.year<2000:return None
        if result.tzinfo is None:result=result.replace(tzinfo=ZoneInfo('Asia/Jerusalem'))
        return result.astimezone(timezone.utc).isoformat()
    except ValueError:return None


def parse_page(payload):
    if not isinstance(payload,dict):raise FeedError('Yad2 feed response is not an object')
    data=payload.get('data',payload)
    if not isinstance(data,dict) or not isinstance(data.get('feed'),dict):raise FeedError('Yad2 feed structure changed (missing feed)')
    feed=data['feed'];items=feed.get('feed_items');paging=data.get('pagination')
    if not isinstance(items,list) or not isinstance(paging,dict):raise FeedError('Yad2 feed structure changed (items/pagination)')
    page=paging.get('current_page');last=paging.get('last_page')
    if type(page)!=int or type(last)!=int or not 1<=page<=1000 or not 0<=last<=1000:raise FeedError('Invalid Yad2 pagination')
    if any(not isinstance(item,dict) for item in items):raise FeedError('Invalid Yad2 feed item')
    if last==0 and (paging.get('total_items')!=0 or any(item.get('type')=='ad' for item in items)):raise FeedError('Inconsistent empty Yad2 feed')
    return items,page,last


def axios_response(params):
    node=shutil.which('node')
    if not node:raise FeedError('Axios transport requires Node.js on PATH')
    helper=Path(__file__).resolve().parents[1]/'scripts'/'yad2-http'/'fetch.mjs'
    try:
        result=subprocess.run([node,str(helper),json.dumps(params)],capture_output=True,timeout=35,check=False)
    except subprocess.TimeoutExpired:raise FeedError('Yad2 Axios request timed out; stopped') from None
    except OSError:raise FeedError('Could not start the Yad2 Axios helper') from None
    if result.returncode:
        if b'ERR_MODULE_NOT_FOUND' in result.stderr:
            raise FeedError('Install Axios first: npm ci --prefix scripts/yad2-http --ignore-scripts')
        try:message=json.loads(result.stderr).get('error','Axios request failed')
        except (ValueError,AttributeError):message='Axios helper failed'
        raise FeedError(str(message)[:300])
    return result.stdout


def fetch_page(page,*,city=5000,min_price=0,max_price=8000,min_rooms=2,max_rooms=12,opener=urlopen,transport='urllib'):
    if type(page)!=int or not 1<=page<=100:raise ValueError('Page must be 1–100')
    params=dict(rooms=f'{min_rooms:g}-{max_rooms:g}',price=f'{min_price}-{max_price}',priceOnly=1,forceLdLoad='true',city=city,page=page)
    if transport=='axios':
        raw=axios_response(params)
        return decode_response(raw,page)
    if transport!='urllib':raise ValueError('Unknown Yad2 transport')
    query=urlencode(params)
    request=Request(FEED_URL+'?'+query,headers={'User-Agent':'ApartmentMonitor/0.1','Accept':'application/json'})
    try:
        with opener(request,timeout=25) as response:
            if 'application/json' not in response.headers.get('Content-Type',''):raise FeedError('Yad2 returned non-JSON, possibly a challenge page; stopped')
            raw=response.read(MAX_BYTES+1)
    except HTTPError as exc:raise FeedError(f'Yad2 HTTP {exc.code}; stopped without retrying') from None
    except (URLError,TimeoutError,OSError):raise FeedError('Yad2 network request failed; stopped') from None
    return decode_response(raw,page)


def decode_response(raw,page):
    if len(raw)>MAX_BYTES:raise FeedError('Yad2 response exceeded size limit')
    try:payload=json.loads(raw)
    except (ValueError,UnicodeError):raise FeedError('Yad2 returned invalid JSON') from None
    _,actual,_=parse_page(payload)
    if actual!=page:raise FeedError('Yad2 returned a different page; stopped')
    return payload


def item_record(item,*,city=5000,min_price=0,max_price=8000,min_rooms=2,max_rooms=12):
    if item.get('type')!='ad':return None
    # Existing feed rows use link_token; numeric record_id is not a public item URL.
    token=item.get('link_token') or item.get('id')
    if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',token):return None
    if str(item.get('cat_id'))!='2' or str(item.get('subcat_id'))!='6' or str(item.get('city_code'))!=str(city):return None
    currency=str(item.get('currency_text') or '').strip()
    if currency not in {'₪','ILS','NIS','ש״ח','ש"ח'}:return None
    if not isinstance(item.get('row_4'),list):return None
    info={r['key']:r.get('value') for r in item['row_4'] if isinstance(r,dict) and isinstance(r.get('key'),str)}
    price=numeric(item.get('price'));rooms=numeric(info.get('rooms'))
    if price is None or price<=0 or rooms is None or not min_price<=price<=max_price or not min_rooms<=rooms<=max_rooms:return None
    floor=info.get('floor');size=numeric(info.get('SquareMeter'))
    if not isinstance(floor,(str,int,float)) or isinstance(floor,bool):floor=None
    # Expose only address fields the feed explicitly says are visible.
    def visible(value):return value is True or (isinstance(value,str) and value.strip() in {'הצג רחוב','הצג מספר בית','1','true'})
    street=item.get('street') if visible(item.get('show_street_text')) else None
    home=item.get('address_home_number') if street and visible(item.get('show_home_text')) else None
    address=' '.join(str(v).strip() for v in (street,home) if v not in (None,'')) or None
    features={
        'Parking_text':'חניה','Elevator_text':'מעלית','AirConditioner_text':'מיזוג',
        'mamad_text':'מיגון כפי שצוין במקור','Porch_text':'מרפסת','patio_text':'גינה',
        'storeroom_text':'מחסן','handicapped_text':'נגישות','Furniture_text':'ריהוט',
        'Meshupatz_text':'שיפוץ','PetsInHouse_text':'מדיניות בעלי חיים',
        'Partner_text':'התאמה לשותפים (לא בהכרח חדר להשכרה)','LongTerm_text':'משך השכירות',
    }
    lines=['מודעת יד2 להשכרה',f'עיר: {item.get("city") or "לא צוין"}',f'אזור: {item.get("neighborhood") or "לא צוין"}',
           f'כתובת שפורסמה: {address or "לא פורסמה"}',f'סוג נכס: {item.get("HomeTypeID_text") or "לא צוין"}',
           f'מחיר חודשי מוצג: ₪{price:g}',f'חדרים: {rooms:g}']
    if floor is not None:lines.append(f'קומה: {floor}')
    if size is not None:lines.append(f'שטח: {size:g} מ״ר')
    merchant=item.get('merchant')
    if type(merchant)==bool:lines.append('תיווך: כן' if merchant else 'ללא תיווך')
    entry=date_value(item.get('date_of_entry'))
    if isinstance(item.get('Immediate_text'),str) and item['Immediate_text'] in {'מיידי','מיידית','Immediate'}:lines.append('כניסה: מיידית')
    elif entry:lines.append('כניסה: '+datetime.fromisoformat(entry).astimezone(ZoneInfo('Asia/Jerusalem')).strftime('%d.%m.%Y'))
    for key,label in features.items():
        value=item.get(key)
        if isinstance(value,str) and value.strip():lines.append(label+': '+value.strip())
    # The old search_text combines free text with SEO placeholders and repeated
    # amenity labels. Preserve it as evidence, never silently trust it as clean facts.
    text=item.get('search_text')
    if isinstance(text,str) and text.strip():
        text=re.sub(r'\$[A-Za-z_][A-Za-z0-9_]*','[שדה תבנית חסר]',text)
        lines+=['טקסט החיפוש במקור (כולל תיאור, חזרות ומילות סינון; אינו פירוט מאומת):',text[:14000],
                'יש להסתמך על השדות המובנים למאפיינים. טקסט החיפוש עשוי לכלול מילות סינון ותבניות; אין להסיק מהן מאפיינים נוספים. אם המחיר או פרטי הדירה סותרים את התיאור, יש לציין את הסתירה ולא לבחור אוטומטית בפרשנות הנוחה.']
    lines.append('המודעה נמצאה בפיד יד2; זמינות ופרטי קשר לא נבדקו. ארנונה וועד בית אינם ידועים אלא אם נאמרו במפורש בתיאור.')
    photos=[]
    for value in item.get('images_urls') if isinstance(item.get('images_urls'),list) else []:
        if (photo:=image_url(value)) and photo not in photos:photos.append(photo)
        if len(photos)==6:break
    return dict(token=token,url=yad2_url('https://www.yad2.co.il/realestate/item/'+token),
                text='\n'.join(lines),photos=photos,published_at=date_value(item.get('date_added')),updated_at=date_value(item.get('date')))


def import_page(conn,payload,*,limit=40,**filters):
    from .store import capture
    items,page,last=parse_page(payload)
    counts=dict(rows=len(items),saved=0,updated=0,duplicates=0,skipped=0)
    urls=set();seen=set()
    for item in items:
        record=item_record(item,**filters)
        if record is None:counts['skipped']+=1;continue
        if record['token'] in seen:continue
        if len(urls)>=limit:break
        seen.add(record['token'])
        result=capture(conn,record['text'],record['url'],source=SOURCE,update_existing=True,defer_match=True,image_urls=record['photos'])
        with conn:
            conn.execute('''INSERT INTO yad2_import_items(listing_id,token,published_at,updated_at,observed_at)
                VALUES(?,?,?,?,?) ON CONFLICT(listing_id) DO UPDATE SET
                published_at=COALESCE(yad2_import_items.published_at,excluded.published_at),
                updated_at=excluded.updated_at,observed_at=excluded.observed_at''',
                (result.item_id,record['token'],record['published_at'],record['updated_at'],datetime.now(timezone.utc).isoformat()))
        counts['saved' if result.inserted else 'updated' if result.updated else 'duplicates']+=1
        urls.add(record['url'])
    return counts,urls,page,last
