import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('area_backfill',Path(__file__).resolve().parents[1]/'scripts/resolve-saved-areas.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class AreaBackfillTests(unittest.TestCase):
    def test_only_unresolved_housing_is_selected(self):
        base=dict(source='facebook_group_scan',neighborhood='Unknown',raw_text='',verdict='reject')
        rows=[dict(base,id=1),dict(base,id=2,post_type='non_listing'),
              dict(base,id=3,neighborhood='בבלי'),dict(base,id=4,map_area='Florentin'),
              dict(base,id=5,verdict='possible')]
        self.assertEqual([r['id'] for r in module.unresolved(rows)],[1,5])
