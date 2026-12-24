"""The picture review's measurements: motion bounds on calm takes, signalstats parsing, the stranger rule, a late
vision error, cached hints after a script edit and the line times of the speaker check."""
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boomer.drama import faces, glyphs, listen, look, media
from boomer.drama.project import Project, read, version, write

HAS_FFMPEG = bool(shutil.which(media.FFMPEG) and shutil.which(media.FFPROBE))


def ffmpeg(*args):
    media.run([media.FFMPEG, "-v", "error", "-y", *args])


def face(frame, who, sim, h=120, near=None):
    return {"t": frame / 4, "frame": frame, "box": (10, 10, h, h), "who": who, "near": near or who, "sim": sim,
            "second": 0.1, "print": False}


class HintTest(unittest.TestCase):
    S = {"cast": [{"id": "a", "name": "小胖"}, {"id": "b", "name": "金少"}, {"id": "c", "name": "老板"}]}

    def test_a_scripted_person_without_a_sheet_is_not_a_stranger(self):
        gallery = {"a": [1], "b": [1]}                                   # c has no character sheet
        shot = {"id": "X", "cast": ["a", "c"]}
        both = [f for k in range(6) for f in (face(k, "a", 0.7), face(k, None, 0.1, near="a"))]
        self.assertEqual(look._face_hints(self.S, shot, both, gallery), [])
        # a face beyond the sheetless person is still a stranger
        crowd = both + [face(k, None, 0.12, near="b") for k in (2, 3)]
        hints = look._face_hints(self.S, shot, crowd, gallery)
        self.assertEqual([(h["kind"], h["t"], h["until"]) for h in hints], [("stranger", 0.5, 0.75)])
        self.assertIn("每帧最大的 1 张认不出的脸当作本镜没有定妆照的人", hints[0]["text"])
        # with everyone sheeted the rule is as before
        alone = {"id": "X", "cast": ["a"]}
        self.assertEqual([h["kind"] for h in look._face_hints(self.S, alone, both, gallery)], ["stranger"])

    def test_the_stranger_shown_is_a_face_beyond_the_sheetless_person(self):
        gallery = {"a": [1], "b": [1]}                                   # c has no character sheet
        shot = {"id": "X", "cast": ["a", "c"]}
        # c is the large face in every frame; a small unknown face (a passer-by, a false detection) stands behind
        frames = [f for k in range(6) for f in (face(k, "a", 0.7), face(k, None, 0.14, h=200, near="a"),
                                                face(k, None, 0.12, h=80, near="b"))]
        hints = look._face_hints(self.S, shot, frames, gallery)
        self.assertEqual([h["kind"] for h in hints], ["stranger"])
        self.assertEqual(hints[0]["face"]["box"][3], 80)
        self.assertIn("最高 0.12", hints[0]["text"])

    def test_a_sheetless_person_who_half_matches_a_sheet_is_never_the_surplus_face(self):
        gallery = {"a": [1], "b": [1]}
        shot = {"id": "X", "cast": ["a", "c"]}
        # c scores 0.35 against a sheet (not a stranger), a real stranger stands behind
        frames = [f for k in range(6) for f in (face(k, "a", 0.7), face(k, None, 0.35, h=200, near="b"),
                                                face(k, None, 0.10, h=100, near="b"))]
        hints = look._face_hints(self.S, shot, frames, gallery)
        self.assertEqual([(h["kind"], h["face"]["box"][3]) for h in hints], [("stranger", 100)])
        # without the stranger the surplus face is still the one beyond c
        frames = [f for k in range(6) for f in (face(k, "a", 0.7), face(k, None, 0.35, h=200, near="b"),
                                                face(k, None, 0.36, h=100, near="b"))]
        hints = look._face_hints(self.S, shot, frames, gallery)
        self.assertEqual([(h["kind"], h["face"]["box"][3]) for h in hints], [("count", 100)])

    def test_an_off_screen_line_raises_no_speaker_hint(self):
        shot = {"id": "X", "cast": ["a"], "dialogue": [{"who": "b", "line": "这也太小了吧"}]}
        line = [{"start": 0.0, "end": 2.0}]
        motion = {"a": [(t / 4, 0.5) for t in range(8)], "b": [(t / 4, 0.1) for t in range(8)]}
        self.assertEqual(look._speaker_hints(self.S, shot, line, motion), [])
        self.assertEqual([h["kind"] for h in look._speaker_hints(self.S, dict(shot, cast=["a", "b"]), line, motion)],
                         ["speaker"])

    def test_speaker_check_pairs_heard_times_or_else_the_draft_with_the_script(self):
        shot = {"id": "X", "dialogue": [{"who": "a", "line": "开门"}, {"who": "b", "line": "快走"}]}
        draft = [{"who": "a", "text": "开门", "start": 0.2, "end": 1.0}, {"who": "b", "text": "快走", "start": 1.1, "end": 2.0}]
        times = [{"who": "a", "text": "开门", "start": 0.3, "end": 0.9}, {"who": "b", "text": "快走", "start": 1.2, "end": 1.8}]
        phrases = [{"text": "开", "start": 0.3, "end": 0.5}, {"text": "门", "start": 0.6, "end": 0.9},
                   {"text": "快走", "start": 1.2, "end": 1.8}]
        self.assertEqual(look._speaker_lines({"draft_lines": draft}, shot), draft)          # nobody listened yet
        self.assertEqual(look._speaker_lines({"draft_lines": draft, "lines": times}, shot), times)
        # "lines": "asr" heard three phrases for two lines: they cannot be paired, the draft can
        self.assertEqual(look._speaker_lines({"draft_lines": draft, "lines": phrases}, shot), draft)
        self.assertEqual(look._speaker_lines({"draft_lines": draft, "lines": []}, shot), [])  # heard no line
        self.assertEqual(look._speaker_lines({"draft_lines": []}, shot), [])                  # a silent take


@unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg and ffprobe")
class SignalTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_small_differences_printed_in_exponent_form(self):
        self.assertEqual(media._stat("lavfi.signalstats.YDIF=8.68056e-05\nlavfi.signalstats.YDIF=0\n"
                                     "lavfi.signalstats.YDIF=1.5E+01\n", "YDIF"), [8.68056e-05, 0.0, 15.0])
        # one pixel one level brighter, moving across an otherwise frozen picture
        clip = self.dir / "tiny.mkv"
        ffmpeg("-f", "lavfi", "-i", "color=c=0x808080:s=320x180:r=24:d=1,format=gray,"
               "geq=lum='if(eq(X\\,N)*eq(Y\\,90)\\,129\\,128)'", "-c:v", "ffv1", clip)
        diffs, levels, spreads = media.signal(clip, spread=True)
        self.assertEqual(len(diffs), 24)
        self.assertLess(max(diffs), 1e-3)
        self.assertAlmostEqual(diffs[1], 2 / (320 * 180), places=7)
        self.assertEqual((round(levels[1]), spreads[1]), (128, 1.0))

    def test_crop_measures_the_top_of_the_frame_only(self):
        # the top stays still while a band at the bottom (where captions and overlays sit) blinks every frame
        clip = self.dir / "band.mkv"
        ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=320x180:r=24:d=1,format=gray,"
               "geq=lum='if(gt(Y\\,140)*eq(mod(N\\,2)\\,1)\\,235\\,60)'", "-c:v", "ffv1", clip)
        whole, _ = media.signal(clip)
        top, levels, spreads = media.signal(clip, spread=True, crop=0.6)
        self.assertGreater(min(whole[1:]), 10)
        self.assertEqual((len(top), max(top)), (24, 0.0))
        self.assertEqual((round(min(levels)), round(max(levels)), max(spreads)), (60, 60, 0.0))
        self.assertEqual(media.signal(clip, crop=1.0), media.signal(clip))
        for bad in (0, 1.5, -0.2):
            with self.subTest(crop=bad), self.assertRaises(ValueError):
                media.signal(clip, crop=bad)

    def test_motion_bounds_take_in_calm_motion_and_leave_out_held_frames(self):
        # a box drifting slowly (frame differences 0.2-0.6, like a calm talking take), a fast move in the middle,
        # the slow drift again, and the picture held 0.5 s before and 1 s after
        clip = self.dir / "calm.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=gray:s=640x360:r=24:d=3[bg];color=white:s=160x200:r=24:d=3[box];"
               "[bg][box]overlay=x='if(lt(t\\,1)\\,60+40*t\\,if(lt(t\\,2)\\,100+240*(t-1)\\,340+40*(t-2)))':y=80,"
               "tpad=start_mode=clone:start_duration=0.5:stop_mode=clone:stop_duration=1",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", clip)
        diffs, _ = media.signal(clip)
        calm = [d for d in diffs[14:30] if d > 0.01]
        self.assertTrue(calm and media.MOVING_DIFF <= min(calm) and max(calm) < 0.6, calm)
        stats = media.motion_stats(clip)
        self.assertAlmostEqual(stats["start"], 0.5, delta=0.1)
        self.assertAlmostEqual(stats["end"], 3.5, delta=0.1)


@unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg and ffprobe")
class PrepareTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "看片 test")
        self.clip = self.p.path("clips", "S01.mp4")
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:d=1.5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               self.clip)
        from PIL import Image
        assets = []
        for who in ("a", "b"):
            sheet = self.p.path("assets", f"{who}.png")
            sheet.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (100, 200), "#888").save(sheet)
            assets.append({"id": who, "path": str(sheet)})
        write(self.p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60, "assets": assets})
        self.shot = {"id": "S01", "seconds": 1.5, "shot": "双人全景", "location": "L", "cast": ["a", "b"],
                     "dialogue": [{"who": "a", "line": "开门"}]}
        self.save()

    def save(self, **cast_names):
        cast = [{"id": w, "name": cast_names.get(w, w), "asset": w} for w in ("a", "b")]
        write(self.p.path("script.json"), {"cast": cast, "shots": [self.shot]})

    def qa(self, **fields):
        write(self.clip.with_suffix(".qa.json"), {"source": version(self.clip), "audio": None,
                                                  "draft_lines": [{"who": "a", "text": "开门", "start": 0.2,
                                                                   "end": 1.2}], **fields})

    def test_a_shot_of_two_passes_only_with_both_counted(self):
        write(look.record_path(self.p, "S01"), {"source": version(self.clip), "shown": version(self.clip), "hints": []})
        self.qa(audio=None)
        for update, why in (({"picture_ok": True}, "数过人"), (True, "数过人"), ({"picture_ok": True, "seen": ["a"]}, "没看到b"),
                            ({"picture_ok": True, "seen": ["a", "x"]}, "cast ids"),
                            ({"picture_ok": True, "seen": ["a", "b"]}, "穿模"),
                            ({"picture_ok": True, "seen": ["a", "b"], "touch": []}, "touch is a list")):
            with self.subTest(update=update), self.assertRaisesRegex(ValueError, why):
                listen.note(self.p, {"S01": update})
        with redirect_stdout(io.StringIO()):
            listen.note(self.p, {"S01": {"picture_issues": ["b 不见了"], "seen": ["a"]}})
            listen.note(self.p, {"S01": {"picture_ok": True, "seen": ["a", "b"], "touch": ["a 的手按在门外侧"]}})
        rec = read(look.record_path(self.p, "S01"))
        self.assertEqual((rec["seen"], rec["touch"]), (["a", "b"], ["a 的手按在门外侧"]))

    def test_a_thing_that_pops_up_is_drawn_large(self):
        ffmpeg("-f", "lavfi", "-i", "color=gray:s=360x640:r=24:d=2[bg];color=orange:s=80x80:r=24:d=2[box];"
               "[bg][box]overlay=x=200:y=300:enable='gte(t,1)'", "-c:v", "libx264", "-pix_fmt", "yuv420p", self.clip)
        spots = look.sudden(self.clip)
        self.assertEqual(len(spots), 1)
        self.assertAlmostEqual(spots[0]["t"], 1.0, delta=0.15)
        x, y, w, h = spots[0]["box"]
        self.assertTrue(x < 240 / 360 < x + w and y < 340 / 640 < y + h, spots)
        with patch.object(look, "draw_rows", wraps=look.draw_rows) as drawn:
            look.prepare(self.p, self.shot)
        self.assertTrue(any("查穿模" in title and cells for title, cells in drawn.call_args.args[0]))
        ffmpeg("-f", "lavfi", "-i", "color=gray:s=360x640:r=24:d=1", "-c:v", "libx264", self.clip)
        self.assertEqual(look.sudden(self.clip), [])

    def test_the_film_board_shows_every_shot_in_order(self):
        with patch.object(look, "draw_rows", wraps=look.draw_rows) as drawn:
            self.assertTrue(look.film_board(self.p, self.p.script()).is_file())
        self.assertEqual([label for _, label in drawn.call_args.args[0][0][1]], ["S01 a、b", "结尾"])

    def test_fewer_faces_than_people_and_someone_gone_are_pointed_out(self):
        def frames(*who):
            return {k: [{"who": w, "t": k / 4} for w in ws] for k, ws in enumerate(who)}
        kinds = lambda *who: [h["kind"] for h in look._fewer_hints({}, ["a", "b"], frames(*who))]
        self.assertEqual(kinds(*["ab"] * 8), [])
        self.assertEqual(kinds(*["a"] * 8), ["fewer"])
        self.assertEqual(kinds(*["ab"] * 4, *["a"] * 6), ["gone"])
        self.assertEqual(kinds(*["ab"] * 6, *["a"] * 2), [])                # only just turned away

    def test_a_late_vision_error_drops_the_hints_made_before_it(self):
        import numpy as np
        samples = [(k / 4, np.zeros((360, 640, 3), np.uint8)) for k in range(4)]
        subtitle = {"t": 0.5, "until": 0.75, "box": (200, 300, 240, 30), "subtitle": True, "frame": 3, "score": 0.95}
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(faces, "gallery", return_value=({"a": [1], "b": [1]}, [])), \
                patch.object(faces, "frames", return_value=samples), patch.object(faces, "scan", return_value=[]), \
                patch.object(glyphs, "scan", return_value=[subtitle]), \
                patch.object(look, "_face_hints", side_effect=RuntimeError("model error")):
            rec = look.prepare(self.p, self.shot)
        self.assertTrue(rec["vision"].startswith("failed"))
        self.assertNotIn("subtitle", [h["kind"] for h in rec["hints"]])
        self.assertIn("vision", [h["kind"] for h in rec["hints"]])
        self.assertTrue(self.p.path(rec["board"]).is_file())
        self.assertEqual(read(look.record_path(self.p, "S01"))["source"], version(self.clip))

    def test_a_failed_detection_is_not_retried_while_its_models_failed_to_load_in_this_run(self):
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(faces, "gallery", side_effect=RuntimeError("download failed")):
            rec = look.prepare(self.p, self.shot)
        self.assertEqual(rec["inputs"]["vision"], "failed")
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), patch.dict(faces._FAILED, {"yunet": "offline"}), \
                patch.object(media, "signal", wraps=media.signal) as signal:
            self.assertEqual(look.prepare(self.p, self.shot), rec)
            signal.assert_not_called()
        # in a later run (no failed download known) the take is measured again
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), patch.dict(faces._FAILED, clear=True), \
                patch.object(faces, "gallery", side_effect=RuntimeError("still failing")), \
                patch.object(media, "signal", wraps=media.signal) as signal:
            look.prepare(self.p, self.shot)
            self.assertTrue(signal.called)

    def test_a_cut_with_no_hard_cut_names_where_the_take_was_split(self):
        write(self.p.path("clips", "groups", "S01-S02.json"),
              {"planned": [[0.0, 4.0], [4.0, 8.0]], "cuts": [{"cut": 1, "planned": 4.0, "found": None}]})
        write(self.clip.with_suffix(".src.json"), {"group": "S01-S02", "index": 0, "of": 2, "start": 0.0, "end": 5.4})
        hints = [h for h in look._plan_hints(self.p, "S01", 5.4) if h["kind"] == "split"]
        self.assertEqual(len(hints), 1)
        self.assertIn("在组片段的 5.40s 切开（计划 4.00s）", hints[0]["text"])
        self.assertIn("clips/groups/S01-S02.mp4", hints[0]["text"])

    def test_a_checksum_failure_counts_as_a_failed_model_for_the_run(self):
        model = self.p.path("vision", "bad.onnx")
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_bytes(b"<html>rate limited</html>")         # a proxy's error page saved as the model
        with patch.dict(faces._FAILED, clear=True), patch.dict(os.environ, {"VIDEO_BOOMER_VISION_DIR": str(model.parent)}), \
                patch.dict(faces.MODELS, {"bad": ("bad.onnx", "http://example.invalid/bad.onnx", "0" * 64)}):
            with self.assertRaises(ValueError):
                faces.model_path("bad")
            self.assertIn("bad", faces._FAILED)
            with self.assertRaisesRegex(RuntimeError, "could not be loaded earlier in this run"):
                faces.model_path("bad")

    def test_script_text_the_hints_read_measures_the_take_again(self):
        look.prepare(self.p, self.shot)
        edits = [dict(self.shot, shot="双人近景"), dict(self.shot, background="门口排队的路人"),
                 dict(self.shot, dialogue=[{"who": "b", "line": "开门"}])]
        with patch.object(look, "_motion_hints", wraps=look._motion_hints) as measured:
            look.prepare(self.p, self.shot)
            self.assertEqual(measured.call_count, 0)                      # nothing changed: the record is reused
            for k, shot in enumerate(edits, 1):
                self.shot = shot
                self.save()
                look.prepare(self.p, shot)
                self.assertEqual(measured.call_count, k, shot)
            self.save(a="小胖")                                           # names are printed in the hints
            look.prepare(self.p, self.shot)
            self.assertEqual(measured.call_count, len(edits) + 1)

    def test_speaker_check_runs_on_draft_times_until_heard_times_pair_with_the_script(self):
        windows = []

        def mouths(clip, spans, gallery, prints=()):
            windows.append(spans)
            a, b = spans[0]
            series = [a + (b - a) * k / 11 for k in range(12)]
            return {"a": [(t, 0.1) for t in series], "b": [(t, 0.4) for t in series]}

        def speaker():
            rec = look.prepare(self.p, self.shot)
            return [(h["t"], h["until"]) for h in rec["hints"] if h["kind"] == "speaker"]

        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(faces, "gallery", return_value=({"a": [1], "b": [1]}, [])), \
                patch.object(faces, "frames", return_value=[]), patch.object(faces, "mouths", side_effect=mouths):
            self.qa()
            self.assertEqual(speaker(), [(0.2, 1.2)])                      # before anyone listened: the draft
            # the listener kept the heard phrases ("lines": "asr"), two for the one scripted line: the draft hint stays
            self.qa(lines=[{"text": "开", "start": 0.3, "end": 0.6}, {"text": "门", "start": 0.7, "end": 1.0}])
            self.assertEqual(speaker(), [(0.2, 1.2)])
            self.qa(lines=[{"who": "a", "text": "开门", "start": 0.3, "end": 1.0}])   # heard times, one per line
            self.assertEqual(speaker(), [(0.3, 1.0)])
            self.qa(lines=[])                                              # nobody speaks in this take
            self.assertEqual(speaker(), [])
        self.assertEqual(windows, [[(0.2, 1.2)], [(0.3, 1.0)]])


if __name__ == "__main__":
    unittest.main()
