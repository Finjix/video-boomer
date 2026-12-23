"""Small, entirely local media fixtures. No accounts, production assets or services."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from boomer.drama import creative, dialogue, edit, faces, listen, look, media, render, review, takes, upscale
from boomer.drama.project import Project, read, write
from tests import accept_all_images


def ffmpeg(*args):
    media.run([media.FFMPEG, "-v", "error", "-y", *args])


def sound(file):
    with wave.open(str(file), "rb") as stream:
        return stream.getframerate(), stream.readframes(stream.getnframes())


@unittest.skipUnless(shutil.which(media.FFMPEG) and shutil.which(media.FFPROBE), "requires ffmpeg and ffprobe")
class MediaTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "听审 test")
        self.first = self.p.path("clips", "S01.mp4")
        self.second = self.p.path("clips", "S02.mp4")
        write(self.p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60, "sample_video": str(self.first)})
        self.shots = [{"id": "S01", "seconds": 1.5, "music": "silence", "location": "L",
                       "keyframe_prompt": "测试间的全景，桌子在正中",
                       "dialogue": [{"who": "extra", "line": "无尽冬日"}]},
                      {"id": "S02", "seconds": 1.5, "music": "silence", "location": "L", "dialogue": []}]
        self.locations = [{"id": "L", "place": "测试间", "stage": {"marks": [{"item": "桌", "x": 0.5, "z": 0.5}]}}]
        write(self.p.path("script.json"), {"title": "示例", "locations": self.locations, "shots": self.shots,
                                           "cover": {"title": "示例标题", "subtitle": "副标题", "shot": "S01"}})

    def clips(self):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:d=2.5",
               "-f", "lavfi", "-i", "sine=f=400:r=44100:d=1",
               "-af", "adelay=300:all=1,apad=whole_dur=2.5", "-c:v", "libx264", "-c:a", "aac", self.first)
        ffmpeg("-f", "lavfi", "-i", "color=orange:size=1280x720:rate=24:d=2.5", "-c:v", "libx264", self.second)

    def command(self, *args, ok=True):
        cmd = [sys.executable, "-m", "boomer.drama", args[0], str(self.p.dir), *args[1:]]
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout if ok else result.stdout + result.stderr

    def test_end_to_end_with_cover_and_silent_shot(self):
        self.clips()
        result = json.loads(self.command("analyze"))
        self.assertEqual(len(result["sample_sheets"]), 1)
        self.assertEqual(sound(result["sample_audio"])[0], media.AUDIO_RATE)
        self.assertIn("CHECK: ok", self.command("check"))
        self.assertIn("无音轨", self.command("qa"))
        q = read(self.first.with_suffix(".qa.json"))
        self.assertIsNone(q["matches_script"])  # a test tone is no proof of spoken words
        self.assertAlmostEqual(q["draft_lines"][0]["start"], 0.3, delta=0.04)
        self.assertAlmostEqual(q["draft_lines"][0]["end"], 1.3, delta=0.04)
        self.assertIsNone(read(self.second.with_suffix(".qa.json"))["audio"])
        # nothing heard or looked at yet: no cut without --unreviewed (a draft)
        self.assertIn("还没审完：S01 待听、S01 画面待看、S02 画面待看", self.command("final", ok=False))
        self.assertFalse(self.p.path("final").exists())
        self.assertIn("草稿，未审", self.command("final", "--unreviewed"))  # missing EDL is built automatically
        report = read(self.p.path("review", "final_review.json"))
        edl = read(self.p.path("edl.json"))
        mp4 = Path(report["video"])
        info = media.probe(mp4)
        main, audio, thumb = info["streams"]
        self.assertEqual((main["width"], main["height"], main["r_frame_rate"]), (2560, 1440, "24/1"))
        self.assertEqual((main["codec_name"], main["pix_fmt"], audio["codec_name"], audio["sample_rate"]),
                         ("h264", "yuv420p", "aac", "44100"))
        self.assertEqual(thumb["disposition"]["attached_pic"], 1)
        from PIL import Image
        with Image.open(self.p.path("final", "cover.jpg")) as cover:
            self.assertEqual(cover.size, (2560, 1440))
        self.assertEqual(int(main["nb_frames"]), 1 + sum(map(edit.frames, edl["shots"])))
        self.assertIn("无尽冬日", Path(report["subtitles"]).read_text(encoding="utf8"))
        self.assertEqual(mp4.read_bytes(), (self.p.dir.parent / mp4.name).read_bytes())
        self.assertTrue(all(Path(f).exists() for f in report["sheets"]))
        self.assertEqual(report["metrics"]["rows"][0]["source_audio"], "待听")
        self.assertAlmostEqual(float(report["metrics"]["lufs"]), edit.TARGET_LUFS, delta=0.7)
        rate, mix = sound(report["audio"]["mix"])
        self.assertEqual(len(report["audio"]["shots"]), 2)
        for entry, (a, b, row) in zip(report["audio"]["shots"], review._timeline(edl)):
            self.assertEqual(entry["id"], row["id"])
            # Every shot is exactly its slice of the AAC as decoded from the exported MP4.
            self.assertEqual(sound(entry["audio"]), (rate, mix[round(rate * a) * 2:round(rate * b) * 2]))
        ffmpeg("-xerror", "-i", mp4, "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-")

    def test_hard_cut_ignores_legacy_hold_and_keeps_audio_at_full_level(self):
        tone = self.p.path("bgm", "tone.wav")
        ffmpeg("-f", "lavfi", "-i", "sine=f=400:r=44100:d=2", tone)
        self.clips()
        for bgm in (False, True):
            with self.subTest(bgm=bgm):
                row = {"clip": "clips/S02.mp4" if bgm else "bgm/tone.wav",
                       "in": 0, "out": 1, "subs": []}
                edl = {"shots": [row], "tail": 0.5}
                if bgm:
                    edl["bgm"] = [{"track": tone.name, "start": 0, "end": 1.5}]
                self.p.path("final").mkdir(exist_ok=True)
                edit.render_audio(self.p, edl)
                rate, pcm = sound(self.p.path("final", "mix_raw.wav"))
                self.assertEqual(len(pcm), rate * 4)  # one second of stereo s16
                samples = memoryview(pcm).cast("h")
                window = rate // 50  # 10 ms, both channels
                self.assertGreater(max(samples[-window:]), 0.9 * max(samples))

    def test_no_audio_sample_and_static_portrait_render(self):
        for clip, colour in [(self.first, "red"), (self.second, "blue")]:
            ffmpeg("-f", "lavfi", "-i", f"color={colour}:size=720x1280:rate=24:d=2", "-c:v", "libx264", clip)
        write(self.p.path("brief.json"), dict(self.p.brief, aspect="9:16"))
        sample = creative.prepare_analysis(self.p)
        self.assertIsNone(sample["sample_audio"])
        self.assertTrue(Path(sample["sample_sheets"][0]).is_file())
        self.shots[0]["dialogue"] = []
        write(self.p.path("script.json"), {"locations": self.locations, "shots": self.shots})
        self.command("qa")
        self.assertIn("还没看过", self.command("note", '{"S01": {"picture_ok": true}}', ok=False))
        self.assertIn("画面待看", self.command("look"))
        self.command("note", '{"S01": {"picture_ok": true}, "S02": {"picture_ok": true}}')
        self.assertNotIn("草稿", self.command("final"))
        edl = read(self.p.path("edl.json"))
        report = read(self.p.path("review", "final_review.json"))
        main = media.probe(report["video"])["streams"][0]
        self.assertEqual((main["width"], main["height"]), (1440, 2560))
        self.assertEqual(int(main["nb_frames"]), round(edit.total_seconds(edl) * edit.FPS))
        self.assertFalse(any(sound(report["audio"]["mix"])[1]))
        self.assertFalse(Path(report["subtitles"]).read_text(encoding="utf8"))

    def test_upscaled_segments_are_reused_while_they_cover_the_trim(self):
        # 24 fps with every 4th frame a copy of the one before, the way Seedance pads its motion
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=18:d=2", "-vf", "fps=24", "-c:v", "libx264",
               "-pix_fmt", "yuv420p", self.first)
        copies = upscale.repeats(self.first, 0, 48)
        self.assertGreaterEqual(len(copies), 10)
        self.assertTrue(all(b - a >= 2 for a, b in zip(sorted(copies), sorted(copies)[1:])))
        dst = self.p.path("clips", "x2", "S01.mp4")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(upscale.segment(self.first, dst, 6, 40), (dst, 5))   # 6 is a copy: from 5
            made = dst.stat().st_mtime_ns
            self.assertEqual(upscale.segment(self.first, dst, 10, 30), (dst, 5))   # inside: reused
            self.assertEqual(dst.stat().st_mtime_ns, made)
            # starts earlier: only frames 1-4 (2 is a copy) are upscaled and joined on before the cached 5-39
            self.assertEqual(upscale.segment(self.first, dst, 2, 30), (dst, 1))
            self.assertEqual(read(dst.with_suffix(".json"))["start"], 1)
            self.assertEqual(upscale.segment(self.first, dst, 20, 46), (dst, 1))   # and the tail 40-47 after it (46 is a copy)
            self.assertEqual(upscale.cached(self.first, dst, 3, 45), 1)
            self.assertIsNone(upscale.cached(self.first, dst, 0, 45))
        main = media.probe(dst)["streams"]
        self.assertEqual([(x["codec_type"], x["width"], x["height"], x["nb_frames"]) for x in main],
                         [("video", 640, 360, "46")])
        # the joined pieces line up frame for frame with the source: its copies fall on the same frames
        self.assertEqual(upscale.repeats(dst, 0, 46), upscale.repeats(self.first, 1, 47))
        self.assertEqual(sorted(q.name for q in dst.parent.iterdir()), ["S01.json", "S01.mp4"])
        # another source (the shot was reshot) starts over
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               self.first)
        self.assertIsNone(upscale.cached(self.first, dst, 10, 20))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(upscale.segment(self.first, dst, 10, 20), (dst, 10))
        self.assertEqual(media.probe(dst)["streams"][0]["nb_frames"], "10")

    def test_reference_images_must_fit_seedance(self):
        from PIL import Image
        for size, ok in (((1536, 1024), True), ((299, 600), False), ((3000, 1000), False), ((6001, 3000), False)):
            path = self.p.path(f"ref-{size[0]}x{size[1]}.png")
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", size).save(path)
            with self.subTest(size=size):
                if ok:
                    render.check_image(path)
                else:
                    with self.assertRaisesRegex(ValueError, "Seedance 2.6"):
                        render.check_image(path)

    def test_split_preserves_all_frames_and_invalidates_prior_review(self):
        source = self.p.path("clips", "groups", "S01-S02.mp4")
        ffmpeg("-f", "lavfi", "-i", "color=black:size=160x90:rate=24:d=2.25[a];"
               "color=white:size=160x90:rate=24:d=1.75[b];[a][b]concat=n=2:v=1:a=0",
               "-f", "lavfi", "-i", "sine=f=400:r=44100:d=4", "-c:v", "libx264", "-c:a", "aac", source)
        write(self.first.with_suffix(".qa.json"), {"matches_script": True})
        group = {"id": "S01-S02", "shots": [dict(s, window=2) for s in self.shots]}
        result = render.split_group(self.p, group, source)
        self.assertEqual(result["cuts"][0]["found"], 2.25)
        self.assertEqual([len(media.motion(clip)) for clip in (self.first, self.second)], [54, 42])
        self.assertFalse(self.first.with_suffix(".qa.json").exists())
        self.assertEqual(read(self.second.with_suffix(".src.json"))["index"], 1)

    def test_documented_project_from_group_take_through_solo_reshoot(self):
        spec = Path("docs/drama-script-spec.md").read_text(encoding="utf8")
        sample, *_ = [json.loads(v) for v in re.findall(r"```json\s+([\s\S]*?)\s+```", spec)]
        write(self.p.path("script.json"), sample)
        self.assertEqual(creative.check(self.p), [])
        self.assertEqual(accept_all_images(self.p), ["plate-L1", "master-L1", "key-S01"])
        group = render.clip_groups(sample)[0]
        seconds, spans = render.group_timing(group["shots"])
        cut = spans[0][1]
        video = self.p.path("test.mp4")
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=24:d={cut}[a];"
               f"testsrc2=size=640x360:rate=24:d={seconds - cut},negate,hflip[b];[a][b]concat=n=2:v=1:a=0",
               "-f", "lavfi", "-i", f"sine=f=330:r=44100:d={seconds}", "-c:v", "libx264", "-c:a", "aac", video)

        api, net = Mock(), Mock()
        api.submit_seedance_reference.side_effect = [{"generation_id": "group"}, {"generation_id": "solo"}]
        api.SEEDANCE_LIMITS = {"images": 30, "image_edge": (300, 6000), "image_aspect": (0.4, 2.5)}
        api.result_urls.return_value = ["file"]
        api.upload.side_effect = lambda path, kind: {"id": Path(path).name}
        net.download.side_effect = lambda url, dst, timeout: shutil.copyfile(video, dst)
        service = SimpleNamespace(lumos=api, net=net)
        with patch.dict(sys.modules, {"lumos_api": service}), redirect_stdout(io.StringIO()):
            first = render.clips(self.p)
            self.assertEqual(set(first), {"S01-S02", "qa:S01", "qa:S02"})
            self.assertTrue(self.p.path(first["qa:S02"]["audio"]).is_file())
            self.assertTrue(look.record_path(self.p, "S01").is_file())   # picture hints made as the take landed
            prompt, uploaded = api.submit_seedance_reference.call_args.args
            self.assertIn("守夜人压低声音说", prompt)
            self.assertEqual(prompt.count(sample["shots"][0]["dialogue"][0]["line"]), 1)
            # The first take is shown the code-drawn staging diagram and its own copies of the accepted plate,
            # staging master and opening keyframe, each named in the prompt.
            names = lambda uploaded: [re.sub(r"\.[0-9a-f]{8}\.jpg$", ".jpg", u["id"]) for u in uploaded]
            self.assertEqual(names(uploaded), ["L1.png", "S01-S02.still-plate-L1.jpg", "S01-S02.still-master-L1.jpg",
                                               "S01-S02.still-key-S01.jpg"])
            self.assertIn("[图片1]是这个地点的站位示意图", prompt)
            self.assertIn("[图片2]是这个地点的空景", prompt)
            self.assertIn("[图片3]是这个地点的站位母版", prompt)
            self.assertIn("[图片4]是镜头1开头的画面", prompt)
            self.assertIn("地点：木板搭的小避寒棚", prompt)
            self.assertEqual(api.submit_seedance_reference.call_args.kwargs["duration"], seconds)
            self.assertEqual(api.submit_seedance_reference.call_args.kwargs["resolution"], "720p")
            qa = self.p.path("clips", "S02.qa.json")
            write(qa, dict(read(qa), matches_script=True))
            again = render.clips(self.p)
            self.assertTrue(again["qa:S02"]["matches_script"])
            api.submit_seedance_reference.assert_called_once()
            take = render.clips(self.p, only=["S02"], force=True, solo=True)
            self.assertFalse(self.p.path("clips", "S02.src.json").exists())
            self.assertIsNone(take["qa:S02"]["matches_script"])
            self.assertEqual(api.submit_seedance_reference.call_count, 2)
            prompt, uploaded = api.submit_seedance_reference.call_args.args
            # The reshoot (S02 has no keyframe) sees the staging, the plate and master its shot is given and its own
            # last opening; no frame of the shot before it at the same location.
            self.assertEqual(names(uploaded), ["L1.png", "S02.still-plate-L1.jpg", "S02.still-master-L1.jpg",
                                               "S02.first.png"])
            self.assertIn("[图片4]是这个镜头上一版的开头画面", prompt)
            self.assertNotIn("上一个镜头结束时的画面", prompt)
            self.assertEqual(read(self.p.path("clips", "S02.refs.json"))["relay"], {})
            self.assertEqual(render.stale(self.p, sample), [])
            # The version cut out of the group take was kept, and comes back with its verdict and references.
            self.assertEqual(list(takes.versions(self.p, "S02")), [1])
            group_refs = read(self.p.path("clips", "groups", "S01-S02.refs.json"))
            write(self.p.path("clips", "groups", "S01-S02.refs.json"), {"images": [], "relay": {}, "stills": {}})
            takes.pick(self.p, "S02", 1)
            self.assertEqual(list(takes.versions(self.p, "S02")), [1, 2])
            self.assertTrue(render.qa(self.p, ["S02"])["S02"]["matches_script"])
            self.assertEqual(read(self.p.path("clips", "S02.src.json"))["index"], 1)
            self.assertEqual(read(takes.refs_path(self.p, "S02")), group_refs)
            takes.pick(self.p, "S02", 2)
            self.assertFalse(self.p.path("clips", "S02.src.json").exists())
            self.assertEqual(list(takes.versions(self.p, "S02")), [1, 2])
            with self.assertRaisesRegex(ValueError, "no version 3"):
                takes.pick(self.p, "S02", 3)

    def test_relay_frames_come_from_clean_moments_or_are_left_out(self):
        from PIL import Image, ImageStat
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:d=1.5[a];color=black:size=640x360:rate=24:d=0.5[b];"
               "[a][b]concat=n=2:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", self.first)
        ffmpeg("-f", "lavfi", "-i", "color=orange:size=640x360:rate=24:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               self.second)
        path, source = render.relay_frame(self.p, "S01", "end")
        self.assertEqual(source, render._content(self.first))
        self.assertLessEqual(read(path.with_suffix(".json"))["t"], 1.5)       # before the black tail
        with Image.open(path) as im:
            self.assertGreater(ImageStat.Stat(im.convert("L")).mean[0], 40)
        # a take that never moves (a still picture) has nothing fit to hand on
        self.assertEqual(render.relay_frame(self.p, "S02", "end"), (None, render._content(self.second)))
        with patch.object(render, "_pick") as pick:
            self.assertIsNone(render.relay_frame(self.p, "S02", "end")[0])  # remembered for this clip
        pick.assert_not_called()
        self.assertIsNone(render.opening_frame(self.p, "S02"))
        self.assertFalse(self.p.path("clips", "S02.first.png").exists())
        images = [{"kind": "relay", "shot": sid, "which": "end", "path": render.relay_path(self.p, sid, "end"),
                   "text": sid} for sid in ("S02", "S01")]
        with redirect_stdout(io.StringIO()) as out:
            kept = render.materialize(self.p, images)
        self.assertEqual([(i["shot"], i["source"]) for i in kept], [("S01", source)])
        self.assertIn("S02: 整镜没有能接的干净画面", out.getvalue())

    def test_look_shows_each_take_and_measures_it_again_when_its_inputs_change(self):
        self.clips()
        rec = look.prepare(self.p, self.shots[0])
        self.assertNotIn("shown", rec)
        with redirect_stdout(io.StringIO()) as out:
            look.run(self.p)
        for clip in (self.first, self.second):
            rec = read(clip.with_suffix(".look.json"))
            self.assertEqual(rec["shown"], rec["source"])
            self.assertTrue(clip.with_suffix(".sheet.jpg").is_file())
            self.assertTrue(self.p.path(rec["board"]).is_file())
        self.assertIn("整镜几乎不动", out.getvalue())                       # the orange still
        look.note(self.p, "S01", {"picture_ok": True})
        measured = read(look.record_path(self.p, "S01"))
        write(self.p.path("script.json"), dict(read(self.p.path("script.json")),
                                               cast=[{"id": "extra", "name": "路人"}],
                                               shots=[dict(self.shots[0], cast=["extra"]), self.shots[1]]))
        rec = look.prepare(self.p, dict(self.shots[0], cast=["extra"]))
        self.assertNotEqual(rec["inputs"], measured["inputs"])
        self.assertEqual((rec["picture_ok"], rec["shown"]), (True, measured["shown"]))   # the verdict stays
        # face and text detection that cannot run leaves a hint and is tried again next time
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(faces, "frames", side_effect=RuntimeError("model download failed")) as frames:
            rec = look.prepare(self.p, self.shots[1])
            self.assertTrue(rec["vision"].startswith("failed"))
            self.assertIn("vision", [h["kind"] for h in rec["hints"]])
            look.prepare(self.p, self.shots[1])
        self.assertEqual(frames.call_count, 2)

    def test_the_cut_is_rebuilt_when_what_it_was_built_from_changes(self):
        self.clips()
        with redirect_stdout(io.StringIO()):
            edl = edit.build_edl(self.p)
            self.assertEqual(edit.stale_reasons(self.p, edl), [])
            write(self.p.path("review", "edl_overrides.json"), {"S02": {"speed": 1.1}})
            self.assertEqual(edit.stale_reasons(self.p, edl), ["review/edl_overrides.json 改了"])
            with self.assertRaisesRegex(ValueError, "out of date"):
                edit.render(self.p)
            edl = edit.build_edl(self.p)
            look.run(self.p, ["S02"])
            look.note(self.p, "S02", {"picture_ok": True})
            self.assertEqual(edit.stale_reasons(self.p, edl), ["S02 的听审或看片记录变了"])
            edl = edit.build_edl(self.p)
            self.assertEqual(edl["shots"][1]["qa"]["picture"], "画面已看")
            self.assertEqual(edit.unreviewed(edl), ["S01 待听", "S01 画面待看"])
            ffmpeg("-f", "lavfi", "-i", "color=blue:size=1280x720:rate=24:d=2", "-c:v", "libx264", self.second)
            self.assertEqual(edit.stale_reasons(self.p, edl), ["S02 换了片段"])
            # the cover preview plans the cut in memory and leaves edl.json alone
            self.p.path("edl.json").unlink()
            cover = edit.cover(self.p)
        self.assertTrue(cover.is_file())
        self.assertFalse(self.p.path("edl.json").exists())

    @unittest.skipUnless(all((faces._folder() / name).is_file() for name, _, _ in faces.MODELS.values()),
                         "the face and text models are not downloaded")
    def test_look_reads_text_drawn_into_the_frame(self):
        # testsrc2 prints its timecode in the middle of the frame
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:d=1.5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               self.first)
        with patch.dict(os.environ, {"VIDEO_BOOMER_VISION": "1"}):
            rec = look.prepare(self.p, self.shots[0])
        self.assertIn("text", [h["kind"] for h in rec["hints"]])
        self.assertNotIn("subtitle", [h["kind"] for h in rec["hints"]])

    def test_look_finds_a_cut_inside_a_shot_and_keeps_the_verdict_per_take(self):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:d=1[a];color=white:size=640x360:rate=24:d=1[b];"
               "[a][b]concat=n=2:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", self.first)
        rec = look.prepare(self.p, self.shots[0])
        self.assertEqual([h["kind"] for h in rec["hints"]], ["cut"])
        self.assertAlmostEqual(rec["hints"][0]["t"], 1.0, delta=0.05)
        self.assertTrue(self.p.path(rec["board"]).is_file())
        self.assertEqual(look.status(rec), "画面待看")
        with redirect_stdout(io.StringIO()) as out:
            look.run(self.p, ["S01"])
        self.assertIn("镜头里自己硬切了", out.getvalue())
        look.note(self.p, "S01", {"picture_ok": False, "picture_issues": ["1 秒处跳成白屏"]})
        self.assertEqual(look.status(look.prepare(self.p, self.shots[0])), "画面有问题")    # same take: kept
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               self.first)
        self.assertEqual(look.status(look.prepare(self.p, self.shots[0])), "画面待看")      # a new take starts over

    def test_local_ear_hears_blind_and_records_only_current_takes(self):
        self.clips()
        creative.prepare_analysis(self.p)
        tone = [{"text": ch, "start": 0.35 + 0.22 * k, "end": 0.55 + 0.22 * k} for k, ch in enumerate("无尽冬日")]
        ghost = [{"text": "啊", "start": 2.1, "end": 2.3}]          # over silence: ASR made it up

        def fake(files):
            return [{"text": "无尽冬日啊", "chars": [dict(c) for c in tone + ghost]} for _ in files]

        for shot in self.shots:
            dialogue.prepare(self.p, shot)
        with patch("boomer.drama.asr.transcribe", side_effect=fake) as heard, redirect_stdout(io.StringIO()) as out:
            with self.assertRaisesRegex(ValueError, "还没听过"):
                listen.note(self.p, {"S01": True})
            first, second = listen.clips(self.p)
            self.assertEqual(heard.call_count, 1)       # the take without a soundtrack is not sent to the model
            self.assertEqual(first["differences"], ["多「啊」"])     # shown, flagged, left to the reviewer
            self.assertTrue(first["heard"][-1]["suspect"])
            self.assertFalse(first["heard"][0]["suspect"])
            self.assertAlmostEqual(first["heard"][0]["pitch"], 400, delta=15)
            self.assertEqual(second["status"], "无音轨")
            listen.clips(self.p)
            self.assertEqual(heard.call_count, 1)       # same take, cached
            listen.note(self.p, {"S01": {"matches_script": True, "times": "asr"}, "S02": {"lines": []}})
            qa = read(self.first.with_suffix(".qa.json"))
            self.assertEqual(qa["lines"][0]["text"], "无尽冬日")
            self.assertEqual((qa["lines"][0]["start"], qa["lines"][0]["end"]), (0.35, tone[-1]["end"]))
            self.assertEqual(dialogue.status(qa), "已核对")
            listen.note(self.p, {"S01": {"lines": "asr"}})
            self.assertEqual([l["text"] for l in read(self.first.with_suffix(".qa.json"))["lines"]], ["无尽冬日"])
            with self.assertRaisesRegex(ValueError, "unknown fields"):
                listen.note(self.p, {"S01": {"verdict": "ok"}})
            # a new take must be heard again before anything is recorded for it
            render._discard_review(self.first)
            os.utime(self.first, ns=(1, 1))
            dialogue.prepare(self.p, self.shots[0])
            with self.assertRaisesRegex(ValueError, "还没听过"):
                listen.note(self.p, {"S01": True})
            listen.clips(self.p, ["S01"])
            self.assertEqual(heard.call_count, 2)
            listen.note(self.p, {"S01": {"matches_script": False, "audio_issues": ["只有测试音"], "lines": []}})
            self.assertEqual(listen.span(self.p, 0.2, 1.5, "sample")["phrases"][0]["text"], "无尽冬日")
            self.assertEqual(listen.sample(self.p)["text"], "无尽冬日啊")
        self.assertIn("疑似幻听", out.getvalue())
        qa = dialogue.prepare(self.p, self.shots[0], force=True)
        self.assertEqual(dialogue.status(qa), "有差异")
        self.assertFalse(dialogue.lines(qa))
        self.assertEqual(qa["audio_issues"], ["只有测试音"])
        self.command("final", "--unreviewed")
        with patch("boomer.drama.asr.transcribe", side_effect=lambda files: [
                {"text": "无尽冬", "chars": [dict(c) for c in tone[:3]]} for _ in files]), redirect_stdout(io.StringIO()):
            shots = listen.final(self.p, ["S01"])
        self.assertEqual([s["id"] for s in shots], ["S01"])
        self.assertEqual(shots[0]["subtitles"], [])     # the rejected take carries no subtitle
        self.assertEqual(shots[0]["differences"], ["多「无尽冬」"])
