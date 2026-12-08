"""Pockets on both faces, and the projection frame.

Run from the repo root (plain Python 3, no Fusion needed):
    python3 -m unittest discover -s tests -v

The end-to-end tests run the real geometry_extractor and json_builder on
fake Fusion bodies (tests/fake_fusion.py) built from tests/fixtures/
plates.json, a B-rep dump of OpenCASCADE test plates (regenerate with
tests/fixtures/dump_brep.py in the STEP Converter container). Every plate
is 200 x 100 x 18 mm.
"""

import json
import math
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import fake_fusion  # noqa: E402

fake_fusion.install()

from CloudCutExporter import config  # noqa: E402
from CloudCutExporter.lib import geometry_extractor as ge  # noqa: E402
from CloudCutExporter.lib import json_builder  # noqa: E402
from CloudCutExporter.lib import two_sided  # noqa: E402

TOL = 1e-4


def rect(x0, y0, x1, y1):
    return [('line', (x0, y0), (x1, y0)), ('line', (x1, y0), (x1, y1)),
            ('line', (x1, y1), (x0, y1)), ('line', (x0, y1), (x0, y0))]


class SideChoice(unittest.TestCase):
    def test_more_pockets_wins(self):
        self.assertTrue(two_sided.machining_top_is_high(2, 10.0, 1, 99.0))
        self.assertFalse(two_sided.machining_top_is_high(1, 99.0, 2, 10.0))

    def test_tie_on_count_goes_to_area(self):
        self.assertTrue(two_sided.machining_top_is_high(1, 36.0, 1, 9.0))
        self.assertFalse(two_sided.machining_top_is_high(1, 9.0, 1, 36.0))

    def test_full_tie_keeps_high_side(self):
        self.assertTrue(two_sided.machining_top_is_high(1, 36.0, 1, 36.0))
        self.assertTrue(two_sided.machining_top_is_high(0, 0.0, 0, 0.0))

    def test_one_sided_unchanged(self):
        self.assertTrue(two_sided.machining_top_is_high(3, 1.0, 0, 0.0))
        self.assertFalse(two_sided.machining_top_is_high(0, 0.0, 3, 1.0))

    def test_split_by_outward_normal(self):
        pockets = [(0, 0, 1), (0, 0, -1), (0, 0, 1)]
        high, low = two_sided.split_pockets_by_side(pockets, (0, 0, 1), lambda n: n)
        self.assertEqual(len(high), 2)
        self.assertEqual(len(low), 1)

    def test_warning_text(self):
        self.assertEqual(two_sided.underside_warning(1), {
            'code': 'underside',
            'message': "Has pockets on both faces. It's laid with the busier face up, "
                       "so the 1 pocket on the underside won't be cut."})
        self.assertIn('the 3 pockets on the underside', two_sided.underside_warning(3)['message'])


class Footprint(unittest.TestCase):
    def test_dado_across_the_part_keeps_full_outline(self):
        # Bed face split in two by an underside dado (x 100..120), plus the
        # dado floor: the footprint is the whole 200 x 100 rectangle.
        tiles = [[(True, rect(0, 0, 100, 100))],
                 [(True, rect(120, 0, 200, 100))],
                 [(True, rect(100, 0, 120, 100))]]
        loops = two_sided.footprint_loops(tiles, TOL)
        self.assertEqual(len(loops), 1)
        self.assertAlmostEqual(abs(two_sided.loop_area(loops[0])), 20000.0)
        self.assertEqual(len(loops[0]), 4)  # collinear pieces merged

    def test_underside_pocket_opening_is_not_a_hole(self):
        tiles = [[(True, rect(0, 0, 200, 100)), (False, rect(120, 10, 180, 70))],
                 [(True, rect(120, 10, 180, 70))]]
        loops = two_sided.footprint_loops(tiles, TOL)
        self.assertEqual(len(loops), 1)

    def test_through_hole_stays(self):
        hole = [('circle', (100.0, 85.0), 4.0)]
        tiles = [[(True, rect(0, 0, 200, 100)), (False, rect(120, 10, 180, 70)), (False, hole)],
                 [(True, rect(120, 10, 180, 70))]]
        loops = two_sided.footprint_loops(tiles, TOL)
        self.assertEqual(len(loops), 2)
        self.assertTrue(two_sided.is_full_circle(loops[1]))

    def test_hole_through_an_underside_pocket_floor(self):
        # Counterbore from below (r 15) with a through-hole (r 5) in its floor
        tiles = [[(True, rect(0, 0, 200, 100)), (False, [('circle', (150.0, 50.0), 15.0)])],
                 [(True, [('circle', (150.0, 50.0), 15.0)]), (False, [('circle', (150.0, 50.0), 5.0)])]]
        loops = two_sided.footprint_loops(tiles, TOL)
        self.assertEqual(len(loops), 2)
        self.assertAlmostEqual(loops[1][0][2], 5.0)

    def test_partly_shared_edges_are_split(self):
        # A deeper floor inside an underside dado touching its wall: the bed
        # face's dado edge (x=100, y 0..100) meets three pieces below it.
        tiles = [[(True, rect(0, 0, 100, 100))],
                 [(True, rect(120, 0, 200, 100))],
                 [(True, [('line', (100, 0), (120, 0)), ('line', (120, 0), (120, 100)),
                          ('line', (120, 100), (100, 100)), ('line', (100, 100), (100, 60)),
                          ('line', (100, 60), (110, 60)), ('line', (110, 60), (110, 40)),
                          ('line', (110, 40), (100, 40)), ('line', (100, 40), (100, 0))])],
                 [(True, rect(100, 40, 110, 60))]]
        loops = two_sided.footprint_loops(tiles, TOL)
        self.assertEqual(len(loops), 1)
        self.assertAlmostEqual(abs(two_sided.loop_area(loops[0])), 20000.0)

    def test_arcs_cancel_and_split(self):
        # Rounded underside pocket: the bed face's opening is two half
        # circles; the floor's edge is one circle split at the same points.
        c, r = (100.0, 50.0), 20.0
        halves = [('arc', (80.0, 50.0), (120.0, 50.0), c, r, True, False),
                  ('arc', (120.0, 50.0), (80.0, 50.0), c, r, True, False)]
        tiles = [[(True, rect(0, 0, 200, 100)), (False, halves)],
                 [(True, [('circle', c, r)])]]
        loops = two_sided.footprint_loops(tiles, TOL)
        self.assertEqual(len(loops), 1)

    def test_sloped_walls_fail(self):
        # The floor of a tapered pocket is smaller than its opening
        tiles = [[(True, rect(0, 0, 200, 100)), (False, rect(120, 10, 180, 70))],
                 [(True, rect(125, 15, 175, 65))]]
        with self.assertRaises(two_sided.FootprintError):
            two_sided.footprint_loops(tiles, TOL)

    def test_arc_area(self):
        c, r = (0.0, 0.0), 2.0
        loop = [('arc', (2.0, 0.0), (-2.0, 0.0), c, r, True, False),
                ('arc', (-2.0, 0.0), (2.0, 0.0), c, r, True, False)]
        self.assertAlmostEqual(abs(two_sided.loop_area(loop)), math.pi * 4)


def export(body):
    skipped = []
    comps = ge.extract_from_bodies([body], skipped)
    doc = None
    if comps:
        doc = json.loads(json_builder.build_json(comps, 'mm', ge.get_body_thickness(body) or 0))
    return doc, skipped


def summary(doc):
    """[(type, depth_mm, n_paths, n_circles)] and the warning codes."""
    comp = doc['components'][0]
    ops = [(op['type'], op['cutDepth'], len(op['paths']), len(op['circles']))
           for op in comp['operations']]
    return ops, [w['code'] for w in comp.get('warnings', [])]


def path_bbox(d):
    v = [float(x) for x in re.findall(r'-?\d+\.?\d*', d)]
    xs, ys = v[0::2], v[1::2]
    return min(xs), min(ys), max(xs), max(ys)


class Plates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plates = fake_fusion.load_plates()
        cls.out = {name: export(body) for name, body in cls.plates.items()}

    def check(self, name, ops, warnings):
        doc, skipped = self.out[name]
        self.assertEqual(skipped, [])
        self.assertEqual(summary(doc), (ops, warnings))
        return doc

    def test_one_pocket_each_side_and_a_hole(self):
        # Tie (one 60x60 each side): the high side (+Z, as modelled) stays
        # up. The 5 mm underside pocket isn't cut, and its opening isn't
        # cut through. The hole stays a drill.
        self.check('tie_hole', [('profile', 18.0, 1, 0), ('drill', 18.0, 0, 1),
                                ('pocket', 8.0, 1, 0)], ['underside'])

    def test_busier_underside_flips_the_part(self):
        self.check('flips', [('profile', 18.0, 1, 0), ('pocket', 3.0, 1, 0),
                             ('pocket', 5.0, 1, 0)], ['underside'])

    def test_underside_dado_keeps_full_outline(self):
        doc = self.check('dado', [('profile', 18.0, 1, 0), ('pocket', 8.0, 2, 0)], ['underside'])
        x0, y0, x1, y1 = path_bbox(doc['components'][0]['operations'][0]['paths'][0])
        self.assertAlmostEqual(x1 - x0, 200.0)
        self.assertAlmostEqual(y1 - y0, 100.0)

    def test_underside_rabbet_keeps_full_outline(self):
        doc = self.check('rabbet', [('profile', 18.0, 1, 0), ('pocket', 8.0, 2, 0)], ['underside'])
        x0, y0, x1, y1 = path_bbox(doc['components'][0]['operations'][0]['paths'][0])
        self.assertAlmostEqual(x1 - x0, 200.0)
        self.assertAlmostEqual(y1 - y0, 100.0)

    def test_two_top_one_bottom(self):
        self.check('two_top_one_bottom', [('profile', 18.0, 1, 0), ('pocket', 6.0, 1, 0),
                                          ('pocket', 8.0, 1, 0)], ['underside'])

    def test_hole_in_underside_counterbore(self):
        doc = self.check('hole_in_underside_pocket', [('profile', 18.0, 1, 0), ('drill', 18.0, 0, 1),
                                                      ('pocket', 8.0, 2, 0)], ['underside'])
        self.assertAlmostEqual(doc['components'][0]['operations'][1]['circles'][0]['r'], 5.0)

    def test_stepped_underside_dado(self):
        self.check('stepped_dado', [('profile', 18.0, 1, 0), ('pocket', 8.0, 3, 0)], ['underside'])

    def test_round_pockets_both_sides(self):
        self.check('round_both', [('profile', 18.0, 1, 0), ('pocket', 8.0, 0, 2)], ['underside'])

    def test_rounded_underside_slot(self):
        # The slot's opening in the bed face is lines and arcs: it cancels
        # against the slot floor instead of being cut through.
        self.check('rounded_underside', [('profile', 18.0, 1, 0), ('pocket', 8.0, 2, 0)],
                   ['underside'])

    def test_part_notes(self):
        self.assertEqual(ge.part_notes(self.plates['one_sided']), [])
        self.assertEqual(ge.part_notes(self.plates['tie_hole']),
                         [two_sided.underside_warning(1)['message']])
        self.assertEqual(ge.part_notes(self.plates['stepped_dado']),
                         [two_sided.underside_warning(2)['message']])
        self.assertEqual(ge.part_notes(self.plates['sloped_underside']),
                         [two_sided.SLOPED_TWO_SIDED + ". It's left out of the export."])

    def test_sloped_two_sided_is_skipped(self):
        doc, skipped = self.out['sloped_underside']
        self.assertIsNone(doc)
        self.assertEqual(skipped, [('sloped_underside', two_sided.SLOPED_TWO_SIDED)])

    def test_one_sided_is_byte_identical_to_main(self):
        for unit in ('mm', 'in'):
            comps = ge.extract_from_bodies([self.plates['one_sided']])
            got = json_builder.build_json(comps, unit, ge.get_body_thickness(self.plates['one_sided']))
            with open(os.path.join(HERE, 'fixtures', 'golden_one_sided_main_{}.json'.format(unit)),
                      encoding='utf-8') as f:
                want = f.read()
            # The golden was written by version 1.5.2 (main)
            want = want.replace('"version": "1.5.2"', '"version": "{}"'.format(config.VERSION))
            want = want.replace('"exporterVersion": "1.5.2"',
                                '"exporterVersion": "{}"'.format(config.VERSION))
            self.assertEqual(got, want)

    def test_same_part_any_way_up_is_never_mirrored(self):
        """Upside down or standing, the part is drawn as seen from the tool.

        Rotations in the drawing are fine; a mirror image is a different
        part. Chirality: the turn from the outline's centre to the hole and
        to the pocket keeps its sign under rotation, flips under a mirror.
        """
        def chirality(name):
            comp = self.out[name][0]['components'][0]
            ops = {op['type']: op for op in comp['operations']}
            cx0, cy0, cx1, cy1 = path_bbox(ops['profile']['paths'][0])
            c = ((cx0 + cx1) / 2, (cy0 + cy1) / 2)
            h = (ops['drill']['circles'][0]['cx'], ops['drill']['circles'][0]['cy'])
            px0, py0, px1, py1 = path_bbox(ops['pocket']['paths'][0])
            p = ((px0 + px1) / 2, (py0 + py1) / 2)
            return math.copysign(1, (h[0] - c[0]) * (p[1] - c[1]) - (h[1] - c[1]) * (p[0] - c[0]))

        upright = chirality('one_sided')
        for name in ('one_sided_upside_down', 'one_sided_standing', 'one_sided_standing_back'):
            self.assertEqual(chirality(name), upright, name)
        self.assertEqual(self.out['one_sided_upside_down'][0]['components'][0]['operations'],
                         self.out['one_sided'][0]['components'][0]['operations'])

    def test_debug_report_runs(self):
        path = os.path.join(HERE, '_debug_report.txt')
        try:
            ge.dump_debug_report(list(self.plates.values()), path)
            with open(path, encoding='utf-8') as f:
                text = f.read()
            self.assertIn('UNDERSIDE POCKET', text)
        finally:
            if os.path.exists(path):
                os.remove(path)


if __name__ == '__main__':
    unittest.main()
