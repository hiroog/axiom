import unittest
from unittest.mock import Mock

from bootstrap import COMPONENTS, seed_endpoint
from self_tune import check_components, experiment, select, specialize
from test_scalar_native import has_gmp


class SelfTuneTests(unittest.TestCase):
    def test_verified_table_and_unseen_inputs(self):
        cases = [(0, 9, 0, 0, 1), (-20, 3, -7, 4, 0)]
        rule = Mock(side_effect=seed_endpoint)
        lookup = specialize(cases*4, rule)
        self.assertEqual(rule.call_count, 2)
        for case in cases + [(0, 9, 1, 0, 1), (-20, 3, -7, 4, 1),
                             (-2**100, 2**100, -2**50, 1, 0)]:
            self.assertEqual(lookup(case), seed_endpoint(case))
        self.assertEqual(rule.call_count, 2)

    def test_reject_bad_endpoint(self):
        with self.assertRaisesRegex(ValueError, 'wrong specialized endpoint'):
            specialize([(1, 2, -1, 0, 0)], lambda _: 0)

    def test_reject_changed_component(self):
        expected = {path: path.read_bytes() for path, _ in COMPONENTS}
        expected[COMPONENTS[-1][0]] += b' '
        with self.assertRaisesRegex(ValueError, 'component changed'):
            check_components(seed_endpoint, expected)

    def test_selection_requires_consistent_gain(self):
        samples = {'installed': [100]*12, 'cached': [95]*12,
                   'native': [80]*8 + [110]*4}
        self.assertEqual(select(samples)[1], 'installed')
        samples['native'][8] = 80
        self.assertEqual(select(samples)[1], 'native')
        samples['cached'] = [70]*12
        self.assertEqual(select(samples)[1], 'cached')

    @unittest.skipUnless(has_gmp(), 'requires cc and GMP')
    def test_train_rebuild_and_recompile(self):
        before = {path: path.read_bytes() for path, _ in COMPONENTS}
        calls, distinct, choice, times, selected = experiment()
        self.assertEqual((calls, distinct), (128, 4))
        self.assertNotIn('=auto', choice)
        self.assertEqual(set(times), {'installed', 'native', 'cached'})
        self.assertIn(selected, times)
        self.assertEqual(before, {path: path.read_bytes() for path in before})
