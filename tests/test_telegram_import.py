from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from apartment_monitor.store import connect,permalink_from_browser
from apartment_monitor.telegram_import import import_messages,yad2_url,photo_data,PEER_ID
from apartment_monitor.report_scope import window_urls


class TelegramImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.conn=connect(Path(self.tmp.name)/'test.sqlite3')
        self.now=datetime(2026,10,24,10,tzinfo=timezone.utc)
    def tearDown(self):self.conn.close();self.tmp.cleanup()
    def message(self,**changes):
        row=dict(id='6041',peer=PEER_ID,timestamp=int(self.now.timestamp()),
            text='Apartment Found! Price: ₪6800 Location: פלורנטין, תל אביב יפו Rooms: 2.5',
            urls=['https://www.yad2.co.il/realestate/item/abc123?tracking=1'])
        return dict(row,**changes)
    def test_import_repeat_update_and_review_queue(self):
        counts,urls=import_messages(self.conn,[self.message()],now=self.now)
        self.assertEqual(counts['saved'],1)
        self.assertEqual(urls,{'https://www.yad2.co.il/realestate/item/abc123'})
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM review_jobs').fetchone()[0],1)
        counts,_=import_messages(self.conn,[self.message()],now=self.now)
        self.assertEqual(counts['duplicates'],1)
        counts,_=import_messages(self.conn,[self.message(text='Updated apartment price ₪6500, 2 rooms תל אביב')],now=self.now)
        self.assertEqual(counts['updated'],1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0],1)
        self.assertEqual(window_urls(self.conn,now=self.now),urls)
    def test_wrong_chat_multiple_links_and_old_messages_are_skipped(self):
        rows=[self.message(peer='other'),self.message(urls=['https://evil.test/x']),
            self.message(urls=['https://www.yad2.co.il/realestate/item/a','https://www.yad2.co.il/realestate/item/b']),
            self.message(timestamp=int(self.now.timestamp())-9*86400),self.message(timestamp='bad')]
        counts,urls=import_messages(self.conn,rows,now=self.now)
        self.assertEqual((counts['skipped'],counts['older'],len(urls)),(4,1,0))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0],0)
    def test_reposted_yad2_identity_and_expired_report_window(self):
        counts,_=import_messages(self.conn,[self.message(),self.message(id='6042')],now=self.now)
        self.assertEqual((counts['saved'],counts['duplicates']),(1,1))
        import_messages(self.conn,[self.message()],now=datetime(2026,10,30,10,tzinfo=timezone.utc))
        later=datetime(2026,11,3,10,tzinfo=timezone.utc)
        self.assertEqual(window_urls(self.conn,now=later),set())
    def test_url_and_photo_validation(self):
        self.assertIsNone(yad2_url('https://www.yad2.co.il.evil.test/realestate/item/a'))
        self.assertIsNone(yad2_url('https://user@www.yad2.co.il/realestate/item/a'))
        self.assertIsNone(yad2_url('https://www.yad2.co.il/realestate/rent'))
        self.assertIsNone(permalink_from_browser('https://www.yad2.co.il/realestate/item/a'))
        self.assertIsNone(photo_data('data:image/svg+xml;base64,AAA='))
        self.assertIsNone(photo_data('blob:https://web.telegram.org/test'))
        self.assertIsNone(photo_data('data:image/jpeg;base64,not-valid!'))
        self.assertIsNone(photo_data('data:image/jpeg;base64,'+'A'*1100000))

    def test_photo_updates_replace_one_telegram_photo_instead_of_duplicating_it(self):
        from apartment_monitor.store import capture
        from apartment_monitor.telegram_client import resize_photo
        from PIL import Image
        from io import BytesIO
        import json
        def photo(color):
            blob=BytesIO();Image.new('RGB',(100,100),color).save(blob,'JPEG');return resize_photo(blob.getvalue())
        url='https://www.yad2.co.il/realestate/item/test'
        capture(self.conn,'Apartment for rent 2 rooms ₪7000',url,source='telegram_yad2',image_url=photo('blue'),defer_match=True)
        replacement=photo('green')
        capture(self.conn,'Apartment for rent 2 rooms ₪7000',url,source='telegram_yad2',image_url=replacement,defer_match=True)
        self.assertEqual(json.loads(self.conn.execute('SELECT image_urls_json FROM listings').fetchone()[0]),[replacement])

    def test_second_bot_without_paid_link_preserves_message_identity(self):
        from apartment_monitor.post_links import permalink_url,source_label,original_url
        text='להשכרה\nעיר: תל אביב-יפו\nמחיר: ₪6800\nחדרים: 2\nכניסה: מיידית\nתיווך'
        message=self.message(id='6114',bot='Rent_tlv_bot',peer='7616626803',text=text,urls=['https://www.keyreal.co.il/plans'])
        counts,urls=import_messages(self.conn,[message],now=self.now)
        identity='urn:telegram:bot:Rent_tlv_bot:message:6114'
        self.assertEqual((counts['saved'],urls),(1,{identity}))
        row=self.conn.execute('SELECT * FROM listings').fetchone()
        self.assertIn('Original listing URL and exact address are not provided',row['raw_text'])
        self.assertNotIn('keyreal.co.il/plans',row['post_url'])
        self.assertEqual(source_label(identity),'Telegram')
        self.assertEqual(permalink_url(identity),'https://web.telegram.org/k/#@Rent_tlv_bot')
        self.assertEqual(original_url(identity),'https://web.telegram.org/k/#@Rent_tlv_bot')
        counts,_=import_messages(self.conn,[message],now=self.now)
        self.assertEqual(counts['duplicates'],1)
        self.assertEqual(self.conn.execute('SELECT bot FROM telegram_import_messages').fetchone()[0],'Rent_tlv_bot')
        self.assertEqual(window_urls(self.conn,now=self.now),{identity})
    def test_source_claim_cannot_override_verified_peer_and_promotion_is_not_listing(self):
        records=[self.message(bot='Rent_tlv_bot'),self.message(peer='7616626803',urls=['https://www.keyreal.co.il/plans'],text='Join our premium plans for more apartments')]
        counts,urls=import_messages(self.conn,records,now=self.now)
        self.assertEqual((counts['skipped'],urls),(2,set()))
    def test_same_message_number_in_different_chats_stays_separate(self):
        second=self.message(peer='7616626803',text='להשכרה מחיר: ₪6800 חדרים: 2 תל אביב',urls=[])
        counts,_=import_messages(self.conn,[self.message(),second],now=self.now)
        self.assertEqual(counts['saved'],2)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM telegram_import_messages').fetchone()[0],2)
