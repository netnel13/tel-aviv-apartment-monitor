import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apartment_monitor import scanner
from apartment_monitor.store import connect, record_scan_run, scan_stats, _CREATE_SCAN_RUNS

GROUP = 'https://www.facebook.com/groups/11'


def post(number=1, **kwargs):
    return dict(text='Apartment for rent in Lev HaIr 2 rooms 7000 NIS',
                url=f'{GROUP}/posts/{number}', extraction_method='message', **kwargs)


class Clock:
    now = 0.0

    def pause(self, driver, seconds):
        self.now += seconds


class Driver:
    def __init__(self, feed=None, detail=None):
        self.feed = feed or []
        self.detail = detail or []
        self.active = 'feed'
        self.routes = {'feed': GROUP}
        self.visits = []
        self.switch_to = SimpleNamespace(new_window=self.new_window, window=self.window)

    @property
    def window_handles(self):
        return list(self.routes)

    @property
    def current_window_handle(self):
        return self.active

    @property
    def current_url(self):
        return self.routes[self.active]

    def new_window(self, kind):
        self.active = 'detail'
        self.routes['detail'] = 'about:blank'

    def window(self, name):
        assert name in self.routes
        self.active = name

    def close(self):
        self.routes.pop(self.active)

    def get(self, url):
        self.visits.append((self.active, url))
        self.routes[self.active] = url

    def execute_script(self, script, *args):
        if script == scanner.POSTS_SCRIPT:
            value = self.detail if self.active == 'detail' else self.feed
            return value() if callable(value) else value
        if script == scanner.SCROLL_SCRIPT:
            return {'target': 'page', 'moved': True}
        return 0


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / 'scan.sqlite3'
        self.conn = connect(self.path)
        self.clock = Clock()
        self.monotonic = patch.object(scanner.time, 'monotonic', lambda: self.clock.now)
        self.pause = patch.object(scanner, '_pause', self.clock.pause)
        self.monotonic.start()
        self.pause.start()

    def tearDown(self):
        self.pause.stop()
        self.monotonic.stop()
        self.conn.close()
        self.temp.cleanup()

    def test_ready_feed_returns_after_two_seconds_instead_of_twenty(self):
        posts, elapsed, timeout = scanner._wait_for_posts(Driver([post()]), 20)
        self.assertEqual((elapsed, timeout), (2, False))
        self.assertEqual(len(posts), 1)

    def test_waits_for_new_links_even_when_virtualized_count_stays_same(self):
        driver = Driver(lambda: [post(1 if self.clock.now < 4 else 2)])
        posts, elapsed, timeout = scanner._wait_for_posts(driver, 20, previous_urls={post()['url']})
        self.assertEqual((elapsed, timeout), (5, False))
        self.assertEqual(posts[0]['url'], post(2)['url'])

    def test_waits_for_text_to_settle_and_expansion_to_finish(self):
        driver = Driver(lambda: [dict(post(), text='Apartment text ' +
                                     str(min(int(self.clock.now * 2), 6)))])
        posts, elapsed, timeout = scanner._wait_for_posts(driver, 20)
        self.assertEqual((elapsed, timeout), (4, False))
        self.assertTrue(posts[0]['text'].endswith('6'))

    def test_unchanged_feed_uses_bounded_timeout_and_keeps_snapshot(self):
        posts, elapsed, timeout = scanner._wait_for_posts(Driver([post()]), 7,
                                                         previous_urls={post()['url']})
        self.assertEqual((elapsed, timeout), (7, True))
        self.assertEqual(len(posts), 1)

    def test_login_and_closed_browser_interrupt_wait(self):
        driver = Driver()
        driver.routes['feed'] = 'https://www.facebook.com/login/'
        with self.assertRaises(scanner.LoginRequired):
            scanner._wait_for_posts(driver, 20)
        driver.routes.clear()
        with self.assertRaises(scanner.BrowserClosed):
            scanner._wait_for_posts(driver, 20)

    def test_quality_flags_incomplete_and_uncertain_content(self):
        for text in ('Apartment … See more', 'Apartment... הצג עוד', 'Apartment … ראה עוד'):
            self.assertEqual(scanner._post_quality_issue(dict(post(), text=text)), 'truncated')
        self.assertEqual(scanner._post_quality_issue(post(truncated=True)), 'truncated')
        self.assertEqual(scanner._post_quality_issue(dict(post(), extraction_method='text_block')), 'uncertain')
        self.assertEqual(scanner._post_quality_issue(dict(post(), text='...')), 'uncertain')
        self.assertIsNone(scanner._post_quality_issue(post()))

    def test_permalink_reads_target_and_preserves_feed_tab(self):
        driver = Driver([post()], [post(99), post()])
        result = scanner._read_permalink(driver, post()['url'], 20)
        self.assertEqual(result['url'], post()['url'])
        self.assertEqual(driver.current_window_handle, 'feed')
        self.assertEqual(driver.window_handles, ['feed'])
        self.assertEqual(driver.visits, [('detail', post()['url'])])
        self.assertEqual(driver.current_url, GROUP)

    def test_permalink_never_uses_another_post_or_wrong_route(self):
        driver = Driver([post()], [post(99)])
        self.assertIsNone(scanner._read_permalink(driver, post()['url'], 3))
        self.assertEqual(driver.window_handles, ['feed'])
        def redirect(url):
            driver.routes[driver.active] = post(99)['url']
        driver.detail = [post()]
        driver.get = redirect
        self.assertIsNone(scanner._read_permalink(driver, post()['url'], 3))
        self.assertEqual(driver.current_window_handle, 'feed')

    def test_permalink_restores_feed_on_navigation_error_or_login(self):
        driver = Driver([post()])
        def fail(url):
            raise RuntimeError('navigation failed')
        driver.get = fail
        with self.assertRaisesRegex(RuntimeError, 'navigation failed'):
            scanner._read_permalink(driver, post()['url'], 3)
        self.assertEqual(driver.window_handles, ['feed'])
        def login(url):
            driver.routes[driver.active] = 'https://www.facebook.com/login/'
        driver.get = login
        with self.assertRaises(scanner.LoginRequired):
            scanner._read_permalink(driver, post()['url'], 3)
        self.assertEqual(driver.current_window_handle, 'feed')

    def test_closing_feed_during_permalink_read_stops_scan(self):
        driver = Driver([post()], [post()])
        def close_feed(url):
            driver.routes.pop('feed')
            driver.routes[driver.active] = url
        driver.get = close_feed
        with self.assertRaises(scanner.BrowserClosed):
            scanner._read_permalink(driver, post()['url'], 0)

    def test_recovered_post_and_combined_photos_are_saved_for_review(self):
        preview = dict(post(), text='Apartment … See more', truncated=True,
                       image_urls=['https://scontent.fbcdn.net/feed.jpg'])
        full = post(image_urls=['https://scontent.fbcdn.net/detail.jpg'])
        driver = Driver([preview], [full])
        counts = scanner.scan_group(driver, self.conn, GROUP, scrolls=0, pause_seconds=3)
        self.assertEqual((counts.saved, counts.fallback_attempts, counts.fallback_recovered,
                          counts.fallback_failed, counts.truncated), (1, 1, 1, 0, 0))
        row = self.conn.execute('SELECT * FROM listings').fetchone()
        self.assertEqual(row['raw_text'], full['text'])
        self.assertEqual(row['post_url'], full['url'])
        self.assertEqual(len(json.loads(row['image_urls_json'])), 2)
        self.assertEqual(self.conn.execute('SELECT status FROM review_jobs').fetchone()[0], 'pending')

    def test_unreliable_blocks_are_skipped_when_fallback_fails(self):
        driver = Driver([dict(post(), extraction_method='text_block')], [post(99)])
        counts = scanner.scan_group(driver, self.conn, GROUP, scrolls=1, pause_seconds=2)
        self.assertEqual((counts.saved, counts.uncertain, counts.fallback_attempts,
                          counts.fallback_failed), (0, 1, 1, 1))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0], 0)

    def test_recovered_date_respects_cutoff_and_updates_unknown_count(self):
        preview = dict(post(), truncated=True)
        full = post(published_at=(datetime.now(timezone.utc) - timedelta(days=9)).isoformat())
        counts = scanner.scan_group(Driver([preview], [full]), self.conn, GROUP,
                                     scrolls=0, pause_seconds=0)
        self.assertEqual((counts.fallback_recovered, counts.older, counts.unknown_dates,
                          counts.saved), (1, 1, 0, 0))

    def test_headless_unreadable_error_retains_extraction_counts(self):
        from apartment_monitor.cli import scan_with_login
        driver = Driver([dict(post(), extraction_method='text_block')])
        with self.assertRaises(RuntimeError) as raised:
            scan_with_login(driver, self.conn, GROUP, scrolls=0, pause_seconds=0,
                            interactive=False, post_fallback_limit=0)
        self.assertEqual(raised.exception.scan_counts.uncertain, 1)

    def test_fallback_limit_and_disable_are_respected(self):
        feed = [dict(post(n), truncated=True) for n in range(1, 4)]
        counts = scanner.scan_group(Driver(feed), self.conn, GROUP, scrolls=1,
                                     pause_seconds=0, post_fallback_limit=1)
        self.assertEqual((counts.fallback_attempts, counts.fallback_failed, counts.truncated), (1, 1, 3))
        counts = scanner.scan_group(Driver(feed), self.conn, GROUP, scrolls=0,
                                     pause_seconds=0, post_fallback_limit=0)
        self.assertEqual((counts.fallback_attempts, counts.truncated), (0, 3))

    def test_complete_feed_posts_do_not_open_extra_tabs(self):
        driver = Driver([post()])
        counts = scanner.scan_group(driver, self.conn, GROUP, scrolls=0, pause_seconds=0)
        self.assertEqual((counts.saved, counts.fallback_attempts), (1, 0))
        self.assertEqual(counts.new_urls, counts.eligible_urls)
        self.assertTrue(all(tab == 'feed' for tab, _ in driver.visits))

    def test_late_message_attribute_allows_previously_uncertain_text(self):
        class LoadingDriver(Driver):
            page = 0

            def execute_script(self, script, *args):
                if script == scanner.SCROLL_SCRIPT:
                    self.page += 1
                if script == scanner.POSTS_SCRIPT:
                    return [dict(post(), extraction_method='message' if self.page else 'text_block')]
                return super().execute_script(script, *args)
        counts = scanner.scan_group(LoadingDriver(), self.conn, GROUP, scrolls=1,
                                     pause_seconds=0, post_fallback_limit=0)
        self.assertEqual((counts.saved, counts.uncertain), (1, 0))

    def test_scrolling_through_tall_loaded_cards_does_not_stop_before_new_posts(self):
        class TallDriver(Driver):
            page = 0

            def execute_script(self, script, *args):
                if script == scanner.POSTS_SCRIPT:
                    return [post()] + ([post(2)] if self.page >= 4 else [])
                if script == scanner.SCROLL_SCRIPT:
                    self.page += 1
                    return {'target': 'page', 'moved': True, 'loading_edge': False}
                return super().execute_script(script, *args)
        driver = TallDriver()
        counts = scanner.scan_group(driver, self.conn, GROUP, scrolls=4, pause_seconds=0)
        self.assertEqual((counts.saved, counts.scrolls_moved), (2, 4))
        self.assertEqual(counts.stopped_by, '4 scroll limit')

    def test_new_counts_persist_and_old_scan_history_migrates(self):
        with self.conn:
            self.conn.execute('DROP TABLE scan_runs')
            self.conn.execute(_CREATE_SCAN_RUNS)
            self.conn.execute("INSERT INTO scan_runs(group_url,started_at,finished_at,saved) VALUES (?,?,?,?)",
                              (GROUP, '2026-10-17', '2026-10-17', 4))
        self.conn.close()
        self.conn = connect(self.path)
        old = self.conn.execute('SELECT * FROM scan_runs').fetchone()
        self.assertEqual((old['saved'], old['fallback_attempts']), (4, 0))
        counts = scanner.ScanCounts(fallback_attempts=2, fallback_recovered=1,
                                     fallback_failed=1, uncertain=1, wait_seconds=4.5, wait_timeouts=1)
        record_scan_run(self.conn, GROUP, '2026-10-17', counts)
        saved = self.conn.execute('SELECT * FROM scan_runs ORDER BY id DESC').fetchone()
        self.assertEqual((saved['fallback_failed'], saved['wait_timeouts']), (1, 1))
        stats = scan_stats(self.conn, '2026-10-16')[0]
        self.assertEqual((stats['saved'], stats['fallback_attempts'], stats['fallback_recovered'],
                          stats['uncertain'], stats['wait_seconds']), (4, 2, 1, 1, 4.5))

    @unittest.skipUnless(shutil.which('node'), 'Node is optional; used only to parse embedded JavaScript')
    def test_embedded_javascript_compiles(self):
        scripts = [scanner.POSTS_SCRIPT, scanner.EXPAND_SCRIPT, scanner.SCROLL_SCRIPT,
                   scanner.DISMISS_CONTENT_INFO_SCRIPT]
        result = subprocess.run(['node', '-e',
                                 "const fs=require('fs'); for(const s of JSON.parse(fs.readFileSync(0,'utf8'))) new Function(s);"],
                                input=json.dumps(scripts), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_recovery_breaker_records_all_incomplete_posts_without_extra_requests(self):
        feed=[dict(post(n),truncated=True) for n in range(1,7)]
        counts=scanner.scan_group(Driver(feed),self.conn,GROUP,scrolls=0,pause_seconds=0)
        self.assertEqual((counts.fallback_attempts,counts.fallback_failed,counts.fallback_budget_skips),(2,2,4))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM scan_extraction_issues').fetchone()[0],6)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0],0)
        # Failed cards cool down, allowing previously unattempted cards a turn.
        again=scanner.scan_group(Driver(feed),self.conn,GROUP,scrolls=0,pause_seconds=0)
        self.assertEqual((again.fallback_cooldown_skips,again.fallback_attempts,again.fallback_budget_skips),(2,2,2))

    def test_changed_text_and_expired_cooldown_can_retry_and_resolve(self):
        partial=dict(post(),truncated=True)
        scanner.scan_group(Driver([partial]),self.conn,GROUP,scrolls=0,pause_seconds=0)
        changed=dict(partial,text=partial['text']+' updated')
        recovered=post()
        counts=scanner.scan_group(Driver([changed],[recovered]),self.conn,GROUP,scrolls=0,pause_seconds=0)
        self.assertEqual(counts.fallback_recovered,1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM scan_extraction_issues').fetchone()[0],0)
        scanner.scan_group(Driver([dict(post(2),truncated=True)]),self.conn,GROUP,scrolls=0,pause_seconds=0)
        with self.conn:self.conn.execute("UPDATE scan_extraction_issues SET retry_after='2000-01-01'")
        retried=scanner.scan_group(Driver([dict(post(2),truncated=True)]),self.conn,GROUP,scrolls=0,pause_seconds=0)
        self.assertEqual((retried.fallback_attempts,retried.fallback_cooldown_skips),(1,0))

    def test_recovery_success_resets_consecutive_failure_breaker(self):
        feed=[dict(post(n),truncated=True) for n in range(1,5)]
        with patch.object(scanner,'_read_permalink',side_effect=[None,post(2),None,None]) as detail:
            counts=scanner.scan_group(Driver(feed),self.conn,GROUP,scrolls=0,pause_seconds=0)
        self.assertEqual((detail.call_count,counts.fallback_recovered,counts.fallback_failed),(4,1,3))

    def test_stable_id_recognizes_alias_permalink_and_story_urls_without_duplicate_rows(self):
        from apartment_monitor.store import capture
        from apartment_monitor.scan_state import post_id
        old='https://www.facebook.com/groups/saved-alias/posts/123'
        capture(self.conn,post()['text'],old,source='facebook_group_scan')
        forms=[f'{GROUP}/permalink/123?tracking=abc',
               'https://m.facebook.com/story.php?story_fbid=123&id=11',
               f'{GROUP}/posts/123']
        for link in forms:
            self.assertEqual(post_id(link),'123')
            counts=scanner.scan_group(Driver([dict(post(),url=link)]),self.conn,GROUP,scrolls=0,pause_seconds=0)
            self.assertEqual((counts.known_posts,counts.saved),(1,0))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0],1)

    def test_known_boundary_stops_early_across_aliases_but_scans_overlap_for_new_posts(self):
        from apartment_monitor.store import capture
        for n in range(1,17):
            capture(self.conn,post(n)['text'],f'https://www.facebook.com/groups/alias/posts/{n}',source='facebook_group_scan')
        first=[dict(post(n),url=f'{GROUP}/permalink/{n}') for n in range(1,9)]
        pages=[(first,0,False),(first+[post(100)],0,False),
               ([post(n) for n in range(9,17)],0,False)]
        with patch.object(scanner,'_wait_for_posts',side_effect=pages):
            counts=scanner.scan_group(Driver(),self.conn,GROUP,scrolls=8,pause_seconds=0)
        self.assertEqual((counts.saved,counts.known_posts,counts.scrolls_moved),(1,16,2))
        self.assertEqual(counts.stopped_by,'8 previously saved posts in a row')

    def test_deep_scan_can_disable_known_boundary(self):
        from apartment_monitor.store import capture
        feed=[post(n) for n in range(1,9)]
        for p in feed:capture(self.conn,p['text'],p['url'],source='facebook_group_scan')
        counts=scanner.scan_group(Driver(feed),self.conn,GROUP,scrolls=2,pause_seconds=0,known_post_streak=0)
        self.assertEqual((counts.scrolls_moved,counts.stopped_by),(2,'2 scroll limit'))

    def test_security_checkpoint_stops_without_retrying_or_opening_posts(self):
        driver=Driver([post()]);driver.routes['feed']='https://www.facebook.com/checkpoint/123'
        with self.assertRaises(scanner.AccessRestricted):scanner._wait_for_posts(driver,20)
        self.assertEqual(driver.visits,[])

    def test_image_only_dialog_exits_promptly_and_always_closes_temporary_tab(self):
        photo=dict(post(),text='',extraction_method='image_only',image_urls=['https://scontent.fbcdn.net/apartment.jpg'])
        driver=Driver([post()],[photo])
        with self.assertRaises(scanner.ImageOnlyPost) as raised:
            scanner._read_permalink(driver,post()['url'],20)
        self.assertEqual(raised.exception.post['image_urls'],photo['image_urls'])
        self.assertEqual(self.clock.now,5)
        self.assertEqual((driver.current_window_handle,driver.window_handles),('feed',['feed']))

    def test_image_only_is_ignored_without_retries_or_pending_work(self):
        preview=dict(post(),text='Interface label not a body',extraction_method='text_block')
        photo=dict(post(),text='',extraction_method='image_only',image_urls=['https://scontent.fbcdn.net/apartment.jpg'])
        counts=scanner.scan_group(Driver([preview],[photo]),self.conn,GROUP,scrolls=0,pause_seconds=20)
        self.assertEqual((counts.saved,counts.uncertain,counts.fallback_failed,counts.ignored_image_only),(0,0,0,1))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM scan_extraction_issues').fetchone()[0],0)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM scan_ignored_posts').fetchone()[0],1)
        again=scanner.scan_group(Driver([preview],[photo]),self.conn,GROUP,scrolls=0,pause_seconds=20)
        self.assertEqual((again.fallback_attempts,again.ignored_image_only),(0,1))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM listings').fetchone()[0],0)
        # Readable text added later is processed normally, clearing the skip marker.
        changed=scanner.scan_group(Driver([post()]),self.conn,GROUP,scrolls=0,pause_seconds=20)
        self.assertEqual((changed.saved,changed.ignored_image_only),(1,0))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM scan_ignored_posts').fetchone()[0],0)

    def test_image_only_feed_card_never_opens_recovery_tab(self):
        photo=dict(post(),text='',extraction_method='image_only',image_urls=['https://scontent.fbcdn.net/apartment.jpg'])
        driver=Driver([photo])
        counts=scanner.scan_group(driver,self.conn,GROUP,scrolls=0,pause_seconds=20)
        self.assertEqual((counts.ignored_image_only,counts.fallback_attempts,counts.saved),(1,0,0))
        self.assertFalse(any(tab=='detail' for tab,url in driver.visits))

    def test_existing_image_only_candidates_migrate_out_of_pending_work(self):
        from apartment_monitor import scan_state
        scan_state.ensure(self.conn)
        scan_state.record_issue(self.conn,GROUP,post()['url'],post(),'image_only',failed=True)
        scan_state.ensure(self.conn)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM scan_extraction_issues').fetchone()[0],0)
        self.assertTrue(scan_state.ignored(self.conn,post()['url'],post()))

    def test_permalink_accepts_same_post_id_on_equivalent_route(self):
        url=f'{GROUP}/permalink/1'
        driver=Driver([post()],[dict(post(),url=url)])
        def redirect(requested):driver.routes[driver.active]=url
        driver.get=redirect
        result=scanner._read_permalink(driver,post()['url'],20)
        self.assertEqual(result['url'],url)
        self.assertEqual((driver.current_window_handle,driver.window_handles),('feed',['feed']))


    def test_late_caption_is_read_instead_of_premature_image_only_failure(self):
        photo=dict(post(),text='',extraction_method='image_only',image_urls=['https://scontent.fbcdn.net/apartment.jpg'])
        driver=Driver([post()],lambda: [photo] if self.clock.now<3 else [post()])
        result=scanner._read_permalink(driver,post()['url'],20)
        self.assertEqual(result['text'],post()['text'])
        self.assertEqual(self.clock.now,4)
        self.assertEqual(driver.window_handles,['feed'])
