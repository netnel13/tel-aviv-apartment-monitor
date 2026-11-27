from html.parser import HTMLParser
import unittest

from apartment_monitor.post_links import permalink_url, mobile_post_url
from apartment_monitor.report import _post_links
from apartment_monitor.report_images import portable_document

class Links(HTMLParser):
    def __init__(self, text):
        super().__init__();self.urls=[];self.feed(text)
    def handle_starttag(self, tag, attrs):
        if tag=='a':self.urls.append(dict(attrs)['href'])

class PostLinksTests(unittest.TestCase):
    def test_formats_keep_both_post_and_group_identity(self):
        for group in ('579315872436391','tlvapartment'):
            original=f'https://www.facebook.com/groups/{group}/posts/123456789'
            self.assertEqual(permalink_url(original),f'https://www.facebook.com/groups/{group}/permalink/123456789/')
            self.assertEqual(mobile_post_url(original),f'https://m.facebook.com/groups/{group}?view=permalink&id=123456789')

    def test_no_group_only_or_unrelated_link_is_rewritten(self):
        for value in ['https://www.facebook.com/groups/123/', 'https://evil.example/groups/123/posts/456',
                      'https://www.facebook.com/story.php?story_fbid=456&id=123',
                      'https://www.facebook.com/groups/123/posts/456/other',
                      'https://www.facebook.com@evil.example/groups/123/posts/456']:
            self.assertEqual(permalink_url(value),value)
            self.assertEqual(mobile_post_url(value),value)

    def test_every_repost_keeps_one_post_specific_link_without_script(self):
        rows=[dict(id=n,post_url=f'https://www.facebook.com/groups/{n}/posts/{n}99') for n in (1,2)]
        page=portable_document(_post_links(rows))
        urls=Links(page).urls
        self.assertEqual(len(urls),4)
        for row in rows:
            self.assertIn(permalink_url(row['post_url']),urls)
        self.assertNotIn('<script',page)
        self.assertNotIn('Mobile post link',page)
        self.assertIn('Other link',page)
