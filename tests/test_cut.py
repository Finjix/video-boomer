"""The cut: black frames under the overlay, the EDL an export was cut from, x2 segment edges off padding copies,
frame-exact sped-up trims, the hint overlap tolerance and the voice table's extras. Local synthetic media only."""
import io
import os
import shutil
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boomer.drama import __main__ as cli
from boomer.drama import edit, listen, look, media, review, upscale
from boomer.drama.project import Project, read, version, write

HAS_FFMPEG = bool(shutil.which(media.FFMPEG) and shutil.which(media.FFPROBE))


def ffmpeg(*args):
    media.run([media.FFMPEG, "-v", "error", "-y", *args])


def silent(sid: str) -> dict:
    return {"id": sid, "seconds": 3, "location": "L", "dialogue": [], "music": "silence"}


def has_cuda() -> bool:
    try:
        import torch
    except ImportError:
        return False
    return torch.cuda.is_available()


class VoiceTableTest(unittest.TestCase):
    def test_extras_are_told_apart_by_speaker(self):
        def says(*speakers):      # "a" is the cast member, None an extra nobody named, any other name a named extra
            return [{"who": "a", "line": "嗯"} if x == "a" else {"who": "extra", "line": "嗯", **({"speaker": x} if x else {})}
                    for x in speakers]

        s = {"cast": [{"id": "a", "name": "阿明"}],
             "shots": [{"id": sid, "dialogue": says(*who)} for sid, who in (
                 ("S01", ["a"]), ("S03", ["老板"]), ("S05", ["a"]), ("S07", ["小女孩"]), ("S08", ["老板", "小女孩"]),
                 ("S09", ["老板"]), ("S10", [None]), ("S11", [None]), ("S12", ["a", None]))]}
        pitch = {"S01": 150, "S03": 110, "S05": 155, "S07": 320, "S08": 200, "S09": 115, "S10": 260, "S11": 90,
                 "S12": 300}
        heard = {sid: {"phrases": [{"pitch": hz, "suspect": False}]} for sid, hz in pitch.items()}
        # two named extras in one shot are two voices; unnamed extras are nobody in particular, and with a cast
        # member they still make the shot a two-voice one
        self.assertEqual(listen.voices(s, heard), ["阿明：S01 150Hz · S05 155Hz", "老板：S03 110Hz · S09 115Hz"])

    def test_a_voice_far_from_the_persons_other_shots_is_marked(self):
        s = {"cast": [{"id": "a", "name": "阿明"}],
             "shots": [{"id": f"S{k}", "dialogue": [{"who": "a", "line": "嗯"}]} for k in range(1, 5)]}
        heard = {f"S{k}": {"phrases": [{"pitch": hz, "suspect": False}]} for k, hz in enumerate((150, 155, 260, 145), 1)}
        self.assertEqual(listen.voices(s, heard), ["阿明：S1 150Hz · S2 155Hz · S3 260Hz（偏高） · S4 145Hz"])


class JumpCutTest(unittest.TestCase):
    """Whether a cut keeps everyone where they were (the detector's output is given)."""

    def same(self, before: list, after: list) -> bool:
        import numpy as np
        who = {"a": np.array([1.0, 0.0]), "b": np.array([0.0, 1.0])}

        def found(rows):
            return [{"box": box, "feature": who[w]} for w, box in rows]
        with patch("boomer.drama.faces.detect", side_effect=[found(before), found(after)]):
            return review._same_framing(None, None)

    def test_the_same_framing_reads_as_a_jump_and_a_new_one_does_not(self):
        old = [("a", [400, 200, 90, 120])]
        self.assertTrue(self.same(old, [("a", [430, 210, 95, 125])]))
        self.assertFalse(self.same(old, [("a", [400, 200, 150, 200])]))      # closer
        self.assertFalse(self.same(old, [("a", [800, 200, 90, 120])]))       # elsewhere in the frame
        self.assertFalse(self.same(old, [("b", [400, 200, 90, 120])]))       # somebody else
        self.assertFalse(self.same(old, []))
        two = old + [("b", [900, 200, 90, 120])]
        self.assertFalse(self.same(two, [("a", [400, 200, 90, 120]), ("b", [100, 200, 90, 120])]))


@unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg and ffprobe")
class CutTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def project(self, shots: list[dict], aspect: str = "16:9", name: str = "剪辑 test") -> Project:
        p = Project(self.root / name)
        write(p.path("brief.json"), {"aspect": aspect, "max_seconds": 60})
        write(p.path("script.json"), {"title": "示例", "shots": shots, "locations": [
            {"id": "L", "place": "测试间", "stage": {"marks": [{"item": "桌", "x": 0.5, "z": 0.5}]}}]})
        p.path("clips").mkdir(parents=True, exist_ok=True)
        return p

    def cut(self, p: Project, overrides: dict | None = None) -> tuple[dict, Path]:
        if overrides is not None:
            write(p.path("review", "edl_overrides.json"), overrides)
        with redirect_stdout(io.StringIO()):
            edl = edit.build_edl(p)
            return edl, edit.render(p)

    def test_black_frames_at_a_cut_are_seen_under_the_overlay(self):
        for aspect, size in (("16:9", "1280x720"), ("9:16", "720x1280")):
            with self.subTest(aspect=aspect):
                p = self.project([silent("S01"), silent("S02")], aspect, name=aspect.replace(":", "x"))
                ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24:d=2[a];color=black:size={size}:rate=24:d=0.6[b];"
                       "[a][b]concat=n=2:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", p.path("clips", "S01.mp4"))
                ffmpeg("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24:d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                       p.path("clips", "S02.mp4"))
                _, out = self.cut(p, {"S01": {"out": 2.6}})        # the override keeps the black tail in the cut
                problems = edit.check_cuts(p, out)
                self.assertTrue(any(x.startswith("S01: black frames at the cut at") for x in problems), problems)
                self.assertFalse(any(x.startswith("S02: black") for x in problems), problems)

    def test_black_at_the_head_of_a_shot_is_reported_under_that_shot(self):
        p = self.project([silent("S01"), silent("S02")])
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               p.path("clips", "S01.mp4"))
        ffmpeg("-f", "lavfi", "-i", "color=black:size=1280x720:rate=24:d=0.5[a];testsrc2=size=1280x720:rate=24:d=2.5[b];"
               "[a][b]concat=n=2:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", p.path("clips", "S02.mp4"))
        _, out = self.cut(p, {"S02": {"in": 0}})           # the override keeps the black head in the cut
        problems = edit.check_cuts(p, out)
        self.assertTrue(any(x.startswith("S02: black frames at the start of the shot") for x in problems), problems)
        self.assertFalse(any(x.startswith("S01: black") for x in problems), problems)

    def test_only_held_frames_before_a_cut_are_reported_as_still(self):
        p = self.project([silent("S01"), silent("S02")])
        rows = {"cover_frame": False, "shots": [{"id": "S01", "in": 0.0, "out": 2.0}, {"id": "S02", "in": 0.0, "out": 2.0}]}
        levels, spreads = [120.0] * 96, [40.0] * 96
        for tail, still in ((0.15, False), (0.03, True)):          # calm real motion, a held frame
            with self.subTest(tail=tail):
                diffs = [2.0] * 96
                diffs[44:48] = [tail] * 4
                with patch.object(media, "signal", return_value=(diffs, levels, spreads)):
                    problems = edit.check_cuts(p, p.path("x.mp4"), rows)
                self.assertEqual(any("S01: still frame before the cut" in x for x in problems), still, problems)

    def test_people_moving_low_in_a_still_wide_shot_are_not_a_held_frame(self):
        rows = {"shots": [{"id": "S01", "in": 0, "out": 2, "speed": 1}, {"id": "S02", "in": 0, "out": 2, "speed": 1}]}
        p = self.project([silent("S01"), silent("S02")])
        lit = [100.0] * 96
        top = [2.0] * 96
        top[45:48] = [0.03, 0.04, 0.02]
        for low, still in ((0.12, False), (0.03, True)):
            whole = [2.0] * 45 + [low] * 3 + [2.0] * 48
            with patch.object(media, "signal", side_effect=lambda path, spread=False, crop=None:
                              (top, lit, lit) if crop else (whole, lit)):
                self.assertEqual(any("still frame" in x for x in edit.check_cuts(p, p.path("x.mp4"), rows)), still)

    def test_a_short_track_loops_through_its_section_and_a_missing_one_is_named(self):
        shot = {"id": "S01", "seconds": 4, "location": "L", "dialogue": [], "music": "funny"}
        p = self.project([shot])
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:d=4", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
               "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", p.path("clips", "S01.mp4"))
        ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1", p.path("bgm", "short.wav"))
        write(p.path("bgm", "library.json"), [{"file": "short.wav", "mood": "funny"}, {"file": "gone.mp3", "mood": "funny"}])
        with redirect_stdout(io.StringIO()) as out:
            edl = edit.build_edl(p)
            mix = edit.render_audio(p, edl)
        self.assertIn("gone.mp3", out.getvalue())
        self.assertIn("循环", out.getvalue())
        levels = media.energy(mix)
        self.assertGreater(min(sum(levels[k:k + 25]) / 25 for k in range(50, 150, 25)), -45)     # still music at 1-3 s

    def test_an_export_of_another_length_is_not_checked_against_the_edl(self):
        p = self.project([silent("S01"), silent("S02")])
        rows = {"cover_frame": False, "shots": [{"id": "S01", "in": 0.0, "out": 2.0}, {"id": "S02", "in": 0.0, "out": 2.0}]}
        lit = [120.0] * 68
        with patch.object(media, "signal", return_value=([2.0] * 68, lit, lit)):
            problems = edit.check_cuts(p, p.path("x.mp4"), rows)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("has 68 frames, the EDL 96", problems[0])

    def test_black_at_the_end_of_a_short_last_shot_is_reported_once(self):
        p = self.project([silent("S01"), silent("S02")])
        rows = {"cover_frame": False, "shots": [{"id": "S01", "in": 0.0, "out": 2.0}, {"id": "S02", "in": 0.0, "out": 0.125}]}
        levels, spreads = [120.0] * 51, [40.0] * 51                # a 3-frame black last shot
        levels[48:], spreads[48:] = [0.0] * 3, [0.0] * 3
        with patch.object(media, "signal", return_value=([2.0] * 51, levels, spreads)):
            problems = edit.check_cuts(p, p.path("x.mp4"), rows)
        self.assertEqual([x for x in problems if "black" in x], ["S02: black frames at the start of the shot at 2.00s "
                                                                 "(a dip to black, not a hard cut)"], problems)
        rows["shots"][1]["out"] = 2.0
        levels, spreads = [120.0] * 96, [40.0] * 96
        levels[-2:], spreads[-2:] = [0.0, 0.0], [0.0, 0.0]
        with patch.object(media, "signal", return_value=([2.0] * 96, levels, spreads)):
            problems = edit.check_cuts(p, p.path("x.mp4"), rows)
        self.assertIn("S02: black frames at the end of the film at 4.00s (a dip to black, not a hard cut)", problems)

    def test_the_length_limit_is_for_the_cut_before_the_speed_up(self):
        p = self.project([silent("S01"), silent("S02")])
        row = lambda sid, out: {"id": sid, "in": 0.0, "out": out, "speed": edit.FINAL_SPEED, "subs": []}
        edl = {"cover_frame": True, "shots": [row("S01", 30.0), row("S02", 30.0)]}
        self.assertAlmostEqual(edit.natural_seconds(edl), 60)
        self.assertEqual(edit.over_limit(p, edl), 0)                # 60 s is allowed
        edit._fit(p, edl)
        self.assertEqual([r["out"] for r in edl["shots"]], [30.0, 30.0])
        edl["shots"][1]["out"] = 33.0                               # 63 s before the speed-up
        self.assertAlmostEqual(edit.over_limit(p, edl), 3 / edit.FINAL_SPEED)
        edit._fit(p, edl)
        self.assertEqual(edit.over_limit(p, edl), 0)
        edl["shots"][1]["out"] += 60 - edit.natural_seconds(edl) + 0.01      # a part of a frame over still comes off
        edit._fit(p, edl)
        self.assertEqual(edit.over_limit(p, edl), 0)
        self.assertGreater(edit.natural_seconds(edl), 59.8)

    def test_the_review_reads_the_edl_the_export_was_cut_from(self):
        p = self.project([dict(silent("S01"), dialogue=[{"who": "extra", "line": "无尽冬日"}]),
                          dict(silent("S02"), dialogue=[{"who": "extra", "line": "开门"}])])
        for sid, at in (("S01", 300), ("S02", 500)):
            ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:d=3", "-f", "lavfi", "-i", "sine=f=400:r=44100:d=0.8",
                   "-af", f"adelay={at}:all=1,apad=whole_dur=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                   "-shortest", p.path("clips", f"{sid}.mp4"))
        with redirect_stdout(io.StringIO()):
            self.assertTrue(cli._final(Namespace(rebuild=False, unreviewed=True, no_review=True), p))
        exported = read(p.path("final", "edl.json"))
        self.assertEqual(exported, read(p.path("edl.json")))
        mp4 = p.path("final", f"{p.name}_16x9.mp4")
        video, plan = mp4.read_bytes(), p.path("edl.json").read_bytes()
        # an export refused for unreviewed shots does not rewrite edl.json either
        write(p.path("review", "edl_overrides.json"), {"S01": {"in": 1.0}})
        with redirect_stdout(io.StringIO()) as out:
            self.assertFalse(cli._final(Namespace(rebuild=False, unreviewed=False, no_review=False), p))
        self.assertIn("还没审完", out.getvalue())
        self.assertIn("edl.json 未改", out.getvalue())
        self.assertEqual(p.path("edl.json").read_bytes(), plan)
        self.assertEqual(mp4.read_bytes(), video)
        # nor is a cut over the length limit exported
        with patch.object(edit, "natural_seconds", return_value=60.5), patch.object(edit, "unreviewed", return_value=[]), \
                redirect_stdout(io.StringIO()) as out:
            self.assertFalse(cli._final(Namespace(rebuild=True, unreviewed=False, no_review=True), p))
        self.assertIn("60.5s，超过 60s 上限，不导出", out.getvalue())
        self.assertEqual(p.path("edl.json").read_bytes(), plan)
        self.assertEqual(mp4.read_bytes(), video)
        # `edl` moves edl.json ahead of the MP4: the review and the final listen stay with the exported cut
        with redirect_stdout(io.StringIO()):
            planned = edit.build_edl(p)
        self.assertNotEqual(planned["shots"][0]["in"], exported["shots"][0]["in"])
        with redirect_stdout(io.StringIO()):
            result = review.run(p)
        self.assertTrue(p.path("review", "cuts.jpg").exists())
        self.assertEqual([x["id"] for x in result["story"]], [r["id"] for r in edit.exported(p)["shots"]])
        self.assertEqual([(s["id"], s["start"], s["end"]) for s in result["audio"]["shots"]],
                         [(r["id"], round(a, 4), round(b, 4)) for a, b, r in review._timeline(exported)])
        with patch("boomer.drama.asr.transcribe", side_effect=lambda files: [{"text": "", "chars": []} for _ in files]), \
                redirect_stdout(io.StringIO()):
            heard = listen.final(p)
        self.assertEqual([x["subtitles"] for x in heard], [["无尽冬日"], ["开门"]])

    def test_a_sped_up_row_opens_on_its_own_in_frame(self):
        p = self.project([silent("S01"), silent("S02")])
        clip = p.path("clips", "S01.mp4")
        # every source frame k is a flat grey of luma 40 + 30 * (k mod 6): a frame early or late is 30 off
        ffmpeg("-f", "lavfi", "-i", "color=gray:size=1280x720:rate=24:d=2", "-vf",
               r"format=yuv420p,geq=lum=40+30*mod(N\,6):cb=128:cr=128", "-c:v", "libx264", "-qp", "0", "-pix_fmt",
               "yuv420p", clip)
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               p.path("clips", "S02.mp4"))
        for k in (7, 10):           # in-points whose rounded start time fell just past the frame (x2 from frame 2)
            with self.subTest(frame=k):
                edl, out = self.cut(p, {"S01": {"in": k / edit.FPS, "out": 1.5}})
                self.assertAlmostEqual(edl["shots"][0]["speed"], edit.FINAL_SPEED)
                self.assertEqual(read(p.path("clips", "x2", "S01.json"))["start"], 2)
                cut = media.signal(out, crop=0.5)[1]        # above the warning overlay
                self.assertAlmostEqual(cut[0], 40 + 30 * (k % 6), delta=8)
                self.assertEqual(len(cut), sum(map(edit.frames, edl["shots"])))

    def test_a_sped_up_row_does_not_reach_past_a_hard_cut_at_its_out_point(self):
        p = self.project([silent("S01"), silent("S02")])
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24,trim=end_frame=50[a];"
               "color=white:size=1280x720:rate=24,trim=end_frame=22[b];[a][b]concat=n=2:v=1:a=0",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", p.path("clips", "S01.mp4"))
        ffmpeg("-f", "lavfi", "-i", "color=black:size=1280x720:rate=24:d=3,noise=alls=40:allf=t", "-c:v", "libx264",
               "-pix_fmt", "yuv420p", p.path("clips", "S02.mp4"))
        edl, out = self.cut(p, {"S01": {"in": 7 / edit.FPS}})
        row = edl["shots"][0]
        self.assertAlmostEqual(row["out"], 50 / edit.FPS, places=3)        # the edit stops at the model's cut
        n = edit.frames(row)
        levels = media.signal(out, crop=0.5)[1]
        self.assertLess(max(levels[n - 3:n]), 200, levels[n - 3:n])         # no white frame before the cut to S02

    def test_hints_the_edit_trimmed_off_are_not_reported_in_the_cut(self):
        p = self.project([silent("S01")])
        clip = p.path("clips", "S01.mp4")
        ffmpeg("-f", "lavfi", "-i", "color=black:size=640x360:rate=24,trim=end_frame=5[a];"
               "testsrc2=size=640x360:rate=24,trim=end_frame=60[b];color=black:size=640x360:rate=24,trim=end_frame=12[c];"
               "[a][b][c]concat=n=3:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", clip)
        hints = [{"kind": "black", "t": 0.0, "until": round(5 / 24, 2)},          # look rounds hint times to 0.01 s
                 {"kind": "black", "t": round(65 / 24, 2), "until": round(77 / 24, 2)}]
        for extra, inside in (([], None), ([{"kind": "flash", "t": 1.0, "until": 1.1}], "1.00-1.10s")):
            with self.subTest(inside=inside):
                write(look.record_path(p, "S01"), {"source": version(clip), "shown": version(clip), "picture_ok": False,
                                                   "picture_issues": ["手指多了一根"], "hints": hints + extra})
                with redirect_stdout(io.StringIO()) as out:
                    edl = edit.build_edl(p, save=False)
                row = edl["shots"][0]
                self.assertEqual((row["in"], row["out"]), (round(5 / 24, 4), round(65 / 24, 4)))
                warning = next(x for x in out.getvalue().splitlines() if "S01 画面有问题" in x)
                if inside:
                    self.assertTrue(warning.endswith(f"剪进去的部分还有提示过的 {inside}"), warning)
                else:
                    self.assertNotIn("剪进去的部分", warning)


@unittest.skipUnless(HAS_FFMPEG, "requires ffmpeg and ffprobe")
class SegmentEdgeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.src = self.root / "S01.mp4"

    def padded(self, noise: bool = False) -> set[int]:
        """3 s of 18 fps motion padded to 24 fps the way Seedance pads it: frames 2, 6, 10, ... are copies."""
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=18:d=3", "-vf",
               "fps=24" + (",noise=alls=6:allf=t" if noise else ""), "-c:v", "libx264", "-pix_fmt", "yuv420p", self.src)
        copies = upscale.repeats(self.src, 0, 72)
        self.assertEqual(copies, set(range(2, 72, 4)))
        return copies

    def test_segment_edges_stay_off_padding_copies(self):
        copies = self.padded()
        self.assertEqual(upscale.off_copies(copies, 6, 30, 72), (5, 31))
        self.assertEqual(upscale.off_copies(copies, 7, 29, 72), (7, 29))
        self.assertEqual(upscale.off_copies(copies, 9, 70, 71), (9, 71))
        dst = self.root / "x2" / "S01.mp4"
        calls, real = [], upscale._upscale

        def spy(src, path, a, b):
            calls.append((a, b))
            real(src, path, a, b)

        with patch.object(upscale, "_upscale", side_effect=spy), redirect_stdout(io.StringIO()):
            self.assertEqual(upscale.segment(self.src, dst, 18, 30), (dst, 17))   # 18 and 30 are copies
            self.assertEqual(upscale.segment(self.src, dst, 10, 60), (dst, 9))    # head and tail joined on
            self.assertEqual(calls, [(17, 31), (9, 17), (31, 60)])
            self.assertEqual(upscale.repeats(dst, 0, 51), upscale.repeats(self.src, 9, 60))
            # a segment cached with an edge on a copy is joined only at its other edge ...
            real(self.src, dst, 17, 30)
            write(dst.with_suffix(".json"), {**upscale._key(self.src), "start": 17, "end": 30})
            calls.clear()
            self.assertEqual(upscale.segment(self.src, dst, 10, 25), (dst, 9))
            self.assertEqual(calls, [(9, 17)])
            # ... and redone whole rather than joined at the copy
            calls.clear()
            self.assertEqual(upscale.segment(self.src, dst, 20, 40), (dst, 20))
            self.assertEqual(calls, [(20, 40)])
        self.assertEqual(media.probe(dst)["streams"][0]["nb_frames"], "20")
        self.assertEqual(read(dst.with_suffix(".json"))["start"], 20)

    def test_a_segment_asked_past_the_clip_end_is_reused(self):
        self.padded()
        dst = self.root / "x2" / "S01.mp4"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(upscale.segment(self.src, dst, 40, 80), (dst, 40))
            stamp = dst.stat().st_mtime_ns
            with patch.object(upscale, "_upscale") as again, patch.object(upscale, "repeats") as scan:
                self.assertEqual(upscale.segment(self.src, dst, 40, 80), (dst, 40))
                again.assert_not_called()
                scan.assert_not_called()
        self.assertEqual(dst.stat().st_mtime_ns, stamp)

    @unittest.skipUnless(has_cuda(), "requires CUDA PyTorch")
    def test_a_joined_esrgan_segment_keeps_every_copy_a_copy(self):
        """The network's first frame of each piece is its own pass; a sharpening stand-in for it turns the noise
        between a near-copy pair into a real difference, as Real-ESRGAN does."""
        from torch.nn import functional as F

        def sharpen(x):
            up = F.interpolate(x, scale_factor=2, mode="nearest")
            return up + 12 * (up - F.avg_pool2d(F.pad(up, (1, 1, 1, 1), mode="replicate"), 3, 1))

        copies = self.padded(noise=True)
        folder = self.root / "x2"
        env = {"VIDEO_BOOMER_UPSCALE": "esrgan", "VIDEO_BOOMER_SR_DIR": str(self.root / "sr")}
        with patch.dict(os.environ, env), patch.object(upscale, "model", return_value=sharpen), \
                redirect_stdout(io.StringIO()):
            upscale.segment(self.src, folder / "full.mp4", 10, 60)
            upscale.segment(self.src, folder / "joined.mp4", 18, 30)
            upscale.segment(self.src, folder / "joined.mp4", 10, 60)
        for name in ("full", "joined"):
            with self.subTest(name):
                made = read(folder / f"{name}.json")
                a, b = made["start"], made["end"]
                # the render's mpdecimate still finds every padding copy in the x2 frames
                self.assertEqual(upscale.repeats(folder / f"{name}.mp4", 0, b - a), {c - a for c in copies if a < c < b})


if __name__ == "__main__":
    unittest.main()
