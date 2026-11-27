import tempfile
import unittest
import sqlite3
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from apartment_monitor.extract import extract_listing, parse_price, parse_rooms
from apartment_monitor.store import connect, capture, permalink_from_browser, image_from_browser, pending_alerts, mark_alerted, record_scan_run, scan_stats, scan_daily_stats
from apartment_monitor.telegram import render_listing, send_document, send_photo
from apartment_monitor.scanner import BrowserClosed, _dismiss_content_info_dialog, load_groups, normalize_group_url, parse_post_time, scan_group, SCROLL_SCRIPT
from apartment_monitor.cli import prompt_while_browser_open, scan_with_login, notify_pending, review_and_report, send_listing_preview
from apartment_monitor.review import review_urls, current_reviews, ensure_review_table
from apartment_monitor.report import render_report
from apartment_monitor.report_images import embed_report_images
from apartment_monitor.report import _group_rows


class ParsingTests(unittest.TestCase):
    def test_hebrew_matching_lev_hair(self):
        post = 'להשכרה ללא תיווך, לב העיר תל אביב, 2.5 חדרים, 7,200 ש"ח'
        listing = extract_listing(post)
        self.assertTrue(listing.is_match)
        self.assertEqual((listing.price_ils, listing.rooms, listing.neighborhood, listing.broker_status),
                         (7200, 2.5, 'Lev HaIr', 'no'))

    def test_old_and_new_north(self):
        a = extract_listing('להשכרה דירה בצפון הישן 2 חדרים ₪6,500 ללא תיווך')
        b = extract_listing('להשכרה דירה בצפון החדש 3 חדרים 7.4k nis ללא תיווך')
        self.assertEqual(a.neighborhood, 'Old North')
        self.assertEqual(b.neighborhood, 'New North')
        self.assertEqual(b.price_ils, 7400)
        self.assertTrue(a.is_match and b.is_match)

    def test_max_price_and_room_limits(self):
        self.assertFalse(extract_listing('בלב העיר, 2 חדרים, 7,600 ש"ח, ללא תיווך').is_match)
        self.assertFalse(extract_listing('בלב העיר, 1.5 חדרים, ₪5,000, ללא תיווך').is_match)
        self.assertTrue(extract_listing('בלב העיר, 2 חדרים, ₪7,500, ללא תיווך').is_match)

    def test_broker_is_explicit(self):
        self.assertTrue(extract_listing('להשכרה בלב העיר 2 חדרים ₪7000').is_match)
        brokered = extract_listing('להשכרה בתיווך בלב העיר 2 חדרים ₪7000')
        self.assertTrue(brokered.is_match)
        self.assertEqual(brokered.broker_status, 'yes')
        self.assertEqual(extract_listing('להשכרה בלב העיר 2 חדרים ₪7000 ללא תיווך אבל דמי תיווך').broker_status,
                         'unknown')
        self.assertTrue(extract_listing('להשכרה בלב העיר 2 חדרים ₪7000 מתווכים לא לפנות').is_match)

    def test_wanted_posts_and_ambiguous_neighborhood(self):
        self.assertFalse(extract_listing('מחפש דירה בלב העיר 2 חדרים עד ₪7000 ללא תיווך').is_match)
        self.assertFalse(extract_listing('להשכרה לב העיר או הצפון הישן 2 חדרים ₪7000 ללא תיווך').is_match)

    def test_unknown_rent_and_explicit_price(self):
        self.assertIsNone(parse_price('מחיר גמיש, 2 חדרים'))
        self.assertEqual(parse_price('מחיר: 7500'), 7500)
        self.assertEqual(parse_rooms('דירת 2 וחצי חדרים'), 2.5)
        self.assertEqual(parse_price('6,800 ₪'), 6800)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.temp_dir.name) / 'test.sqlite3')
        self.text = 'להשכרה בלי תיווך בלב העיר 2.5 חדרים ₪7,000 ליד גן מאיר'

    def tearDown(self):
        self.conn.close()
        self.temp_dir.cleanup()

    def test_dedupe_normalized_text_and_permalink(self):
        url = 'https://www.facebook.com/groups/123/posts/456/?fbclid=irrelevant'
        first = capture(self.conn, self.text, url)
        self.assertTrue(first.inserted)
        self.assertTrue(first.parsed.is_match)
        self.assertEqual(first.url, 'https://www.facebook.com/groups/123/posts/456')
        second = capture(self.conn, self.text.replace(' ', '  '), url)
        self.assertFalse(second.inserted)
        third = capture(self.conn, 'NEW: ' + self.text, url)
        self.assertFalse(third.inserted)
        self.assertEqual(len(pending_alerts(self.conn)), 1)
        mark_alerted(self.conn, first.item_id)
        self.assertEqual(len(pending_alerts(self.conn)), 0)

    def test_scan_counts_persist_by_group_including_failures(self):
        started = datetime.now(timezone.utc).isoformat()
        group = 'https://www.facebook.com/groups/123'
        record_scan_run(self.conn, group, started,
                        SimpleNamespace(visible=100, saved=12, updated=3,
                                        duplicates=85, older=0, unknown_dates=4,
                                        missing_links=0, truncated=0,
                                        stopped_by='100 post limit'))
        record_scan_run(self.conn, group, started, error='login required')
        self.conn.close()
        self.conn = connect(Path(self.temp_dir.name) / 'test.sqlite3')
        rows = scan_stats(self.conn, (datetime.now(timezone.utc)-timedelta(days=7)).isoformat())
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['runs'], rows[0]['successful'], rows[0]['saved'],
                          rows[0]['cap_hits'], rows[0]['failures']), (2, 1, 12, 1, 1))
        self.assertEqual(scan_daily_stats(self.conn, (datetime.now(timezone.utc)-timedelta(days=7)).isoformat())[0]['saved'], 12)

    def test_telegram_report_upload_uses_html_document(self):
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self, *_):
                return b'{"ok":true}'
        report = Path(self.temp_dir.name) / 'report.html'
        report.write_text('<html>Apartment report</html>')
        with patch('apartment_monitor.telegram.urlopen', return_value=Response()) as opened:
            send_document(report, 'Latest report', token='test-token', chat_id='123')
        request = opened.call_args.args[0]
        self.assertIn(b'filename="report.html"', request.data)
        self.assertIn(b'<html>Apartment report</html>', request.data)
        self.assertIn(b'Latest report', request.data)

    def test_photo_alert_contains_listing_details(self):
        url = 'https://www.facebook.com/groups/11/posts/88'
        photo = 'https://scontent.fbcdn.net/apartment.jpg'
        capture(self.conn, self.text, url, source='facebook_group_scan', defer_match=True,
                image_url=photo)
        row = self.conn.execute('SELECT * FROM listings WHERE post_url=?', (url,)).fetchone()
        review = {
            'verdict': 'match', 'city': 'Tel Aviv-Yafo', 'neighborhood': 'Lev HaIr',
            'location_detail': 'רחוב שינקין', 'price_ils': 7000, 'rooms': 2.5,
            'entry_date': '15/11/2026', 'arnona_monthly_ils': 350,
            'arnona_detail': '₪700 every two months', 'vaad_monthly_ils': 120,
            'vaad_detail': '₪120 monthly', 'broker': 'no',
            'tags_json': json.dumps(['pets_allowed', 'balcony', 'safe_room']),
            'fit_summary': 'Fits the preferred date, location, and budget.'}
        message = render_listing(row, review)
        for detail in ('רחוב שינקין', 'ארנונה: ₪350 לחודש', 'ועד בית: ₪120 לחודש',
                       'בעלי חיים: מותר', 'מרפסת', 'ממ״ד', '15/11/2026', url):
            self.assertIn(detail, message)
        self.assertLessEqual(len(message), 1024)
        with patch('apartment_monitor.telegram.api_call') as api:
            send_photo(photo, message, token='test-token', chat_id='123')
        self.assertEqual(api.call_args.args[:2], ('test-token', 'sendPhoto'))
        self.assertEqual(api.call_args.args[2]['photo'], photo)

    def test_photo_failure_still_sends_text_alert(self):
        url = 'https://www.facebook.com/groups/11/posts/89'
        capture(self.conn, self.text, url,
                image_url='https://scontent.fbcdn.net/apartment.jpg')
        with patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'test-token',
                                    'TELEGRAM_CHAT_ID': 'test-chat'}), \
                patch('apartment_monitor.cli.send_photo', side_effect=RuntimeError('image unavailable')) as photo, \
                patch('apartment_monitor.cli.send_message') as message:
            notify_pending(self.conn)
        self.assertEqual(photo.call_count, 1)
        self.assertEqual(message.call_count, 1)
        self.assertEqual(len(pending_alerts(self.conn)), 0)

    def test_incomplete_review_never_automatically_attaches_report(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {'TELEGRAM_SEND_REPORT': '1',
                                    'TELEGRAM_BOT_TOKEN': 'test-token',
                                    'TELEGRAM_CHAT_ID': 'test-chat'}), \
                patch('apartment_monitor.cli.data_dir', return_value=Path(directory)), \
                patch('apartment_monitor.cli.review_urls', return_value=(0, ['post #1 failed'])), \
                patch('apartment_monitor.cli.notify_pending'), \
                patch('apartment_monitor.cli.send_document') as document:
            review_and_report(self.conn, set(), open_browser=False)
        self.assertEqual(document.call_count, 0)

    def test_identical_text_at_different_post_links_is_saved_twice(self):
        first = capture(self.conn, self.text, 'https://www.facebook.com/groups/123/posts/1')
        second = capture(self.conn, self.text, 'https://www.facebook.com/groups/123/posts/2')
        self.assertTrue(first.inserted and second.inserted)
        self.assertNotEqual(first.item_id, second.item_id)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0], 2)

    def test_old_text_unique_database_migrates_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'old.sqlite3'
            old = sqlite3.connect(path)
            old.execute('''CREATE TABLE listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
                post_url TEXT, text_hash TEXT NOT NULL UNIQUE, raw_text TEXT NOT NULL,
                price_ils INTEGER, rooms REAL, neighborhood TEXT,
                broker_status TEXT NOT NULL, is_match INTEGER NOT NULL,
                reasons TEXT NOT NULL, created_at TEXT NOT NULL, alerted_at TEXT)''')
            old.execute('''INSERT INTO listings VALUES
                (7, 'facebook_group_scan', 'https://www.facebook.com/groups/123/posts/1',
                 ?, 'example listing text', NULL, NULL, NULL,
                 'unknown', 0, 'price unknown', '2026-10-17T00:00:00+00:00', NULL)''',
                        (hashlib.sha256(b'example listing text').hexdigest(),))
            old.commit()
            old.close()
            migrated = connect(path)
            try:
                self.assertEqual(migrated.execute('SELECT id FROM listings').fetchone()[0], 7)
                other = capture(migrated, 'example listing text',
                                'https://www.facebook.com/groups/123/posts/2')
                self.assertTrue(other.inserted)
                self.assertEqual(migrated.execute('SELECT COUNT(*) FROM listings').fetchone()[0], 2)
            finally:
                migrated.close()

    def test_prevent_generic_group_url_as_permalink(self):
        generic = 'https://www.facebook.com/groups/apartments'
        self.assertIsNone(permalink_from_browser(generic))
        captured = capture(self.conn, self.text, generic)
        self.assertIsNone(captured.url)

    def test_saved_row_alert(self):
        capture(self.conn, self.text, 'https://www.facebook.com/groups/11/permalink/22')
        msg = render_listing(pending_alerts(self.conn)[0])
        self.assertIn('₪7,000', msg)
        self.assertIn('לב העיר', msg)
        self.assertIn('https://www.facebook.com/groups/11/permalink/22', msg)

    def test_full_post_replaces_saved_preview_and_becomes_match(self):
        url = 'https://www.facebook.com/groups/11/posts/22'
        preview = 'להשכרה בלי תיווך בלב העיר 2.5 חדרים … עוד'
        full = 'להשכרה בלי תיווך בלב העיר 2.5 חדרים ₪7,000 ליד גן מאיר'
        first = capture(self.conn, preview, url, source='facebook_group_scan')
        self.assertFalse(first.parsed.is_match)
        second = capture(self.conn, full, url, source='facebook_group_scan', update_existing=True)
        self.assertFalse(second.inserted)
        self.assertTrue(second.updated)
        self.assertTrue(second.newly_matched)
        self.assertEqual(first.item_id, second.item_id)
        self.assertEqual(len(pending_alerts(self.conn)), 1)
        self.assertEqual(self.conn.execute('SELECT raw_text FROM listings').fetchone()[0], full)

    def test_ai_review_drives_flags_and_html_report(self):
        url = 'https://www.facebook.com/groups/11/posts/22'
        stretch_url = 'https://www.facebook.com/groups/11/posts/23'
        captured = capture(self.conn, 'להשכרה בתיווך בלב העיר 2.5 חדרים ₪7,000 <script>alert(1)</script>', url,
                           source='facebook_group_scan', defer_match=True,
                           image_url='https://scontent.fbcdn.net/photo.jpg')
        stretch = capture(self.conn, 'להשכרה בצפון הישן דירת 3 חדרים ₪7,800 מרפסת וממ"ד',
                          stretch_url, source='facebook_group_scan', defer_match=True)
        self.assertEqual(len(pending_alerts(self.conn)), 0)
        calls = []

        def fake_codex(command, **kwargs):
            calls.append(command)
            output = Path(command[command.index('--output-last-message') + 1])
            output.write_text(json.dumps({'reviews': [{
                'id': captured.item_id, 'verdict': 'match', 'reason': 'All criteria stated.',
                'price_ils': 7000, 'rooms': 2.5, 'neighborhood': 'Lev HaIr',
                'broker': 'yes', 'city': 'Tel Aviv-Yafo', 'location_detail': 'Near Gan Meir',
                'entry_date': '01/11/2026',
                'arnona_monthly_ils': 350, 'arnona_detail': '₪700 every two months',
                'vaad_monthly_ils': 120, 'vaad_detail': '₪120 monthly',
                'deal_quality': 'strong', 'fit_summary': 'Fits the area, rooms, and budget. Check the broker fee.',
                'tags': ['balcony']
            }, {
                'id': stretch.item_id, 'verdict': 'stretch', 'reason': 'Balcony and safe room support the extra ₪300.',
                'price_ils': 7800, 'rooms': 3, 'neighborhood': 'Old North',
                'broker': 'unknown', 'city': 'Tel Aviv-Yafo', 'location_detail': None,
                'entry_date': None,
                'arnona_monthly_ils': None, 'arnona_detail': None,
                'vaad_monthly_ils': None, 'vaad_detail': None,
                'deal_quality': 'fair', 'fit_summary': 'The balcony and safe room help justify the extra rent.',
                'tags': ['balcony', 'safe_room']
            }]}), encoding='utf-8')
            return type('Result', (), {'returncode': 0, 'stderr': '', 'stdout': ''})()

        urls = {url, stretch_url}
        reviewed, errors = review_urls(self.conn, urls, codex_path='codex', runner=fake_codex)
        self.assertEqual((reviewed, errors), (2, []))
        self.assertEqual(len(pending_alerts(self.conn)), 2)
        reviewed_again, errors = review_urls(self.conn, urls, codex_path='codex', runner=fake_codex)
        self.assertEqual((reviewed_again, errors, len(calls)), (0, [], 2))
        with patch('apartment_monitor.cli.send_photo') as send:
            self.assertEqual(send_listing_preview(self.conn, captured.item_id), captured.item_id)
        self.assertEqual(send.call_count, 1)
        self.assertIn('ארנונה: ₪350 לחודש', send.call_args.args[1])
        self.assertIsNone(self.conn.execute('SELECT alerted_at FROM listings WHERE id=?',
                                            (captured.item_id,)).fetchone()[0])
        with tempfile.TemporaryDirectory() as directory:
            page = render_report(current_reviews(self.conn, urls), scanned_count=2,
                                 errors=[], path=Path(directory) / 'report.html')
            rendered = page.read_text(encoding='utf-8')
            self.assertIn('All criteria stated.', rendered)
            self.assertIn('id="originals"', rendered)
            self.assertIn('id="stretch"', rendered)
            self.assertIn('מרפסת', rendered)
            self.assertIn('ממ״ד', rendered)
            self.assertIn('תיווך', rendered)
            self.assertIn('scontent.fbcdn.net/photo.jpg', rendered)
            self.assertIn('₪350לחודש', re.sub(r'<[^>]+>', '', rendered))
            self.assertIn('01/11/2026', rendered)
            self.assertIn('ועד בית', rendered)
            self.assertIn('סקירת AI', rendered)
            self.assertIn('Fits the area, rooms, and budget.', rendered)
            self.assertIn('target="_blank"', rendered)
            self.assertIn('&lt;script&gt;', rendered)
            self.assertNotIn('<script>alert(1)</script>', rendered)

    def test_image_url_is_saved_on_later_pass_without_text_change(self):
        url = 'https://www.facebook.com/groups/11/posts/22'
        capture(self.conn, self.text, url, source='facebook_group_scan', defer_match=True)
        result = capture(self.conn, self.text, url, source='facebook_group_scan',
                         update_existing=True, defer_match=True,
                         image_url='https://scontent.fbcdn.net/apartment.jpg')
        self.assertTrue(result.updated)
        self.assertEqual(self.conn.execute('SELECT image_url FROM listings').fetchone()[0],
                         'https://scontent.fbcdn.net/apartment.jpg')
        self.assertIsNone(image_from_browser('https://example.com/unsafe.jpg'))

    def test_multiple_photos_render_as_gallery_and_embed_in_telegram_copy(self):
        url = 'https://www.facebook.com/groups/11/posts/90'
        photos = ['https://scontent.fbcdn.net/one.jpg',
                  'https://scontent.fbcdn.net/two.jpg']
        capture(self.conn, self.text, url, source='facebook_group_scan', defer_match=True,
                image_url=photos[0], image_urls=photos)
        stored = self.conn.execute('SELECT image_urls_json FROM listings WHERE post_url=?',
                                   (url,)).fetchone()[0]
        self.assertEqual(json.loads(stored), photos)
        with tempfile.TemporaryDirectory() as directory:
            source = render_report(current_reviews(self.conn, {url}), scanned_count=1,
                                   errors=[], path=Path(directory) / 'report.html')
            local_html = source.read_text(encoding='utf-8')
            self.assertIn('data-photo-step="1"', local_html)
            self.assertIn('1 / 2', local_html)
            target, embedded, unavailable = embed_report_images(
                source, Path(directory) / 'report-telegram.html',
                cache_dir=Path(directory) / 'photo-cache',
                fetcher=lambda image_url: ('image/jpeg', b'\xff\xd8photo-data'))
            self.assertEqual((embedded, unavailable), (2, 0))
            telegram_html = target.read_text(encoding='utf-8')
            self.assertEqual(telegram_html.count('src="data:image/jpeg;base64,'), 2)
            self.assertNotIn('src="https://scontent.fbcdn.net/', telegram_html)

    def test_likely_reposts_group_without_losing_original_links(self):
        text = 'להשכרה דירת 2.5 חדרים בלב העיר, מחיר ₪7000, מרפסת גדולה ומוארת ברחוב שינקין'
        first_url = 'https://www.facebook.com/groups/11/posts/30'
        second_url = 'https://www.facebook.com/groups/11/posts/31'
        for url in (first_url, second_url):
            capture(self.conn, text, url, source='facebook_group_scan', defer_match=True)
        rows = current_reviews(self.conn, {first_url, second_url})
        self.assertEqual(len(_group_rows(rows)), 1)
        capture(self.conn,
                'להשכרה דירת 2.5 חדרים בלב העיר, מחיר ₪7000, קומה רביעית ללא מעלית ליד התחנה המרכזית',
                'https://www.facebook.com/groups/11/posts/32',
                source='facebook_group_scan', defer_match=True)
        expanded = current_reviews(self.conn, {first_url, second_url,
                                                'https://www.facebook.com/groups/11/posts/32'})
        self.assertEqual(len(_group_rows(expanded)), 2)
        with tempfile.TemporaryDirectory() as directory:
            rendered = render_report(rows, scanned_count=2, errors=[],
                                     path=Path(directory) / 'report.html').read_text()
            self.assertIn('2 פרסומים של אותה דירה', rendered)
            self.assertIn(first_url, rendered)
            self.assertIn(second_url, rendered)
            self.assertIn('דירות לאחר איחוד כפילויות', rendered)

    def test_identical_reposts_use_one_ai_review_and_reuse_it_later(self):
        urls = [f'https://www.facebook.com/groups/11/posts/{number}' for number in (40, 41, 42)]
        text = 'להשכרה דירת 2 חדרים בלב העיר תל אביב במחיר ₪7000 לחודש עם מרפסת'
        for url in urls[:2]:
            capture(self.conn, text, url, source='facebook_group_scan', defer_match=True)
        calls = []

        def fake_codex(command, **kwargs):
            calls.append((command, json.loads(kwargs['input'].split('\n\n', 1)[1])))
            output = Path(command[command.index('--output-last-message') + 1])
            output.write_text(json.dumps({'reviews': [{
                'id': calls[-1][1][0]['id'], 'verdict': 'match', 'reason': 'Fits stated criteria.',
                'price_ils': 7000, 'rooms': 2, 'neighborhood': 'Lev HaIr',
                'broker': 'unknown', 'city': 'Tel Aviv-Yafo', 'location_detail': None,
                'entry_date': 'Immediate',
                'arnona_monthly_ils': None, 'arnona_detail': None,
                'vaad_monthly_ils': None, 'vaad_detail': None,
                'deal_quality': 'fair', 'fit_summary': 'The stated location, rooms, and rent fit.',
                'tags': ['balcony']
            }]}), encoding='utf-8')
            return type('Result', (), {'returncode': 0, 'stderr': '', 'stdout': ''})()

        with patch.dict(os.environ, {'APARTMENT_REVIEW_MODEL': 'gpt-6-luna',
                                    'APARTMENT_REVIEW_REASONING_EFFORT': 'low'}):
            count, errors = review_urls(self.conn, set(urls[:2]), codex_path='codex', runner=fake_codex)
            self.assertEqual((count, errors), (2, []))
            self.assertEqual(len(calls), 2)  # One screen and one detailed review per unique text.
            self.assertEqual(len(calls[0][1]), 1)
            self.assertIn('gpt-6-luna', calls[0][0])
            self.assertIn('model_reasoning_effort="low"', calls[0][0])
            capture(self.conn, text, urls[2], source='facebook_group_scan', defer_match=True)
            count, errors = review_urls(self.conn, {urls[2]}, codex_path='codex', runner=fake_codex)
            self.assertEqual((count, errors, len(calls)), (1, [], 2))
            self.assertEqual(current_reviews(self.conn, set(urls))[0]['verdict'], 'match')

    def test_identical_reposts_send_one_telegram_alert(self):
        urls = [f'https://www.facebook.com/groups/11/posts/{number}' for number in (50, 51, 52)]
        for url in urls[:2]:
            capture(self.conn, self.text, url)
        with patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'test-token',
                                    'TELEGRAM_CHAT_ID': 'test-chat'}), \
                patch('apartment_monitor.cli.send_message') as send:
            notify_pending(self.conn)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(len(pending_alerts(self.conn)), 0)
            capture(self.conn, self.text, urls[2])
            notify_pending(self.conn)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(len(pending_alerts(self.conn)), 0)

    def test_bad_ai_batch_is_split_and_pending_post_can_retry(self):
        urls = [f'https://www.facebook.com/groups/11/posts/{number}' for number in (60, 61, 62)]
        captured = [capture(self.conn, f'להשכרה בלב העיר דירת 2 חדרים ₪{7000 + number}', url,
                            source='facebook_group_scan', defer_match=True)
                    for number, url in enumerate(urls)]
        bad_id = captured[1].item_id
        allow_bad_post = False
        calls = []

        def fake_codex(command, **kwargs):
            posts = json.loads(kwargs['input'].split('\n\n', 1)[1])
            calls.append([post['id'] for post in posts])
            reviews = []
            for post in posts:
                reviews.append({
                    'id': post['id'], 'verdict': 'match', 'reason': 'Fits the stated criteria.',
                    'price_ils': 7000, 'rooms': 2, 'neighborhood': 'Lev HaIr',
                    'broker': 'unknown', 'city': 'Tel Aviv-Yafo', 'location_detail': None,
                    'entry_date': None, 'arnona_monthly_ils': None, 'arnona_detail': None,
                    'vaad_monthly_ils': None, 'vaad_detail': None,
                    'deal_quality': 'invalid' if post['id'] == bad_id and not allow_bad_post else 'fair',
                    'fit_summary': 'The stated rent, rooms, and location fit.', 'tags': []})
            Path(command[command.index('--output-last-message') + 1]).write_text(
                json.dumps({'reviews': reviews}), encoding='utf-8')
            return type('Result', (), {'returncode': 0, 'stderr': '', 'stdout': ''})()

        count, errors = review_urls(self.conn, set(urls), codex_path='codex', runner=fake_codex)
        self.assertEqual(count, 2)
        self.assertEqual(len(errors), 1)
        self.assertIn(f'post #{bad_id}', errors[0])
        self.assertEqual(sum(row['verdict'] is None for row in current_reviews(self.conn, set(urls))), 1)
        ids = [item.item_id for item in captured]
        self.assertEqual(calls, [ids, ids, [bad_id]])
        allow_bad_post = True
        count, errors = review_urls(self.conn, set(urls), codex_path='codex', runner=fake_codex)
        self.assertEqual((count, errors), (1, []))
        self.assertEqual(sum(row['verdict'] is None for row in current_reviews(self.conn, set(urls))), 0)

    def test_partial_ai_response_retries_only_missing_post(self):
        urls = [f'https://www.facebook.com/groups/11/posts/{number}' for number in (70, 71)]
        ids = [capture(self.conn, f'להשכרה בלב העיר דירת 2 חדרים ₪{7000 + number}', url,
                       source='facebook_group_scan', defer_match=True).item_id
               for number, url in enumerate(urls)]
        calls = []

        def fake_codex(command, **kwargs):
            posts = json.loads(kwargs['input'].split('\n\n', 1)[1])
            calls.append([post['id'] for post in posts])
            chosen = posts[:1]
            reviews = [{
                'id': post['id'], 'verdict': 'match', 'reason': 'Fits the stated criteria.',
                'price_ils': 7000, 'rooms': 2, 'neighborhood': 'Lev HaIr',
                'broker': 'unknown', 'city': 'Tel Aviv-Yafo', 'location_detail': None,
                'entry_date': None, 'arnona_monthly_ils': None, 'arnona_detail': None,
                'vaad_monthly_ils': None, 'vaad_detail': None, 'deal_quality': 'fair',
                'fit_summary': 'The stated rent, rooms, and location fit.', 'tags': []}
                for post in chosen]
            Path(command[command.index('--output-last-message') + 1]).write_text(
                json.dumps({'reviews': reviews}), encoding='utf-8')
            return type('Result', (), {'returncode': 0, 'stderr': '', 'stdout': ''})()

        count, errors = review_urls(self.conn, set(urls), codex_path='codex', runner=fake_codex)
        self.assertEqual((count, errors), (2, []))
        self.assertEqual(calls, [ids, [ids[1]], ids, [ids[1]]])

    def test_legacy_reviews_migrate_and_wait_for_new_rubric(self):
        url = 'https://www.facebook.com/groups/11/posts/24'
        listing = capture(self.conn, self.text, url, source='facebook_group_scan', defer_match=True)
        with self.conn:
            self.conn.execute('''CREATE TABLE ai_reviews (
                listing_id INTEGER PRIMARY KEY, text_hash TEXT NOT NULL,
                criteria_hash TEXT NOT NULL,
                verdict TEXT NOT NULL CHECK(verdict IN ('match', 'possible', 'reject')),
                reason TEXT NOT NULL, price_ils INTEGER, rooms REAL,
                neighborhood TEXT NOT NULL, broker TEXT NOT NULL,
                reviewed_at TEXT NOT NULL)''')
            text_hash = self.conn.execute('SELECT text_hash FROM listings WHERE id=?',
                                          (listing.item_id,)).fetchone()[0]
            self.conn.execute('''INSERT INTO ai_reviews VALUES
                (?,?,?,?,?,?,?,?,?,?)''',
                (listing.item_id, text_hash, 'prior-rubric', 'reject',
                 'Broker excluded under old rule.', 7000, 2.5, 'Lev HaIr', 'yes',
                 '2026-10-16T00:00:00+00:00'))
        ensure_review_table(self.conn)
        migrated = self.conn.execute('SELECT * FROM ai_reviews').fetchone()
        self.assertEqual(migrated['verdict'], 'reject')
        self.assertEqual(migrated['tags_json'], '[]')
        self.assertIsNone(migrated['city'])
        self.assertIsNone(migrated['entry_date'])
        self.assertIsNone(current_reviews(self.conn, {url})[0]['verdict'])
        ensure_review_table(self.conn)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM ai_reviews').fetchone()[0], 1)


class ScannerTests(unittest.TestCase):
    def test_content_info_dialog_verifies_close_click(self):
        class FakeDriver:
            window_handles = [1]

            def __init__(self):
                self.calls = 0

            def execute_script(self, script):
                self.calls += 1
                return 'closed' if self.calls == 1 else ''

        driver = FakeDriver()
        _dismiss_content_info_dialog(driver)
        self.assertEqual(driver.calls, 2)

    def test_content_info_dialog_closes_with_escape_when_close_control_is_unlabeled(self):
        class FakeDriver:
            window_handles = [1]

            def __init__(self):
                self.dialog_open = True
                self.keys = []
                self.switch_to = SimpleNamespace(active_element=self)

            def execute_script(self, script):
                return 'present' if self.dialog_open else ''

            def send_keys(self, key):
                self.keys.append(key)
                self.dialog_open = False

        driver = FakeDriver()
        _dismiss_content_info_dialog(driver)
        self.assertEqual(driver.keys, ['\ue00c'])

    def test_content_info_dialog_reports_failure_if_escape_does_not_close_it(self):
        class FakeDriver:
            window_handles = [1]
            switch_to = SimpleNamespace(active_element=SimpleNamespace(send_keys=lambda key: None))

            def execute_script(self, script):
                return 'present'

        with self.assertRaisesRegex(RuntimeError, 'content-info popup blocked'):
            _dismiss_content_info_dialog(FakeDriver())

    def test_post_dates_from_timestamp_and_relative_label(self):
        now = datetime(2026, 10, 17, 12, tzinfo=timezone.utc)
        self.assertEqual(parse_post_time({'published_at': '2026-10-10T12:00:00Z'}, now),
                         now - timedelta(days=7))
        self.assertEqual(parse_post_time({'date_label': '2 days ago'}, now),
                         now - timedelta(days=2))
        self.assertEqual(parse_post_time({'date_label': 'לפני 3 שעות'}, now),
                         now - timedelta(hours=3))
        self.assertEqual(parse_post_time({'date_label': '\u200f2 ימים'}, now),
                         now - timedelta(days=2))
        self.assertEqual(parse_post_time({'date_label': '8 ימים'}, now),
                         now - timedelta(days=8))
        self.assertEqual(parse_post_time({'date_label': 'לפני שבוע'}, now),
                         now - timedelta(days=7))
        self.assertIsNone(parse_post_time({'date_label': 'posted recently'}, now))

    def test_group_list_rejects_non_group_urls(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'groups.txt'
            path.write_text('# example\nhttps://www.facebook.com/groups/579315872436391\n'
                            'https://m.facebook.com/groups/579315872436391?ref=share\n', encoding='utf-8')
            self.assertEqual(load_groups(path), ['https://www.facebook.com/groups/579315872436391'])
            with self.assertRaises(ValueError):
                normalize_group_url('https://example.com/groups/579315872436391')

    def test_scan_saves_matching_posts_once(self):
        class FakeDriver:
            current_url = 'https://www.facebook.com/groups/579315872436391'

            def get(self, url):
                self.current_url = url

            def execute_script(self, script):
                if 'return articles.map' in script:
                    return [{'text': 'להשכרה בלי תיווך בלב העיר 2.5 חדרים ₪7,000 ליד גן מאיר',
                             'url': 'https://www.facebook.com/groups/579315872436391/posts/456',
                             'image_url': 'https://scontent.fbcdn.net/apartment.jpg'}]
                return None

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                first = scan_group(FakeDriver(), conn,
                                   'https://www.facebook.com/groups/579315872436391',
                                   scrolls=1, pause_seconds=0)
                second = scan_group(FakeDriver(), conn,
                                    'https://www.facebook.com/groups/579315872436391',
                                    scrolls=0, pause_seconds=0)
                self.assertEqual((first.visible, first.saved), (1, 1))
                self.assertEqual(first.eligible_urls,
                                 {'https://www.facebook.com/groups/579315872436391/posts/456'})
                self.assertEqual(len(pending_alerts(conn)), 0)
                self.assertEqual((second.visible, second.duplicates), (1, 1))
                self.assertEqual(conn.execute('SELECT source FROM listings').fetchone()[0],
                                 'facebook_group_scan')
                self.assertEqual(conn.execute('SELECT image_url FROM listings').fetchone()[0],
                                 'https://scontent.fbcdn.net/apartment.jpg')
            finally:
                conn.close()

    def test_scanner_skips_collapsed_previews(self):
        class FakeDriver:
            current_url = 'https://www.facebook.com/groups/579315872436391'

            def get(self, url):
                self.current_url = url

            def execute_script(self, script):
                if 'return articles.map' in script:
                    return [{'text': 'להשכרה בלב העיר 2 חדרים … עוד',
                             'url': 'https://www.facebook.com/groups/579315872436391/posts/456'}]
                return 0

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                counts = scan_group(FakeDriver(), conn,
                                    'https://www.facebook.com/groups/579315872436391',
                                    scrolls=0, pause_seconds=0)
                self.assertEqual((counts.visible, counts.truncated, counts.saved), (1, 1, 0))
            finally:
                conn.close()

    def test_rerun_stops_after_known_posts_follow_new_posts(self):
        group = 'https://www.facebook.com/groups/579315872436391'
        def post(number):
            return {'text': f'להשכרה בלב העיר דירת 2 חדרים מחיר ₪{7000 + number}',
                    'url': f'{group}/posts/{number}'}

        class FakeDriver:
            page = 0
            current_url = group

            def get(self, url):
                self.current_url = url

            def execute_script(self, script):
                if 'return articles.map' in script:
                    first = [post(i) for i in range(1, 5)] + [post(100)]
                    if self.page == 0:
                        return first
                    return first + [post(101)] + [post(i) for i in range(5, 13)]
                if script == SCROLL_SCRIPT:
                    self.page += 1
                    return {'target': 'page', 'moved': True}
                return 0

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                for number in range(1, 13):
                    capture(conn, post(number)['text'], post(number)['url'],
                            source='facebook_group_scan')
                counts = scan_group(FakeDriver(), conn, group, scrolls=5, pause_seconds=0)
                self.assertEqual((counts.saved, counts.scrolls_moved), (2, 1))
                self.assertEqual(counts.stopped_by, '8 previously saved posts in a row')
            finally:
                conn.close()

    def test_known_posts_at_top_do_not_hide_later_new_post(self):
        group = 'https://www.facebook.com/groups/579315872436391'
        def post(number):
            return {'text': f'להשכרה בלב העיר דירת 2 חדרים מחיר ₪{7000 + number}',
                    'url': f'{group}/posts/{number}'}

        class FakeDriver:
            page = 0
            current_url = group

            def get(self, url):
                self.current_url = url

            def execute_script(self, script):
                if 'return articles.map' in script:
                    return [post(i) for i in range(1, 9)] + ([post(100)] if self.page else [])
                if script == SCROLL_SCRIPT:
                    self.page += 1
                    return {'target': 'page', 'moved': True}
                return 0

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                for number in range(1, 9):
                    capture(conn, post(number)['text'], post(number)['url'],
                            source='facebook_group_scan')
                counts = scan_group(FakeDriver(), conn, group, scrolls=1, pause_seconds=0)
                self.assertEqual(counts.saved, 1)
                self.assertEqual(counts.stopped_by, '1 scroll limit')
            finally:
                conn.close()

    def test_scanner_caps_distinct_links_and_skips_old_posts(self):
        now = datetime.now(timezone.utc)
        class FakeDriver:
            current_url = 'https://www.facebook.com/groups/579315872436391'

            def get(self, url):
                self.current_url = url

            def execute_script(self, script):
                if 'return articles.map' not in script:
                    return 0
                return [
                    {'text': f'להשכרה בלי תיווך בלב העיר 2 חדרים ₪{7000+i}',
                     'url': f'https://www.facebook.com/groups/579315872436391/posts/{i}',
                     'published_at': (now - timedelta(days=8 if i == 1 else 1)).isoformat()}
                    for i in range(1, 5)
                ]

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                counts = scan_group(FakeDriver(), conn,
                                    'https://www.facebook.com/groups/579315872436391',
                                    scrolls=0, pause_seconds=0, max_posts=3)
                self.assertEqual((counts.visible, counts.older, counts.saved), (3, 1, 2))
                self.assertEqual(counts.stopped_by, '3 post limit')
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0], 2)
            finally:
                conn.close()

    def test_week_cutoff_requires_recent_then_three_old_posts(self):
        now = datetime.now(timezone.utc)
        class FakeDriver:
            current_url = 'https://www.facebook.com/groups/579315872436391'

            def get(self, url):
                self.current_url = url

            def execute_script(self, script):
                if 'return articles.map' not in script:
                    return 0
                return [
                    {'text': f'להשכרה בלי תיווך בלב העיר 2 חדרים ₪{7000+i}',
                     'url': f'https://www.facebook.com/groups/579315872436391/posts/{i}',
                     'published_at': (now - timedelta(days=1 if i == 1 else 8)).isoformat()}
                    for i in range(1, 6)
                ]

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                counts = scan_group(FakeDriver(), conn,
                                    'https://www.facebook.com/groups/579315872436391',
                                    scrolls=0, pause_seconds=0, assume_newest_first=True)
                self.assertEqual((counts.visible, counts.older, counts.saved), (4, 3, 1))
                self.assertIn('7-day cutoff', counts.stopped_by)
            finally:
                conn.close()

    def test_scanner_does_not_save_post_without_link(self):
        class FakeDriver:
            current_url = 'https://www.facebook.com/groups/579315872436391'

            def get(self, url):
                self.current_url = url

            def execute_script(self, script):
                if 'return articles.map' in script:
                    return [{'text': 'להשכרה בלי תיווך בלב העיר 2 חדרים ₪7000', 'url': ''}]
                return 0

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                counts = scan_group(FakeDriver(), conn,
                                    'https://www.facebook.com/groups/579315872436391',
                                    scrolls=0, pause_seconds=0)
                self.assertEqual((counts.visible, counts.missing_links, counts.saved), (0, 1, 0))
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0], 0)
            finally:
                conn.close()

    def test_closed_browser_stops_scan(self):
        class FakeDriver:
            window_handles = []

            def get(self, url):
                pass

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                with self.assertRaises(BrowserClosed):
                    scan_group(FakeDriver(), conn,
                               'https://www.facebook.com/groups/579315872436391',
                               scrolls=0, pause_seconds=0.01)
            finally:
                conn.close()

    def test_closed_browser_stops_login_prompt(self):
        class FakeDriver:
            window_handles = []

        with self.assertRaises(BrowserClosed):
            prompt_while_browser_open(FakeDriver(), 'Ready? ')

    def test_visible_scan_waits_for_login_then_retries(self):
        class FakeDriver:
            logged_in = False
            current_url = ''

            def get(self, url):
                self.current_url = url if self.logged_in else 'https://www.facebook.com/login/'

            def execute_script(self, script):
                return [{'text': 'להשכרה בלי תיווך בלב העיר 2.5 חדרים ₪7,000 ליד גן מאיר',
                         'url': 'https://www.facebook.com/groups/579315872436391/posts/456'}]

        driver = FakeDriver()
        prompts = []

        def finish_login(message):
            prompts.append(message)
            driver.logged_in = True
            return ''

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                counts = scan_with_login(driver, conn,
                                         'https://www.facebook.com/groups/579315872436391',
                                         scrolls=0, pause_seconds=0, interactive=True,
                                         prompt=finish_login)
                self.assertEqual(counts.saved, 1)
                self.assertEqual(len(prompts), 1)
            finally:
                conn.close()

    def test_headless_scan_reports_login_required(self):
        class LoginDriver:
            current_url = 'https://www.facebook.com/login/'

            def get(self, url):
                pass

        with tempfile.TemporaryDirectory() as directory:
            conn = connect(Path(directory) / 'scan.sqlite3')
            try:
                with self.assertRaisesRegex(RuntimeError, 'visible scan'):
                    scan_with_login(LoginDriver(), conn,
                                    'https://www.facebook.com/groups/579315872436391',
                                    scrolls=0, pause_seconds=0, interactive=False)
            finally:
                conn.close()


if __name__ == '__main__':
    unittest.main()
