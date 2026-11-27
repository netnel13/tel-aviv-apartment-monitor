import html
from html.parser import HTMLParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from apartment_monitor.report_readable import filter_tags
from apartment_monitor.report import render_report


def listing(ident,tags,broker='no',verdict='match',favorite=False):
    return dict(id=ident,property_id=ident,post_url=f'https://www.facebook.com/groups/1/posts/{ident}',
        raw_text=f'Apartment listing {ident}',image_url=None,image_urls_json='[]',verdict=verdict,
        price_ils=7000,rooms=2,broker=broker,tags_json=json.dumps(tags),neighborhood='Lev HaIr',
        city='Tel Aviv-Yafo',location_detail=f'Test street {ident}',reason='Fits the search',fit_summary='Good fit',
        deal_quality='fair',entry_date=None,arnona_monthly_ils=None,arnona_detail=None,
        vaad_monthly_ils=None,vaad_detail=None,favorite=favorite)


def sample_rows():
    return [listing(1,['balcony','pets_allowed'],favorite=True),listing(2,['balcony','elevator'],'yes'),
            listing(3,['pets_allowed','safe_room'],'unknown'),listing(4,['parking'],'no','stretch')]


class ReportTagTests(unittest.TestCase):
    def test_tags_match_visible_features_and_broker_status(self):
        self.assertEqual(filter_tags(listing(1,['balcony','balcony','not_a_known_tag'])),['Balcony','No broker'])
        self.assertEqual(filter_tags(listing(1,[],'unknown')),['Broker unclear'])
        self.assertNotIn('Pets welcome',filter_tags(listing(1,['pets_not_allowed'])))
    def test_card_metadata_and_filter_controls_are_present(self):
        class Cards(HTMLParser):
            def __init__(self):super().__init__();self.tags=[]
            def handle_starttag(self,tag,attrs):
                attrs=dict(attrs)
                if tag=='article' and 'data-filter-tags' in attrs:self.tags.append(json.loads(attrs['data-filter-tags']))
        with TemporaryDirectory() as tmp:
            path=render_report(sample_rows(),scanned_count=4,errors=[],path=Path(tmp)/'report.html')
            text=path.read_text();cards=Cards();cards.feed(text)
            self.assertIn(['Balcony','No broker','Pets welcome'],cards.tags)
            self.assertIn('data-filter-sources="[&quot;Facebook&quot;]"',text)
            self.assertIn('class="source-filters"',text)
            self.assertIn('סינון לפי תגיות',text);self.assertIn('aria-live="polite"',text)
            self.assertNotIn('setInterval',text);self.assertNotIn('Refreshes every minute',text)

    def test_sources_include_bot_names_and_all_grouped_reposts(self):
        from apartment_monitor.report_readable import source_tags
        facebook=listing(1,['balcony'])
        rent=dict(listing(2,[]),post_url='urn:telegram:bot:Rent_tlv_bot:message:6114')
        yad2=dict(listing(3,[]),post_url='https://www.yad2.co.il/realestate/item/test',telegram_bots='aptapt_finder2_bot,Rent_tlv_bot')
        self.assertEqual(source_tags([yad2]),['Telegram · Rent_tlv_bot','Telegram · aptapt_finder2_bot'])
        self.assertEqual(source_tags([facebook,rent]),['Facebook','Telegram · Rent_tlv_bot'])
        self.assertNotIn('Telegram · Rent_tlv_bot',filter_tags(facebook,group=[facebook,rent]))
        self.assertNotIn('Safe room',filter_tags(facebook,group=[facebook,dict(rent,tags_json='["safe_room"]')]))

    def test_grouped_sources_are_separate_from_feature_filter_metadata(self):
        class Cards(HTMLParser):
            def __init__(self):super().__init__();self.cards=[]
            def handle_starttag(self,tag,attrs):
                attrs=dict(attrs)
                if tag=='article' and 'data-filter-sources' in attrs:self.cards.append(attrs)
        facebook=listing(1,['balcony'])
        yad2=dict(listing(2,['balcony']),property_id=1,source='yad2_feed',post_url='https://www.yad2.co.il/realestate/item/test')
        with TemporaryDirectory() as tmp:
            text=render_report([facebook,yad2],scanned_count=2,errors=[],path=Path(tmp)/'report.html').read_text()
        parser=Cards();parser.feed(text)
        self.assertTrue(any(set(json.loads(card['data-filter-sources']))=={'Facebook','Yad2'} for card in parser.cards))
        self.assertTrue(all('Yad2' not in json.loads(card['data-filter-tags']) for card in parser.cards))

    def test_newest_first_uses_discovery_date_not_database_id(self):
        recent=dict(listing(1,[]),created_at='2026-10-23T00:00:00Z')
        older=dict(listing(99,[]),created_at='2026-10-20T00:00:00Z')
        with TemporaryDirectory() as tmp:
            text=render_report([older,recent],scanned_count=2,errors=[],path=Path(tmp)/'report.html').read_text()
            for panel in ('matches','originals'):
                section=text.split(f'<section id="{panel}"',1)[1].split('</section>',1)[0]
                self.assertLess(section.index('Test street 1'),section.index('Test street 99'))
            self.assertIn('23 באוקטובר 2026, 03:00',text)
    def test_repost_keeps_first_found_but_latest_terms(self):
        old=dict(listing(1,[]),created_at='2026-10-20T00:00:00Z',content_updated_at='2026-10-20T00:00:00Z')
        other=dict(listing(2,[]),created_at='2026-10-22T00:00:00Z',content_updated_at='2026-10-22T00:00:00Z')
        repost=dict(listing(3,[]),property_id=1,created_at='2026-10-24T00:00:00Z',content_updated_at='2026-10-24T00:00:00Z',price_ils=6900)
        with TemporaryDirectory() as tmp:
            text=render_report([repost,other,old],scanned_count=3,errors=[],path=Path(tmp)/'report.html').read_text()
            section=text.split('<section id="matches"',1)[1].split('</section>',1)[0]
            self.assertLess(section.index('Test street 2'),section.index('Test street 3'))
            self.assertIn('₪6,900',section)
            self.assertIn('20 באוקטובר 2026, 03:00',section)
    def test_found_and_original_telegram_alert_date_are_distinct(self):
        from apartment_monitor.listing_dates import found_date_html,parse_date
        row=dict(listing(1,[]),created_at='2026-10-24T09:00:00Z',source_published_at='2026-10-19T09:00:00Z')
        text=found_date_html([row])
        self.assertIn('Found <time',text);self.assertIn('24 Oct 2026, 12:00',text)
        self.assertIn('First Telegram alert',text);self.assertIn('19 Oct 2026, 12:00',text)
        self.assertIsNone(parse_date('not a date'))
        self.assertIn('Found date unavailable',found_date_html([listing(1,[])]))
    def test_database_first_found_includes_reposts_outside_report_selection(self):
        from apartment_monitor.store import connect,capture
        from apartment_monitor.review import current_reviews
        with TemporaryDirectory() as tmp:
            conn=connect(Path(tmp)/'db.sqlite3')
            try:
                first=capture(conn,'Apartment 2 rooms ₪7000 in Tel Aviv','https://www.facebook.com/groups/1/posts/1',source='facebook_group_scan',defer_match=True)
                second=capture(conn,'Apartment 2 rooms ₪7000 in Tel Aviv','https://www.facebook.com/groups/1/posts/2',source='facebook_group_scan',defer_match=True)
                prop=conn.execute('SELECT property_id FROM property_posts WHERE listing_id=?',(first.item_id,)).fetchone()[0]
                with conn:
                    conn.execute('UPDATE property_posts SET property_id=? WHERE listing_id=?',(prop,second.item_id))
                    conn.execute("UPDATE listings SET created_at='2026-10-20T00:00:00Z' WHERE id=?",(first.item_id,))
                    conn.execute("UPDATE listings SET created_at='2026-10-24T00:00:00Z' WHERE id=?",(second.item_id,))
                row=current_reviews(conn,{second.url})[0]
                self.assertEqual(row['created_at'],'2026-10-24T00:00:00Z')
                self.assertEqual(row['found_at'],'2026-10-20T00:00:00Z')
                capture(conn,'Apartment 2 rooms ₪7000 in Tel Aviv',second.url,source='facebook_group_scan',defer_match=True,update_existing=True)
                self.assertEqual(current_reviews(conn,{second.url})[0]['found_at'],'2026-10-20T00:00:00Z')
            finally:conn.close()

    def test_imported_older_alert_does_not_sort_ahead_of_newer_listing(self):
        from apartment_monitor.listing_dates import newest_listing_key
        old_alert=dict(listing(99,[]),created_at='2026-10-24T12:00:00Z',source_published_at='2026-10-19T12:00:00Z')
        recent=dict(listing(1,[]),created_at='2026-10-23T12:00:00Z')
        self.assertLess(newest_listing_key([old_alert]),newest_listing_key([recent]))

    def test_area_normalization_and_explicit_location_fallbacks(self):
        from apartment_monitor.report_readable import filter_area
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Old North',location_detail='Florentin')), 'Old North')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Other',location_detail='Florentin, Tel Aviv-Yafo')), 'Florentin')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Other',location_detail='',raw_text='Location: בנבנישתי, פלורנטין, תל אביב יפו')), 'Florentin')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Unknown',location_detail='',raw_text='‏📍‏ אזור: הצפון הישן־החלק הדרומי')), 'Old North')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Unknown',location_detail='Tel Aviv-Yafo')), 'Area not stated')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Unknown',location_detail='',raw_text='Not in Florentin. Looking for a place in the center.')), 'Area not stated')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Other',location_detail='')), 'Other area')
    def test_card_contains_one_area_for_the_representative_listing(self):
        with TemporaryDirectory() as tmp:
            row=dict(listing(1,[]),neighborhood='Other',location_detail='Florentin')
            text=render_report([row],scanned_count=1,errors=[],path=Path(tmp)/'report.html').read_text()
            self.assertIn('data-filter-area="Florentin"',text)
            self.assertLess(text.index('class="tag-filters"'),text.index('class="area-filters"'))
            self.assertIn('ללא בחירה יוצגו כל האזורים',text)

    def test_new_neighborhoods_are_not_limited_to_alias_dictionary(self):
        from apartment_monitor.report_readable import filter_area
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='רמת החייל')), 'רמת החייל')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='שכונת ביצרון')), 'ביצרון')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='הצפון הישן')), 'Old North')
        for label in ('Neighborhood','Area','שכונה','אזור'):
            self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Other',location_detail='',raw_text=f'{label}: ביצרון')), 'ביצרון')
        for value in ('Not Florentin','פלורנטין או שפירא','רחוב הבושם','תל אביב-יפו'):
            self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Unknown',location_detail='',raw_text=f'שכונה: {value}')), 'Area not stated')
        self.assertEqual(filter_area(dict(listing(1,[]),neighborhood='Unknown',location_detail='רחוב הבושם',raw_text='Location: רחוב הבושם')), 'Area not stated')
        with TemporaryDirectory() as tmp:
            row=dict(listing(1,[]),neighborhood='רמת החייל')
            text=render_report([row],scanned_count=1,errors=[],path=Path(tmp)/'report.html').read_text()
            self.assertIn('data-filter-area="רמת החייל"',text)
