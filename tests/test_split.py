import itertools
import unittest

from boomer.drama import render


class AlignCutsTest(unittest.TestCase):
    LENGTHS = [5.3, 3.47, 6.07, 3.67, 4.49]          # planned shot lengths of a 23 s group take at 24 fps
    PLAN = [round(t * 24) for t in itertools.accumulate(LENGTHS[:-1])]

    def align(self, peaks, frames=552):
        return render.align_cuts(peaks, self.LENGTHS, 24, frames)

    def test_hard_cuts_are_taken_in_order_when_a_shot_runs_long(self):
        # the third shot ran 2.2 s long: its cut lands nearer the planned time of the next one
        self.assertEqual(self.align([125, 213, 410, 500], 554), [(125, True), (213, True), (410, True), (500, True)])

    def test_a_long_shot_next_to_the_last_one_keeps_its_hard_cut(self):
        # the fourth shot ran 1.6 s long: the last shot absorbs the drift too, so taking the cut costs twice the overrun
        self.assertEqual(self.align([125, 211, 358, 485], 553), [(125, True), (211, True), (358, True), (485, True)])
        # a two-shot take whose first shot ran 1.7 s long
        self.assertEqual(render.align_cuts([161], [5.0, 5.0], 24, 240), [(161, True)])

    def test_a_soft_cut_goes_one_planned_length_after_the_previous_cut(self):
        a, b, _, d = self.PLAN
        self.assertEqual(self.align([a, b, d]), [(a, True), (b, True), (b + round(6.07 * 24), False), (d, True)])

    def test_cuts_inside_a_shot_are_left_over(self):
        self.assertEqual(self.align(sorted(self.PLAN + [self.PLAN[1] + 60])), [(i, True) for i in self.PLAN])

    def test_no_hard_cuts_splits_at_the_planned_lengths(self):
        self.assertEqual(self.align([]), [(i, False) for i in self.PLAN])

    def test_every_shot_keeps_a_frame_in_a_short_take(self):
        cuts = [i for i, _ in render.align_cuts([], self.LENGTHS, 24, 6)]
        self.assertEqual(cuts, sorted(set(cuts)))
        self.assertTrue(0 < cuts[0] and cuts[-1] < 6)


if __name__ == "__main__":
    unittest.main()
