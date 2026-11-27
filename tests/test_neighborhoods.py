import json
from unittest import TestCase
from unittest.mock import patch
from apartment_monitor import review


class NeighborhoodTests(TestCase):
    def test_open_neighborhood_schema_keeps_existing_caches_valid(self):
        current=(review.criteria_hash(),review._facts_version(),review._screen_version())
        original=type(review.SCHEMA_PATH).read_bytes
        legacy=review._compatible_schema_bytes()
        def read(path):
            return legacy if path == review.SCHEMA_PATH else original(path)
        with patch.object(type(review.SCHEMA_PATH),'read_bytes',read):
            self.assertEqual(current,(review.criteria_hash(),review._facts_version(),review._screen_version()))
        schema=json.loads(review.SCHEMA_PATH.read_bytes())['properties']['reviews']['items']['properties']
        self.assertNotIn('enum',schema['neighborhood'])
        prompt=review._stage_instructions('detail')
        self.assertIn('open string',prompt)
        self.assertIn("Suitability still follows the renter's target areas",prompt)

    def test_neighborhood_validation_accepts_new_names_but_rejects_bad_values(self):
        # Valid sample review, retaining its independent policy decision.
        value=dict(id=1,verdict='reject',reason='מחוץ לאזור המבוקש',price_ils=7000,rooms=2,
                   broker='unknown',city='תל אביב',location_detail=None,entry_date=None,
                   arnona_monthly_ils=None,arnona_detail=None,vaad_monthly_ils=None,
                   vaad_detail=None,deal_quality='weak',fit_summary='מחוץ לאזור המבוקש',tags=[])
        for name in ('רמת החייל','ביצרון','Florentin','Old North','Unknown'):
            self.assertIsNone(review._invalid_review_field(dict(value,neighborhood=name)))
        for name in ('','  ','x'*101,'Florentin\nShapira',None,7):
            self.assertEqual(review._invalid_review_field(dict(value,neighborhood=name)),'neighborhood')
