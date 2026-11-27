from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
import unittest

import test_review_queue as fixtures
from apartment_monitor.store import capture, connect, mark_alerted
from apartment_monitor.report_scope import window_urls, remember_scan, latest_new_urls
from apartment_monitor.cli import review_and_report
from apartment_monitor.review import current_reviews
from apartment_monitor.report import render_report


class ReportScopeTests(unittest.TestCase):
    setUp = fixtures.ReviewQueueTests.setUp
    tearDown = fixtures.ReviewQueueTests.tearDown
    add = fixtures.ReviewQueueTests.add
    run_review = fixtures.ReviewQueueTests.run_review

    def test_window_boundary_limit_and_history_retention(self):
        ids_urls = [self.add(n) for n in range(1, 4)]
        for (ident, _), date in zip(ids_urls, ['2026-10-10T12:00:00Z', '2026-10-10T11:59:59Z', '2026-10-17T10:00:00Z']):
            self.conn.execute('UPDATE listings SET last_seen_at=? WHERE id=?', (date, ident))
        now = datetime(2026, 10, 17, 12, tzinfo=timezone.utc)
        self.assertEqual(window_urls(self.conn, now=now), {ids_urls[0][1], ids_urls[2][1]})
        self.assertEqual(window_urls(self.conn, now=now, limit=1), {ids_urls[2][1]})
        self.assertEqual(len(window_urls(self.conn, now=now, days=8)), 3)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0], 3)
        with self.assertRaises(ValueError):
            window_urls(self.conn, days=0)

    def test_duplicate_refresh_does_not_invalidate_review_or_alert(self):
        ident, url = self.add(1)
        self.run_review({url})
        mark_alerted(self.conn, ident)
        old = dict(self.conn.execute('SELECT * FROM listings WHERE id=?', (ident,)).fetchone())
        versions = self.conn.execute('SELECT COUNT(*) FROM listing_versions').fetchone()[0]
        self.conn.execute("UPDATE listings SET last_seen_at='2000-01-01' WHERE id=?", (ident,))
        result = capture(self.conn, old['raw_text'], url, source='facebook_group_scan', update_existing=True, defer_match=True)
        new = dict(self.conn.execute('SELECT * FROM listings WHERE id=?', (ident,)).fetchone())
        self.assertFalse(result.inserted or result.updated)
        self.assertEqual(old['alerted_at'], new['alerted_at'])
        self.assertEqual(old['text_hash'], new['text_hash'])
        self.assertIn(url, window_urls(self.conn))
        self.assertEqual(len(current_reviews(self.conn, {url})), 1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listing_versions').fetchone()[0], versions)
        runner = fixtures.FakeCodex()
        self.run_review({url}, runner)
        self.assertEqual(runner.calls, [])

    def test_weekly_report_keeps_previous_groups_and_new_badges(self):
        _, first = self.add(1)
        _, second = self.add(2, 'REJECT Apartment 2 outside Tel Aviv 3 rooms 5500 NIS')
        self.run_review({first, second})
        remember_scan(self.conn, started_at='2026-10-17T10:00:00Z', new_urls={second})
        path = Path(self.temp.name) / 'report.html'
        with patch('apartment_monitor.cli.data_dir', return_value=Path(self.temp.name)), \
                patch('apartment_monitor.cli.notify_pending'), \
                patch('apartment_monitor.cli.review_urls', return_value=(0, [])), \
                patch.dict('os.environ', {'TELEGRAM_SEND_REPORT': '0'}):
            review_and_report(self.conn, {second}, open_browser=False)
        page = path.read_text()
        self.assertIn('בתקציב', page)
        self.assertIn(first, page)
        self.assertIn('7 הימים האחרונים', page)
        self.assertEqual(page.count('title="פרסום מקור שנשמר לראשונה'), 1)
        self.assertEqual(latest_new_urls(self.conn), {second})
        remember_scan(self.conn, started_at='2026-10-17T11:00:00Z', new_urls=set())
        page = render_report(current_reviews(self.conn, {first, second}), scanned_count=2,
                             errors=[], path=path, new_urls=latest_new_urls(self.conn)).read_text()
        self.assertNotIn('title="פרסום מקור שנשמר לראשונה', page)

    def test_migration_uses_capture_history(self):
        ident, _ = self.add(1)
        self.conn.execute("UPDATE listing_versions SET captured_at='2026-10-01T12:00:00Z'")
        self.conn.execute('UPDATE listings SET last_seen_at=NULL')
        self.conn.commit()
        self.conn.close()
        self.conn = connect(self.path)
        self.assertEqual(self.conn.execute('SELECT last_seen_at FROM listings WHERE id=?', (ident,)).fetchone()[0], '2026-10-01T12:00:00Z')

    def test_expired_queue_work_stays_outside_report(self):
        ident, old = self.add(1, 'REJECT Apartment 1 outside Tel Aviv 3 rooms 5500 NIS')
        _, fresh = self.add(2)
        self.conn.execute("UPDATE listings SET last_seen_at='2000-01-01' WHERE id=?", (ident,))
        self.run_review({old, fresh})
        with patch('apartment_monitor.cli.data_dir', return_value=Path(self.temp.name)), \
                patch('apartment_monitor.cli.notify_pending'), \
                patch('apartment_monitor.cli.review_urls', return_value=(0, [])), \
                patch.dict('os.environ', {'TELEGRAM_SEND_REPORT': '0'}):
            review_and_report(self.conn, {old}, open_browser=False)
        page = (Path(self.temp.name) / 'report.html').read_text()
        self.assertIn(fresh, page)
        self.assertNotIn(old, page)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0], 2)

    def test_older_related_source_keeps_link_and_new_badge(self):
        ident, old = self.add(1)
        text = self.conn.execute('SELECT raw_text FROM listings WHERE id=?', (ident,)).fetchone()[0]
        _, fresh = self.add(2, text)
        self.run_review({old, fresh})
        self.conn.execute("UPDATE listings SET last_seen_at='2000-01-01' WHERE id=?", (ident,))
        remember_scan(self.conn, started_at='2026-10-17T10:00:00Z', new_urls={fresh})
        with patch('apartment_monitor.cli.data_dir', return_value=Path(self.temp.name)), \
                patch('apartment_monitor.cli.notify_pending'), \
                patch('apartment_monitor.cli.review_urls', return_value=(0, [])), \
                patch.dict('os.environ', {'TELEGRAM_SEND_REPORT': '0'}):
            review_and_report(self.conn, {fresh}, open_browser=False)
        page = (Path(self.temp.name) / 'report.html').read_text()
        self.assertIn(old, page)
        self.assertIn(fresh, page)
        self.assertIn('2 פרסומים של אותה דירה', page)
        self.assertEqual(page.count('title="פרסום נוסף לדירה שכבר נמצאה בעבר'), 2)  # repost: match + originals
