import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from apartment_monitor import favorites
from apartment_monitor.store import connect, capture
from apartment_monitor.review import review_urls
from apartment_monitor.telegram_favorites import consume
from apartment_monitor.cli import rebuild_report, notify_pending
from test_properties import TEXT, FactAwareCodex


class FavoriteTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.conn = connect(self.root/'db.sqlite3')
        self.env = patch.dict(os.environ, {'APARTMENT_REVIEW_MODEL':'gpt-6-luna',
            'APARTMENT_REVIEW_REASONING_EFFORT':'medium', 'TELEGRAM_BOT_TOKEN':'fake',
            'TELEGRAM_CHAT_ID':'123','TELEGRAM_BOT_USERNAME':'example_bot'})
        self.env.start()
        self.url = 'https://www.facebook.com/groups/11/posts/1'
        self.item = capture(self.conn,TEXT,self.url,source='facebook_group_scan',defer_match=True)
        self.review()

    def tearDown(self):
        self.conn.close()
        self.env.stop()
        self.temp.cleanup()

    def review(self):
        review_urls(self.conn,{self.url},runner=FactAwareCodex(),codex_path='fake')

    def test_property_favorite_idempotent_and_reposts(self):
        copy = capture(self.conn,TEXT,'https://www.facebook.com/groups/22/posts/2',source='facebook_group_scan',defer_match=True)
        with self.conn:
            favorites.set_favorite(self.conn,self.item.item_id,True)
            favorites.set_favorite(self.conn,copy.item_id,True)
        self.assertEqual(self.conn.execute('SELECT count(*) FROM favorites').fetchone()[0],1)
        self.assertEqual(favorites.favorite_ids(self.conn),{self.item.item_id,copy.item_id})
        with self.conn:
            favorites.set_favorite(self.conn,copy.item_id,False)
        self.assertFalse(favorites.favorite_ids(self.conn))

    def update(self,number,sender=123,data='fav_1'):
        return {'update_id':number,'callback_query':{'id':str(number),'from':{'id':sender},'data':data,
            'message':{'message_id':10,'chat':{'id':123,'type':'private'}}}}

    def test_owner_only_cursor_replay_and_keyboard(self):
        with patch('apartment_monitor.telegram_favorites.api_call') as api, patch('apartment_monitor.cli.rebuild_report'):
            consume(self.conn,[self.update(1,sender=999),self.update(2)])
            self.assertTrue(favorites.favorite_ids(self.conn))
            self.assertEqual(self.conn.execute('SELECT offset FROM telegram_cursor').fetchone()[0],3)
            self.assertEqual(api.call_count,2)
            consume(self.conn,[self.update(2,data='unfav_1')])
            self.assertTrue(favorites.favorite_ids(self.conn))
            consume(self.conn,[self.update(3,data='unfav_1')])
            self.assertFalse(favorites.favorite_ids(self.conn))

    def test_report_keeps_old_favorite_and_offers_remove(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
            self.conn.execute("UPDATE listings SET last_seen_at='2000-01-01'")
        with patch('apartment_monitor.cli.data_dir',return_value=self.root):
            report = rebuild_report(self.conn).read_text()
        self.assertIn('id="favorites"',report)
        self.assertIn('https://t.me/example_bot?start=unfav_1',report)
        self.assertIn('שינקין',report)

    def test_fee_change_notifies_once_and_not_new_candidate(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
        capture(self.conn,TEXT.replace('700 ש"ח לחודשיים','900 ש"ח לחודשיים'),self.url,
                source='facebook_group_scan',update_existing=True,defer_match=True)
        self.review()
        with patch('apartment_monitor.telegram.send_message') as message, patch('apartment_monitor.cli.send_listing_to_telegram') as candidate:
            notify_pending(self.conn)
            notify_pending(self.conn)
        self.assertEqual(message.call_count,1)
        self.assertIn('ארנונה',message.call_args.args[0])
        candidate.assert_not_called()

    def test_unreviewed_edit_does_not_notify_stale_facts(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
        capture(self.conn,TEXT+' הדירה כבר הושכרה',self.url,source='facebook_group_scan',update_existing=True,defer_match=True)
        with patch('apartment_monitor.telegram.send_message') as message:
            favorites.notify_updates(self.conn)
        message.assert_not_called()

    def test_daily_refresh_unverified_is_not_closed_and_unchanged_no_ai(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
        with patch('apartment_monitor.scanner._read_permalink',return_value=None) as read:
            self.assertFalse(favorites.refresh(self.conn,object()))
            favorites.refresh(self.conn,object())
            self.assertEqual(read.call_count,1)
        self.assertEqual(self.conn.execute('SELECT check_status FROM favorites').fetchone()[0],'unverified')
        with self.conn:
            self.conn.execute('UPDATE favorites SET checked_at=NULL')
        with patch('apartment_monitor.scanner._read_permalink',return_value={'text':TEXT,'image_urls':[]}):
            self.assertEqual(favorites.refresh(self.conn,object()),{self.url})
        self.assertEqual(self.conn.execute('SELECT status FROM review_jobs WHERE listing_id=1').fetchone()[0],'completed')

    def test_weak_fit_does_not_send_new_candidate(self):
        with self.conn:
            self.conn.execute("UPDATE ai_reviews SET deal_quality='weak'")
        with patch('apartment_monitor.cli.send_listing_to_telegram') as message:
            notify_pending(self.conn)
        message.assert_not_called()

    def test_failed_update_delivery_remains_retryable(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
            self.conn.execute("UPDATE ai_reviews SET price_ils=7200")
        before = self.conn.execute('SELECT snapshot FROM favorites').fetchone()[0]
        with patch('apartment_monitor.telegram.send_message',side_effect=RuntimeError('offline')):
            favorites.notify_updates(self.conn)
        self.assertEqual(self.conn.execute('SELECT snapshot FROM favorites').fetchone()[0],before)
        with patch('apartment_monitor.telegram.send_message') as message:
            favorites.notify_updates(self.conn)
            favorites.notify_updates(self.conn)
        self.assertEqual(message.call_count,1)

    def test_availability_rejection_updates_favorite_without_removing_it(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
            self.conn.execute("UPDATE ai_reviews SET verdict='reject',reason='הדירה כבר הושכרה.'")
        with patch('apartment_monitor.telegram.send_message') as message:
            favorites.notify_updates(self.conn)
        self.assertIn('מצב: לא מתאימה',message.call_args.args[0])
        self.assertIn('הדירה כבר הושכרה',message.call_args.args[0])
        self.assertTrue(favorites.favorite_ids(self.conn))

    def test_subjective_overview_change_does_not_alert(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
            self.conn.execute("UPDATE ai_reviews SET fit_summary='New wording',reason='Different explanation'")
        with patch('apartment_monitor.telegram.send_message') as message:
            favorites.notify_updates(self.conn)
        message.assert_not_called()

    def test_favorite_mutation_and_cursor_rollback_together(self):
        real_set = favorites.set_favorite
        def failed(*args):
            real_set(*args)
            raise RuntimeError('crash before cursor commit')
        with patch('apartment_monitor.telegram_favorites.favorites.set_favorite',side_effect=failed):
            with self.assertRaises(RuntimeError):
                consume(self.conn,[self.update(1)])
        self.assertFalse(favorites.favorite_ids(self.conn))
        self.assertIsNone(self.conn.execute('SELECT offset FROM telegram_cursor').fetchone())

    def test_report_deep_link_saves_and_confirms_with_remove_button(self):
        update = {'update_id':1,'message':{'from':{'id':123},'chat':{'id':123,'type':'private'},'text':'/start fav_1'}}
        with patch('apartment_monitor.telegram_favorites.send_message') as message, patch('apartment_monitor.cli.rebuild_report'):
            consume(self.conn,[update])
        self.assertTrue(favorites.favorite_ids(self.conn))
        self.assertEqual(message.call_args.kwargs['reply_markup']['inline_keyboard'][1][0]['callback_data'],'unfav_1')

    def test_phone_only_edit_triggers_favorite_update(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
        capture(self.conn,TEXT+' לפרטים 050-234-5678',self.url,source='facebook_group_scan',update_existing=True,defer_match=True)
        self.review()
        with patch('apartment_monitor.telegram.send_message') as message:
            favorites.notify_updates(self.conn)
        self.assertEqual(message.call_count,1)
        self.assertIn('טלפון',message.call_args.args[0])
        self.assertIn('https://wa.me/972502345678',message.call_args.args[0])

    def test_existing_favorite_contact_baseline_migrates_without_alert(self):
        with self.conn:
            favorites.set_favorite(self.conn,1,True)
            value=json.loads(self.conn.execute('SELECT snapshot FROM favorites').fetchone()[0])
            value.pop('phone_numbers')
            self.conn.execute('UPDATE favorites SET snapshot=?',(json.dumps(value),))
        with patch('apartment_monitor.telegram.send_message') as message:
            favorites.notify_updates(self.conn)
        message.assert_not_called()
        self.assertIn('phone_numbers',json.loads(self.conn.execute('SELECT snapshot FROM favorites').fetchone()[0]))
