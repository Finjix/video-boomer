"""Relay frames and what a take is given when they cannot be used: synthetic clips, a mocked Lumos."""
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from boomer.drama import look, media, render
from boomer.drama.project import Project, read, write


def ffmpeg(*args):
    media.run([media.FFMPEG, "-v", "error", "-y", *args])


def record(vision=False, *hints):
    """A picture-review record as look.prepare returns it."""
    return {"inputs": {"vision": vision}, "hints": [dict(zip(("kind", "t", "until"), h)) for h in hints]}


@unittest.skipUnless(shutil.which(media.FFMPEG) and shutil.which(media.FFPROBE), "requires ffmpeg and ffprobe")
class RelayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.media = Path(folder.name)
        cls.moving, cls.still, cls.tail = (cls.media / f"{n}.mp4" for n in ("moving", "still", "tail"))
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               cls.moving)
        ffmpeg("-f", "lavfi", "-i", "color=orange:size=640x360:rate=24:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               cls.still)
        # a model cut three frames before the end: the last stretch is shorter than the cut margins
        ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:d=3.875[a];"
               "mandelbrot=size=640x360:rate=24,trim=duration=0.125[b];[a][b]concat=n=2:v=1:a=0",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", cls.tail)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "relay")
        write(self.p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60})
        self.cast = [{"id": "a", "name": "甲", "look_zh": "穿棕大衣的男人"},
                     {"id": "b", "name": "乙", "look_zh": "穿白羽绒服的年轻人"}]
        self.locations = [{"id": "M", "place": "营地", "stage": {"marks": [{"item": "树", "x": 0.5, "z": 0.5}]}},
                          {"id": "L", "place": "湖边"}]
        self.shots = [{"id": "S00", "seconds": 4, "location": "M", "shot": "全景", "cast": ["a"]},
                      {"id": "S01", "seconds": 4, "location": "L", "shot": "远景", "cast": []},
                      {"id": "S02", "seconds": 3, "location": "L", "shot": "中景", "cast": ["a"], "solo": True}]
        self.script()

    def script(self):
        write(self.p.path("script.json"), {"cast": self.cast, "locations": self.locations, "shots": self.shots})
        return self.p.script()

    def clip(self, sid, src):
        dst = self.p.path("clips", f"{sid}.mp4")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        return dst

    def note(self, sid, which):
        return read(render.relay_path(self.p, sid, which).with_suffix(".json"))

    # ------------------------------------------------------------ render-5: never past the last frame

    def test_end_moments_stop_at_the_last_frame_and_a_frame_past_it_is_skipped(self):
        clip = self.clip("S00", self.tail)
        stats = media.motion_stats(clip)
        last = min(media.duration(clip), stats["end"]) - 1 / stats["fps"]
        # a doubtful hint over the main stretch puts the short last stretch first
        rec = record(False, ("worn", 0.0, 3.6))
        times = render._moments(self.p, "S00", "end", clip, rec)
        self.assertTrue(times)
        self.assertLessEqual(max(times), last + 1e-6)
        if stats["cuts"]:                                        # the model cut is found: its stretch comes first
            self.assertAlmostEqual(times[0], last, delta=0.002)
        with patch.object(render, "_record", return_value=rec):
            path, _ = render.relay_frame(self.p, "S00", "end")
        self.assertTrue(path.is_file())
        self.assertLessEqual(self.note("S00", "end")["t"], last + 1e-6)
        # FFmpeg writes nothing at the clip's end: a clear error, and _pick goes on to the next candidate
        with self.assertRaisesRegex(render.NoFrame, "no frame"):
            render._grab(clip, media.duration(clip), self.p.path("past.png"))
        picked = render._pick(clip, [media.duration(clip) + 1, 2.0], self.p.path("pick.png"))
        self.assertEqual(picked["t"], 2.0)
        self.assertTrue(self.p.path("pick.png").is_file())
        self.assertEqual(list(self.p.dir.glob("*.tmp.png")), [])

    # ------------------------------------------------------------ docs-1: no frame when every candidate has text

    def test_tries_spread_over_the_whole_list_only_for_a_middle_still(self):
        tries = render._tries(list(range(45)), spread=True)
        self.assertEqual(len(tries), render.RELAY_TRIES)
        self.assertEqual(tries[:render.RELAY_FIRST], list(range(render.RELAY_FIRST)))
        self.assertEqual(tries[-1], 44)
        self.assertEqual(tries, sorted(set(tries)))
        self.assertEqual(render._tries([3, 1, 2], spread=True), [3, 1, 2])
        # an end or opening still stays next to the moment asked for: never seconds away, before the shot's change
        self.assertEqual(render._tries(list(range(45)), spread=False), list(range(render.RELAY_TRIES)))

    def test_a_relay_frame_with_text_in_every_candidate_is_left_out(self):
        self.clip("S00", self.moving)
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(render, "_record", return_value=record(True)), \
                patch.object(render, "_drawn_text", return_value=True) as drawn:
            self.assertIsNone(render.relay_frame(self.p, "S00", "end")[0])
            self.assertEqual(drawn.call_count, render.RELAY_TRIES)
            self.assertFalse(render.relay_path(self.p, "S00", "end").exists())
            self.assertIn("底部都有字幕", self.note("S00", "end")["why"])
            images = [render._relay_image(self.p, self.script(), "S00", "end", "last", "M")]
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(render.materialize(self.p, images), [])
            self.assertIn(f"S00: 整镜没有能接的干净画面（试抽的 {render.RELAY_TRIES} 帧底部都有字幕）", out.getvalue())
            # the opening of a solo reshoot is left out the same way
            self.assertIsNone(render.opening_frame(self.p, "S00"))

    def test_a_pick_made_with_detection_is_kept_when_detection_is_off_or_failing(self):
        self.clip("S00", self.moving)
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(render, "_record", return_value=record(True)), \
                patch.object(render, "_drawn_text", side_effect=[True, False]):
            path, _ = render.relay_frame(self.p, "S00", "end")
        first = self.note("S00", "end")
        self.assertEqual(first["check"], "on")
        for vision, env in ((False, "0"), ("failed", "1")):
            with self.subTest(vision=vision), patch.dict(os.environ, {"VIDEO_BOOMER_VISION": env}), \
                    patch.object(render, "_record", return_value=record(vision)), \
                    patch.object(render, "_pick") as pick:
                self.assertEqual(render.relay_frame(self.p, "S00", "end")[0], path)
                pick.assert_not_called()
        self.assertEqual(self.note("S00", "end"), first)
        # a pick made blind is made again once detection runs
        render.relay_path(self.p, "S00", "end").with_suffix(".json").unlink()
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "0"}), patch.object(render, "_record", return_value=record()):
            render.relay_frame(self.p, "S00", "end")
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(render, "_record", return_value=record(True)), \
                patch.object(render, "_drawn_text", return_value=False) as drawn:
            render.relay_frame(self.p, "S00", "end")
            self.assertEqual(drawn.call_count, 1)
        self.assertEqual(self.note("S00", "end")["basis"]["vision"], True)

    def test_a_clean_candidate_far_down_the_list_is_found(self):
        clip = self.clip("S00", self.moving)
        rec = record(True)
        times = render._moments(self.p, "S00", "mid", clip, rec)
        self.assertGreater(len(times), render.RELAY_TRIES)
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), patch.object(render, "_record", return_value=rec), \
                patch.object(render, "_drawn_text", side_effect=[True] * (render.RELAY_TRIES - 1) + [False]):
            path, _ = render.relay_frame(self.p, "S00", "mid")
        self.assertTrue(path.is_file())
        self.assertEqual(self.note("S00", "mid")["t"], times[-1])

    # ------------------------------------------------------------ render-2: the basis of a pick

    def test_a_pick_is_made_again_when_the_picture_review_changes_or_the_check_failed(self):
        self.clip("S00", self.moving)
        with patch.object(render, "_record", return_value=record(False)):
            render.relay_frame(self.p, "S00", "mid")
        first = self.note("S00", "mid")
        self.assertEqual((first["basis"], first["check"]), ({"vision": False, "spans": []}, "off"))
        t = first["t"]
        # detection works now and flags a subtitle over the frame that was picked blind
        seen = record(True, ("subtitle", t - 1, t + 1))
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), patch.object(render, "_record", return_value=seen), \
                patch.object(render, "_drawn_text", return_value=False):
            path, _ = render.relay_frame(self.p, "S00", "mid")
            again = self.note("S00", "mid")
            self.assertTrue(path.is_file())
            self.assertFalse(t - 1.15 <= again["t"] <= t + 1.15)
            self.assertEqual((again["basis"]["vision"], again["basis"]["spans"], again["check"]),
                             (True, [[t - 1, t + 1]], "on"))
            with patch.object(render, "_pick") as pick:
                render.relay_frame(self.p, "S00", "mid")       # same clip, same basis: kept
            pick.assert_not_called()
        # a text check that could not run takes the frame unchecked and is tried again next time
        doubt = record(True, ("extra", 0.0, 1.0))
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), patch.object(render, "_record", return_value=doubt):
            with patch.object(render, "_drawn_text", side_effect=OSError("model missing")), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertIsNotNone(render.relay_frame(self.p, "S00", "mid")[0])
            self.assertTrue(self.note("S00", "mid")["check"].startswith("failed: OSError"))
            self.assertIn("S00: 接力帧的字幕检查没运行（OSError: model missing）", out.getvalue())
            with patch.object(render, "_drawn_text", return_value=False) as drawn:
                render.relay_frame(self.p, "S00", "mid")
            drawn.assert_called()
            self.assertEqual(self.note("S00", "mid")["check"], "on")

    def test_the_note_records_the_real_picture_review(self):
        self.clip("S00", self.moving)
        render.relay_frame(self.p, "S00", "end")                 # tests run with VIDEO_BOOMER_VISION=0
        rec = look.prepare(self.p, self.shots[0])
        self.assertEqual(self.note("S00", "end")["basis"],
                         {"vision": rec["inputs"]["vision"],
                          "spans": [list(x) for x in look.spans(rec, look.AVOID | look.DOUBT)]})
        with patch.object(render, "_pick") as pick:
            self.assertTrue(render.relay_frame(self.p, "S00", "end")[0].is_file())
        pick.assert_not_called()

    # ------------------------------------------------------------ render-1: a take left with no image

    def shoot(self, take):
        api, net = Mock(), Mock()
        api.SEEDANCE_LIMITS = {"images": 30, "image_edge": (300, 6000), "image_aspect": (0.4, 2.5)}
        api.submit_seedance_reference.return_value = {"generation_id": "g"}
        api.result_urls.return_value = ["file"]
        api.upload.side_effect = lambda path, kind: {"id": Path(path).name}
        net.download.side_effect = lambda url, dst, timeout: shutil.copyfile(self.moving, dst)
        s = self.p.script()
        g = next(g for g in render.clip_groups(s) if g["id"] == take)
        with patch.dict(sys.modules, {"lumos_api": SimpleNamespace(lumos=api, net=net)}), \
                redirect_stdout(io.StringIO()) as out:
            try:
                render._shoot(self.p, s, g, False)
                error = None
            except ValueError as e:
                error = e
        return api, out.getvalue(), error

    def test_a_take_whose_relay_frames_all_go_falls_back_to_the_first_shot_for_the_look(self):
        self.clip("S00", self.moving)
        self.clip("S01", self.still)                             # nothing in it may be copied
        planned = render.reference_images(self.p, self.p.script(), [self.shots[2]])
        self.assertEqual([(i["kind"], i["shot"]) for i in planned], [("relay", "S01")])
        api, log, error = self.shoot("S02")
        self.assertIsNone(error)
        self.assertIn("S01: 整镜没有能接的干净画面", log)
        self.assertIn("S02: 要接的画面都不能用，改带 S00 的结尾只作画风参考", log)
        prompt, uploaded = api.submit_seedance_reference.call_args.args
        self.assertEqual(uploaded, [{"id": "S00-end.png"}])
        self.assertIn("[图片1]是前一个镜头的画面：只参考画风、色调和质感，不是这个地点", prompt)
        self.assertEqual(read(self.p.path("clips", "S02.refs.json"))["relay"],
                         {"S00": render._content(self.p.path("clips", "S00.mp4"))})

    def test_a_take_with_no_usable_image_names_the_frames_left_out(self):
        self.clip("S00", self.still)
        self.clip("S01", self.still)
        api, log, error = self.shoot("S02")
        self.assertRegex(str(error), r"S02: no reference image -- 要接的画面都不能用：S01 的接力帧（.+）；S00 的接力帧（.+）。重拍")
        api.submit_seedance_reference.assert_not_called()
        # the film's first shot is never its own fallback, nor one already left out
        s = self.p.script()
        self.assertEqual(render.look_fallback(self.p, s, [self.shots[0]], []), [])
        planned = render.reference_images(self.p, s, [self.shots[1]])
        self.assertEqual([(i["shot"], i["which"]) for i in planned], [("S00", "end")])
        self.assertEqual(render.look_fallback(self.p, s, [self.shots[1]], planned), [])
        self.p.path("clips", "S00.mp4").unlink()
        self.assertEqual(render.look_fallback(self.p, s, [self.shots[2]], []), [])

    # ------------------------------------------------------------ render-6: a shot with no cast

    def test_a_shot_with_no_cast_keeps_everyone_at_the_place_out_of_frame(self):
        self.locations[1]["stage"] = {"marks": [{"who": "a", "x": 0.3, "z": 0.5}, {"who": "b", "x": 0.7, "z": 0.5},
                                                {"item": "炉子", "x": 0.5, "z": 0.2}]}
        self.shots[1].update(shot="特写", video_prompt="炉子上的锅冒热气")
        s = self.script()
        self.assertEqual(render.in_frame(s, s["shots"][1]),
                         "本镜画面里不出现穿棕大衣的男人、穿白羽绒服的年轻人（在画外，不入画）。")
        self.assertEqual(render.in_frame(s, s["shots"][2]), "本镜画面里只有穿棕大衣的男人，穿白羽绒服的年轻人在画外，不入画。")
        self.assertIn("炉子上的锅冒热气。本镜画面里不出现", render.take_prompt(self.p, s, [s["shots"][1]]))
        # a stage with things only, or no stage: nobody to keep out
        self.assertEqual(render.in_frame(s, dict(s["shots"][0], cast=[])), "")
        self.assertEqual(render.in_frame(s, dict(s["shots"][1], location="X")), "")


if __name__ == "__main__":
    unittest.main()
