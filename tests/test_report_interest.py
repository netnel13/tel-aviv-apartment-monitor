import html
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from apartment_monitor.report import render_report
from apartment_monitor.report_images import portable_document
from apartment_monitor.report_readable import _interest_keys
from test_report_tags import sample_rows


class ReportInterestTests(unittest.TestCase):
    def test_group_keys_cover_reposts_and_property_identity(self):
        rows=sample_rows()
        copy=dict(rows[0],id=91)
        keys=json.loads(html.unescape(_interest_keys([rows[0],copy])))
        self.assertEqual(set(keys),{'listing:1','listing:91','property:1'})
        self.assertEqual(set(json.loads(html.unescape(_interest_keys([dict(rows[0],property_id=None)])))),{'listing:1'})

    def test_report_has_direct_toggle_and_filter_without_telegram_dependency(self):
        with TemporaryDirectory() as tmp:
            rows=[dict(row,favorite_bot=None) for row in sample_rows()]
            page=render_report(rows,scanned_count=4,errors=[],path=Path(tmp)/'report.html').read_text()
            self.assertIn('class="interest-toggle" aria-pressed="false" hidden',page)
            self.assertIn('class="tag not-interested" hidden',page)
            self.assertIn('apartment-not-interested:v1:',page)
            self.assertIn("panel.id === 'originals' ? allCards",page)
            self.assertIn('לא מעוניין',page)
            self.assertIn('data-count-for="matches"',page)
            self.assertNotIn('start=dismiss',page)
            # Offline exports cannot expose a non-working action button.
            static=portable_document(page)
            self.assertIn('class="interest-toggle" aria-pressed="false" hidden',static)
            self.assertNotIn('<script',static)
