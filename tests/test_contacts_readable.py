from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from apartment_monitor.contacts import phone_numbers,display_phone,whatsapp_url
from apartment_monitor.report import render_report
from apartment_monitor.report_images import portable_document
from apartment_monitor.report_readable import card
from apartment_monitor.telegram import render_listing


class Document(HTMLParser):
    def __init__(self, page):
        super().__init__(); self.tags=[]; self.text=[]; self.feed(page)
    def handle_starttag(self, tag, attrs):
        self.tags.append((tag,dict(attrs)))
    def handle_data(self,data):
        self.text.append(data)


def row(**changes):
    base=dict(id=10,post_url='https://www.facebook.com/groups/11/posts/123',
        raw_text='להשכרה ברחוב שינקין, לפרטים 050-234-5678',property_id=3,
        image_url=None,image_urls_json='[]',verdict='match',reason='Fits the criteria.',
        price_ils=7000,rooms=2,neighborhood='Lev HaIr',broker='yes',city='Tel Aviv',
        location_detail='שינקין 12',entry_date='15/11/2026',arnona_monthly_ils=350,
        arnona_detail='₪700 every two months',vaad_monthly_ils=100,vaad_detail='₪100 monthly',
        tags_json='["pets_allowed","balcony"]',deal_quality='fair',fit_summary='A good location and entry date.',
        favorite_bot='example_bot',favorite=False,new_this_run=False)
    return dict(base,**changes)


class ContactTests(unittest.TestCase):
    def test_israeli_formats_bidi_and_deduplication(self):
        self.assertEqual(phone_numbers('טלפון: \u200f050-234-5678 או +972 50 234 5678'),('+972502345678',))
        self.assertEqual(display_phone('+972502345678'),'050-234-5678')
        self.assertEqual(phone_numbers('03-234-5678'),('+97232345678',))

    def test_international_whatsapp_and_tel_numbers(self):
        self.assertEqual(whatsapp_url('+972502345678'),'https://wa.me/972502345678')
        self.assertEqual(whatsapp_url('+16502532222'),'https://wa.me/16502532222')
        self.assertEqual(phone_numbers('https://wa.me/972502345678?text=hello tel:%2B972-50-234-5678'),('+972502345678',))
        self.assertEqual(phone_numbers('Call +1 650 253 2222'),('+16502532222',))

    def test_dates_prices_and_urls_are_not_contacts(self):
        text='15/11/2026 rent ₪7500, 500 fees, 70 sqm, https://www.facebook.com/groups/972502345678/posts/501234567'
        self.assertEqual(phone_numbers(text),())
        self.assertEqual(phone_numbers('050-12-34'),())

    def test_telegram_contact_explicit_and_no_hallucinated_number(self):
        item=row()
        self.assertIn('וואטסאפ: https://wa.me/972502345678',render_listing(item,item))
        item['raw_text']='No phone is provided, contact through Facebook.'
        self.assertNotIn('וואטסאפ:',render_listing(item,item))


class ReadableTests(unittest.TestCase):
    def test_contact_actions_and_all_repost_links_survive_without_js(self):
        first=row()
        other=row(id=9,post_url='https://www.facebook.com/groups/22/posts/456')
        doc=Document(portable_document(card([first,other],'match')))
        links=[attrs for tag,attrs in doc.tags if tag=='a']
        self.assertTrue(any(a['href']=='https://wa.me/972502345678' for a in links))
        for r in (first,other):
            self.assertTrue(any(a['href']==r['post_url'] for a in links))
        self.assertTrue(any('start=fav_10' in a['href'] for a in links))
        self.assertFalse(any('hidden' in attrs for tag,attrs in doc.tags if tag=='details'))

    def test_shared_fee_disclosure_does_not_duplicate_the_same_charge(self):
        note='₪500 monthly combined charge; individual amounts are unstated.'
        page=card([row(arnona_monthly_ils=None,vaad_monthly_ils=None,arnona_detail=note,vaad_detail=note)],'match')
        self.assertEqual(''.join(Document(page).text).count(note),1)
        self.assertIn('ארנונה + ועד בית',page)

    def test_untrusted_text_is_escaped_and_no_phone_invented(self):
        page=card([row(raw_text='<script>alert(1)</script>',location_detail='<img onerror=alert(1)>')],'match')
        self.assertNotIn('<script>',page)
        self.assertNotIn('<img onerror',page)
        self.assertNotIn('href="tel:',page)

    def test_new_default_and_classic_template_remain_selectable(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'report.html'
            readable=render_report([row()],scanned_count=1,errors=[],path=path).read_text()
            classic=render_report([row()],scanned_count=1,errors=[],path=path,template_style='classic').read_text()
        self.assertIn('הדירות שלך בתל אביב',readable)
        self.assertIn('Tel Aviv apartment review',classic)
        self.assertNotIn('Your Tel Aviv shortlist',classic)
        self.assertIn('href="https://wa.me/972502345678"',readable)

    def test_above_target_rent_is_not_labeled_within_budget(self):
        page=card([row(price_ils=7700)],'match')
        self.assertNotIn('Within budget',page)
        self.assertIn('מעל התקציב · +₪200',page)
