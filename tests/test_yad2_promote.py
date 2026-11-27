import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from apartment_monitor.store import capture, connect
from apartment_monitor.yad2_promote import promote
from apartment_monitor.review import ensure_review_table, criteria_hash, _save_decision
from test_yad2_import import payload, import_page


class PromotionTests(unittest.TestCase):
    def test_remaps_ids_preserves_dates_reviews_and_existing_records(self):
        with TemporaryDirectory() as folder:
            src=connect(Path(folder)/'test.sqlite');dst=connect(Path(folder)/'main.sqlite')
            try:
                import_page(src,payload(),limit=1)
                source=src.execute('SELECT * FROM listings').fetchone()
                # Main ID 1 is an unrelated Facebook capture: it must survive.
                fb=capture(dst,'דירה להשכרה ברחוב דיזנגוף 2 חדרים מחיר 7000 שקלים',
                           'https://www.facebook.com/groups/123/posts/456/',source='facebook_group_scan')
                dst.execute('INSERT INTO favorites(listing_id,created_at) VALUES (?,?)',(fb.item_id,'2026-10-20'))
                dst.commit()
                ensure_review_table(src)
                item=dict(verdict='possible',reason='יש לברר פרטים',price_ils=7000,rooms=2,
                          neighborhood='Old North',broker='no',city='תל אביב',location_detail='דיזנגוף',
                          entry_date=None,arnona_monthly_ils=None,arnona_detail=None,vaad_monthly_ils=None,
                          vaad_detail=None,deal_quality='fair',fit_summary='דירה לבדיקה',tags=[])
                with src:_save_decision(src,source,item,criteria_hash(),'2026-10-26T12:00:00+00:00')
                first=promote(src,dst)
                self.assertEqual(first,dict(imported=1,existing=0,reviews=1))
                row=dst.execute("SELECT * FROM listings WHERE source='yad2_feed'").fetchone()
                self.assertNotEqual(row['id'],source['id'])
                self.assertEqual(row['created_at'],source['created_at'])
                self.assertEqual(row['last_seen_at'],source['last_seen_at'])
                self.assertEqual(dst.execute('SELECT count(*) FROM favorites').fetchone()[0],1)
                self.assertEqual(dst.execute('SELECT verdict FROM ai_reviews WHERE listing_id=?',(row['id'],)).fetchone()[0],'possible')
                self.assertEqual(promote(src,dst),dict(imported=0,existing=1,reviews=0))
                self.assertEqual(dst.execute('SELECT count(*) FROM listings').fetchone()[0],2)
            finally:src.close();dst.close()
