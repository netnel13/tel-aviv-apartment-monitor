from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from apartment_monitor.store import connect
from apartment_monitor.coverage import outcome,latest_groups,render
from apartment_monitor import workflow
from apartment_monitor.report import _new_badge


class CoverageTests(unittest.TestCase):
    def test_stop_reason_classification_does_not_equate_caps_or_stalls_with_coverage(self):
        for text,code in [('8 previously saved posts in a row','known_posts'),('7-day cutoff after 3 older posts','age_cutoff'),
                          ('100 post limit','capped'),('50 scroll limit','capped'),('no new posts after 3 scrolls','stalled'),
                          ('feed did not move after 3 scrolls','stalled'),('','unknown')]:
            self.assertEqual(outcome(text),code)
        self.assertEqual(outcome('', 'Group membership pending: no readable feed'),'skipped')
        self.assertEqual(outcome('', 'Chrome window closed'),'failed')
    def test_latest_attempt_replaces_old_success_and_unreached_plan_is_visible(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db')
            a,b='https://www.facebook.com/groups/11','https://www.facebook.com/groups/22'
            for url,reason in [(a,'8 previously saved posts in a row'),(b,'8 previously saved posts in a row'),(a,'50 scroll limit')]:
                with conn:conn.execute('INSERT INTO scan_runs(group_url,started_at,finished_at,stopped_by) VALUES (?,?,?,?)',
                                       (url,'2026-10-26T10:00:00+00:00','2026-10-26T10:02:00+00:00',reason))
            self.assertEqual({r['group_url']:r['coverage'] for r in latest_groups(conn)}, {a:'capped',b:'known_posts'})
            _,_,_=workflow.begin(conn,dict(groups=[a,b],yad2=False,yad2_limit=200))
            rows=latest_groups(conn)
            self.assertTrue(all(r['coverage']=='pending' for r in rows))
            text=render(rows)
            self.assertIn('טרם נסרקה',text);self.assertIn('לא הבטחה לכיסוי מלא',text)
            conn.close()
    def test_portable_health_keeps_sections_after_nested_coverage(self):
        from apartment_monitor.report_images import portable_document
        coverage=render([dict(group_url='https://www.facebook.com/groups/11',name='דירות',
                              coverage='capped',finished_at='2026-10-26T10:00:00Z',stopped_by='50 scroll limit')])
        health='<section id="health">'+coverage+'<h3>שגיאות אחרונות שתועדו</h3><p>כל השגיאות כאן</p></section>'
        text=portable_document('<main><a href="health.html">מצב</a><footer></footer></main>',health_document=health)
        self.assertIn('כיסוי הסריקה האחרונה',text)
        self.assertIn('כל השגיאות כאן',text)
        self.assertIn('href="#health"',text)

    def test_new_repost_does_not_get_new_apartment_badge(self):
        group=[dict(id=2,new_this_run=True,created_at='2026-10-26T10:00:00Z',found_at='2026-10-20T10:00:00Z')]
        self.assertIn('פרסום חוזר בסריקה',_new_badge(group,language='he'))
        group[0]['found_at']=group[0]['created_at']
        self.assertIn('מקור חדש בסריקה',_new_badge(group,language='he'))
