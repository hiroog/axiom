import unittest
from unittest.mock import Mock

from bootstrap import COMPONENTS, ROOT, seed_endpoint, verify_endpoints
from src.direct_endpoint import build_direct, supported
from src.frontend import parse_ir
from self_tune import check_components, experiment, select, specialize
from tests.test_scalar_native import has_gmp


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
        methods = {'installed', 'native', 'cached'}
        if supported():
            methods.add('direct')
        self.assertEqual(set(times), methods)
        self.assertIn(selected, times)
        self.assertEqual(before, {path: path.read_bytes() for path in before})


@unittest.skipUnless(supported() and has_gmp(), 'requires CPython headers and native build tools')
class DirectEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        graph = parse_ir((ROOT/'bootstrap/endpoint.ax').read_text(encoding='utf-8'))
        cls.fallback = Mock(side_effect=seed_endpoint)
        cls.direct = staticmethod(build_direct(graph, cls.fallback))

    def setUp(self):
        self.fallback.reset_mock()

    def test_boundaries(self):
        verify_endpoints(self.direct)
        self.assertGreater(self.fallback.call_count, 0)
        self.assertLess(self.fallback.call_count, 1960)

    def test_no_truncation(self):
        k = 2**63
        for case in [(-k, k-1, 1, 0, 0), (-k, k-1, 1, 0, 1),
                     (-1, -1, 1, 0, 0), (-3, 5, -4, 1, 1)]:
            self.assertEqual(self.direct(case), seed_endpoint(case))
        self.fallback.assert_not_called()
        for case in [(-k-1, 0, 1, 0, 0), (0, k, 1, 0, 1),
                     (-k, 0, -1, 0, 1), (0, k-1, 1, 1, 1),
                     (0, k//2, 2, -1, 1), (0, 10**200, -1, 2, 0)]:
            self.fallback.reset_mock()
            self.assertEqual(self.direct(case), seed_endpoint(case))
            self.fallback.assert_called_once_with(case)

    def test_reject_invalid_tuple(self):
        for bad in [(), (1, 2), (1, 2, 3, None, 0), [1, 2, 3, 4, 0]]:
            with self.assertRaises(TypeError):
                self.direct(bad)
        self.fallback.assert_not_called()

    def test_fallback_error_propagates(self):
        self.fallback.side_effect = ValueError('failure')
        try:
            with self.assertRaisesRegex(ValueError, 'failure'):
                self.direct((0, 2**80, 1, 0, 1))
        finally:
            self.fallback.side_effect = seed_endpoint
