from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from apartment_monitor import scanner,cli
from apartment_monitor.extract import extract_listing
from apartment_monitor.store import connect
from test_extraction import Driver,Clock,post,GROUP


class GroupAccessTests(unittest.TestCase):
    def test_membership_signals_require_a_gate_not_a_join_button_alone(self):
        self.assertIn('pending',scanner.group_access_issue('Private group',['Cancel request']))
        self.assertIn('pending',scanner.group_access_issue('קבוצה פרטית',['ביטול הבקשה']))
        self.assertIn('required',scanner.group_access_issue('קבוצה פרטית',['הצטרפות לקבוצה']))
        self.assertIsNone(scanner.group_access_issue('Public group',['Join group']))
        self.assertIn('unavailable',scanner.group_access_issue("This content isn't available right now"))

    def test_pending_empty_feed_skips_without_an_interactive_login_prompt(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db');clock=Clock()
            class Pending(Driver):
                def execute_script(self,script,*args):
                    if script==scanner.GROUP_ACCESS_SCRIPT:return dict(text='Private group',buttons=['Cancel request'])
                    return super().execute_script(script,*args)
            with patch.object(scanner.time,'monotonic',lambda:clock.now),patch.object(scanner,'_pause',clock.pause):
                with self.assertRaises(scanner.GroupUnavailable):
                    cli.scan_with_login(Pending(),conn,GROUP,scrolls=0,pause_seconds=2,interactive=True,
                                        prompt=lambda message:self.fail('Must not ask user to wait for approval'))
                # Public readable posts are collected even if the header says request pending.
                counts=scanner.scan_group(Pending([post()]),conn,GROUP,scrolls=0,pause_seconds=2)
                self.assertEqual(counts.saved,1)
            conn.close()

    def test_unrecognized_empty_feed_also_does_not_wait_for_user(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db');clock=Clock()
            with patch.object(scanner.time,'monotonic',lambda:clock.now),patch.object(scanner,'_pause',clock.pause):
                with self.assertRaises(scanner.GroupUnavailable):
                    cli.scan_with_login(Driver(),conn,GROUP,scrolls=0,pause_seconds=2,interactive=True,
                                        prompt=lambda message:self.fail('Empty group must not block all groups'))
            conn.close()

    def test_unlinked_placeholder_feed_does_not_scroll_fifty_times(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db');clock=Clock();driver=Driver([dict(text='A group header with no post link')])
            with patch.object(scanner.time,'monotonic',lambda:clock.now),patch.object(scanner,'_pause',clock.pause):
                counts=scanner.scan_group(driver,conn,GROUP,scrolls=50,pause_seconds=2)
            self.assertEqual(counts.visible,0)
            self.assertEqual(counts.missing_links,1)
            self.assertIn('initial loading timeout',counts.stopped_by)
            self.assertLessEqual(clock.now,2)
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0],0)
            conn.close()

    def test_skipped_group_does_not_stop_remaining_groups(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db');driver=Mock()
            webdriver=SimpleNamespace(ChromeOptions=lambda:Mock(),Chrome=lambda **kw:driver)
            args=SimpleNamespace(groups_file=Path(tmp)/'groups.txt',headless=True,scrolls=1,pause_seconds=2,
                max_posts=100,max_age_days=7,assume_newest_first=False,no_request_newest=False,
                known_post_streak=8,no_open_report=True,interval_minutes=0)
            with patch.dict('sys.modules',{'selenium':SimpleNamespace(webdriver=webdriver)}), \
                 patch.object(cli.sys,'platform','darwin'),patch.object(cli,'data_dir',return_value=Path(tmp)), \
                 patch.object(cli,'load_groups',return_value=[GROUP,GROUP+'2']), \
                 patch.object(cli,'scan_with_login',side_effect=[scanner.GroupUnavailable('Group membership pending'),scanner.ScanCounts()]) as scan, \
                 patch.object(cli.favorites,'refresh',return_value=set()),patch.object(cli,'review_and_report'):
                cli.scan_session(conn,args)
            self.assertEqual(scan.call_count,2)
            driver.quit.assert_called_once()
            self.assertIn('membership pending',conn.execute('SELECT error FROM scan_runs ORDER BY id LIMIT 1').fetchone()[0])
            conn.close()

    def test_florentin_is_a_fully_accepted_target(self):
        for text in ('להשכרה בפלורנטין 2 חדרים 7000 ש"ח ללא תיווך','For rent in Florentin, 2 rooms, 7000 NIS'):
            result=extract_listing(text)
            self.assertEqual(result.neighborhood,'Florentin')
            self.assertTrue(result.is_match)
        policy=(Path(__file__).resolve().parents[1]/'renter_preferences.md').read_text()
        self.assertIn('Florentin (פלורנטין)',policy)
