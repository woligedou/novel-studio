import unittest
from tests import test_v5_t3a as fixture


class CardLabels(unittest.TestCase):
    def test_scoped_person_labels_and_scene_number(self):
        t=fixture.Extraction(); t.setUp(); self.addCleanup(t.doCleanups)
        c=t.group_case(1)
        self.assertEqual(c['groups'][0]['scene_no'],1)
        self.assertIn('甲',{p['name'] for p in c['people']})
        self.assertTrue(all(set(p)=={'id','name','profile_id'} for p in c['people']))
