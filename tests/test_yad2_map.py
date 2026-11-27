import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from apartment_monitor.store import connect
from apartment_monitor.yad2_import import FeedError, import_page
from apartment_monitor.yad2_map import MAP_LABEL, import_map, marker_record, parse_map
from apartment_monitor.review import review_urls
from test_yad2_import import ad, payload
from test_review_queue import FakeCodex


def marker(**changes):
    return dict(dict(token='map123', categoryId=2, subcategoryId=2, adType='private', price=7000,
        address=dict(city=dict(text='תל אביב יפו'), neighborhood=dict(text='הצפון הישן'),
                     street=dict(text='דיזנגוף'), house=dict(number=12, floor=0)),
        additionalDetails=dict(roomsCount=2, squareMeter=55, property=dict(text='דירה')),
        metaData=dict(coverImage='https://img.yad2.co.il/a.jpg',images=['https://img.yad2.co.il/b.jpg']),
        tags=[dict(name='מרפסת')]), **changes)


class Yad2MapTests(unittest.TestCase):
    def test_summary_fields_and_missing_facts_are_explicit(self):
        record=marker_record(marker())
        self.assertTrue(record['text'].startswith(MAP_LABEL))
        self.assertIn('קומה: 0',record['text'])
        self.assertIn('מרפסת',record['text'])
        self.assertIn('אין תיאור חופשי',record['text'])
        self.assertIsNone(record['published_at'])
        self.assertIsNone(record['updated_at'])
        self.assertEqual(len(record['photos']),2)
        self.assertIsNone(marker_record(marker(price=8001)))
        self.assertIsNone(marker_record(marker(address=dict(city=dict(text='רמת גן')))))
        self.assertIsNone(marker_record(marker(additionalDetails=[])))

    def test_invalid_envelopes_do_not_become_empty_results(self):
        for value in ({}, {'data':{}}, {'data':{'markers':[None]}}, []):
            with self.assertRaises(FeedError):parse_map(value)
        self.assertEqual(parse_map({'data':{'markers':[]}}),[])

    def test_cap_idempotence_and_richer_record_preservation(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db')
            try:
                rows={'data':{'markers':[marker()]*200}}
                counts,urls,capped=import_map(conn,rows)
                self.assertTrue(capped);self.assertEqual(counts['saved'],1)
                counts,_,_=import_map(conn,rows)
                self.assertEqual(counts['duplicates'],1)
                import_page(conn,payload([ad(link_token='map123')]))
                before=tuple(conn.execute('SELECT raw_text,text_hash,image_urls_json FROM listings').fetchone())
                import_map(conn,rows)
                self.assertEqual(tuple(conn.execute('SELECT raw_text,text_hash,image_urls_json FROM listings').fetchone()),before)
            finally:conn.close()

    def test_incomplete_map_summary_cannot_become_confident_match(self):
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db')
            try:
                _,urls,_=import_map(conn,{'data':{'markers':[marker()]}})
                done,errors=review_urls(conn,urls,runner=FakeCodex(),codex_path='fake',only_selected=True)
                self.assertFalse(errors);self.assertEqual(done,1)
                self.assertEqual(conn.execute('SELECT verdict FROM ai_reviews').fetchone()[0],'possible')
                self.assertEqual(conn.execute('SELECT is_match FROM listings').fetchone()[0],0)
            finally:conn.close()
