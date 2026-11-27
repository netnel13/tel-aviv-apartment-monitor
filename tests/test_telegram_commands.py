from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock,patch
import json,os,threading
import unittest

from apartment_monitor.store import connect,capture
from apartment_monitor import favorites,interest
from apartment_monitor.telegram_favorites import handle,consume
from apartment_monitor.telegram_commands import COMMANDS,HELP,start_report_delivery,_report_lock
from apartment_monitor.telegram import render_listing
from apartment_monitor.cli import notify_pending,rebuild_report
from apartment_monitor.review import review_urls
from test_properties import TEXT,FactAwareCodex


class TelegramCommandsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.root=Path(self.tmp.name)
        self.conn=connect(self.root/'db')
        self.env=patch.dict(os.environ,{'TELEGRAM_CHAT_ID':'123','TELEGRAM_BOT_TOKEN':'fake','TELEGRAM_BOT_USERNAME':'test_bot'})
        self.env.start()
        self.url='https://www.facebook.com/groups/11/posts/1'
        self.ident=capture(self.conn,TEXT,self.url,source='facebook_group_scan',defer_match=True).item_id
    def tearDown(self):self.conn.close();self.env.stop();self.tmp.cleanup()
    def message(self,text,owner=123,callback=False,number=1):
        msg={'message_id':9,'from':{'id':owner},'chat':{'id':123,'type':'private'},'text':text}
        return {'update_id':number,'callback_query':{'id':'cb','from':{'id':owner},'message':msg,'data':text}} if callback else {'update_id':number,'message':msg}
    def test_keyboard_original_first_hebrew_and_reversible_dismissal(self):
        keys=favorites.keyboard(1,False,self.url,TEXT)['inline_keyboard']
        self.assertEqual(keys[0][0]['url'],self.url)
        self.assertIn('מקורית',keys[0][0]['text'])
        self.assertEqual(keys[1][1]['callback_data'],'notint_1')
        self.assertEqual(favorites.keyboard(1,True,self.url,not_interested=True)['inline_keyboard'][1][1]['callback_data'],'restore_1')
        for key in ('Favorite','Open original','Draft inquiry'):self.assertNotIn(key,str(keys))
    def test_dismissal_persists_for_reposts_report_and_alerts_and_can_be_restored(self):
        copy=capture(self.conn,TEXT,'https://www.facebook.com/groups/22/posts/2',source='facebook_group_scan',defer_match=True).item_id
        review_urls(self.conn,{self.url},runner=FactAwareCodex(),codex_path='fake')
        with self.conn:favorites.set_favorite(self.conn,1,True)
        with self.conn:handle(self.conn,self.message('notint_1',callback=True))
        self.conn.close();self.conn=connect(self.root/'db')
        self.assertEqual(interest.ids(self.conn),{1,copy})
        with patch('apartment_monitor.cli.data_dir',return_value=self.root):page=rebuild_report(self.conn).read_text()
        self.assertIn('data-tab="matches" data-count="0"',page)
        self.assertIn('data-tab="favorites" data-count="0"',page)
        self.assertIn('data-server-dismissed="true"',page)
        self.assertIn('start=restore_',page)
        with patch('apartment_monitor.cli.send_message') as send,patch('apartment_monitor.telegram.send_message') as updates:
            notify_pending(self.conn);send.assert_not_called();updates.assert_not_called()
        with self.conn:handle(self.conn,self.message(f'/interested {copy}'))
        self.assertEqual(interest.ids(self.conn),set())
        self.assertTrue(favorites.state(self.conn,1))
    def test_foreign_user_cannot_dismiss_or_request_report(self):
        self.assertIsNone(handle(self.conn,self.message('notint_1',owner=999,callback=True)))
        self.assertIsNone(handle(self.conn,self.message('/report',owner=999)))
        self.assertFalse(interest.ids(self.conn))
    def test_favorites_explains_not_checked_and_source_support_in_hebrew(self):
        with self.conn:favorites.set_favorite(self.conn,1,True)
        text=handle(self.conn,self.message('/favorites'))['favorite_cards'][0]['check_note']
        self.assertIn('טרם בוצעה בדיקה חוזרת',text);self.assertNotIn('not checked',text)
        with self.conn:
            self.conn.execute("UPDATE listings SET source='yad2_feed' WHERE id=1")
        self.assertIn('אין בדיקה חוזרת אוטומטית',handle(self.conn,self.message('/favorites'))['favorite_cards'][0]['check_note'])
    def test_favorites_delivers_cards_with_photos_controls_and_no_ai_or_duplicate_replay(self):
        capture(self.conn,TEXT,'https://www.facebook.com/groups/22/posts/2',source='facebook_group_scan',defer_match=True,image_url='https://scontent.fbcdn.net/apartment.jpg')
        with self.conn:favorites.set_favorite(self.conn,1,True)
        self.assertEqual(len(handle(self.conn,self.message('/favorite'))['favorite_cards']),1)
        with patch('apartment_monitor.telegram_favorites.send_message'),patch('apartment_monitor.cli.send_photo') as photo,patch('apartment_monitor.cli.send_message') as text:
            consume(self.conn,[self.message('/favorites')])
            consume(self.conn,[self.message('/favorites')])
        photo.assert_called_once();text.assert_not_called()
        args=photo.call_args
        self.assertIn('דירה מהמועדפים',args.args[1])
        self.assertIn('טרם בוצעה בדיקה חוזרת',args.args[1])
        self.assertEqual(args.kwargs['reply_markup']['inline_keyboard'][1][0]['callback_data'],'unfav_2')
        self.assertIn('url',args.kwargs['reply_markup']['inline_keyboard'][0][0])
        with self.conn:interest.set_state(self.conn,1,True)
        self.assertEqual(handle(self.conn,self.message('/favorites'))['favorite_cards'],[])

    def test_contact_status_persists_is_owner_only_idempotent_and_shared_by_reposts(self):
        from apartment_monitor import contacted
        copy=capture(self.conn,TEXT,'https://www.facebook.com/groups/22/posts/2',source='facebook_group_scan',defer_match=True).item_id
        self.assertIsNone(handle(self.conn,self.message('contact_1',owner=999,callback=True)))
        self.assertEqual(contacted.dates(self.conn),{})
        with self.conn:handle(self.conn,self.message('contact_1',callback=True))
        first=contacted.dates(self.conn)
        self.assertEqual(set(first),{1,copy})
        with self.conn:handle(self.conn,self.message(f'/contact {copy}'))
        self.assertEqual(contacted.dates(self.conn),first)
        self.assertFalse(favorites.state(self.conn,1))
        self.conn.close();self.conn=connect(self.root/'db')
        self.assertEqual(contacted.dates(self.conn),first)
        with self.conn:interest.set_state(self.conn,1,True)
        cards=handle(self.conn,self.message('/contacted'))['favorite_cards']
        self.assertEqual(len(cards),1)
        self.assertIn('שלחתי הודעה',cards[0]['check_note'])
        keys=favorites.keyboard_for(self.conn,cards[0]['row'])['inline_keyboard']
        self.assertTrue(any(b.get('callback_data')==f'uncontact_{copy}' for row in keys for b in row))
        self.assertTrue(any(b.get('callback_data')==f'restore_{copy}' for row in keys for b in row))
        with self.conn:handle(self.conn,self.message(f'/uncontact {copy}'))
        self.assertEqual(contacted.dates(self.conn),{})
        self.assertEqual(handle(self.conn,self.message('/contacted'))['favorite_cards'],[])
        self.assertIn('אינה קיימת',handle(self.conn,self.message('/contact 999'))['text'])

    def test_contacted_delivers_listing_cards_without_sending_to_advertisers(self):
        with self.conn:handle(self.conn,self.message('/contact 1'))
        with patch('apartment_monitor.telegram_favorites.send_message'),patch('apartment_monitor.cli.send_listing_to_telegram') as send:
            consume(self.conn,[self.message('/contacted',number=2)])
            consume(self.conn,[self.message('/contacted',number=2)])
        send.assert_called_once()
        self.assertIn('שלחתי',send.call_args.kwargs['heading'])
        keys=send.call_args.kwargs['reply_markup']['inline_keyboard']
        self.assertEqual(keys[0][0]['url'],self.url)
        # Contacting does not silently favorite the apartment.
        self.assertEqual(keys[1][0]['callback_data'],'fav_1')

    def test_help_covers_every_registered_command_and_report_without_ai(self):
        text=handle(self.conn,self.message('/help@test_bot'))['text']
        self.assertEqual(text,HELP)
        for command,_ in COMMANDS:self.assertIn('/'+command,text)
        self.assertIn('ללא סריקה',text)
        self.assertNotIn('report_path',handle(self.conn,self.message('/report')))
    def test_report_uses_existing_file_and_cursor_does_not_export_twice(self):
        (self.root/'report.html').write_text('saved snapshot')
        with patch('apartment_monitor.telegram_commands.start_report_delivery',return_value=True) as deliver,patch('apartment_monitor.telegram_favorites.send_message'):
            consume(self.conn,[self.message('/report')]);consume(self.conn,[self.message('/report')])
        deliver.assert_called_once_with((self.root/'report.html').resolve())
        self.assertEqual((self.root/'report.html').read_text(),'saved snapshot')
    def test_background_export_is_single_flight_and_leaves_listener_available(self):
        started=threading.Event();release=threading.Event()
        def fake_export(*args):started.set();release.wait(2)
        try:
            with patch('apartment_monitor.cli.send_report_to_telegram',side_effect=fake_export):
                self.assertTrue(start_report_delivery(self.root/'report.html'))
                self.assertTrue(started.wait(1))
                self.assertFalse(start_report_delivery(self.root/'report.html'))
                # Commands still execute while photos are being exported.
                self.assertEqual(handle(self.conn,self.message('/help'))['text'],HELP)
                release.set()
                for thread in threading.enumerate():
                    if thread.name=='telegram-report':thread.join(2)
            self.assertFalse(_report_lock.locked())
        finally:release.set()
    def test_listing_fields_and_uncached_english_summary_are_presented_in_hebrew(self):
        review_urls(self.conn,{self.url},runner=FactAwareCodex(),codex_path='fake')
        row=self.conn.execute('SELECT * FROM listings WHERE id=1').fetchone()
        review=dict(self.conn.execute('SELECT * FROM ai_reviews WHERE listing_id=1').fetchone(),fit_summary='This uncached English summary must not leak')
        text=render_listing(row,review)
        for label in ('ארנונה','ועד בית','בעלי חיים','כניסה','תיווך','דירה מתאימה'):self.assertIn(label,text)
        self.assertNotIn('This uncached',text)
