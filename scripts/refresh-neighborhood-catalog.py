#!/usr/bin/env python3
"""Explicit manual refresh of the public municipal neighborhood boundary snapshot."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apartment_monitor.neighborhoods import CATALOG

SOURCE = 'https://gisn.tel-aviv.gov.il/arcgis/rest/services/IView2/MapServer/511'


def main():
    url = SOURCE + '/query?where=1%3D1&outFields=ms_shchuna,shem_shchuna&returnGeometry=true&outSR=4326&f=geojson'
    request = urllib.request.Request(url, headers={'User-Agent': 'ApartmentMonitor/0.1'})
    with urllib.request.urlopen(request, timeout=45) as response:
        raw = response.read(5_000_001)
    if len(raw) > 5_000_000:
        raise ValueError('Municipal response exceeded 5 MB; keeping the old catalog')
    data = json.loads(raw)
    features = data.get('features', [])
    if (data.get('type') != 'FeatureCollection' or not 60 <= len(features) <= 200
            or data.get('exceededTransferLimit') or len({f['properties']['ms_shchuna'] for f in features}) != len(features)):
        raise ValueError('Unexpected or partial municipal catalog; keeping the old copy')
    for feature in features:
        if (not isinstance(feature['properties']['shem_shchuna'], str)
                or feature['geometry']['type'] not in {'Polygon', 'MultiPolygon'}):
            raise ValueError('Invalid municipal feature; keeping the old catalog')
        polygons = [feature['geometry']['coordinates']] if feature['geometry']['type'] == 'Polygon' else feature['geometry']['coordinates']
        for polygon in polygons:
            for ring in polygon:
                if len(ring) < 4 or ring[0] != ring[-1]:
                    raise ValueError('Invalid municipal polygon; keeping the old catalog')
                for x, y in ring:
                    if not (34.65 < x < 34.95 and 31.95 < y < 32.25):
                        raise ValueError('Unexpected coordinate system; keeping the old catalog')
    data['metadata'] = dict(source=SOURCE, retrieved_at=datetime.now(timezone.utc).isoformat(),
                            coordinate_system='EPSG:4326',
                            note='Official municipal names and boundaries. Search-area grouping is a local convention.')
    temp = CATALOG.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    temp.replace(CATALOG)
    print(f'Saved {len(features)} official neighborhoods to {CATALOG}')


if __name__ == '__main__':
    main()
