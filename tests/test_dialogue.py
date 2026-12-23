import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boomer.drama import dialogue, edit, listen, media
from boomer.drama.project import Project, read, write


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

    def test_only_a_short_stray_piece_at_an_end_is_cut_off(self):
        with redirect_stdout(io.StringIO()) as out:
            # the line ends just past a cut 0.2 s before the clip's end (S08 of a 27 s group): keep the shot, drop the jump
            self.assertEqual(edit.off_stray_ends("S08", 0.2, 3.08, [2.875], [1.2, 3.04]), (0.2, 2.875))
            self.assertEqual(edit.off_stray_ends("S08", 0.0, 3.0, [0.25], [0.8, 2.5]), (0.25, 3.0))
            self.assertEqual(edit.off_stray_ends("S08", 0.0, 3.0, [0.0, 3.0, 4.0], None), (0.0, 3.0))
            self.assertEqual(edit.off_stray_ends("S08", 0.0, 3.0, [2.0], None), (0.0, 2.0))
            self.assertEqual(edit.off_stray_ends("S08", 0.0, 6.0, [0.5, 3.0, 5.5], None), (0.5, 5.5))   # deeper: left alone
            self.assertEqual(edit.off_stray_ends("S08", 0.0, 6.0, [0.9], [0.1, 0.8]), (0.0, 6.0))       # it holds the line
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


class SubtitleTextTest(unittest.TestCase):
    def test_a_line_breaks_between_its_sentences(self):
        self.assertEqual(edit.subtitle_parts("可恶……又被骗了！走，砍树去！", 16), ["可恶 又被骗了", "走 砍树去"])
        self.assertEqual(edit.subtitle_parts("咱的房子呢？", 16), ["咱的房子呢"])
        self.assertEqual(edit.subtitle_parts("“好兄弟！”", 16), ["好兄弟"])
        self.assertEqual(edit.subtitle_parts("……", 16), [])

    def test_no_part_is_longer_than_the_line_allows_and_no_word_is_lost(self):
        text = "想住木屋，伐木场还得多派几个人才行，不然今年冬天咱们全都得睡在外面的雪地里面！"
        for limit in (11, 16):
            parts = edit.subtitle_parts(text, limit)
            self.assertLessEqual(max(map(len, parts)), limit)
            self.assertEqual("".join(parts).replace(" ", ""), text.replace("，", "").replace("！", ""))

    def test_numbers_stay_whole(self):
        self.assertEqual(edit.clean_text("一共3.5吨，1,000块，1:30开工。"), "一共3.5吨 1,000块 1:30开工")
        for part in edit.split_line("今年一共领到了12345678块木头", 11):
            self.assertTrue("12345678" in part or not any(ch.isdigit() for ch in part), part)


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

    def hear(self, *words: tuple[str, float, float]) -> None:
        """Write what `listen` heard in the current take: each word's characters spread evenly over its time."""
        chars = [{"text": ch, "start": a + (b - a) * k / len(w), "end": a + (b - a) * (k + 1) / len(w)}
                 for w, a, b in words for k, ch in enumerate(w)]
        write(self.p.path("clips", "S01.asr.json"), {"source": dialogue.prepare(self.p, self.shot)["source"], "chars": chars})

    def test_subtitles_follow_the_words_that_were_heard_not_the_noise(self):
        # noise from 0.08 s; the line is spoken at 0.9-1.3 s, waits, and ends at 2.1 s
        self.assertAlmostEqual(edit.build_edl(self.p)["shots"][0]["subs"][0]["start"], 0.0, delta=0.05)
        self.hear(("无尽", 0.9, 1.3), ("冬日", 1.7, 2.1))
        edl = edit.build_edl(self.p)
        row = edl["shots"][0]
        self.assertEqual([(x["text"], x["start"], x["end"]) for x in row["subs"]], [("无尽冬日", 0.8, 2.25)])
        self.assertEqual(row["qa"]["speech_seconds"], 0.8)              # the wait in the middle is not talking
        self.assertEqual(row["shot_speed"], 1.0)
        self.assertGreaterEqual(row["voice"][0], 0.9 - edit.WORD_EDGE)  # the noise before the line is not voice
        self.assertEqual(edit.stale_reasons(self.p, edl), [])
        self.hear(("无尽冬日", 0.5, 1.3))
        self.assertEqual(edit.stale_reasons(self.p, edl), ["S01 的听审或看片记录变了"])

    def test_heard_times_of_another_take_or_another_line_are_not_used(self):
        self.hear(("快去那边看看", 0.9, 2.1))
        self.assertIsNone(dialogue.heard_lines(self.shot, dialogue.heard(self.p, "S01", dialogue.prepare(self.p, self.shot))))
        self.hear(("无尽冬日", 0.9, 2.1))
        self.clip.write_bytes(b"replacement")
        self.assertEqual(dialogue.heard(self.p, "S01", dialogue.prepare(self.p, self.shot)), [])

    def test_a_split_line_changes_when_the_next_part_is_spoken(self):
        self.shot["dialogue"][0]["line"] = "可恶，又被骗了！走，砍树去！"
        write(self.p.path("script.json"), {"shots": [self.shot]})
        self.hear(("可恶又被骗了", 0.2, 0.9), ("走砍树去", 1.8, 2.3))
        row = edit.build_edl(self.p)["shots"][0]
        self.assertEqual([x["text"] for x in row["subs"]], ["可恶 又被骗了", "走 砍树去"])
        self.assertAlmostEqual(row["subs"][1]["start"], 1.75, delta=0.02)

    def test_a_verdict_says_back_the_hints_it_passes_over_and_lines_it_cannot_place(self):
        source = dialogue.prepare(self.p, self.shot)["source"]
        look_file = self.p.path("clips", "S01.look.json")
        write(look_file, {"source": source, "shown": source, "hints": [{"t": 1, "kind": "extra", "text": "多出一个人：看是谁"}]})
        self.hear(("嗯嗯", 0.5, 0.8))
        with redirect_stdout(io.StringIO()) as out:
            listen.note(self.p, {"S01": True})
        self.assertIn("按没问题处理的自动提示：多出一个人", out.getvalue())
        self.assertIn("用 times 写明", out.getvalue())
        self.hear(("无尽冬日", 0.5, 1.3))
        with redirect_stdout(io.StringIO()) as out:
            listen.note(self.p, {"S01": {"matches_script": True}})
        self.assertNotIn("提示", out.getvalue())
        self.assertNotIn("times", out.getvalue())

    def test_a_subtitle_neither_scripted_nor_heard_is_refused(self):
        self.hear(("无尽冬日啊", 0.5, 1.3))
        line = lambda text, a=0.5, b=1.3: {"S01": {"matches_script": False, "lines": [{"text": text, "start": a, "end": b}]}}
        with self.assertRaisesRegex(ValueError, "无尽东日.*都对不上"):
            listen.note(self.p, line("无尽东日"))
        for text in ("无尽冬日！", "无尽冬日啊"):                                 # the script's words, or the heard ones
            with redirect_stdout(io.StringIO()):
                listen.note(self.p, line(text))
        with redirect_stdout(io.StringIO()) as out:
            listen.note(self.p, line("无尽冬日啊", 0.5, 2.2))
        self.assertIn("字幕核对：「无尽冬日啊」记在 0.50–2.20s", out.getvalue())
        self.assertEqual(edit.subtitle_doubts(self.p, edit.build_edl(self.p)), ["S01 字幕「无尽冬日啊」，脚本「无尽冬日」"])
        odd = line("无尽东日")
        odd["S01"]["text_checked"] = True
        with redirect_stdout(io.StringIO()):
            listen.note(self.p, odd)
        self.assertNotIn("text_checked", read(self.p.path("clips", "S01.qa.json")))

    def test_a_misspelt_override_is_an_error(self):
        for bad, word in (({"S9": {"in": 1}}, "S9"), ({"S01": {"int": 1}}, "int"), ({"S01": 1.2}, "S01")):
            write(self.p.path("review", "edl_overrides.json"), bad)
            with self.assertRaisesRegex(ValueError, word):
                edit.build_edl(self.p)

    def test_keep_and_speed_override_survive_rebuild(self):
        write(self.p.path("review", "edl_overrides.json"), {"S01": {"keep": [0, 2.75], "speed": 1.05}})
        row = edit.build_edl(self.p)["shots"][0]
        self.assertEqual((row["in"], row["speed"]), (0, round(1.05 * edit.FINAL_SPEED, 4)))
        self.assertGreaterEqual(row["out"], 2.75)
