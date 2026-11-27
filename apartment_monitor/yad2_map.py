"""Bounded map-feed input with explicitly incomplete listing details."""
import json
import math
from datetime import datetime, timezone

from .yad2_import import FeedError, MAX_BYTES, SOURCE, image_url, item_record

MAP_URL = 'https://gw.yad2.co.il/realestate-feed/rent/map'
MAP_LABEL = 'מקור: רשומת מפת יד2 בלבד (ללא תיאור)'


def parse_map(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), dict):
        raise FeedError('Invalid Yad2 map response')
    rows = payload['data'].get('markers')
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise FeedError('Yad2 map response is missing valid markers')
    return rows


def fetch_map(**filters):
    import httpx
    params = dict(region=3, city=5000, minPrice=filters.get('min_price', 0),
                  maxPrice=filters.get('max_price', 8000), minRooms=filters.get('min_rooms', 2),
                  maxRooms=filters.get('max_rooms', 12), priceOnly=1)
    try:
        with httpx.Client(timeout=25, follow_redirects=False,
                          headers={'Accept': 'application/json', 'User-Agent': 'ApartmentMonitor/0.1'}) as client:
            with client.stream('GET', MAP_URL, params=params) as response:
                if response.status_code != 200:
                    raise FeedError(f'Yad2 map HTTP {response.status_code}; stopped')
                if 'application/json' not in response.headers.get('content-type', ''):
                    raise FeedError('Yad2 map returned non-JSON; stopped')
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_BYTES: raise FeedError('Yad2 map exceeded size limit')
        payload = json.loads(raw)
    except httpx.HTTPError: raise FeedError('Yad2 map network request failed; stopped') from None
    except ValueError: raise FeedError('Yad2 map returned invalid JSON') from None
    parse_map(payload)
    return payload


def marker_record(marker, **filters):
    address = marker.get('address'); details = marker.get('additionalDetails')
    if not isinstance(address, dict) or not isinstance(details, dict): return None
    def text(value): return value.get('text') if isinstance(value, dict) else None
    city = text(address.get('city'))
    if city not in {'תל אביב יפו', 'תל אביב-יפו', 'תל אביב - יפו'}: return None
    if marker.get('categoryId') != 2 or marker.get('subcategoryId') not in (2, 6): return None
    house = address.get('house') if isinstance(address.get('house'), dict) else {}
    metadata = marker.get('metaData') if isinstance(marker.get('metaData'), dict) else {}
    images = metadata.get('images') if isinstance(metadata.get('images'), list) else []
    item = dict(type='ad', link_token=marker.get('token'), cat_id='2', subcat_id='6', city_code='5000',
                city=city, neighborhood=text(address.get('neighborhood')), currency_text='ILS', price=marker.get('price'),
                street=text(address.get('street')), address_home_number=house.get('number'),
                show_street_text=True, show_home_text=True, HomeTypeID_text=text(details.get('property')),
                row_4=[dict(key='rooms', value=details.get('roomsCount')), dict(key='floor', value=house.get('floor')),
                       dict(key='SquareMeter', value=details.get('squareMeter'))],
                images_urls=([metadata['coverImage']] if image_url(metadata.get('coverImage')) else []) + images)
    if marker.get('adType') in {'private', 'commercial', 'agency'}:
        item['merchant'] = marker['adType'] != 'private'
    record = item_record(item, **filters)
    if record:
        tags = marker.get('tags') if isinstance(marker.get('tags'), list) else []
        names = [tag['name'].strip()[:150] for tag in tags if isinstance(tag, dict) and isinstance(tag.get('name'), str) and tag['name'].strip()]
        record['text'] = MAP_LABEL + '\n' + record['text']
        if names: record['text'] += '\nתגיות שפורסמו במפה: ' + ', '.join(dict.fromkeys(names))
        record['text'] += '\nאין תיאור חופשי. משך השכירות, סאבלט, זמינות, תאריך כניסה, טלפון, ארנונה וועד בית לא אומתו. פרטים שלא פורסמו אינם שליליים או חיוביים.'
    return record


def import_map(conn, payload, *, limit=40, **filters):
    from .store import capture
    from .neighborhoods import ensure_table
    with conn: ensure_table(conn)
    rows = parse_map(payload)
    counts = dict(rows=len(rows), saved=0, updated=0, duplicates=0, skipped=0)
    urls = set()
    for marker in rows:
        record = marker_record(marker, **filters)
        if not record: counts['skipped'] += 1; continue
        if record['url'] in urls: continue
        if len(urls) >= limit: break
        existing = conn.execute('SELECT id,source,raw_text FROM listings WHERE post_url=?', (record['url'],)).fetchone()
        # A summary from the map must never replace an existing full feed/Telegram description.
        if existing and existing['source'] in {'yad2_feed', 'telegram_yad2'} and not existing['raw_text'].startswith(MAP_LABEL):
            with conn:
                now=datetime.now(timezone.utc).isoformat()
                conn.execute('UPDATE listings SET last_seen_at=? WHERE id=?',(now,existing['id']))
                conn.execute('''INSERT INTO yad2_import_items(listing_id,token,observed_at) VALUES(?,?,?)
                    ON CONFLICT(listing_id) DO UPDATE SET observed_at=excluded.observed_at''',
                    (existing['id'],record['token'],now))
            counts['duplicates'] += 1
            urls.add(record['url'])
            continue
        result = capture(conn, record['text'], record['url'], source=SOURCE, update_existing=True,
                         defer_match=True, image_urls=record['photos'])
        with conn:
            coords = marker.get('address', {}).get('coords') or {}
            lon = coords.get('lon') if isinstance(coords, dict) else None
            lat = coords.get('lat') if isinstance(coords, dict) else None
            valid = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (lon, lat))
            # Invalid/missing new coordinates remove stale points from earlier captures.
            conn.execute('DELETE FROM listing_map_points WHERE listing_id=?', (result.item_id,))
            if valid and -180 <= lon <= 180 and -90 <= lat <= 90:
                conn.execute('INSERT INTO listing_map_points VALUES(?,?,?,?)',
                             (result.item_id, lon, lat, 'yad2_map'))
            conn.execute('''INSERT INTO yad2_import_items(listing_id,token,observed_at) VALUES(?,?,?)
                ON CONFLICT(listing_id) DO UPDATE SET observed_at=excluded.observed_at''',
                (result.item_id, record['token'], datetime.now(timezone.utc).isoformat()))
        counts['saved' if result.inserted else 'updated' if result.updated else 'duplicates'] += 1
        urls.add(record['url'])
    return counts, urls, len(rows) >= 200
