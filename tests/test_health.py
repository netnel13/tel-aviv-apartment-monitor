from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from apartment_monitor.store import connect,capture
from apartment_monitor.review import ensure_review_table
from apartment_monitor.health import collect,render
from apartment_monitor.report import render_report


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.conn=connect(Path(self.tmp.name)/'db.sqlite3');ensure_review_table(self.conn)
        self.a='https://www.facebook.com/groups/a';self.b='https://www.facebook.com/groups/b'
        self.now=datetime(2026,10,23,12,tzinfo=timezone.utc)
    def tearDown(self):self.conn.close();self.tmp.cleanup()
    def listing(self,group,num,prop,when,verdict='match'):
        url=f'{group}/posts/{num}'
        result=capture(self.conn,f'להשכרה בלב העיר דירת 2 חדרים ₪7000 מודעה {num}',url,source='facebook_group_scan',defer_match=True)
        row=self.conn.execute('SELECT * FROM listings WHERE id=?',(result.item_id,)).fetchone()
        with self.conn:
            self.conn.execute('INSERT OR IGNORE INTO properties(id,created_at) VALUES(?,?)',(prop,when))
            self.conn.execute('UPDATE listings SET created_at=?,last_seen_at=? WHERE id=?',(when,when,row['id']))
            self.conn.execute('UPDATE property_posts SET property_id=?,content_updated_at=? WHERE listing_id=?',(prop,when,row['id']))
            self.conn.execute('''INSERT INTO ai_reviews(listing_id,text_hash,criteria_hash,verdict,reason,neighborhood,broker,deal_quality,reviewed_at)
                VALUES(?,?,?,?,?,?,?,?,?)''',(row['id'],row['text_hash'],'rubric',verdict,'Reason','Lev HaIr','no','strong',when))
        return row['id']
    def scan(self,group,start,end,ids,measured=True,error=None):
        with self.conn:
            cur=self.conn.execute('INSERT INTO scan_runs(group_url,started_at,finished_at,saved,metrics_version,error) VALUES(?,?,?,?,?,?)',
                (group,start,end,len(ids),int(measured),error))
            if measured:
                self.conn.executemany('INSERT INTO scan_post_observations VALUES(?,?,1)',[(cur.lastrowid,i) for i in ids])
    def sample(self):
        one=self.listing(self.a,1,101,'2026-10-23T10:00:30+00:00')
        two=self.listing(self.a,2,102,'2026-10-23T10:01:00+00:00')
        copy=self.listing(self.b,3,101,'2026-10-23T10:02:30+00:00')
        self.scan(self.a,'2026-10-23T10:00:00+00:00','2026-10-23T10:02:00+00:00',[one,two])
        self.scan(self.b,'2026-10-23T10:02:00+00:00','2026-10-23T10:03:00+00:00',[copy])
        return collect(self.conn,now=self.now,rubric_hash='rubric')
    def test_deduplicated_yield_and_first_discovery_credit(self):
        data=self.sample();a,b=data['groups']
        self.assertEqual((a['unique_useful'],a['new_contribution'],a['shared']),(2,2,1))
        self.assertEqual((b['unique_useful'],b['new_contribution'],b['shared']),(1,0,1))
        self.assertEqual((a['useful_per_minute'],b['useful_per_minute']),(1,1))
        self.assertEqual((a['contribution_per_minute'],b['contribution_per_minute']),(1,0))
        self.assertEqual(data['measured_runs'],2)
        self.assertEqual((a['saved'],a['average_seconds']),(2,120))
        self.assertIn('<th>פרסומים שנשמרו</th>',render(data))
        self.assertIn('<th>דירות שימושיות לדקת סריקה</th>',render(data))
    def test_latest_rejection_supersedes_older_matching_repost(self):
        self.sample()
        self.conn.execute("UPDATE ai_reviews SET verdict='reject' WHERE listing_id=(SELECT MAX(id) FROM listings)");self.conn.commit()
        data=collect(self.conn,now=self.now,rubric_hash='rubric')
        self.assertEqual([g['unique_useful'] for g in data['groups']],[1,0])
    def test_legacy_rates_are_estimates_and_errors_cost_time(self):
        ident=self.listing(self.a,1,101,'2026-10-23T10:00:30+00:00')
        self.scan(self.a,'2026-10-23T10:00:00+00:00','2026-10-23T10:01:00+00:00',[ident],False)
        self.scan(self.a,'2026-10-23T10:02:00+00:00','2026-10-23T10:03:00+00:00',[],False,'Chrome window closed')
        data=collect(self.conn,now=self.now,rubric_hash='rubric');g=data['groups'][0]
        self.assertEqual((g['evidence'],g['useful_per_minute'],data['scan_errors']),('estimated',.5,1))
        self.assertEqual(data['errors'][0]['category'],'browser_closed')
    def test_unknown_time_not_zero_and_html_is_escaped(self):
        self.scan(self.a,'2026-10-23T10:00:00+00:00','2026-10-23T10:00:00+00:00',[])
        data=collect(self.conn,now=self.now,rubric_hash='rubric')
        self.assertIsNone(data['groups'][0]['useful_per_minute'])
        data['groups'][0]['url']='https://www.facebook.com/groups/<script>bad</script>'
        content=render(data)
        self.assertNotIn('<script>bad',content);self.assertIn('&lt;script&gt;',content)
        path=render_report([],scanned_count=0,errors=[],path=Path(self.tmp.name)/'report.html',health_html=content)
        self.assertNotIn('data-tab="health"',path.read_text())
        self.assertIn('health.html',path.read_text())
        self.assertIn('תרומה חדשה',path.with_name('health.html').read_text())
        self.assertNotIn('New posts/min',content)
    def test_old_discoveries_do_not_get_new_credit_and_stale_rubric_not_useful(self):
        ident=self.listing(self.a,1,101,'2026-10-01T10:00:00+00:00')
        self.scan(self.a,'2026-10-23T10:00:00+00:00','2026-10-23T10:01:00+00:00',[ident])
        data=collect(self.conn,now=self.now,rubric_hash='rubric')
        self.assertEqual((data['groups'][0]['unique_useful'],data['groups'][0]['new_contribution']),(1,0))
        self.assertEqual(collect(self.conn,now=self.now,rubric_hash='changed')['groups'][0]['unique_useful'],0)

    def test_group_name_is_cached_normalized_and_escaped(self):
        from apartment_monitor.group_metadata import remember
        remember(self.conn,self.a+'/', '(2) דירות <test> | Facebook')
        data=self.sample()
        self.assertEqual(data['groups'][0]['name'], 'דירות <test>')
        self.assertIn('דירות &lt;test&gt;',render(data))
        remember(self.conn,self.a,'Facebook')
        self.assertEqual(collect(self.conn,now=self.now,rubric_hash='rubric')['groups'][0]['name'],'דירות <test>')
