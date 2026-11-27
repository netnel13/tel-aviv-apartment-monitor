from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from apartment_monitor.report import render_report
from apartment_monitor.report_images import portable_document
from test_report_tags import sample_rows


class VirtualReportTests(unittest.TestCase):
    def test_originals_are_inert_but_retain_every_sorted_card_and_filter_metadata(self):
        with TemporaryDirectory() as tmp:
            page=render_report(sample_rows(),scanned_count=4,errors=[],path=Path(tmp)/'report.html').read_text()
            original=page.split('<template id="original-listings">',1)[1].split('</template>',1)[0]
            self.assertEqual(original.count('<article class="listing'),4)
            self.assertIn('data-listing-id="1"',original)
            self.assertIn('data-filter-area="Lev HaIr"',original)
            self.assertIn('class ListingWindow',page)
            self.assertIn('panelCards.get(panel)',page)
            self.assertNotIn('src="virtual-list.js"',page)

    def test_static_attachment_unwraps_originals_and_drops_interactive_controls(self):
        with TemporaryDirectory() as tmp:
            page=render_report(sample_rows(),scanned_count=4,errors=[],path=Path(tmp)/'report.html').read_text()
            static=portable_document(page)
            self.assertNotIn('<template',static);self.assertNotIn('<script',static)
            self.assertNotIn('original-show-all',static)
            self.assertEqual(static.count('<article class="listing'),page.count('<article class="listing'))
            self.assertIn('Apartment listing 4',static)

    def test_classic_report_stays_static(self):
        with TemporaryDirectory() as tmp:
            page=render_report(sample_rows(),scanned_count=4,errors=[],path=Path(tmp)/'report.html',template_style='classic').read_text()
            self.assertNotIn('class ListingWindow',page)
            self.assertNotIn('original-listings',page)
