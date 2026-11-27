import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from apartment_monitor.post_types import annotate,classify_rejections
from apartment_monitor.report import render_report
from apartment_monitor.store import connect
from test_report_tags import listing


class Classifier:
    def __init__(self,decisions=None):self.calls=[];self.decisions=decisions or {}
    def __call__(self,command,**kwargs):
        posts=json.loads(kwargs['input'].split('\n\n',1)[1]);self.calls.append(posts)
        items=[dict(id=p['id'],post_type=self.decisions.get(p['text'],'unknown')) for p in posts]
        Path(command[command.index('--output-last-message')+1]).write_text(json.dumps({'reviews':items}))
        return SimpleNamespace(returncode=0,stdout='',stderr='')


class PostTypeTests(unittest.TestCase):
    def test_deduplicated_semantic_classification_cache_and_fail_open(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db')
            try:
                rows=[dict(listing(1,[],verdict='reject'),reason='Wanted apartment ad'),
                      dict(listing(2,[],verdict='reject'),reason='Wanted apartment ad'),
                      dict(listing(3,[],verdict='reject'),reason='Too expensive apartment'),
                      dict(listing(4,[],verdict='reject'),reason='Unclear subject')]
                runner=Classifier({'Wanted apartment ad':'non_listing','Too expensive apartment':'housing_offer'})
                done,errors=classify_rejections(conn,rows,codex_path='fake',runner=runner)
                self.assertEqual(done,3);self.assertFalse(errors)
                self.assertEqual(len(runner.calls[0]),3)
                self.assertEqual([r['post_type'] for r in annotate(conn,rows)],['non_listing','non_listing','housing_offer','unknown'])
                classify_rejections(conn,rows,codex_path='fake',runner=runner)
                self.assertEqual(len(runner.calls),1)
                changed=dict(rows[0],reason='Changed reason')
                self.assertEqual(annotate(conn,[changed])[0]['post_type'],'unknown')
                # Suitability changes must not inherit a prior non-listing classification.
                self.assertEqual(annotate(conn,[dict(rows[0],verdict='match')])[0]['post_type'],'unknown')
            finally:conn.close()

    def test_only_non_listings_are_removed_from_report_and_counts(self):
        rows=[dict(listing(1,[],verdict='reject'),post_type='non_listing'),
              dict(listing(2,[],verdict='reject'),post_type='housing_offer'),
              dict(listing(3,[],verdict='reject'),post_type='unknown')]
        with TemporaryDirectory() as tmp:
            text=render_report(rows,scanned_count=3,errors=[],path=Path(tmp)/'report.html').read_text()
        self.assertNotIn(rows[0]['post_url'],text)
        self.assertIn(rows[1]['post_url'],text);self.assertIn(rows[2]['post_url'],text)
        self.assertIn('הוסתרו 1 פרסומי מקור',text)

    def test_bad_response_does_not_hide_posts(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db')
            try:
                row=dict(listing(1,[],verdict='reject'),reason='Unclear')
                done,errors=classify_rejections(conn,[row],codex_path='fake',runner=Classifier({'Unclear':'invalid'}))
                self.assertEqual(done,0);self.assertTrue(errors)
                self.assertEqual(annotate(conn,[row])[0]['post_type'],'unknown')
            finally:conn.close()
