import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import shutil
import subprocess

from apartment_monitor.report_facts import source_facts
from apartment_monitor.report_readable import filter_area
from apartment_monitor.report import render_report
from apartment_monitor.yad2_map import marker_record
from test_yad2_map import marker
from test_report_tags import listing


class SourceFactTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node.js is required for the local-favorite unit test')
    def test_local_favorite_lifecycle(self):
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run([shutil.which('node'),str(root/'tests/local-favorites.test.cjs'),str(root/'templates/report-favorites.js')],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_screened_rejection_keeps_known_map_details_and_verdict(self):
        record=marker_record(marker())
        row=dict(listing(1,[],broker='unknown',verdict='reject'),source='yad2_feed',raw_text=record['text'],
                 price_ils=None,rooms=None,neighborhood='Unknown',city=None,location_detail=None)
        result=source_facts(row)
        self.assertEqual(result['verdict'],'reject')
        self.assertEqual(result['price_ils'],7000)
        self.assertEqual(result['rooms'],2)
        self.assertEqual(result['neighborhood'],'הצפון הישן')
        self.assertEqual(result['location_detail'],'דיזנגוף 12')
        self.assertEqual(result['broker'],'no')
        self.assertIn('balcony',json.loads(result['tags_json']))
        self.assertIsNone(row['price_ils'])
        with TemporaryDirectory() as tmp:
            text=render_report([row],scanned_count=1,errors=[],path=Path(tmp)/'report.html').read_text()
        self.assertIn('₪7,000',text)
        self.assertIn('data-favorite-keys=',text)
        self.assertIn('local-favorite-toggle',text)
        self.assertIn('שמירה בדפדפן הזה בלבד',text)
        self.assertNotIn('href="https://wa.me/',text)

    def test_official_compound_area_is_not_discarded(self):
        row=dict(listing(1,[]),neighborhood='Unknown',source_neighborhood='צהלון, שיכוני חסכון')
        self.assertEqual(filter_area(row),'צהלון, שיכוני חסכון')

    def test_rejected_post_can_keep_explicit_neighborhood_but_not_wanted_or_excluded(self):
        row=dict(listing(1,[]),neighborhood='Unknown',location_detail='')
        self.assertEqual(filter_area(dict(row,raw_text='הצפון החדש – כיכר המדינה\nדירה להשכרה')),'New North')
        self.assertEqual(filter_area(dict(row,raw_text='חדש להשכרה ברחוב רחל 7, הצפון הישן - תל אביב!')),'Old North')
        self.assertEqual(filter_area(dict(row,raw_text='מחפשת דירה להשכרה הצפון החדש')),'Area not stated')
        self.assertEqual(filter_area(dict(row,raw_text='להשכרה, לא בפלורנטין')),'Area not stated')

    def test_free_text_cannot_supply_fabricated_structured_values(self):
        row=dict(listing(1,[]),source='facebook_group_scan',raw_text='מחיר חודשי מוצג: ₪1000',price_ils=None)
        self.assertIsNone(source_facts(row)['price_ils'])
        row=dict(row,source='yad2_feed',raw_text='מודעת יד2 להשכרה\nטקסט החיפוש במקור:\nמחיר חודשי מוצג: ₪1000')
        self.assertIsNone(source_facts(row)['price_ils'])

    def test_explicit_phrases_from_audited_posts_are_not_missed(self):
        row=dict(listing(1,[]),neighborhood='Unknown',location_detail='')
        cases={
            'להשכרה - דירת 3 חדרים עם מרפסת\n* ממוקמת ברחוב שקט בלב העיר סמוך לשינקין':'Lev HaIr',
            'להשכרה - דירת 3 חדרים מרוהטת עם חנייה בשכונת מונטיפיורי!':'מונטיפיורי',
            'להשכרה בבלעדיות\nברחוב בבלי 35, שכונת בבלי המבוקשת תל אביב.':'Bavli',
            'להשכרה ללא תיווך בפלורנטין':'Florentin',
            'להשכרה | רחוב בצלאל, מרכז תל אביב\nמחפשים דירה אחרת?':'Central Tel Aviv',
            'להשכרה בצפון תל אביב':'North Tel Aviv',
        }
        for text,expected in cases.items():
            with self.subTest(text=text):self.assertEqual(filter_area(dict(row,raw_text=text)),expected)
        self.assertEqual(filter_area(dict(row,raw_text='להשכרה בשכונת פלורנטין או שפירא')),'Area not stated')
        self.assertEqual(filter_area(dict(row,raw_text='מחפשת דירה בשכונת מונטיפיורי')),'Area not stated')
