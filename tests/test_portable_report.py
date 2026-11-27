from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from apartment_monitor.report_images import portable_document, embed_report_images


class Tags(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.elements = []
        self.feed(document)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


class PortableReportTests(unittest.TestCase):
    def test_template_sections_and_links_work_without_script(self):
        template = (Path(__file__).parents[1] / 'templates/report.html').read_text()
        tags = Tags(template)
        panels = [attrs for tag, attrs in tags.elements if tag == 'section' and attrs.get('class') == 'panel']
        self.assertEqual({attrs['id'] for attrs in panels}, {'favorites', 'matches', 'stretch', 'possible', 'originals'})
        self.assertTrue(all('hidden' not in attrs for attrs in panels))
        links = [attrs for tag, attrs in tags.elements if tag == 'a' and 'data-tab' in attrs]
        self.assertEqual({a['href'] for a in links}, {'#' + p['id'] for p in panels})
        self.assertNotIn('scrollbar-width: none', template)

    def test_portable_attachment_has_visible_content_and_no_script_refresh_or_dead_buttons(self):
        template = (Path(__file__).parents[1] / 'templates/report.html').read_text()
        result = portable_document(template)
        tags = Tags(result)
        self.assertFalse(any(tag in {'script', 'button'} for tag, _ in tags.elements))
        self.assertFalse(any(tag == 'meta' and attrs.get('http-equiv') == 'refresh' for tag, attrs in tags.elements))
        self.assertIn('All sections are visible', result)
        self.assertTrue(all('hidden' not in attrs for tag, attrs in tags.elements if tag == 'section'))

    def test_older_saved_report_is_upgraded_without_rescan(self):
        source = '''<nav><button type="button" data-tab="originals" aria-selected="false">Original posts (2)</button></nav>
          <section id="originals" class="panel" hidden><p>Captured listing</p></section>
          <script>throw new Error('must not execute')</script>'''
        result = portable_document(source)
        self.assertIn('<a href="#originals" data-tab="originals">Original posts (2)</a>', result)
        self.assertIn('<section id="originals" class="panel">', result)
        self.assertIn('Captured listing', result)
        self.assertNotIn('<script', result)

    def test_image_embedding_keeps_portability_and_source_unchanged(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'report.html'
            original = '''<script>selectTab('matches')</script><section id="originals" class="panel" hidden>
              <img class="post-image" src="https://scontent.fbcdn.net/photo.jpg"></section>'''
            source.write_text(original)
            target, embedded, unavailable = embed_report_images(
                source, root / 'telegram.html', cache_dir=root / 'cache',
                fetcher=lambda url: ('image/jpeg', b'test-image'))
            result = target.read_text()
            self.assertEqual((embedded, unavailable), (1, 0))
            self.assertIn('data:image/jpeg;base64,', result)
            self.assertNotIn('<script', result)
            self.assertNotIn(' hidden', result)
            self.assertEqual(source.read_text(), original)


    def test_shortlist_attachment_removes_original_content_before_embedding(self):
        with TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/'report.html'
            original='''<nav><a href="#matches" data-tab="matches">Matches</a>
                <a href="#originals" data-tab="originals">All listings</a></nav>
                <section id="matches" class="panel"><p>Keep candidate</p></section>
                <section id="originals" class="panel"><template id="original-listings">
                <article>Excluded private text<img class="post-image" src="https://scontent.fbcdn.net/excluded.jpg"></article>
                </template></section><section id="possible" class="panel">Keep possible</section>'''
            source.write_text(original)
            def fetch(url):
                self.fail('Excluded photo should not be fetched')
            target,embedded,unavailable=embed_report_images(source,root/'telegram.html',cache_dir=root/'cache',
                fetcher=fetch,include_originals=False)
            document=target.read_text()
            self.assertNotIn('originals',document)
            self.assertNotIn('Excluded private text',document)
            self.assertIn('Keep candidate',document)
            self.assertIn('Keep possible',document)
            self.assertEqual((embedded,unavailable),(0,0))
            self.assertEqual(source.read_text(),original)


    def test_embedded_health_navigation_works_without_sibling_files_or_script(self):
        source='''<html lang="he"><body><main><nav><a href="report.html">מודעות</a>
            <a href="health.html">מצב המערכת</a></nav><section id="matches">מודעות</section>
            <footer>סוף</footer></main><script>tabs()</script></body></html>'''
        health='''<html lang="he" dir="rtl"><head><style>body { color:red; }
            .health-table { width:100%; } .health-note { padding:10px; }</style></head>
            <body><section id="health"><h3>תרומת הקבוצות</h3><p>נתוני בדיקה</p></section></body></html>'''
        result=portable_document(source,include_originals=False,health_document=health)
        tags=Tags(result)
        ids={attrs.get('id') for _,attrs in tags.elements}
        self.assertIn('health',ids)
        for tag,attrs in tags.elements:
            if tag=='a' and attrs.get('href','').startswith('#'):
                self.assertIn(attrs['href'][1:],ids)
        self.assertNotIn('href="health.html"',result)
        self.assertNotIn('href="report.html"',result)
        self.assertNotIn('<script',result)
        self.assertIn('תרומת הקבוצות',result)
        self.assertIn('.health-table { width:100%; }',result)
        self.assertNotIn('body { color:red; }',result)
        missing=portable_document(source)
        self.assertNotIn('href="health.html"',missing)
