import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from apartment_monitor import review
from apartment_monitor.hebrew import localize_row,label,translation_error,connect_cache,load_translations,source_hash
from test_report_tags import listing
from apartment_monitor.report import render_report


class HebrewTests(unittest.TestCase):
    def test_language_instruction_applies_to_every_review_stage_without_changing_policy_hashes(self):
        before=(review.criteria_hash(),review._facts_version(),review._screen_version())
        original=Path.read_text
        def read(path,*args,**kwargs):
            if path.name=='output_language.md':return 'Write {{USER_TEXT_FIELDS}} in Hebrew only. Language version changed.'
            return original(path,*args,**kwargs)
        with patch.object(Path,'read_text',read):
            for stage in ('screen','detail','rescore'):
                prompt=review._stage_instructions(stage)
                self.assertIn('Hebrew only',prompt)
                self.assertNotIn('{{USER_TEXT_FIELDS}}',prompt)
            self.assertEqual(before,(review.criteria_hash(),review._facts_version(),review._screen_version()))
        self.assertNotIn('fit_summary',review._stage_instructions('screen'))
    def test_localized_rows_preserve_decisions_facts_and_original_source(self):
        row=dict(listing(1,['balcony']),reason='Fits the criteria',fit_summary='Rent is ₪7000',city='Tel Aviv',entry_date='Immediate')
        original=json.dumps(row,sort_keys=True)
        localized=localize_row(row,{'Fits the criteria':'מתאימה לחיפוש','Rent is ₪7000':'שכר הדירה הוא ₪7000'})
        self.assertEqual(localized['reason'],'מתאימה לחיפוש')
        self.assertEqual(localized['city'],'תל אביב');self.assertEqual(localized['entry_date'],'מיידית')
        for field in ('verdict','price_ils','rooms','broker','neighborhood','tags_json','raw_text','post_url'):
            self.assertEqual(localized[field],row[field])
        self.assertEqual(json.dumps(row,sort_keys=True),original)
    def test_numbers_and_hebrew_are_validated(self):
        self.assertIsNone(translation_error('2/2.5 rooms, ₪7,500','2 או 2.5 חדרים, ₪7500'))
        self.assertEqual(translation_error('Rent ₪7500','שכר דירה ₪7000'),'numbers_changed')
        self.assertEqual(translation_error('Good fit','Good fit'),'not_hebrew')
    def test_cache_is_reusable_and_rtl_report_preserves_raw_source(self):
        with TemporaryDirectory() as tmp,patch.dict(os.environ,{'APARTMENT_MONITOR_DATA_DIR':tmp}):
            c=connect_cache()
            with c:c.execute('INSERT INTO translations VALUES(?,?,?,?)',(source_hash('Fits the search'),'Fits the search','מתאימה לחיפוש','2026-10-24'))
            c.close();self.assertEqual(load_translations()['Fits the search'],'מתאימה לחיפוש')
            row=dict(listing(1,['balcony']),reason='Fits the search',raw_text='Previous photo New this run original text',location_detail='שינקין')
            page=render_report([row],scanned_count=1,errors=[],path=Path(tmp)/'report.html').read_text()
            self.assertIn('<html lang="he" dir="rtl">',page)
            self.assertIn('מתאימה לחיפוש',page);self.assertIn('מרפסת',page)
            self.assertIn('data-filter-area="Lev HaIr"',page)
            self.assertIn(row['raw_text'],page)
            self.assertEqual(label('Telegram · Rent_tlv_bot'),'טלגרם · Rent_tlv_bot')
