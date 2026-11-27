import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from apartment_monitor import neighborhoods as n
from apartment_monitor.report_readable import filter_area
from apartment_monitor.store import connect
from apartment_monitor.yad2_map import import_map
from apartment_monitor.review import _stage_instructions
from apartment_monitor.area_metadata import supported_area
from test_yad2_map import marker


def polygon(name, number, outer, holes=()):
    return dict(properties=dict(ms_shchuna=number, shem_shchuna=name),
                geometry=dict(type='Polygon', coordinates=[outer, *holes]))


class NeighborhoodTests(unittest.TestCase):
    def test_official_names_and_local_grouping(self):
        self.assertEqual(len(n.features()), 71)
        self.assertEqual(n.resolve_name('הצפון החדש-סביבת ככר המדינה'), 'New North')
        self.assertEqual(n.resolve_name('לב תל אביב'), 'Lev HaIr')
        self.assertEqual(n.resolve_name('נווה שרת'), 'נוה שרת')
        self.assertIsNone(n.resolve_name('בבלי קו שני לפארק'))
        self.assertTrue(supported_area('נוה שרת', 'בנווה שרת'))
        self.assertEqual(n.resolve_name("יפו ד', גבעת התמרים"), 'יפו ד׳ (גבעת התמרים)')
        self.assertEqual(filter_area(dict(neighborhood='הצפון הישן - החלק הצפוני')), 'Old North')
        self.assertEqual(filter_area(dict(neighborhood='קריית אונו')), 'קריית אונו')
        instructions = _stage_instructions('detail')
        self.assertIn('רמת-אביב', instructions)
        self.assertNotIn('FeatureCollection', instructions)
        self.assertNotIn('Local reference:', _stage_instructions('detail', presentation=False))

    def test_spatial_lookup_rejects_holes_border_overlap_and_invalid_points(self):
        outer = [[34.7,32.0],[34.8,32.0],[34.8,32.1],[34.7,32.1],[34.7,32.0]]
        hole = [[34.72,32.02],[34.74,32.02],[34.74,32.04],[34.72,32.04],[34.72,32.02]]
        f = polygon('test', 999, outer, [hole])
        with patch.object(n, 'features', return_value=[f]):
            self.assertEqual(n.locate(34.77,32.07)['official_name'], 'test')
            for point in ((34.73,32.03),(34.7,32.05),(34.9,32.2),(None,32.05),(True,32.05),(float('nan'),32.05)):
                self.assertIsNone(n.locate(*point))
        with patch.object(n, 'features', return_value=[f, f]):
            self.assertIsNone(n.locate(34.77,32.07))

    def test_map_coordinates_are_separate_and_explicit_names_win(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db')
            try:
                point=dict(lon=34.78,lat=32.08)
                m=marker(); m['address']['coords']=point
                import_map(conn,dict(data=dict(markers=[m])))
                before=conn.execute('SELECT raw_text,text_hash FROM listings').fetchone()
                row=dict(id=1,source='yad2_feed',neighborhood='Unknown')
                with patch.object(n, 'locate', return_value=dict(official_name='בבלי',area='Bavli')):
                    annotated=n.annotate_points(conn,[row])[0]
                    self.assertEqual(filter_area(annotated),'Bavli')
                    self.assertEqual(filter_area(dict(annotated,source_neighborhood='פלורנטין')),'Florentin')
                self.assertEqual(tuple(before),tuple(conn.execute('SELECT raw_text,text_hash FROM listings').fetchone()))
                # A later capture without coordinates cannot retain the old position.
                del m['address']['coords'];import_map(conn,dict(data=dict(markers=[m])))
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM listing_map_points').fetchone()[0],0)
            finally: conn.close()
