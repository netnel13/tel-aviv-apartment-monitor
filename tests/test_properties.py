import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from apartment_monitor.store import connect, capture
from apartment_monitor.review import review_urls, current_reviews
from apartment_monitor.properties import review_key, property_urls, alert_facts
from apartment_monitor.report import render_report, _group_rows
from apartment_monitor.cli import notify_pending
from test_review_queue import FakeCodex

TEXT = ('להשכרה דירה מוארת בלב העיר תל אביב ברחוב שינקין 12, 2 חדרים, 70 מ"ר, קומה 2. '
        'שכירות 7000 ש"ח לחודש, בתיווך, מותר בעלי חיים, מרפסת גדולה עם נוף פתוח ונעים. '
        'כניסה 15/11/2026, ארנונה 700 ש"ח לחודשיים, ועד בית 100 ש"ח לחודש.')
PHOTO = 'https://scontent.fbcdn.net/123456789_987654321_111222333_n.jpg'


class FactAwareCodex(FakeCodex):
    def __call__(self, command, **kwargs):
        result = super().__call__(command, **kwargs)
        if self.calls[-1][0] == 'detail':
            posts = {post['id']: post['text'] for post in json.loads(kwargs['input'].split('\n\n', 1)[1])}
            output = Path(command[command.index('--output-last-message') + 1])
            payload = json.loads(output.read_text())
            for item in payload['reviews']:
                text = posts[item['id']]
                if '900 ש"ח לחודשיים' in text:
                    item['arnona_monthly_ils'] = 450
                if '15/12/2026' in text:
                    item['entry_date'] = '15/12/2026'
                if 'אסור בעלי חיים' in text:
                    item['tags'] = ['pets_not_allowed', 'balcony']
            output.write_text(json.dumps(payload))
        return result


class PropertyTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.db = Path(self.folder.name)/'properties.sqlite3'
        self.conn = connect(self.db)
        self.env = patch.dict(os.environ, {'APARTMENT_REVIEW_MODEL': 'gpt-6-luna',
            'APARTMENT_REVIEW_REASONING_EFFORT': 'medium',
            'TELEGRAM_BOT_TOKEN': 'test', 'TELEGRAM_CHAT_ID': '123'})
        self.env.start()
        self.model = FactAwareCodex()

    def tearDown(self):
        self.conn.close()
        self.folder.cleanup()
        self.env.stop()

    def add(self, number, text=TEXT, group=11, **kwargs):
        url = f'https://www.facebook.com/groups/{group}/posts/{number}'
        capture(self.conn, text, url, source='facebook_group_scan', defer_match=True, **kwargs)
        return url

    def property_id(self, url):
        return self.conn.execute("""SELECT p.property_id FROM property_posts p JOIN listings l
            ON l.id=p.listing_id WHERE l.post_url=?""", (url,)).fetchone()[0]

    def review(self, urls):
        return review_urls(self.conn, set(urls), codex_path='codex', runner=self.model)

    def test_reordered_sentences_and_bump_share_cached_review(self):
        first = self.add(1)
        self.assertEqual(self.review([first]), (1, []))
        reordered = '\n'.join(reversed(TEXT.split('. '))) + '\nהקפצה'
        second = self.add(2, reordered, group=22)
        self.assertEqual(self.property_id(first), self.property_id(second))
        self.assertEqual(self.review([second]), (1, []))
        self.assertEqual(len(self.model.calls), 2)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM property_review_reuse').fetchone()[0], 1)
        self.assertEqual(len(_group_rows(current_reviews(self.conn, {first, second}))), 1)

    def test_equivalent_variants_in_one_scan_share_both_model_passes(self):
        first = self.add(1)
        second = self.add(2, '\n'.join(reversed(TEXT.split('. '))), group=22)
        self.assertEqual(self.review([first, second]), (2, []))
        self.assertEqual([len(ids) for stage, ids in self.model.calls], [1, 1])

    def test_reworded_ad_links_but_uses_fresh_ai_review(self):
        first = self.add(1)
        second = self.add(2, TEXT.replace('מוארת', 'נעימה'), group=22)
        self.assertEqual(self.property_id(first), self.property_id(second))
        self.assertNotEqual(review_key(TEXT), review_key(TEXT.replace('מוארת', 'נעימה')))
        self.assertEqual(self.review([first, second]), (2, []))
        self.assertEqual([len(ids) for stage, ids in self.model.calls], [2, 2])

    def test_other_street_floor_size_or_unit_stays_separate(self):
        first = self.add(1)
        for number, altered in enumerate((TEXT.replace('שינקין 12', 'דיזנגוף 12'),
                 TEXT.replace('קומה 2', 'קומה 3'), TEXT.replace('70 מ"ר', '90 מ"ר')), 2):
            other = self.add(number, altered, group=22)
            self.assertNotEqual(self.property_id(first), self.property_id(other))
        unit1 = self.add(10, TEXT + ' דירה מספר 4.')
        unit2 = self.add(11, TEXT + ' דירה מספר 5.', group=22)
        self.assertNotEqual(self.property_id(unit1), self.property_id(unit2))

    def test_same_broker_phone_and_price_are_not_identity(self):
        text = TEXT.replace('ברחוב שינקין 12, ', '') + ' לפרטים 0501234567.'
        first = self.add(1, text)
        second = self.add(2, text.replace('מוארת', 'נעימה'), group=22)
        self.assertNotEqual(self.property_id(first), self.property_id(second))

    def test_negation_and_fee_or_entry_changes_are_not_review_equivalent(self):
        for old, new in [('מותר בעלי חיים', 'אסור בעלי חיים'), ('700 ש"ח לחודשיים', '900 ש"ח לחודשיים'),
                         ('15/11/2026', '15/12/2026'), ('7000', '6500')]:
            with self.subTest(change=new):
                self.assertNotEqual(review_key(TEXT), review_key(TEXT.replace(old, new)))
        self.assertNotEqual(review_key('Pets allowed. No parking.'), review_key('No pets allowed. Parking.'))

    def test_changed_fees_and_entry_link_when_property_structure_agrees(self):
        first = self.add(1)
        self.review([first])
        for number, altered in enumerate((TEXT.replace('700 ש"ח לחודשיים', '900 ש"ח לחודשיים'),
                                          TEXT.replace('15/11/2026', '15/12/2026')), 2):
            other = self.add(number, altered, group=22)
            self.assertEqual(self.property_id(first), self.property_id(other))
            before = len(self.model.calls)
            self.review([other])
            self.assertEqual(len(self.model.calls), before + 2)

    def test_reworded_same_terms_sends_one_alert_and_preserves_both_links(self):
        first = self.add(1, image_url=PHOTO)
        self.review([first])
        with patch('apartment_monitor.cli.send_photo') as photo:
            notify_pending(self.conn)
            second = self.add(2, TEXT.replace('מוארת', 'נעימה'), group=22, image_url=PHOTO)
            self.review([second])
            notify_pending(self.conn)
        self.assertEqual(photo.call_count, 1)
        rows = current_reviews(self.conn, {first, second})
        page = render_report(rows, scanned_count=2, errors=[], path=Path(self.folder.name)/'report.html')
        text = page.read_text()
        self.assertIn(first, text)
        self.assertIn(second, text)
        self.assertEqual(len(_group_rows(rows)), 1)

    def test_changed_rent_reviews_again_and_sends_update(self):
        first = self.add(1)
        self.review([first])
        with patch('apartment_monitor.cli.send_message') as send:
            notify_pending(self.conn)
            second = self.add(2, TEXT.replace('7000', '6500'), group=22)
            self.assertEqual(self.property_id(first), self.property_id(second))
            self.review([second])
            notify_pending(self.conn)
        self.assertEqual(send.call_count, 2)
        self.assertIn('₪6,500', send.call_args.args[0])
        self.assertEqual(len(self.model.calls), 4)
        page = render_report(current_reviews(self.conn, {first, second}), scanned_count=2, errors=[],
                             path=Path(self.folder.name)/'report.html').read_text()
        self.assertIn('בפרסומים השונים מופיעים פרטים שונים.', page)
        self.assertIn('₪6,500 / ₪7,000', page)

    def test_newer_pending_or_rejected_post_cannot_trigger_old_terms(self):
        first = self.add(1)
        self.review([first])
        newer = self.add(2, TEXT + ' REJECT already rented.', group=22)
        self.assertEqual(self.property_id(first), self.property_id(newer))
        with patch('apartment_monitor.cli.send_message') as send:
            notify_pending(self.conn)
            self.review([newer])
            notify_pending(self.conn)
        self.assertEqual(send.call_count, 0)
        groups = _group_rows(current_reviews(self.conn, {first, newer}))
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0][0]['verdict'], 'reject')
        page = render_report(current_reviews(self.conn, {first, newer}), scanned_count=2, errors=[],
                             path=Path(self.folder.name)/'report.html').read_text()
        self.assertIn('לא נמצאו התאמות מאושרות בדוח.', page)

    def test_edit_to_older_post_becomes_current_property_version(self):
        first = self.add(1)
        second = self.add(2, group=22)
        self.review([first, second])
        self.add(1, TEXT.replace('7000', '6500'), update_existing=True)
        self.review([first])
        group = _group_rows(current_reviews(self.conn, {first, second}))[0]
        self.assertEqual(group[0]['post_url'], first)
        self.assertEqual(group[0]['price_ils'], 6500)

    def test_similar_chain_does_not_merge_incompatible_endpoints(self):
        prefix = TEXT.split('. ')[0] + '. '
        words = ['alpha' + chr(97 + number // 26) + chr(97 + number % 26) for number in range(60)]
        a = prefix + ' '.join(words)
        bwords = ['xxxxxxx']*3 + words[3:]
        b = prefix + ' '.join(bwords)
        c = prefix + ' '.join(['xxxxxxx']*6 + words[6:])
        first = self.add(1, a)
        middle = self.add(2, b, group=22)
        last = self.add(3, c, group=33)
        self.assertEqual(self.property_id(first), self.property_id(middle))
        self.assertNotEqual(self.property_id(first), self.property_id(last))

    def test_property_ids_and_delivery_history_survive_restart(self):
        first = self.add(1)
        self.review([first])
        with patch('apartment_monitor.cli.send_message') as send:
            notify_pending(self.conn)
            prop = self.property_id(first)
            self.conn.close()
            self.conn = connect(self.db)
            other = self.add(2, TEXT.replace('מוארת', 'נעימה'), group=22)
            self.review([other])
            notify_pending(self.conn)
        self.assertEqual(self.property_id(other), prop)
        self.assertEqual(send.call_count, 1)

    def test_fee_entry_and_pet_changes_can_each_send_new_alert(self):
        first = self.add(1)
        self.review([first])
        variants = [TEXT.replace('700 ש"ח לחודשיים', '900 ש"ח לחודשיים'),
                    TEXT.replace('15/11/2026', '15/12/2026'),
                    TEXT.replace('מותר בעלי חיים', 'אסור בעלי חיים')]
        with patch('apartment_monitor.cli.send_message') as send:
            notify_pending(self.conn)
            for number, text in enumerate(variants, 2):
                url = self.add(number, text, group=22)
                self.assertEqual(self.property_id(url), self.property_id(first))
                self.review([url])
                notify_pending(self.conn)
        self.assertEqual(send.call_count, 4)
        self.assertEqual(len(self.model.calls), 8)

    def test_report_selection_includes_other_known_property_sources(self):
        first = self.add(1)
        second = self.add(2, TEXT.replace('מוארת', 'נעימה'), group=22)
        self.assertEqual(property_urls(self.conn, {second}), {first, second})

    def test_same_photo_different_signed_urls_appears_once_in_gallery(self):
        first = self.add(1, image_url=PHOTO + '?token=one')
        second = self.add(2, group=22, image_url=PHOTO + '?token=two')
        rows = current_reviews(self.conn, {first, second})
        page = render_report(rows, scanned_count=2, errors=[], path=Path(self.folder.name)/'report.html').read_text()
        self.assertEqual(page.count('alt="תמונה 1 מתוך 1"'), 1)

    def test_review_location_can_link_posts_after_capture_and_preserve_delivery(self):
        text = TEXT.replace('ברחוב שינקין 12', 'באזור שינקין')
        first = self.add(1, text, image_url=PHOTO)
        self.review([first])
        with patch('apartment_monitor.cli.send_photo') as photo:
            notify_pending(self.conn)
            second = self.add(2, text.replace('מוארת', 'נעימה'), group=22, image_url=PHOTO)
            self.assertNotEqual(self.property_id(first), self.property_id(second))
            self.review([second])
            self.assertEqual(self.property_id(first), self.property_id(second))
            notify_pending(self.conn)
        self.assertEqual(photo.call_count, 1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM property_merges').fetchone()[0], 1)

    def test_multiple_photos_allow_small_size_correction_without_review_reuse(self):
        photos=[PHOTO,PHOTO.replace('111222333','999888777')]
        first=self.add(1,image_urls=photos)
        second=self.add(2,TEXT.replace('70 מ"ר','73 מ"ר'),group=22,image_urls=photos)
        self.assertEqual(self.property_id(first),self.property_id(second))
        self.assertNotEqual(review_key(TEXT),review_key(TEXT.replace('70 מ"ר','73 מ"ר')))
        for n,text in enumerate((TEXT.replace('70 מ"ר','90 מ"ר'),
                                 TEXT.replace('קומה 2','קומה 3'),
                                 TEXT.replace('שינקין 12','שינקין 14')),3):
            other=self.add(n,text,group=33,image_urls=photos)
            self.assertNotEqual(self.property_id(first),self.property_id(other))

    def test_yad2_photos_detect_reposts_without_street_and_dedup_signed_gallery(self):
        text=TEXT.replace('ברחוב שינקין 12, ','')
        photos=['https://img.yad2.co.il/a-long-apartment-photo.jpg',
                'https://img.yad2.co.il/a-second-apartment-photo.jpg']
        urls=[]
        for token,body,query in [('one',text,'?sig=a'),('two',text.replace('מוארת','נעימה'),'?sig=b')]:
            url='https://www.yad2.co.il/realestate/item/'+token
            capture(self.conn,body,url,source='yad2_feed',defer_match=True,
                    image_urls=[photo+query for photo in photos])
            urls.append(url)
        self.assertEqual(self.property_id(urls[0]),self.property_id(urls[1]))
        rows=current_reviews(self.conn,set(urls))
        self.assertEqual(len(_group_rows(rows)),1)
        page=render_report(rows,scanned_count=2,errors=[],path=Path(self.folder.name)/'report.html').read_text()
        self.assertEqual(page.count('alt="תמונה 1 מתוך 2"'),1)

    def test_tel_aviv_city_language_does_not_create_another_alert(self):
        url = self.add(1)
        self.review([url])
        row = self.conn.execute('SELECT * FROM listings').fetchone()
        review = self.conn.execute('SELECT * FROM ai_reviews').fetchone()
        alternative = dict(review, city='תל אביב יפו')
        self.assertEqual(alert_facts(row, review), alert_facts(row, alternative))


if __name__ == '__main__':
    unittest.main()
