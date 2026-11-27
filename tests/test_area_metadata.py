import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from apartment_monitor.area_metadata import extract_areas,annotate,supported_area,source_quote
from apartment_monitor.report_readable import filter_area
from apartment_monitor.store import connect,capture


class AreaMetadataTests(unittest.TestCase):
    def test_dirty_labels_normalize_without_rejudging(self):
        for value in ('בבלי','בבלי — להשכרה','בבלי קו שני לפארק הירקון'):
            self.assertEqual(filter_area(dict(neighborhood=value)),'Bavli')
        self.assertEqual(filter_area(dict(neighborhood='מעוז אביב )')),'מעוז אביב')
        self.assertEqual(filter_area(dict(neighborhood='שמשוני (חטיבת הראל)')),'שמשוני (חטיבת הראל)')
        for value in ('שקטה ונעימה למשפחה','שקטה ברחוב הפלמ״ח','שדרות יהודית'):
            self.assertEqual(filter_area(dict(neighborhood=value)),'Area not stated')
        row=dict(neighborhood='Unknown',raw_text='דירה להשכרה\nביד אליהו בשכונה שקטה ברחוב הפלמ״ח.')
        self.assertEqual(filter_area(row),'Yad Eliyahu')

    def test_area_requires_quote_support_and_city_is_not_a_neighborhood(self):
        self.assertTrue(supported_area('Bavli','בשכונת בבלי'))
        self.assertTrue(supported_area('New North','בצפון החדש'))
        self.assertTrue(supported_area('Old North','בצפון הישן'))
        self.assertTrue(supported_area('לבונטין','באזור לבונטין'))
        self.assertTrue(supported_area('לבונטין',"שכ' לבונטין"))
        self.assertEqual(source_quote('דירה בעג׳מי להשכרה',"בעג'מי"),'בעג׳מי')
        self.assertIsNone(source_quote('דירה ברחוב א', 'בשכונת א'))
        self.assertTrue(supported_area('יד אליהו','ביד אליהו'))
        self.assertTrue(supported_area('מעוז אביב','שכונת מעוז אביב'))
        self.assertFalse(supported_area('Jaffa','בשכונת עגמי'))
        self.assertFalse(supported_area('אופקים','באופקים'))
        self.assertFalse(supported_area('שקטה','בשכונה שקטה'))

    def test_targeted_extraction_is_cached_and_edit_invalidates_it(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db')
            try:
                item=capture(conn,'להשכרה בשכונת בבלי — להשכרה','https://www.facebook.com/groups/1/posts/1',source='facebook_group_scan',defer_match=True)
                calls=[]
                def runner(command,**kwargs):
                    posts=json.loads(kwargs['input'].split('\n\n',1)[1]);calls.append(posts)
                    Path(command[command.index('--output-last-message')+1]).write_text(json.dumps({'reviews':[{'id':posts[0]['id'],'area':'בבלי','evidence':'בשכונת בבלי'}]}))
                    return SimpleNamespace(returncode=0,stdout='',stderr='')
                done,errors=extract_areas(conn,{item.item_id},codex_path='fake',runner=runner)
                self.assertEqual(done,1);self.assertFalse(errors)
                row=dict(conn.execute('SELECT * FROM listings').fetchone())
                self.assertEqual(annotate(conn,[row])[0]['area_metadata'],'בבלי')
                self.assertEqual(extract_areas(conn,{item.item_id},codex_path='fake',runner=runner),(0,[]))
                self.assertEqual(len(calls),1)
                capture(conn,'דירה אחרת להשכרה ללא אזור','https://www.facebook.com/groups/1/posts/1',source='facebook_group_scan',defer_match=True,update_existing=True)
                edited=dict(conn.execute('SELECT * FROM listings').fetchone())
                self.assertNotIn('area_metadata',annotate(conn,[edited])[0])
            finally:conn.close()
