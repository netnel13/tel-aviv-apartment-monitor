from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

from apartment_monitor.yad2_import import (parse_page,item_record,import_page,fetch_page,image_url,FeedError)
from apartment_monitor.store import connect,capture
from apartment_monitor.report_scope import window_urls
from apartment_monitor.review import current_reviews,review_urls
from apartment_monitor.listing_dates import found_date_html
from test_review_queue import FakeCodex


def ad(**changes):
    row=dict(type='ad',id='abc123',link_token='abc123',cat_id='2',subcat_id='6',city_code='5000',
             city='תל אביב יפו',neighborhood='הצפון הישן',street='דיזנגוף',address_home_number='12',
             show_street_text='הצג רחוב',show_home_text='הצג מספר בית',price='7,000 ₪',currency_text='₪',merchant=False,
             row_4=[{'key':'rooms','value':2},{'key':'floor','value':'קרקע'},{'key':'SquareMeter','value':55}],
             date_of_entry='2026-11-20 00:00:00',date_added='2026-10-22 10:00:00',date='2026-10-24 12:00:00',
             images_urls=['https://img.yad2.co.il/a.jpg','https://img.yad2.co.il/b.jpg'],
             search_text='דירה להשכרה לא סאבלט. $Floor_text',mamad_text='',PetsInHouse_text='חיות מחמד')
    return dict(row,**changes)


def payload(items=None,**paging):
    return dict(feed={'feed_items':items if items is not None else [ad()]},pagination=dict(dict(current_page=1,last_page=3),**paging))


class Yad2ImportTests(unittest.TestCase):
    def test_axios_transport_validates_page_and_reports_failures(self):
        with patch('apartment_monitor.yad2_import.shutil.which',return_value='/node'), patch('apartment_monitor.yad2_import.subprocess.run') as run:
            run.return_value=SimpleNamespace(returncode=0,stdout=json.dumps(payload()).encode())
            self.assertEqual(parse_page(fetch_page(1,transport='axios'))[1],1)
            params=json.loads(run.call_args.args[0][-1])
            self.assertEqual(params['rooms'],'2-12')
            with self.assertRaisesRegex(FeedError,'different page'):fetch_page(2,transport='axios')
            run.return_value=SimpleNamespace(returncode=1,stderr=b'{"error":"Yad2 Axios returned non-JSON; stopped"}')
            with self.assertRaisesRegex(FeedError,'non-JSON'):fetch_page(1,transport='axios')
            run.side_effect=subprocess.TimeoutExpired('node',35)
            with self.assertRaisesRegex(FeedError,'timed out'):fetch_page(1,transport='axios')

    def test_axios_missing_node_stops_without_fetching(self):
        with patch('apartment_monitor.yad2_import.shutil.which',return_value=None):
            with self.assertRaisesRegex(FeedError,'Node.js'):fetch_page(1,transport='axios')

    def test_old_and_current_wrappers_and_invalid_schema(self):
        self.assertEqual(parse_page(payload())[1:],(1,3))
        self.assertEqual(parse_page({'data':payload()})[1:],(1,3))
        self.assertEqual(parse_page(payload([]))[0],[])
        self.assertEqual(parse_page(payload([],last_page=0,total_items=0))[0],[])
        for value in ({},[],{'feed':{'feed_items':[]},'pagination':{}},payload(['not an item'])):
            with self.assertRaises(FeedError):parse_page(value)

    def test_structured_fields_visibility_photos_and_no_invented_features(self):
        row=item_record(ad())
        self.assertEqual(row['url'],'https://www.yad2.co.il/realestate/item/abc123')
        self.assertIn('דיזנגוף 12',row['text']);self.assertIn('20.11.2026',row['text'])
        self.assertIn('קומה: קרקע',row['text']);self.assertIn('שטח: 55',row['text'])
        self.assertIn('ללא תיווך',row['text']);self.assertNotIn('$Floor_text',row['text'])
        self.assertNotIn('מיגון כפי',row['text']);self.assertEqual(len(row['photos']),2)
        hidden=item_record(ad(show_street_text='',show_home_text=''))
        self.assertIn('כתובת שפורסמה: לא פורסמה',hidden['text'])
        self.assertIn('כתובת שפורסמה: לא פורסמה',item_record(ad(show_street_text='אין'))['text'])
        self.assertNotIn('כניסה: מיידית',item_record(ad(Immediate_text='אין'))['text'])
        for change in ({'city_code':'3000'},{'subcat_id':'1'},{'price':'9000 ₪'},{'currency_text':'USD'},{'type':'advanced_ad'},{'link_token':'../../x'}):
            self.assertIsNone(item_record(ad(**change)))
        self.assertIsNone(image_url('https://img.yad2.co.il.evil.test/a'))
        self.assertIsNone(image_url('https://user@img.yad2.co.il/a'))
        self.assertIsNone(item_record(ad(row_4=None)))
        self.assertEqual(item_record(ad(images_urls={'bad':'shape'}))['photos'],[])

    def test_reruns_updates_cross_source_identity_dates_and_pending_review(self):
        with TemporaryDirectory() as tmp:
            c=connect(Path(tmp)/'db.sqlite3')
            try:
                url='https://www.yad2.co.il/realestate/item/abc123'
                capture(c,'Telegram apartment 2 rooms for rent ₪7000',url,source='telegram_alert',defer_match=True)
                counts,urls,_,_=import_page(c,payload([ad(),ad(),{'type':'title'}]))
                self.assertEqual(counts['updated'],1);self.assertEqual(urls,{url})
                self.assertEqual(c.execute('select count(*) from listings').fetchone()[0],1)
                self.assertEqual(c.execute('select status from review_jobs').fetchone()[0],'pending')
                self.assertIn(url,window_urls(c))
                self.assertEqual(import_page(c,payload())[0]['duplicates'],1)
                self.assertEqual(import_page(c,payload([ad(price='6,900 ₪')]))[0]['updated'],1)
                row=current_reviews(c,{url})[0]
                self.assertEqual(row['source'],'yad2_feed');self.assertIsNotNone(row['source_published_at'])
                text=found_date_html([row],language='he')
                self.assertIn('פרסום ראשון ביד2',text);self.assertIn('עדכון במקור ביד2',text)
                self.assertNotIn('התראה ראשונה בטלגרם',text)
                self.assertEqual(len(json.loads(row['image_urls_json'])),2)
                from apartment_monitor.telegram_import import import_messages,PEER_ID
                from datetime import datetime,timezone
                now=datetime.now(timezone.utc)
                before=c.execute('SELECT source,raw_text,image_urls_json FROM listings').fetchone()
                counts,_=import_messages(c,[dict(id='990',peer=PEER_ID,timestamp=int(now.timestamp()),text='Short Telegram alert 2 rooms ₪7000',urls=[url])],now=now)
                self.assertEqual(counts['duplicates'],1)
                self.assertEqual(tuple(before),tuple(c.execute('SELECT source,raw_text,image_urls_json FROM listings').fetchone()))
            finally:c.close()

    def test_network_failures_and_challenges_are_not_empty_results(self):
        def blocked(*args,**kwargs):raise HTTPError('https://www.yad2.co.il/',403,'Forbidden',{},None)
        with self.assertRaisesRegex(FeedError,'403'):fetch_page(1,opener=blocked)
        class Response(BytesIO):
            headers={'Content-Type':'text/html'}
        with self.assertRaisesRegex(FeedError,'non-JSON'):fetch_page(1,opener=lambda *a,**kw:Response(b'<title>Radware Page</title>'))
        class JsonResponse(BytesIO):
            headers={'Content-Type':'application/json'}
        with self.assertRaisesRegex(FeedError,'different page'):fetch_page(2,opener=lambda *a,**kw:JsonResponse(json.dumps(payload()).encode()))

    def test_scoped_review_leaves_unrelated_backlog_unprocessed(self):
        with TemporaryDirectory() as tmp:
            c=connect(Path(tmp)/'db.sqlite3')
            try:
                other=capture(c,'Apartment for rent Lev HaIr 2 rooms 7000 NIS','https://www.facebook.com/groups/1/posts/1',source='facebook_group_scan',defer_match=True)
                _,urls,_,_=import_page(c,payload())
                runner=FakeCodex()
                with patch.dict('os.environ',{'APARTMENT_REVIEW_MODEL':'gpt-6-luna','APARTMENT_REVIEW_REASONING_EFFORT':'medium'}):
                    done,errors=review_urls(c,urls,runner=runner,codex_path='fake',only_selected=True)
                self.assertEqual(done,1);self.assertFalse(errors)
                self.assertEqual(c.execute('select status from review_jobs where listing_id=?',(other.item_id,)).fetchone()[0],'pending')
                self.assertTrue(all(other.item_id not in ids for _,ids in runner.calls))
            finally:c.close()

    def test_source_specific_guidance_does_not_expand_facebook_prompts(self):
        from apartment_monitor.review import _instructions_for_rows
        self.assertNotIn('# Direct Yad2 input',_instructions_for_rows('screen',[dict(source='facebook_group_scan',raw_text='דירה')]))
        self.assertIn('# Direct Yad2 input',_instructions_for_rows('screen',[dict(source='yad2_feed',raw_text='מודעת יד2 להשכרה')]))
