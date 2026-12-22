import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boomer.drama import dialogue, edit, listen, media
from boomer.drama.project import Project, write


class TimingTest(unittest.TestCase):
    def test_quiet_and_no_script_make_no_captions(self):
        for levels, weights in [([], [4]), ([-120] * 20, [2]), ([-12] * 20, [])]:
            self.assertEqual(media.draft_spans(levels, weights, 1), [])

    def test_pause_separates_two_lines(self):
        levels = [-70] * 10 + [-12] * 40 + [-65] * 20 + [-14] * 40 + [-65] * 5
        self.assertEqual(media.draft_spans(levels, [4, 4], 2.3), [(0.2, 1.0), (1.4, 2.2)])

    def test_continuous_bed_is_only_a_timing_guess(self):
        spans = media.draft_spans([-20] * 100, [1, 3], 2)
        self.assertAlmostEqual(spans[0][1], 0.5, delta=0.08)
        self.assertEqual(spans[1][1], 2)
        self.assertLessEqual(spans[0][1], spans[1][0])

    def test_never_accelerate_a_pause_between_voices_as_if_it_were_speech(self):
        lines = [{"text": "我知道了", "start": 0, "end": 0.7},
                 {"text": "那就走吧", "start": 2, "end": 2.76}]
        self.assertEqual(edit.speech_speed(lines), 1.0)
        self.assertLessEqual(edit.speech_speed([dict(lines[0], end=5)]) * edit.FINAL_SPEED, edit.MAX_SPEED)

    def test_short_subtitles_survive_and_never_overlap(self):
        row = {"in": 0, "out": 1.5, "speed": 1.5, "subs": [
            {"start": 0, "end": 0.18, "text": "哎"},
            {"start": 0.16, "end": 0.7, "text": "快看"},
            {"start": 1.22, "end": 1.5, "text": "停"}]}
        events = edit.subtitle_events({"shots": [row, row]})
        self.assertEqual([e[2] for e in events], ["哎", "快看", "停"] * 2)
        for a, b, _ in events:
            self.assertLess(a, b)
        for left, right in zip(events, events[1:]):
            self.assertLessEqual(left[1], right[0])

    def test_dedup_only_for_periodic_repeats(self):
        for diffs, expected in [([0.0] * 24, False), ([0.0, 3.0, 2.0, 5.0] * 6, True)]:
            lit = [100.0] * len(diffs)
            with patch.object(media, "signal", return_value=(diffs, lit, lit)), \
                    patch.object(media, "fps", return_value=24):
                self.assertEqual(media.motion_stats(Path("clip.mp4"))["dedup"], expected)

    def test_trim_stays_on_one_side_of_a_hard_cut(self):
        with redirect_stdout(io.StringIO()) as out:
            # the line ends just past a cut 0.2 s before the clip's end (S08 of a 27 s group): keep the shot, drop the jump
            self.assertEqual(edit.one_side_of_cuts("S08", 0.2, 3.08, [2.875], [1.2, 3.04]), (0.2, 2.875))
            self.assertEqual(edit.one_side_of_cuts("S08", 0.0, 3.0, [0.25], [0.8, 2.5]), (0.25, 3.0))
            self.assertEqual(edit.one_side_of_cuts("S08", 0.0, 3.0, [0.0, 3.0, 4.0], None), (0.0, 3.0))
            self.assertEqual(edit.one_side_of_cuts("S08", 0.0, 3.0, [2.0], None), (0.0, 2.0))
        self.assertIn("inside the line", out.getvalue())

    def test_final_check_reports_a_hard_cut_inside_a_shot(self):
        diffs = [1.0] * 96
        diffs[2 * edit.FPS] = diffs[70] = 40.0  # the edit point at 2 s, and a stray cut at 2.92 s (24 fps) inside S02
        with tempfile.TemporaryDirectory() as d:
            p = Project(Path(d))
            write(p.path("edl.json"), {"shots": [{"id": "S01", "in": 0, "out": 2, "speed": 1},
                                                 {"id": "S02", "in": 0, "out": 2, "speed": 1}]})
            lit = [100.0] * len(diffs)
            with patch.object(media, "signal", return_value=(diffs, lit, lit)):
                problems = edit.check_cuts(p, Path("final.mp4"))
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("S02: hard cut inside the shot at 2.92s"))

    def test_only_manual_lines_override_draft(self):
        draft = [{"text": "抬手", "start": 0, "end": 1.1}]
        self.assertEqual(dialogue.lines({"draft_lines": draft}), draft)
        self.assertEqual(dialogue.lines({"draft_lines": draft, "lines": []}), [])
        self.assertEqual(dialogue.lines({"draft_lines": draft, "lines": [{"text": "停手"}]}), [{"text": "停手"}])


class SpeechSpeedTest(unittest.TestCase):
    def test_a_short_shout_keeps_its_delivery(self):
        slow = [{"text": "坐稳了！", "start": 1.1, "end": 2.2}]
        self.assertEqual(edit.speech_speed(slow), 1.0)
        # the same pace in a spoken sentence is sped up
        self.assertGreater(edit.speech_speed([{"text": "坐稳了吗我们走", "start": 0.0, "end": 2.6}]), 1.0)
        # a shot with a shout and a sentence takes its pace from the sentence alone
        both = slow + [{"text": "木头只够搭帐篷", "start": 2.5, "end": 3.9}]
        self.assertEqual(edit.speech_speed(both), edit.speech_speed(both[1:]))


class AlignLinesTest(unittest.TestCase):
    @staticmethod
    def chars(text: str, start: float = 0.2, step: float = 0.2):
        return [{"text": ch, "start": round(start + k * step, 2), "end": round(start + (k + 1) * step, 2)}
                for k, ch in enumerate(text)]

    def test_a_misheard_last_word_still_ends_where_the_voice_does(self):
        self.assertEqual(listen.align_lines(["坐稳了！"], self.chars("坐稳啦")), [(0.2, 0.8)])
        self.assertEqual(listen.align_lines(["无尽冬日", "开砍！"], self.chars("无尽冬日开卡")), [(0.2, 1.0), (1.0, 1.4)])

    def test_heard_words_between_two_lines_belong_to_neither(self):
        # 嗯 is heard between the lines and in no script line: neither line takes it
        self.assertEqual(listen.align_lines(["走吧", "快点"], self.chars("走吧嗯快点")), [(0.2, 0.6), (0.8, 1.2)])
        # a stretch misheard across two lines is not split between them
        self.assertEqual(listen.align_lines(["走吧", "快点"], self.chars("走八怪点")), [(0.2, 0.4), (0.8, 1.0)])


class LocalReviewTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name))
        self.shot = {"id": "S01", "seconds": 2, "dialogue": [{"who": "extra", "line": "无尽冬日"}], "music": "silence"}
        self.clip = self.p.path("clips", "S01.mp4")
        self.clip.parent.mkdir()
        self.clip.write_bytes(b"first")
        self.qa = self.clip.with_suffix(".qa.json")
        write(self.p.path("script.json"), {"shots": [self.shot]})
        write(self.p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60})
        self.mock_media("probe", return_value={"format": {"duration": "3"}})
        self.sheet = self.mock_media("sheet", side_effect=lambda src, dst, **kw: dst.touch())
        self.audio = self.mock_media("audio_proxy", side_effect=lambda src, dst, **kw: dst.touch() or dst)
        self.levels = self.mock_media("energy", return_value=[-90] * 4 + [-14] * 70 + [-90] * 76)
        self.mock_media("motion_stats", return_value={"start": 0.4, "end": 2.8, "dedup": False, "fps": 24})

    def mock_media(self, name, **kw):
        mock = patch.object(media, name, **kw)
        self.addCleanup(mock.stop)
        return mock.start()

    def test_prepare_is_local_and_reruns_are_cheap(self):
        qa = dialogue.prepare(self.p, self.shot)
        self.assertNotIn("lines", qa)
        self.assertIsNone(qa["matches_script"])
        self.assertEqual(dialogue.status(qa), "待听")
        self.assertEqual(qa["draft_lines"][0]["start"], 0.08)
        self.assertEqual(dialogue.prepare(self.p, self.shot), qa)
        self.sheet.assert_called_once()
        self.audio.assert_called_once()

    def test_silent_video_and_silent_audio_are_distinct(self):
        self.levels.return_value = [-120] * 150
        quiet = dialogue.prepare(self.p, self.shot)
        self.assertEqual(dialogue.status(quiet), "近静音")
        self.assertFalse(dialogue.lines(quiet))
        self.audio.side_effect = None
        self.audio.return_value = None
        missing = dialogue.prepare(self.p, self.shot, force=True)
        self.assertEqual(dialogue.status(missing), "无音轨")
        self.assertFalse(dialogue.lines(missing))
        self.assertIsNone(missing["matches_script"])

    def test_no_scripted_lines_still_get_listening_material(self):
        qa = dialogue.prepare(self.p, dict(self.shot, dialogue=[]))
        self.assertTrue(self.p.path(qa["audio"]).exists())
        self.assertEqual(qa["draft_lines"], [])
        self.assertEqual(dialogue.status(qa), "待听")

    def test_reviewed_text_survives_refresh_but_not_a_new_take(self):
        qa = dialogue.prepare(self.p, self.shot)
        actual = [{"text": "快过来", "start": 0.2, "end": 1.32}]
        write(self.qa, dict(qa, lines=actual, matches_script=False, audio_issues=["改词"]))
        refreshed = dialogue.prepare(self.p, self.shot, force=True)
        self.assertEqual(refreshed["lines"], actual)
        self.assertEqual(dialogue.status(refreshed), "有差异")
        self.clip.write_bytes(b"replacement")
        updated = dialogue.prepare(self.p, self.shot)
        self.assertNotIn("lines", updated)
        self.assertEqual(dialogue.status(updated), "待听")

    def test_script_changes_refresh_the_draft_not_the_media(self):
        qa = dialogue.prepare(self.p, self.shot)
        write(self.qa, dict(qa, matches_script=True))
        self.shot["dialogue"][0]["line"] = "改了台词"
        refreshed = dialogue.prepare(self.p, self.shot)
        self.assertEqual(refreshed["draft_lines"][0]["text"], "改了台词")
        self.assertIsNone(refreshed["matches_script"])
        self.audio.assert_called_once()

    def test_edl_keeps_early_voice_even_on_a_held_frame(self):
        edl = edit.build_edl(self.p)
        row = edl["shots"][0]
        self.assertLess(row["in"], 0.08)
        self.assertGreater(row["out"], 1.48)
        self.assertEqual(row["qa"]["status"], "待听")
        self.assertIn("无尽冬日", row["subs"][0]["text"])

    def test_existing_hand_edited_times_are_not_realigned(self):
        actual = [{"text": "机位二", "start": 0.8, "end": 1.4}]
        write(self.qa, dict(dialogue.prepare(self.p, self.shot), lines=actual))
        with redirect_stdout(io.StringIO()):
            row = edit.build_edl(self.p)["shots"][0]
        self.assertEqual(row["voice"], [0.8, 1.4])
        self.assertEqual(row["subs"][0]["text"], "机位二")

    def test_rejected_text_keeps_speech_until_corrected(self):
        qa = dialogue.prepare(self.p, self.shot)
        write(self.qa, dict(qa, matches_script=False))
        with redirect_stdout(io.StringIO()):
            row = edit.build_edl(self.p)["shots"][0]
        self.assertTrue(edit.has_speech(row))
        self.assertLess(row["in"], 0.08)
        self.assertGreater(row["out"], 1.48)
        self.assertEqual(row["subs"], [])
        self.assertIn("lines", row["qa"]["audio_issues"][0])
        actual = [{"text": "听见了吗", "start": 0.25, "end": 1.25}]
        write(self.qa, dict(qa, matches_script=False, lines=actual))
        with redirect_stdout(io.StringIO()):
            row = edit.build_edl(self.p)["shots"][0]
        self.assertEqual(row["subs"][0]["text"], "听见了吗")
        self.assertEqual(row["qa"]["audio_issues"], [])

    def test_edl_cuts_before_a_hard_cut_near_the_clip_end(self):
        self.mock_media("motion_stats", return_value={"start": 0.4, "end": 3.0, "dedup": False, "fps": 24, "cuts": [2.0]})
        row = edit.build_edl(self.p)["shots"][0]
        self.assertLessEqual(row["out"], 2.0)
        self.assertIn("无尽冬日", row["subs"][0]["text"])

    def test_edl_uses_the_generated_clip_as_it_is(self):
        row = edit.build_edl(self.p)["shots"][0]            # voice ~0.08-1.48 s, motion 0.4-2.8 s
        self.assertAlmostEqual(row["out"], min(2.8, 1.48 + edit.TAIL_KEEP), delta=0.1)   # ends on the last moving frame
        write(self.p.path("script.json"), {"shots": [dict(self.shot, dialogue=[])]})
        with redirect_stdout(io.StringIO()):
            row = edit.build_edl(self.p)["shots"][0]
        self.assertAlmostEqual(row["in"], 0.4, delta=1 / 24)      # a silent shot keeps every moving frame
        self.assertAlmostEqual(row["out"], 2.8, delta=1 / 24)

    def test_keep_and_speed_override_survive_rebuild(self):
        write(self.p.path("review", "edl_overrides.json"), {"S01": {"keep": [0, 2.75], "speed": 1.05}})
        row = edit.build_edl(self.p)["shots"][0]
        self.assertEqual((row["in"], row["speed"]), (0, 1.26))
        self.assertGreaterEqual(row["out"], 2.75)
