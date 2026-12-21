"""Small, entirely local media fixtures. No accounts, production assets or services."""
import hashlib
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

from boomer.drama import creative, dialogue, edit, listen, media, render, review, upscale
from boomer.drama.project import Project, read, write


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
        self.shots = [{"id": "S01", "seconds": 1.5, "music": "silence",
                       "dialogue": [{"who": "extra", "line": "无尽冬日"}]},
                      {"id": "S02", "seconds": 1.5, "music": "silence", "dialogue": []}]
        write(self.p.path("script.json"), {"title": "示例", "shots": self.shots})

    def clips(self):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=24:d=2.5",
               "-f", "lavfi", "-i", "sine=f=400:r=44100:d=1",
               "-af", "adelay=300:all=1,apad=whole_dur=2.5", "-c:v", "libx264", "-c:a", "aac", self.first)
        ffmpeg("-f", "lavfi", "-i", "color=orange:size=1280x720:rate=24:d=2.5", "-c:v", "libx264", self.second)

    def command(self, *args):
        cmd = [sys.executable, "-m", "boomer.drama", args[0], str(self.p.dir), *args[1:]]
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_end_to_end_with_cover_and_silent_shot(self):
        self.clips()
        ffmpeg("-f", "lavfi", "-i", "smptebars=size=320x180", "-frames:v", "1", "-update", "1", self.p.path("cover.png"))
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
        self.command("final")  # missing EDL is built automatically
        report = read(self.p.path("review", "final_review.json"))
        edl = read(self.p.path("edl.json"))
        mp4 = Path(report["video"])
        info = media.probe(mp4)
        main, audio, thumb = info["streams"]
        self.assertEqual((main["width"], main["height"], main["r_frame_rate"]), (2560, 1440, "24/1"))
        self.assertEqual((main["codec_name"], main["pix_fmt"], audio["codec_name"], audio["sample_rate"]),
                         ("h264", "yuv420p", "aac", "44100"))
        self.assertEqual(thumb["disposition"]["attached_pic"], 1)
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
        write(self.p.path("script.json"), {"shots": self.shots})
        self.command("final")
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
            self.assertEqual(upscale.segment(self.first, dst, 6, 40), (dst, 6))
            made = dst.stat().st_mtime_ns
            self.assertEqual(upscale.segment(self.first, dst, 10, 30), (dst, 6))   # inside: reused
            self.assertEqual(dst.stat().st_mtime_ns, made)
            self.assertEqual(upscale.segment(self.first, dst, 2, 30), (dst, 2))    # starts earlier: upscaled again
        main = media.probe(dst)["streams"]
        self.assertEqual([(x["codec_type"], x["width"], x["height"], x["nb_frames"]) for x in main],
                         [("video", 640, 360, "28")])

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

    def test_documented_project_from_images_through_group_and_solo_reshoot(self):
        from PIL import Image

        spec = Path("docs/drama-script-spec.md").read_text(encoding="utf8")
        sample, *_ = [json.loads(v) for v in re.findall(r"```json\s+([\s\S]*?)\s+```", spec)]
        write(self.p.path("script.json"), sample)
        self.assertEqual(creative.check(self.p), [])
        group = render.clip_groups(sample)[0]
        seconds, spans = render.group_timing(group["shots"])
        cut = spans[0][1]
        video = self.p.path("test.mp4")
        ffmpeg("-f", "lavfi", "-i", f"color=black:size=640x360:rate=24:d={cut}[a];"
               f"color=white:size=640x360:rate=24:d={seconds - cut}[b];[a][b]concat=n=2:v=1:a=0",
               "-f", "lavfi", "-i", f"sine=f=330:r=44100:d={seconds}", "-c:v", "libx264", "-c:a", "aac", video)

        def draw(prompt, dst, *args, **kwargs):
            dst.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (640, 360), "orange").save(dst)

        def record_fixture(*files):
            path = self.p.path("review", "references.json")
            records = read(path, {})
            for file in files:
                records[file] = {"note": "synthetic fixture",
                                 "sha256": hashlib.sha256(self.p.path(file).read_bytes()).hexdigest()}
            write(path, records)

        api, net = Mock(), Mock()
        api.submit_seedance_reference.side_effect = [{"generation_id": "group"}, {"generation_id": "solo"}]
        api.SEEDANCE_LIMITS = {"images": 30, "image_edge": (300, 6000), "image_aspect": (0.4, 2.5)}
        api.result_urls.return_value = ["file"]
        api.upload.return_value = {"id": "ref"}
        net.download.side_effect = lambda url, dst, timeout: shutil.copyfile(video, dst)
        service = SimpleNamespace(lumos=api, net=net)
        with (patch.dict(sys.modules, {"lumos_api": service}), redirect_stdout(io.StringIO()),
              patch("boomer.codex_image.generate", side_effect=draw) as generate):
            images = render.images(self.p)
            self.assertTrue(images["sheet"].exists())
            self.assertEqual(generate.call_count, 3)  # plate, first frame and cover
            record_fixture("plates/L1.png", "keyframes/S01.png")
            first = render.clips(self.p)
            self.assertEqual(set(first), {"S01-S02", "qa:S01", "qa:S02"})
            self.assertTrue(self.p.path(first["qa:S02"]["audio"]).is_file())
            prompt, uploaded = api.submit_seedance_reference.call_args.args
            self.assertIn("守夜人压低声音说", prompt)
            self.assertEqual(prompt.count(sample["shots"][0]["dialogue"][0]["line"]), 1)
            # The take is shown the empty location and the opening composition, both named in the prompt.
            self.assertEqual(len(uploaded), 2)
            self.assertIn("[图片1]是这个地点的空景", prompt)
            self.assertIn("[图片2]是镜头1的构图", prompt)
            self.assertEqual(api.submit_seedance_reference.call_args.kwargs["duration"], seconds)
            self.assertEqual(api.submit_seedance_reference.call_args.kwargs["resolution"], "720p")
            qa = self.second.with_suffix(".qa.json")
            write(qa, dict(read(qa), matches_script=True))
            again = render.clips(self.p)
            self.assertTrue(again["qa:S02"]["matches_script"])
            api.submit_seedance_reference.assert_called_once()
            with patch.object(render.traceback, "print_exception"):
                pending = render.clips(self.p, only=["S02"], force=True, solo=True)
            self.assertIn("clips/S02.first.png", str(pending["S02"]))
            api.submit_seedance_reference.assert_called_once()
            record_fixture("clips/S02.first.png")
            take = render.clips(self.p, only=["S02"], force=True, solo=True)
            self.assertTrue(self.second.with_suffix(".first.png").is_file())
            self.assertFalse(self.second.with_suffix(".src.json").exists())
            self.assertIsNone(take["qa:S02"]["matches_script"])
            self.assertEqual(api.submit_seedance_reference.call_count, 2)
            self.assertIn("[图片2]是这个镜头开头的构图", api.submit_seedance_reference.call_args.args[0])
            self.assertEqual(generate.call_count, 3)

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
        self.command("final")
        with patch("boomer.drama.asr.transcribe", side_effect=lambda files: [
                {"text": "无尽冬", "chars": [dict(c) for c in tone[:3]]} for _ in files]), redirect_stdout(io.StringIO()):
            shots = listen.final(self.p, ["S01"])
        self.assertEqual([s["id"] for s in shots], ["S01"])
        self.assertEqual(shots[0]["subtitles"], [])     # the rejected take carries no subtitle
        self.assertEqual(shots[0]["differences"], ["多「无尽冬」"])
