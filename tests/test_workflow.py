"""Recovery tests use real SQLite captures with injected collectors, never live accounts."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from apartment_monitor import workflow, cli, scanner
from apartment_monitor.store import connect, capture
from apartment_monitor.report_scope import latest_new_urls, window_urls
from apartment_monitor.review import review_urls
from apartment_monitor.yad2_map import import_map
from test_yad2_map import marker
from test_review_queue import FakeCodex

TEXT = 'להשכרה דירת 2 חדרים בלב העיר ברחוב שינקין 12, 7000 ש"ח לחודש, ללא תיווך, כניסה מיידית.'
GROUPS = ['https://www.facebook.com/groups/11', 'https://www.facebook.com/groups/22']


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root/'apartments.sqlite3'
        self.conn = connect(self.path)
        self.groups = self.root/'groups.txt'
        self.groups.write_text('\n'.join(GROUPS))
        self.args = SimpleNamespace(groups_file=self.groups, fresh=False, no_yad2=False,
            yad2_max_items=200, headless=True, no_open_report=True,
            scrolls=50, max_posts=100, known_post_streak=8, deep_scan=False,
            max_age_days=7, assume_newest_first=False, no_request_newest=False,
            pause_seconds=20, post_fallback_limit=10, post_fallback_failures=2,report_days=7)
        self.importer = Mock(side_effect=self.import_fixture)
        self.reviewer = Mock(return_value=[])
        self.cached_reporter = Mock()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def import_fixture(self, conn, *, limit):
        counts, urls, capped = import_map(conn, {'data': {'markers': [marker()]}}, limit=limit)
        return dict(counts,capped=capped),urls

    def capture_group(self, conn, group, number=None):
        number = number or ('111' if group == GROUPS[0] else '222')
        url = group+'/posts/'+number
        capture(conn,TEXT,url,source='facebook_group_scan',defer_match=True)
        return url

    def collector(self, conn, args, **kwargs):
        for group in kwargs['groups_override']:
            kwargs['on_group_start'](group)
            self.capture_group(conn,group)
            kwargs['on_group_end'](group,'done',scanner.ScanCounts(saved=1),None)
        if kwargs['refresh_favorites']:
            kwargs['on_group_start'](workflow.FAVORITES)
            kwargs['on_group_end'](workflow.FAVORITES,'done',None,None)
        return set()

    def invoke(self, **kwargs):
        return workflow.run(self.conn,self.args,importer=self.importer,
                            collector=kwargs.pop('collector',self.collector),
                            reviewer=kwargs.pop('reviewer',self.reviewer),cached_reporter=self.cached_reporter,**kwargs)

    def test_full_flow_shares_database_and_one_real_report(self):
        def review(conn, urls, **kwargs):
            done, errors = review_urls(conn,window_urls(conn),runner=FakeCodex(),codex_path='fake')
            self.assertEqual(done,3)
            with patch.object(cli,'data_dir',return_value=self.root):
                cli.rebuild_report(conn)
            return errors
        ident = self.invoke(reviewer=review)
        self.assertEqual(workflow.latest(self.conn)['status'],'completed')
        self.assertTrue(all(s['status']=='done' for s in workflow.steps(self.conn,ident)))
        self.assertEqual(self.conn.execute('SELECT count(*) FROM listings').fetchone()[0],3)
        page=(self.root/'report.html').read_text()
        self.assertIn('Yad2',page);self.assertIn('Facebook',page)
        self.assertEqual(len(latest_new_urls(self.conn)),3)
        # All map-only records must still be "worth checking", not alerts.
        self.assertEqual(self.conn.execute("SELECT is_match FROM listings WHERE source='yad2_feed'").fetchone()[0],0)

    def test_browser_close_reopens_only_partial_group_and_preserves_settings_and_new_posts(self):
        def interrupted(conn,args,**kwargs):
            kwargs['on_group_start'](GROUPS[0])
            self.capture_group(conn,GROUPS[0])
            kwargs['on_group_end'](GROUPS[0],'done',scanner.ScanCounts(saved=1),None)
            kwargs['on_group_start'](GROUPS[1])
            self.capture_group(conn,GROUPS[1],'partial')
            raise scanner.BrowserClosed('Chrome window closed')
        with self.assertRaises(scanner.BrowserClosed):self.invoke(collector=interrupted)
        ident=workflow.latest(self.conn)['id']
        self.assertEqual(workflow.latest(self.conn)['status'],'interrupted')
        self.reviewer.assert_not_called()
        self.cached_reporter.assert_called_once_with(self.conn)
        self.conn.close();self.conn=connect(self.path)  # actual process restart
        self.groups.unlink()  # recovery must use frozen settings, not reread this file
        self.args.max_posts=2
        def resumed(conn,args,**kwargs):
            self.assertEqual(kwargs['groups_override'],[GROUPS[1]])
            self.assertEqual(kwargs['resume_groups'],{GROUPS[1]})
            self.assertEqual(args.max_posts,100)
            return self.collector(conn,args,**kwargs)
        self.assertEqual(self.invoke(collector=resumed),ident)
        self.assertEqual(self.importer.call_count,1)
        self.assertEqual(self.reviewer.call_count,1)
        self.assertEqual(len(latest_new_urls(self.conn)),4)
        self.assertEqual(workflow.latest(self.conn)['status'],'completed')

    def test_hard_kill_running_checkpoint_is_resumable(self):
        settings={key:getattr(self.args,key) for key in workflow.SCAN_SETTINGS}
        settings.update(groups=GROUPS,yad2=False,yad2_limit=200)
        ident,_,_=workflow.begin(self.conn,settings)
        workflow.start_step(self.conn,ident,GROUPS[0])
        self.conn.close();self.conn=connect(self.path)
        self.assertEqual(self.invoke(),ident)
        self.importer.assert_not_called()
        self.assertEqual(workflow.steps(self.conn,ident)[0]['attempts'],2)

    def test_failed_yad2_does_not_block_facebook_and_retry_does_not_reopen_completed_groups(self):
        self.importer.side_effect=RuntimeError('Yad2 HTTP 429')
        with self.assertRaisesRegex(RuntimeError,'unfinished'):self.invoke()
        self.assertEqual(workflow.latest(self.conn)['status'],'needs_retry')
        self.assertEqual(self.reviewer.call_count,1)
        self.importer.side_effect=self.import_fixture
        collector=Mock(side_effect=AssertionError('Completed groups must not be reopened'))
        self.invoke(collector=collector)
        self.assertEqual(self.importer.call_count,2)
        collector.assert_not_called()
        self.assertEqual(self.reviewer.call_count,2)

    def test_skipped_membership_and_failed_group_have_different_recovery(self):
        def failed(conn,args,**kwargs):
            for group,status in zip(GROUPS,['skipped','failed']):
                kwargs['on_group_start'](group)
                kwargs['on_group_end'](group,status,None,'Membership pending' if status=='skipped' else 'Network timeout')
            kwargs['on_group_start'](workflow.FAVORITES)
            kwargs['on_group_end'](workflow.FAVORITES,'done',None,None)
        with self.assertRaises(RuntimeError):self.invoke(collector=failed)
        def retry(conn,args,**kwargs):
            self.assertEqual(kwargs['groups_override'],[GROUPS[1]])
            self.assertFalse(kwargs['refresh_favorites'])
            return self.collector(conn,args,**kwargs)
        self.invoke(collector=retry)
        self.assertEqual(workflow.steps(self.conn,workflow.latest(self.conn)['id'])[1]['status'],'skipped')

    def test_review_failure_retries_only_existing_queue_and_report(self):
        self.reviewer.return_value=['Invalid AI response']
        with self.assertRaises(RuntimeError):self.invoke()
        self.reviewer.return_value=[]
        collector=Mock()
        self.invoke(collector=collector)
        collector.assert_not_called()
        self.assertEqual(self.importer.call_count,1)
        self.assertEqual(self.reviewer.call_count,2)

    def test_favorites_interruption_resumes_favorites_without_group_rescans(self):
        def stop_at_favorites(conn,args,**kwargs):
            for group in kwargs['groups_override']:
                kwargs['on_group_start'](group)
                kwargs['on_group_end'](group,'done',scanner.ScanCounts(),None)
            kwargs['on_group_start'](workflow.FAVORITES)
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):self.invoke(collector=stop_at_favorites)
        def retry(conn,args,**kwargs):
            self.assertEqual(kwargs['groups_override'],[])
            self.assertTrue(kwargs['refresh_favorites'])
            return self.collector(conn,args,**kwargs)
        self.invoke(collector=retry)

    def test_fresh_abandons_old_plan_without_removing_captures(self):
        def interrupted(conn,args,**kwargs):
            kwargs['on_group_start'](GROUPS[0])
            self.capture_group(conn,GROUPS[0])
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):self.invoke(collector=interrupted)
        old=workflow.latest(self.conn)['id']
        self.args.fresh=True;self.args.no_yad2=True
        new=self.invoke()
        self.assertNotEqual(old,new)
        self.assertEqual(self.conn.execute('SELECT status FROM collection_runs WHERE id=?',(old,)).fetchone()[0],'abandoned')
        self.assertEqual(self.conn.execute("SELECT count(*) FROM listings WHERE source='facebook_group_scan'").fetchone()[0],2)
        self.assertEqual(self.importer.call_count,1)

    def test_completed_run_starts_new_cycle_and_reuses_existing_captures(self):
        first=self.invoke();second=self.invoke()
        self.assertNotEqual(first,second)
        self.assertEqual(self.importer.call_count,2)
        self.assertEqual(len(latest_new_urls(self.conn)),0)

    def test_security_gate_does_not_retry_or_review_in_same_invocation(self):
        def restricted(conn,args,**kwargs):
            kwargs['on_group_start'](GROUPS[0])
            raise scanner.AccessRestricted('Facebook security check')
        with self.assertRaises(scanner.AccessRestricted):self.invoke(collector=restricted)
        self.reviewer.assert_not_called()
        states=workflow.steps(self.conn,workflow.latest(self.conn)['id'])
        self.assertEqual(states[1]['status'],'running')
        self.assertEqual(states[2]['attempts'],0)

    def test_status_prints_source_error_without_network(self):
        self.importer.side_effect=RuntimeError('Yad2 HTTP 429')
        with self.assertRaises(RuntimeError):self.invoke()
        with patch('builtins.print') as output:workflow.print_status(self.conn)
        text=' '.join(str(call) for call in output.call_args_list)
        self.assertIn('needs_retry',text);self.assertIn('Yad2 HTTP 429',text)


class CollectorCheckpointTests(unittest.TestCase):
    def test_favorites_only_resume_uses_one_browser_and_no_intermediate_report(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db');driver=Mock()
            webdriver=SimpleNamespace(ChromeOptions=lambda:Mock(),Chrome=lambda **kw:driver)
            args=SimpleNamespace(groups_file=Path(tmp)/'missing.txt',headless=True,pause_seconds=2,
                                 no_open_report=True,interval_minutes=0)
            ends=Mock()
            with patch.dict('sys.modules',{'selenium':SimpleNamespace(webdriver=webdriver)}), \
                 patch.object(cli.sys,'platform','darwin'),patch.object(cli,'data_dir',return_value=Path(tmp)), \
                 patch.object(cli,'scan_with_login') as scan,patch.object(cli.favorites,'refresh',return_value={'favorite-url'}) as refresh, \
                 patch.object(cli,'review_and_report') as review:
                urls=cli.scan_session(conn,args,groups_override=[],collect_only=True,
                    on_group_end=ends,favorites_key=workflow.FAVORITES)
            self.assertEqual(urls,{'favorite-url'})
            ends.assert_called_once_with(workflow.FAVORITES,'done',None,None)
            refresh.assert_called_once();scan.assert_not_called();review.assert_not_called()
            driver.quit.assert_called_once();conn.close()

    def test_real_collector_checkpoints_groups_and_propagates_browser_close_without_review(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db');driver=Mock()
            webdriver=SimpleNamespace(ChromeOptions=lambda:Mock(),Chrome=lambda **kw:driver)
            args=SimpleNamespace(groups_file=Path(tmp)/'groups.txt',headless=True,scrolls=1,pause_seconds=2,
                max_posts=100,max_age_days=7,assume_newest_first=False,no_request_newest=False,
                known_post_streak=8,no_open_report=True,interval_minutes=0)
            starts=Mock();ends=Mock()
            with patch.dict('sys.modules',{'selenium':SimpleNamespace(webdriver=webdriver)}), \
                 patch.object(cli.sys,'platform','darwin'),patch.object(cli,'data_dir',return_value=Path(tmp)), \
                 patch.object(cli,'scan_with_login',side_effect=[scanner.ScanCounts(),scanner.BrowserClosed('closed')]) as scan, \
                 patch.object(cli,'review_and_report') as review:
                with self.assertRaises(scanner.BrowserClosed):
                    cli.scan_session(conn,args,groups_override=GROUPS,collect_only=True,
                        on_group_start=starts,on_group_end=ends,resume_groups={GROUPS[1]})
            self.assertEqual(starts.call_count,2)
            self.assertEqual(ends.call_count,1)
            self.assertEqual(scan.call_args.kwargs['known_post_streak'],0)
            review.assert_not_called();driver.quit.assert_called_once()
            conn.close()
