"""Offline municipal vocabulary and point lookup; no street-to-area guessing."""
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import unicodedata

# Preserve the raw municipal value in the snapshot; fix a malformed display label.
DISPLAY_NAMES = {49: "יפו ד׳ (גבעת התמרים)"}

CATALOG = Path(__file__).resolve().parents[1] / 'data/tel-aviv-neighborhoods.geojson'
# Broader search areas are our grouping, not additional official neighborhoods.
SEARCH_GROUPS = {30: 'Old North', 31: 'Old North', 33: 'New North',
                 34: 'New North', 35: 'New North', 37: 'Lev HaIr',
                 32: 'Bavli', 38: 'Kerem HaTeimanim', 39: 'Neve Tzedek',
                 52: 'Florentin', 54: 'Shapira', 62: 'Yad Eliyahu', 63: 'Hatikva'}


def normalized(value):
    value = unicodedata.normalize('NFKC', value or '').casefold()
    value = re.sub(r'[^\w]+', ' ', value).strip()
    # Common Hebrew spelling variation; word boundaries avoid altering other words.
    return re.sub(r'\bנוה\b', 'נווה', value)


@lru_cache(maxsize=1)
def features():
    return tuple(json.loads(CATALOG.read_text(encoding='utf-8'))['features'])


def area_key(feature):
    props = feature['properties']
    number = int(props['ms_shchuna'])
    return SEARCH_GROUPS.get(number, DISPLAY_NAMES.get(number, props['shem_shchuna']))


def resolve_name(name):
    """Exact name/orthography matching only; never discard compound-name parts."""
    key = normalized(name)
    matches = [feature for feature in features()
               if normalized(feature['properties']['shem_shchuna']) == key]
    return area_key(matches[0]) if len(matches) == 1 else None


def prompt_vocabulary():
    names = ' | '.join(DISPLAY_NAMES.get(int(feature['properties']['ms_shchuna']), feature['properties']['shem_shchuna']) for feature in features())
    return ('Local reference: official Tel Aviv neighborhood names (not a whitelist):\n' + names +
            '\nUse these names to normalize explicitly stated areas only. Do not choose a nearby name '
            'or infer from a street. Retain areas outside Tel Aviv and broad labels when stated. '
            'Old North groups both official הצפון הישן sections; New North groups the three '
            'הצפון החדש sections; לב תל-אביב maps to Lev HaIr. Keep other compound names intact. '
            'This vocabulary changes no eligibility rules. Boundary geometry is resolved locally.')


def _ring_position(x, y, ring):
    """Return inside/outside/boundary, including edges and polygon holes."""
    inside = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1]):
        cross = (x-ax)*(by-ay) - (y-ay)*(bx-ax)
        if abs(cross) < 1e-12 and min(ax,bx)-1e-12 <= x <= max(ax,bx)+1e-12 and min(ay,by)-1e-12 <= y <= max(ay,by)+1e-12:
            return 'boundary'
        if (ay > y) != (by > y) and x < (bx-ax)*(y-ay)/(by-ay)+ax:
            inside = not inside
    return 'inside' if inside else 'outside'


def locate(longitude, latitude):
    """Conservative WGS84 point lookup. Shared borders/overlaps stay unresolved."""
    if any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v)
           for v in (longitude, latitude)):
        return None
    if not (34.65 < longitude < 34.95 and 31.95 < latitude < 32.25):
        return None
    matches = []
    for feature in features():
        geometry = feature['geometry']
        polygons = [geometry['coordinates']] if geometry['type'] == 'Polygon' else geometry['coordinates']
        for polygon in polygons:
            positions = [_ring_position(longitude,latitude,ring) for ring in polygon]
            if 'boundary' in positions:
                return None
            if positions[0] == 'inside' and all(p == 'outside' for p in positions[1:]):
                matches.append(feature)
                break
    if len(matches) != 1:
        return None
    return dict(official_name=matches[0]['properties']['shem_shchuna'], area=area_key(matches[0]))


def ensure_table(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS listing_map_points (
        listing_id INTEGER PRIMARY KEY REFERENCES listings(id),
        longitude REAL NOT NULL,latitude REAL NOT NULL,source TEXT NOT NULL)''')


def annotate_points(conn, rows):
    with conn:
        ensure_table(conn)
    points = {row[0]:row[1:] for row in conn.execute(
        'SELECT listing_id,longitude,latitude FROM listing_map_points')}
    results = []
    for original in rows:
        row = dict(original)
        if row.get('source') == 'yad2_feed' and row['id'] in points:
            match = locate(*points[row['id']])
            if match:
                row['map_neighborhood'] = match['official_name']
                row['map_area'] = match['area']
        results.append(row)
    return results
