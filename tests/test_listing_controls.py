import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone, timedelta
import unittest
from unittest.mock import patch

from apartment_monitor.store import connect, capture
from apartment_monitor import property_controls, favorites
from apartment_monitor.properties import sync_properties
from apartment_monitor.telegram_favorites import handle
from apartment_monitor.listing_status import unavailable_evidence, group_status, render
from apartment_monitor.listing_dates import first_found
from apartment_monitor.review import current_reviews, review_urls, _get_facts
from apartment_monitor.quality import inspect_rows, request_refresh
from apartment_monitor.report import render_report
from test_review_queue import FakeCodex
from test_report_tags import listing

TEXT='להשכרה דירת 2 חדרים ברחוב שינקין 12 בתל אביב, 70 מ"ר קומה 2, שכר דירה 7000 ש"ח. מרפסת ומעלית ללא תיווך.'


class ControlsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.path=Path(self.tmp.name)/'db';self.conn=connect(self.path)
    def tearDown(self):self.conn.close();self.tmp.cleanup()
    def add(self,n,text=TEXT):
        return capture(self.conn,text,f'https://www.facebook.com/groups/11/posts/{n}',source='facebook_group_scan',defer_match=True).item_id
    def prop(self,i):return self.conn.execute('SELECT property_id FROM property_posts WHERE listing_id=?',(i,)).fetchone()[0]
    def test_merge_and_separate_survive_restart_and_future_matching(self):
        a,b=self.add(1),self.add(2)
        self.assertEqual(self.prop(a),self.prop(b))
        with self.conn:property_controls.separate(self.conn,b)
        self.assertNotEqual(self.prop(a),self.prop(b))
        c=self.add(3)
        self.conn.close();self.conn=connect(self.path)
        with self.conn:
            self.conn.execute("UPDATE property_metadata SET value='old' WHERE key='matcher_version'")
            sync_properties(self.conn)
        self.assertNotEqual(self.prop(a),self.prop(b))
        # No new near-copy can bridge the owner's separation.
        self.assertIn(self.prop(c),{self.prop(a),self.prop(b)})
        with self.conn:property_controls.merge(self.conn,a,b)
        self.assertEqual(self.prop(a),self.prop(b))
        self.assertEqual(self.conn.execute('SELECT decision FROM property_decisions WHERE first_id=? AND second_id=?',(a,b)).fetchone()[0],'same')
    def test_explicit_merge_wins_over_different_text_and_remains_on_edit(self):
        a=self.add(1);b=self.add(2,TEXT.replace('שינקין 12','דיזנגוף 80').replace('70 מ"ר','50 מ"ר'))
        self.assertNotEqual(self.prop(a),self.prop(b))
        with self.conn:property_controls.merge(self.conn,a,b)
        capture(self.conn,TEXT.replace('שינקין 12','דיזנגוף 82'),
                'https://www.facebook.com/groups/11/posts/2',source='facebook_group_scan',update_existing=True,defer_match=True)
        self.assertEqual(self.prop(a),self.prop(b))
    def test_favorite_and_delivery_history_follow_manual_changes(self):
        a=self.add(1);b=self.add(2,TEXT.replace('שינקין 12','שינקין 14'))
        with self.conn:
            favorites.set_favorite(self.conn,a,True)
            for ident in (a,b):self.conn.execute('INSERT INTO property_alerts VALUES (?,?,?,?)',(self.prop(ident),str(ident),ident,'2026-10-26'))
            property_controls.merge(self.conn,a,b)
        self.assertEqual(favorites.favorite_ids(self.conn),{a,b})
        self.assertEqual(self.conn.execute('SELECT COUNT(DISTINCT property_id) FROM property_alerts').fetchone()[0],1)
        with self.conn:property_controls.separate(self.conn,b)
        self.assertEqual(favorites.favorite_ids(self.conn),{a})
        self.assertEqual(self.conn.execute('SELECT property_id FROM property_alerts WHERE listing_id=?',(b,)).fetchone()[0],self.prop(b))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0],2)
    def test_telegram_requires_owner_and_explicit_confirmation(self):
        a=self.add(1);b=self.add(2,TEXT.replace('שינקין 12','שינקין 14'))
        def update(text,callback=False,user=123):
            msg={'chat':{'id':123,'type':'private'},'from':{'id':user},'text':text,'message_id':1}
            return {'callback_query':dict(id='callback',data=text,message=msg,**{'from':{'id':user}})} if callback else {'message':msg}
        with patch.dict(os.environ,{'TELEGRAM_CHAT_ID':'123'}):
            result=handle(self.conn,update(f'/start merge_{a}_{b}'))
            self.assertIn('reply_markup',result);self.assertNotEqual(self.prop(a),self.prop(b))
            self.assertIsNone(handle(self.conn,update(f'dupmerge_{a}_{b}',True,user=456)))
            self.assertNotEqual(self.prop(a),self.prop(b))
            handle(self.conn,update(f'dupmerge_{a}_{b}',True))
            self.assertEqual(self.prop(a),self.prop(b))
            # An ordinary message containing confirmation payload is not approval.
            handle(self.conn,update(f'dupsplit_{b}'))
            self.assertEqual(self.prop(a),self.prop(b))
    def test_missing_ids_fail_without_changing_groups(self):
        a=self.add(1)
        with self.assertRaises(ValueError):property_controls.merge(self.conn,a,9999)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM property_decision_history').fetchone()[0],0)

    def test_targeted_refresh_bypasses_caches_and_does_not_rewrite_unselected_copy(self):
        a,b=self.add(1),self.add(2)
        urls={r[0] for r in self.conn.execute('SELECT post_url FROM listings')}
        model=FakeCodex()
        done,errors=review_urls(self.conn,urls,codex_path='fake',runner=model)
        self.assertEqual((done,errors),(2,[]))
        original_b=tuple(self.conn.execute('SELECT * FROM ai_reviews WHERE listing_id=?',(b,)).fetchone())
        with self.conn:url=request_refresh(self.conn,a)
        self.assertIsNotNone(self.conn.execute('SELECT * FROM review_refresh_requests WHERE listing_id=?',(a,)).fetchone())
        class FreshModel(FakeCodex):
            def __call__(self,command,**kwargs):
                result=super().__call__(command,**kwargs)
                output=Path(command[command.index('--output-last-message')+1])
                payload=json.loads(output.read_text())
                for review in payload['reviews']:review['price_ils']=6900
                output.write_text(json.dumps(payload))
                return result
        model=FreshModel()
        done,errors=review_urls(self.conn,{url},codex_path='fake',runner=model,only_selected=True)
        self.assertEqual((done,errors),(1,[]))
        row=self.conn.execute('SELECT * FROM listings WHERE id=?',(a,)).fetchone()
        self.assertEqual(_get_facts(self.conn,row)['price_ils'],6900)
        self.assertEqual([stage for stage,ids in model.calls],['detail'])
        self.assertEqual(tuple(self.conn.execute('SELECT * FROM ai_reviews WHERE listing_id=?',(b,)).fetchone()),original_b)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM review_refresh_requests').fetchone()[0],0)
    def test_pending_refresh_holds_candidate_alert_until_review_is_complete(self):
        from apartment_monitor.cli import notify_pending
        a=self.add(1);url=self.conn.execute('SELECT post_url FROM listings WHERE id=?',(a,)).fetchone()[0]
        review_urls(self.conn,{url},codex_path='fake',runner=FakeCodex())
        with self.conn:request_refresh(self.conn,a)
        with patch.dict(os.environ,{'TELEGRAM_BOT_TOKEN':'test','TELEGRAM_CHAT_ID':'123'}), \
             patch('apartment_monitor.cli.send_message') as send:
            notify_pending(self.conn)
            send.assert_not_called()

    def test_refresh_survives_model_failure_and_retry(self):
        a=self.add(1);url=self.conn.execute('SELECT post_url FROM listings WHERE id=?',(a,)).fetchone()[0]
        review_urls(self.conn,{url},codex_path='fake',runner=FakeCodex())
        with self.conn:request_refresh(self.conn,a)
        self.conn.close();self.conn=connect(self.path)
        def fail(*args,**kwargs):raise OSError('offline')
        done,errors=review_urls(self.conn,{url},codex_path='fake',runner=fail,only_selected=True)
        self.assertEqual(done,0);self.assertTrue(errors)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM review_refresh_requests').fetchone()[0],1)
        self.assertEqual(review_urls(self.conn,{url},codex_path='fake',runner=FakeCodex(),only_selected=True),(1,[]))


class ListingStatusTests(unittest.TestCase):
    def test_closure_needs_source_evidence_and_ignores_negation_questions_and_parking(self):
        for text in ('לא רלוונטי\nלהשכרה דירה','עדכון: הדירה הושכרה!','הדירה כבר הושכרה','המודעה אינה רלוונטית','**לא רלוונטי**','No longer available. Thanks'):
            self.assertIsNotNone(unavailable_evidence(text),text)
        for text in ('עדיין לא הושכרה','לא הושכרה עדיין','Is it rented?','האם הדירה הושכרה?','חניה הושכרה','הושכרה חניה','דירה להשכרה ללא תיווך'):
            self.assertIsNone(unavailable_evidence(text),text)
    def test_first_found_is_stable_and_latest_sighting_is_separate(self):
        now=datetime(2026,10,26,tzinfo=timezone.utc)
        group=[dict(listing(1,[]),created_at='2026-10-20T00:00:00+00:00',last_seen_at=now.isoformat())]
        found=first_found(group)
        info=group_status(group,now=now)
        self.assertFalse(info['stale']);self.assertEqual(info['availability'],'unknown')
        self.assertEqual(first_found(group),found)
        self.assertIn('נצפתה לאחרונה',render(group))
        group[0]['last_seen_at']=(now-timedelta(days=4)).isoformat()
        self.assertTrue(group_status(group,now=now)['stale'])
    def test_old_closed_source_does_not_override_latest_representative(self):
        older=dict(listing(1,[]),raw_text='הושכרה',last_seen_at='2026-10-26T00:00:00+00:00')
        newer=dict(listing(2,[]),raw_text='להשכרה דירה',last_seen_at='2026-10-25T00:00:00+00:00')
        self.assertEqual(group_status([newer,older])['availability'],'unknown')
    def test_unavailable_is_not_in_shortlist_but_stays_in_originals_and_favorites(self):
        row=dict(listing(1,[],favorite=True),raw_text='לא רלוונטי\nלהשכרה דירה')
        with TemporaryDirectory() as tmp:
            text=render_report([row],scanned_count=1,errors=[],path=Path(tmp)/'report.html').read_text()
        self.assertIn('data-tab="matches" data-count="0"',text)
        self.assertIn('data-tab="favorites" data-count="1"',text)
        self.assertIn('סומנה כלא זמינה במקור',text)
        self.assertIn('data-listing-id="1"',text)


class QualityTests(unittest.TestCase):
    def test_structured_price_rooms_and_address_mismatches_are_targetable(self):
        row=dict(listing(1,[]),source='yad2_feed',raw_text='מודעת יד2 להשכרה\nמחיר חודשי מוצג: ₪6500\nחדרים: 3\nכתובת שפורסמה: הרצל 15',price_ils=7000,rooms=2,location_detail='שינקין 12')
        issues=inspect_rows([row])[1]
        self.assertEqual({i['code'] for i in issues},{'price_conflict','rooms_conflict','address_conflict'})
        self.assertTrue(all(i['reviewable'] for i in issues))
    def test_map_missing_details_and_source_price_changes_are_not_ai_errors(self):
        from apartment_monitor.yad2_map import MAP_LABEL
        first=dict(listing(1,[],'no','possible'),source='yad2_feed',raw_text=MAP_LABEL+'\npartial',property_id=10,price_ils=7000)
        second=dict(listing(2,[],'no','possible'),property_id=10,price_ils=6500)
        issues=inspect_rows([first,second])
        self.assertEqual({i['code'] for i in issues[1]},{'duration_check','source_prices'})
        self.assertFalse(any(i['reviewable'] for group in issues.values() for i in group))
    def test_free_text_multiple_amounts_are_not_treated_as_structured_truth(self):
        row=dict(listing(1,[]),raw_text='דירה במחיר 7000 או 7500 כולל חשבונות, ארנונה 200')
        self.assertEqual(inspect_rows([row])[1],[])
    def test_pending_refresh_downgrades_report_only_without_changing_saved_verdict(self):
        row=dict(listing(1,[]),review_refresh_pending=True,favorite_bot='test_bot')
        with TemporaryDirectory() as tmp:
            text=render_report([row],scanned_count=1,errors=[],path=Path(tmp)/'report.html').read_text()
        self.assertEqual(row['verdict'],'match')
        self.assertIn('data-tab="matches" data-count="0"',text)
        self.assertIn('data-tab="possible" data-count="1"',text)
        self.assertIn('בדיקה ממוקדת ממתינה',text)
        self.assertIn('ניהול כפילויות',text)
