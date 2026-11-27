import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apartment_monitor.store import connect, capture, mark_alerted
from apartment_monitor.review import review_urls, current_reviews, queue_review_urls
from apartment_monitor.review_queue import worker_lock
from apartment_monitor.cli import notify_pending, scan_session


class FakeCodex:
    def __init__(self):
        self.calls = []
        self.before = None

    def __call__(self, command, **kwargs):
        stage = 'screen' if Path(command[command.index('--output-schema') + 1]).name.startswith('screening') else 'detail'
        posts = json.loads(kwargs['input'].split('\n\n', 1)[1])
        self.calls.append((stage, [post['id'] for post in posts]))
        if self.before:
            self.before(stage, posts)
        reviews = []
        for post in posts:
            verdict = 'reject' if 'REJECT' in post['text'] else 'possible' if 'POSSIBLE' in post['text'] else 'match'
            item = dict(id=post['id'], verdict=verdict, reason='Outside target area.' if verdict == 'reject' else 'Fits stated criteria.')
            if stage == 'detail':
                item.update(price_ils=6500 if '6500' in post['text'] else 7000, rooms=2,
                            neighborhood='Lev HaIr', broker='yes', city='Tel Aviv-Yafo',
                            location_detail='Shenkin Street', entry_date='15/11/2026',
                            arnona_monthly_ils=350, arnona_detail='700 every two months',
                            vaad_monthly_ils=100, vaad_detail='100 monthly',
                            deal_quality='fair', fit_summary='Fits the budget and preferred entry date.',
                            tags=['pets_allowed', 'balcony'])
            reviews.append(item)
        Path(command[command.index('--output-last-message') + 1]).write_text(
            json.dumps({'reviews': reviews}), encoding='utf-8')
        return SimpleNamespace(returncode=0, stdout='', stderr='')


class ReviewQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / 'monitor.sqlite3'
        self.conn = connect(self.path)
        self.env = patch.dict(os.environ, {'APARTMENT_REVIEW_MODEL': 'gpt-6-luna',
                                          'APARTMENT_REVIEW_REASONING_EFFORT': 'medium'})
        self.env.start()

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()
        self.env.stop()

    def add(self, number, text=None):
        text = text or f'Apartment {number} for rent Lev HaIr 2 rooms 7000 NIS'
        url = f'https://www.facebook.com/groups/11/posts/{number}'
        result = capture(self.conn, text, url, source='facebook_group_scan', defer_match=True)
        return result.item_id, url

    def run_review(self, urls=None, runner=None, **kwargs):
        return review_urls(self.conn, urls or set(), codex_path='codex',
                           runner=runner or FakeCodex(), **kwargs)

    def test_shorter_and_equal_length_edits_are_versioned_and_requeued(self):
        ident, url = self.add(1, 'Apartment for rent Lev HaIr 2 rooms 8000 NIS with a balcony')
        runner = FakeCodex()
        self.run_review({url}, runner)
        mark_alerted(self.conn, ident)
        shortened = 'Apartment for rent Lev HaIr 2 rooms 7000 NIS'
        edited = capture(self.conn, shortened, url, source='facebook_group_scan',
                         defer_match=True, update_existing=True)
        self.assertTrue(edited.updated)
        row = self.conn.execute('SELECT * FROM listings WHERE id=?', (ident,)).fetchone()
        self.assertEqual(row['raw_text'], shortened)
        self.assertEqual(row['is_match'], 0)
        self.assertIsNone(row['alerted_at'])
        self.assertIsNone(current_reviews(self.conn, {url})[0]['verdict'])
        equal_length = shortened.replace('7000', '6500')
        capture(self.conn, equal_length, url, source='facebook_group_scan',
                defer_match=True, update_existing=True)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listing_versions').fetchone()[0], 3)
        self.assertEqual(self.conn.execute('SELECT status FROM review_jobs').fetchone()[0], 'pending')
        self.assertEqual(self.run_review(set(), runner), (1, []))
        self.assertEqual(current_reviews(self.conn, {url})[0]['price_ils'], 6500)

    def test_collapsed_or_whitespace_only_text_does_not_replace_complete_post(self):
        ident, url = self.add(1)
        original = self.conn.execute('SELECT raw_text FROM listings').fetchone()[0]
        capture(self.conn, original.replace(' ', '  '), url, source='facebook_group_scan',
                defer_match=True, update_existing=True)
        capture(self.conn, original[:25] + ' … See more', url, source='facebook_group_scan',
                defer_match=True, update_existing=True)
        self.assertEqual(self.conn.execute('SELECT raw_text FROM listings').fetchone()[0], original)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listing_versions').fetchone()[0], 1)

    def test_only_plausible_posts_receive_detailed_assessments(self):
        rejected, reject_url = self.add(1, 'REJECT whole apartment offered outside Tel Aviv.')
        match, match_url = self.add(2)
        possible, possible_url = self.add(3, 'POSSIBLE apartment in Lev HaIr offered for rent, price missing.')
        runner = FakeCodex()
        self.assertEqual(self.run_review({reject_url, match_url, possible_url}, runner), (3, []))
        self.assertEqual(runner.calls, [('screen', [rejected, match, possible]),
                                       ('detail', [match, possible])])
        row = next(row for row in current_reviews(self.conn, {reject_url}) if row['id'] == rejected)
        self.assertEqual(row['verdict'], 'reject')
        self.assertIsNone(row['arnona_monthly_ils'])
        self.assertEqual(row['fit_summary'], row['reason'])
        self.assertEqual(self.run_review({match_url, reject_url, possible_url}, runner), (0, []))
        self.assertEqual(len(runner.calls), 2)

    def test_failed_detail_resumes_after_reopening_without_rescreening(self):
        ident, url = self.add(1)
        runner = FakeCodex()
        def fail(stage, posts):
            if stage == 'detail':
                raise RuntimeError('Codex review timed out after 5 minutes')
        runner.before = fail
        count, errors = self.run_review({url}, runner)
        self.assertEqual((count, len(errors)), (0, 1))
        row = self.conn.execute('SELECT status,stage,last_error FROM review_jobs').fetchone()
        self.assertEqual(tuple(row[:2]), ('failed', 'detail'))
        self.assertIn('timed out', row['last_error'])
        self.conn.close()
        self.conn = connect(self.path)
        self.assertIn(url, queue_review_urls(self.conn, set()))
        resume = FakeCodex()
        self.assertEqual(self.run_review(set(), resume), (1, []))
        self.assertEqual(resume.calls, [('detail', [ident])])
        self.assertEqual(self.conn.execute('SELECT status FROM review_jobs').fetchone()[0], 'completed')

    def test_interruption_preserves_screening_and_releases_worker(self):
        ident, url = self.add(1)
        runner = FakeCodex()
        def interrupt(stage, posts):
            if stage == 'detail':
                raise KeyboardInterrupt()
        runner.before = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_review({url}, runner)
        self.assertEqual(tuple(self.conn.execute('SELECT status,stage FROM review_jobs').fetchone()),
                         ('pending', 'detail'))
        resume = FakeCodex()
        self.assertEqual(self.run_review(set(), resume), (1, []))
        self.assertEqual(resume.calls, [('detail', [ident])])

    def test_pending_work_from_other_group_is_not_limited_to_current_urls(self):
        first, first_url = self.add(1)
        second = capture(self.conn, 'Other new apartment Lev HaIr 2 rooms 7000 NIS',
                         'https://www.facebook.com/groups/22/posts/22',
                         source='facebook_group_scan', defer_match=True)
        self.assertEqual(self.run_review({first_url}), (2, []))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM review_jobs WHERE status='completed'").fetchone()[0], 2)

    def test_abandoned_reviewing_job_recovers_and_parallel_worker_is_rejected(self):
        ident, url = self.add(1)
        queue_review_urls(self.conn, {url})
        with worker_lock(self.conn):
            with self.assertRaisesRegex(RuntimeError, 'already running'):
                self.run_review({url})
        with self.conn:
            self.conn.execute("UPDATE review_jobs SET status='reviewing'")
        self.assertEqual(self.run_review(set()), (1, []))

    def test_edit_during_model_call_cannot_save_stale_decision(self):
        ident, url = self.add(1)
        runner = FakeCodex()
        def edit(stage, posts):
            if stage == 'detail':
                capture(self.conn, 'Apartment now offered for 6500 NIS in Lev HaIr, 2 rooms',
                        url, source='facebook_group_scan', defer_match=True, update_existing=True)
        runner.before = edit
        self.assertEqual(self.run_review({url}, runner), (0, []))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM ai_reviews').fetchone()[0], 0)
        self.assertEqual(self.conn.execute('SELECT status FROM review_jobs').fetchone()[0], 'pending')
        self.assertEqual(self.run_review(set()), (1, []))
        self.assertEqual(current_reviews(self.conn, {url})[0]['price_ils'], 6500)

    def test_notification_callback_runs_between_completed_detail_batches(self):
        urls = {self.add(number)[1] for number in range(16)}
        runner = FakeCodex()
        notifications = []
        def observe(stage, posts):
            if stage == 'detail' and len(posts) == 1:
                self.assertEqual(notifications, [15])
        runner.before = observe
        def notify():
            notifications.append(self.conn.execute('SELECT COUNT(*) FROM ai_reviews').fetchone()[0])
        self.assertEqual(self.run_review(urls, runner, on_batch_complete=notify), (16, []))
        self.assertEqual(notifications, [15, 16])

    def test_exact_repost_reuses_reject_and_details_without_calls(self):
        runner = FakeCodex()
        ident, url = self.add(1, 'REJECT apartment outside the target area for rent.')
        self.assertEqual(self.run_review({url}, runner), (1, []))
        self.assertEqual(runner.calls, [('screen', [ident])])
        text = self.conn.execute('SELECT raw_text FROM listings').fetchone()[0]
        copy_id, copy_url = self.add(2, text)
        with patch('apartment_monitor.review._review_batch', side_effect=AssertionError('cache missed')):
            self.assertEqual(self.run_review(set()), (1, []))
        self.assertEqual(current_reviews(self.conn, {copy_url})[0]['verdict'], 'reject')

    def test_old_full_review_cache_survives_queue_migration(self):
        ident, url = self.add(1)
        self.run_review({url})
        with self.conn:
            self.conn.execute('DELETE FROM review_jobs')
            self.conn.execute('DELETE FROM ai_screens')
        with patch('apartment_monitor.review._review_batch', side_effect=AssertionError('cache invalidated')):
            self.assertEqual(self.run_review({url}), (0, []))

    def test_screen_prompt_change_rechecks_screened_rejection(self):
        from apartment_monitor.review import SCREEN_PROMPT_PATH
        ident, url = self.add(1, 'REJECT apartment outside target area, available for rent.')
        self.run_review({url})
        changed = Path(self.temp.name) / 'screen_prompt.md'
        changed.write_text(SCREEN_PROMPT_PATH.read_text() + '\nUpdated screening guidance.\n')
        runner = FakeCodex()
        with patch('apartment_monitor.review.SCREEN_PROMPT_PATH', changed):
            self.assertIsNone(current_reviews(self.conn, {url})[0]['verdict'])
            self.assertEqual(self.run_review({url}, runner), (1, []))
        self.assertEqual(runner.calls, [('screen', [ident])])

    def test_overlapping_telegram_senders_do_not_deliver_twice(self):
        capture(self.conn, 'להשכרה בלב העיר 2 חדרים ₪7000 ללא תיווך',
                'https://www.facebook.com/groups/11/posts/100')
        other = connect(self.path)
        try:
            with patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'test', 'TELEGRAM_CHAT_ID': '123'}), \
                    patch('apartment_monitor.cli.send_message', side_effect=lambda message, **kwargs: notify_pending(other)) as send:
                notify_pending(self.conn)
            self.assertEqual(send.call_count, 1)
            self.assertIsNotNone(self.conn.execute('SELECT alerted_at FROM listings').fetchone()[0])
        finally:
            other.close()

    def test_all_group_failures_still_attempt_queued_review_after_browser_closes(self):
        from unittest.mock import Mock
        ident, url = self.add(1)
        from apartment_monitor.report_scope import remember_scan, latest_new_urls
        remember_scan(self.conn, started_at='2026-10-17T10:00:00Z', new_urls={url})
        driver = Mock()
        webdriver = SimpleNamespace(ChromeOptions=lambda: Mock(), Chrome=lambda **kwargs: driver)
        args = SimpleNamespace(groups_file=Path(self.temp.name)/'groups.txt', headless=True,
            scrolls=1, pause_seconds=2, max_posts=100, max_age_days=7, assume_newest_first=False,
            no_request_newest=False, known_post_streak=8, no_open_report=True, interval_minutes=0)
        def check_review(*args, **kwargs):
            self.assertEqual(driver.quit.call_count, 1)
            self.assertIn(url, queue_review_urls(self.conn, set()))
        with patch.dict('sys.modules', {'selenium': SimpleNamespace(webdriver=webdriver)}), \
                patch('apartment_monitor.cli.sys.platform', 'darwin'), \
                patch('apartment_monitor.cli.data_dir', return_value=Path(self.temp.name)), \
                patch('apartment_monitor.cli.load_groups', return_value=['https://www.facebook.com/groups/11']), \
                patch('apartment_monitor.cli.scan_with_login', side_effect=RuntimeError('login required')), \
                patch('apartment_monitor.cli.review_and_report', side_effect=check_review) as review:
            with self.assertRaisesRegex(RuntimeError, 'No group yielded'):
                scan_session(self.conn, args)
        self.assertEqual(review.call_count, 1)
        self.assertEqual(latest_new_urls(self.conn), {url})


    def test_security_restriction_stops_remaining_groups_and_closes_browser(self):
        from unittest.mock import Mock
        from apartment_monitor.scanner import AccessRestricted
        driver=Mock()
        webdriver=SimpleNamespace(ChromeOptions=lambda:Mock(),Chrome=lambda **kwargs:driver)
        args=SimpleNamespace(groups_file=Path(self.temp.name)/'groups.txt',headless=True,
            scrolls=1,pause_seconds=2,max_posts=100,max_age_days=7,assume_newest_first=False,
            no_request_newest=False,known_post_streak=8,no_open_report=True,interval_minutes=0,
            deep_scan=True)
        with patch.dict('sys.modules',{'selenium':SimpleNamespace(webdriver=webdriver)}), \
             patch('apartment_monitor.cli.sys.platform','darwin'), \
             patch('apartment_monitor.cli.data_dir',return_value=Path(self.temp.name)), \
             patch('apartment_monitor.cli.load_groups',return_value=['https://www.facebook.com/groups/11','https://www.facebook.com/groups/22']), \
             patch('apartment_monitor.cli.scan_with_login',side_effect=AccessRestricted('security check')) as scan, \
             patch('apartment_monitor.cli.review_and_report'):
            with self.assertRaisesRegex(RuntimeError,'security check'):scan_session(self.conn,args)
        self.assertEqual(scan.call_count,1)
        self.assertEqual(scan.call_args.kwargs['known_post_streak'],0)
        driver.quit.assert_called_once()


if __name__ == '__main__':
    unittest.main()
