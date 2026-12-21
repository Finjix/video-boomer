import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from boomer import codex_image
from boomer.common import DATA_ENV
from boomer.drama import __main__ as cli
from boomer.drama import creative, listen, render
from boomer.drama.project import Project, read, write


def shot(sid, line="", **fields):
    dialogue = [{"who": "extra", "line": line}] if line else []
    return dict(id=sid, seconds=2, dialogue=dialogue, **fields)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "测试")
        write(self.p.path("brief.json"), {"max_seconds": 60, "aspect": "16:9"})
        self.script = self.p.path("script.json")

    def test_no_creative_quota_or_review_file_required(self):
        s = {"shots": [shot("S01", "第一站到哪儿？"), shot("S02"), shot("S03"), shot("S04")]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        self.assertTrue(creative.notes(self.p))  # no brand mention, informational only
        with redirect_stdout(io.StringIO()):
            self.assertTrue(cli._print_check(self.p))
            self.assertTrue(cli._print_check(self.p))
            for cmd in ("plates", "masters", "keyframes", "images", "clips", "cover"):
                args = Namespace(cmd=cmd, shots=None, force=False, solo=False, no_qa=False)
                with self.subTest(cmd=cmd), patch.object(render, cmd, return_value={}) as run:
                    self.assertTrue(cli._generate(args, self.p, 2))
                    run.assert_called_once()
        self.assertEqual(len(list(self.p.dir.glob("script.v*.json"))), 1)
        self.assertIn("第一站到哪儿", self.p.path("script.md").read_text(encoding="utf8"))

    def test_input_errors_are_actionable(self):
        for shots, problem in [
            ([], "no shots"), ([shot("S"), shot("S")], "duplicate"),
            ([shot("S", location="missing")], "unknown location"),
            ([shot("S", window=0)], "window"), ([shot("S", gen_seconds=2.1)], "gen_seconds"),
            ([shot("S", cast=["nobody"])], "unknown cast"),
        ]:
            with self.subTest(problem=problem):
                write(self.script, {"shots": shots})
                self.assertIn(problem, " ".join(creative.check(self.p)))

    def test_variant_keeps_story_and_music(self):
        write(self.p.path("brief.json"), dict(self.p.brief, variant_of="original"))
        s = {"shots": [shot("S01", "走吧", music="epic", camera="推")]}
        write(self.p.path("source_script.json"), s)
        s["shots"][0].update(camera="横移", video_prompt="来到门口")
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        s["shots"][0]["music"] = "silence"
        write(self.script, s)
        self.assertIn("music", " ".join(creative.check(self.p)))

    def test_dialogue_and_voice_reach_solo_and_group_prompts_once(self):
        line = "火又烧起来了！"
        first = shot("S01", line, video_prompt="伸手。")
        first["dialogue"][0].update(who="a", emotion="笑着")
        s = {"cast": [{"id": "a", "look_zh": "红衣人", "voice": "低沉男声"}], "shots": [first, shot("S02")]}
        for prompt in ("伸手。", f"红衣人说：“{line}”"):
            first["video_prompt"] = prompt
            for result in (render.video_prompt(self.p, s, first),
                           render.group_prompt(self.p, s, render.clip_groups(s)[0])):
                self.assertEqual(result.count(line), 1)
                self.assertEqual(result.count("低沉男声"), 1)
                self.assertIn("红衣人", result)

    def test_one_take_lines_carry_their_time(self):
        take = dict(shot("S01", "让一让！", camera="从左慢慢横移到右"), seconds=12)
        take["dialogue"].append({"who": "extra", "speaker": "胖婶", "line": "挤什么挤！", "at": [4, 6.5]})
        take["dialogue"][0]["at"] = [0.5, 2]
        s = {"shots": [take]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        prompt = render.video_prompt(self.p, s, take)
        self.assertIn("0.5–2秒，画面中的人说：“让一让！”", prompt)
        self.assertIn("4–6.5秒，胖婶说：“挤什么挤！”", prompt)
        self.assertIn("镜头一直不切", prompt)
        for bad in ([6, 4], [0, 99], "4秒"):
            take["dialogue"][1]["at"] = bad
            write(self.script, s)
            with self.subTest(at=bad):
                self.assertIn("dialogue at", " ".join(creative.check(self.p)))

    def test_group_plan_does_not_shorten_long_dialogue(self):
        s = {"shots": [shot("A", "一" * 28), shot("B", window=22), shot("C"), shot("D", solo=True, gen_seconds=5)]}
        groups = render.clip_groups(s)
        self.assertEqual([g["id"] for g in groups], ["A-B", "C", "D"])
        self.assertEqual(render.needed_keyframes(s), {"A", "C", "D"})
        self.assertEqual(render.group_timing(groups[0]["shots"])[0], 30)
        self.assertEqual(render.group_timing(groups[-1]["shots"]), (5, [(0, 5)]))
        self.assertEqual(render.group_problems(s), [])

    def test_takes_default_to_reference_images_named_in_the_prompt(self):
        for name in "ab":
            write(self.p.path("assets", f"{name}.png"), name)
        write(self.p.path("brief.json"), dict(self.p.brief, assets=[
            {"id": name, "path": str(self.p.path("assets", f"{name}.png"))} for name in "ab"]))
        s = {"cast": [{"id": "a", "asset": "a", "name": "小胖", "look_zh": "穿蓝棉袄的胖小伙"},
                      {"id": "b", "asset": "b", "name": "金少"}, {"id": "c", "name": "路人"}],
             "locations": [{"id": "L"}],
             "shots": [shot("A", location="L", cast=["a"], keyframe_prompt="open"),
                       shot("B", location="L", cast=["a", "b", "c"]),
                       shot("C", location="L", cast=["b"], keyframe_prompt="pinned"),
                       shot("D", location="L", solo=True, keyframe_prompt="first frame")]}
        groups = render.clip_groups(s)
        self.assertEqual([g["id"] for g in groups], ["A-C", "D"])
        self.assertEqual(render.needed_keyframes(s), {"A", "C", "D"})
        for name in ("plates/L.png", "masters/L.png", "keyframes/A.png", "keyframes/C.png"):
            write(self.p.path(name), name)
        images = render.reference_images(self.p, s, groups[0]["shots"])
        # Character sheets, then the place and its staging, then the compositions; only generated images need notes.
        self.assertEqual([path.relative_to(self.p.dir).as_posix() for path, _, _ in images],
                         ["assets/a.png", "assets/b.png", "plates/L.png", "masters/L.png",
                          "keyframes/A.png", "keyframes/C.png"])
        self.assertEqual([made for _, _, made in images], [False, False, True, True, True, True])
        prompt = render.group_prompt(self.p, s, groups[0], images)
        self.assertIn("[图片1]是穿蓝棉袄的胖小伙（小胖）的定妆照（三视图和脸部特写）", prompt)
        self.assertIn("[图片3]是这个地点的空景", prompt)
        self.assertIn("[图片4]是这个地点的站位母版", prompt)
        self.assertIn("[图片5]是镜头1的构图；[图片6]是镜头3的构图。", prompt)
        self.assertNotIn("第一帧", prompt)
        s["clip_groups"] = [{"shots": ["A", "B", "C"]}]
        self.assertEqual(render.needed_keyframes(s), {"A", "C", "D"})

    def test_lasting_changes_get_stage_masters_that_later_shots_follow(self):
        write(self.p.path("assets", "a.png"), "a")
        write(self.p.path("brief.json"), dict(self.p.brief, assets=[{"id": "a", "path": str(self.p.path("assets", "a.png"))}]))
        s = {"cast": [{"id": "a", "asset": "a", "name": "小胖", "look_zh": "胖小伙"}],
             "locations": [{"id": "L", "plate_prompt": "igloo", "blocking": "两道墙分三间"}],
             "shots": [shot("A", location="L", cast=["a"], keyframe_prompt="kick", changes="两道墙右移，右屋只剩一半"),
                       shot("B", location="L", cast=["a"]),
                       shot("C", location="L", cast=["a"], changes="第二道墙推到隧道口"),
                       shot("D", location="L", cast=["a"], keyframe_prompt="dog bed"),
                       shot("E", location="L", cast=["a"], changes="最后一镜的变化没有后续镜头")]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        self.assertEqual(render.stage_files(s), ["masters/L@A.png", "masters/L@C.png"])
        a, b, c, d, e = s["shots"]
        self.assertIsNone(render.stage_shot(s, a))
        self.assertEqual([render.stage_shot(s, x)["id"] for x in (b, c, d)], ["A", "A", "C"])
        drawn = []

        def draw(p, key, prompt, refs, dst):
            drawn.append((key, [r.name for r in refs], prompt))
            write(dst, key)
            return dst
        with patch.object(render, "_draw", side_effect=draw):
            render.draw_keyframe(self.p, s, d)
        # The plate, the staging master and both stages are drawn in order, each from the one before it.
        self.assertEqual([k for k, _, _ in drawn], ["plate:L", "master:L", "stage:L@A", "stage:L@C", "keyframe:D"])
        self.assertEqual(drawn[3][1][0], "L@A.png")
        self.assertIn("第二道墙推到隧道口", drawn[3][2])
        self.assertEqual(drawn[4][1][-1], "L@C.png")
        self.assertIn("never revert", drawn[4][2])
        self.assertIn("after A: 两道墙右移", drawn[4][2])
        self.assertNotIn("identical in every shot", drawn[4][2])

        write(self.p.path("keyframes", "A.png"), "A")
        g = render.clip_groups(s)[0]
        images = render.reference_images(self.p, s, g["shots"])
        self.assertEqual([path.name for path, _, _ in images],
                         ["a.png", "L.png", "L.png", "L@A.png", "L@C.png", "A.png", "D.png"])
        prompt = render.group_prompt(self.p, s, g, images)
        self.assertIn("[图片3]是这个地点开场时的站位母版", prompt)
        self.assertIn("[图片4]是镜头1之后的场景状态母版（两道墙右移，右屋只剩一半），镜头2起照这张", prompt)
        self.assertIn("[图片5]是镜头3之后的场景状态母版（第二道墙推到隧道口），镜头4起照这张", prompt)
        self.assertIn("开场站位：两道墙分三间", prompt)
        self.assertIn("镜头1结束时两道墙右移，右屋只剩一半，镜头2起保持。", prompt)
        self.assertIn("不复原", prompt)
        # A later solo take starts from the latest stage, not the opening layout.
        solo = render.reference_images(self.p, s, [d])
        self.assertEqual([path.name for path, _, _ in solo], ["a.png", "L.png", "L@C.png", "D.png"])
        self.assertIn("这个镜头之前的场景状态母版", render.video_prompt(self.p, s, d, solo))
        self.assertIn("masters/L@C.png", listen.reference_files(self.p))
        write(self.script, dict(s, shots=[dict(a, changes=" ")] + s["shots"][1:]))
        self.assertIn("changes must describe", " ".join(creative.check(self.p)))

    def test_scale_in_master_keyframe_and_cover(self):
        scene = {"id": "L"}
        first = shot("A", location="L", keyframe_prompt="A seated man")
        s = {"locations": [scene], "shots": [first]}
        write(self.script, s)
        self.assertIn(render.SCALE, render.master_prompt(self.p, s, scene)[0])
        self.assertIn(render.SCALE, render.keyframe_prompt(self.p, s, first)[0])
        with patch.object(render, "_draw") as draw:
            render.cover(self.p)
            self.assertIn(render.SCALE, draw.call_args.args[2])

    def test_empty_shot_is_flagged_as_a_note_only(self):
        write(self.p.path("assets", "a.png"), "x")
        write(self.p.path("brief.json"), {"max_seconds": 60, "aspect": "16:9",
                                          "assets": [{"id": "a", "path": str(self.p.path("assets", "a.png"))}]})
        write(self.script, {"cast": [{"id": "a", "asset": "a"}], "locations": [{"id": "L"}],
                            "shots": [shot("A", "无尽冬日", location="L", cast=["a"]), shot("B", location="L")]})
        notes = creative.notes(self.p)
        self.assertTrue(any(n.startswith("B: no cast in frame") for n in notes))
        self.assertFalse(any(n.startswith("A: no cast") for n in notes))
        self.assertEqual(creative.check(self.p), [])

    def test_references_stay_within_image_gen_limit(self):
        names = [f"p{i}" for i in range(6)]
        for name in names:
            write(self.p.path("assets", f"{name}.png"), "x")
        write(self.p.path("brief.json"), {"max_seconds": 60, "aspect": "16:9",
                                          "assets": [{"id": n, "path": str(self.p.path("assets", f"{n}.png"))} for n in names]})
        cast = [{"id": n, "asset": n, "look_en": f"look of {n}"} for n in names]
        scene = {"id": "L", "plate_prompt": "a terrace"}
        crowd = shot("A", location="L", cast=names[:4], keyframe_prompt="four people")
        pair = shot("B", location="L", cast=names[:2], keyframe_prompt="two people")
        everyone = shot("C", location="L", cast=names, keyframe_prompt="six people")
        s = {"cast": cast, "locations": [scene], "shots": [crowd, pair, everyone]}
        plate, master = self.p.path("plates", "L.png"), self.p.path("masters", "L.png")
        write(plate, "x")
        write(master, "x")

        prompt, refs = render.keyframe_prompt(self.p, s, crowd)      # 4 sheets + plate + master
        self.assertEqual(len(refs), codex_image.MAX_REFS)
        self.assertNotIn(plate, refs)
        self.assertEqual(refs[-1], master)
        self.assertIn("Image 5 = the staging master", prompt)
        self.assertNotIn("Image 6", prompt)

        prompt, refs = render.keyframe_prompt(self.p, s, pair)       # under the cap: nothing dropped
        self.assertEqual(refs[2:], [plate, master])

        prompt, refs = render.keyframe_prompt(self.p, s, everyone)   # sheets beyond the cap keep their look in words
        self.assertEqual(len(refs), codex_image.MAX_REFS)
        self.assertEqual(refs[-1], master)
        self.assertIn("No reference image attached for p4 (keep them as in the staging master): look of p4", prompt)
        self.assertIn("look of p5", prompt)

        prompt, refs = render.master_prompt(self.p, s, scene)        # 6 sheets + plate
        self.assertEqual(len(refs), codex_image.MAX_REFS)
        self.assertNotIn(plate, refs)
        self.assertIn("No reference image attached for p5: look of p5", prompt)

        with self.assertRaises(ValueError):
            codex_image.generate("x", self.p.path("out.png"), [plate] * 6)

    def test_visual_observations_bound_to_listed_files(self):
        frame = self.p.path("keyframes", "A.png")
        write(frame, "first")
        write(self.script, {"shots": [shot("A")]})
        note = {"keyframes/A.png": "膝盖在桌下，脚踩到地面"}
        with redirect_stdout(io.StringIO()) as out:
            with self.assertRaisesRegex(ValueError, "未列出"):
                listen.note_refs(self.p, note)
            self.assertEqual(listen.refs(self.p), [frame])
            self.assertIn(listen.REFERENCE_QUESTION, out.getvalue())
            with self.assertRaisesRegex(ValueError, "依据"):
                listen.note_refs(self.p, {"keyframes/A.png": " "})
            write(frame, "second")
            with self.assertRaisesRegex(ValueError, "已换图"):
                listen.note_refs(self.p, note)
            listen.refs(self.p, ["keyframes/A.png"])
            listen.note_refs(self.p, note)
            self.assertEqual(listen.refs(self.p), [])           # nothing left to look at
            self.assertEqual(listen.refs(self.p, everything=True), [frame])
        render.check_references(self.p, "L", [frame])
        write(frame, "third")
        with self.assertRaisesRegex(ValueError, "refs 测试"):
            render.check_references(self.p, "L", [frame])

    def test_one_take_shot_is_never_grouped(self):
        take = dict(shot("S02", "你来了", camera="跟拍"), seconds=14)
        take["dialogue"][0]["at"] = [1, 2]
        s = {"shots": [shot("S01", "开门"), take, shot("S03")]}
        self.assertEqual([g["id"] for g in render.clip_groups(s)], ["S01", "S02", "S03"])
        self.assertEqual(render.group_problems(s), [])
        self.assertIn("one-take", " ".join(render.group_problems(dict(s, clip_groups=[["S01", "S02"]]))))
        plain = {"shots": [shot("S01", "开门"), shot("S02", "你来了"), shot("S03")]}
        group = render.clip_groups(plain)[0]
        self.assertNotIn("镜头一直不切", render.group_prompt(self.p, plain, group, images=[]))

    def test_first_frame_mode_is_rejected(self):
        # A take started from a drawn keyframe keeps that image's look, which jumps against the other shots.
        for s in ({"shots": [shot("A"), dict(shot("B"), mode="frames")]},
                  {"shots": [shot("A"), shot("B")], "clip_groups": [{"shots": ["A", "B"], "mode": "frames"}]}):
            with self.subTest(s=s):
                write(self.script, s)
                self.assertIn(render.NO_MODE, " ".join(creative.check(self.p)))
        self.assertNotIn("mode", render.clip_groups({"shots": [shot("A")]})[0])

    def test_projects_share_one_queue_with_no_cap_by_default(self):
        import threading, time
        other = Project(self.p.dir.parent / "第二条")
        write(other.path("brief.json"), self.p.brief)
        write(self.script, {"shots": [shot("A", location="L1"), shot("B", location="L2"), shot("C", location="L3")]})
        write(other.path("script.json"), {"shots": [shot("A")]})
        running, peak, lock = [0], [0], threading.Lock()

        def take(p, s, g, force):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.2)
            with lock:
                running[0] -= 1
            return f"{p.name}:{g['id']}"

        with patch.object(render, "_shoot", side_effect=take), redirect_stdout(io.StringIO()):
            results = render.clips_many([self.p, other], check=False)
            self.assertEqual(peak[0], 4)                    # every group of both projects at once
            self.assertEqual(results[self.p.dir], {k: f"测试:{k}" for k in "ABC"})
            self.assertEqual(results[other.dir], {"A": "第二条:A"})
            peak[0] = 0
            render.clips_many([self.p, other], check=False, workers=2)
            self.assertEqual(peak[0], 2)

    def test_paid_reshoots_need_named_shots(self):
        for flags in (["--force"], ["--solo"], ["--solo", "--force"]):
            with self.subTest(flags=flags):
                result = subprocess.run([sys.executable, "-m", "boomer.drama", "clips", str(self.p.dir), *flags],
                                        capture_output=True, encoding="utf-8", errors="replace")
                self.assertEqual(result.returncode, 2)
                self.assertIn("--shots", result.stderr)

    def test_bad_groups_reported_without_partial_work(self):
        s = {"shots": [shot("A"), shot("B"), shot("C")]}
        for plan in [[[]], [["A", "C"]], [["A", "B"], ["B", "C"]], [["X"]], [{"shots": ["A"], "mode": "oops"}]]:
            with self.subTest(plan=plan):
                self.assertTrue(render.group_problems(dict(s, clip_groups=plan)))

    def test_every_take_stops_at_30_seconds(self):
        s = {"shots": [shot("A", window=15), shot("B", window=15)]}
        s["clip_groups"] = [["A", "B"]]
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        s["shots"][1]["window"] = 16
        write(self.script, s)
        self.assertIn("31s exceeds the 30s", " ".join(creative.check(self.p)))
        self.assertEqual(render.gen_seconds({"seconds": 30}), 30)
        write(self.script, {"shots": [shot("A", gen_seconds=30)]})
        self.assertEqual(creative.check(self.p), [])
        write(self.script, {"shots": [shot("A", gen_seconds=31)]})
        self.assertIn("gen_seconds", " ".join(creative.check(self.p)))

    def test_project_name_does_not_shadow_work_folder(self):
        with patch.dict(os.environ, {DATA_ENV: str(self.p.dir)}):
            self.assertEqual(Project("assets").dir, self.p.path("assets"))
            self.assertEqual(Project(self.p.dir).dir, self.p.dir)

    def test_parallel_jobs_respect_global_budget_and_deduplicate_names(self):
        for budget, count in [(2, 5), (8, 3), (1, 2)]:
            projects = [str(self.p.path(str(i))) for i in range(count)]
            calls = []
            def launch(command, **kwargs):
                calls.append(command)
                proc = Mock(stdout=[], wait=Mock(return_value=0))
                return nullcontext(proc)
            args = Namespace(cmd="qa", names=projects + projects[:1], workers=budget)
            with patch.object(cli.subprocess, "Popen", side_effect=launch):
                cli._many(args)
            self.assertEqual(len(calls), count)
            sizes = [int(c[c.index("--workers") + 1]) for c in calls]
            self.assertEqual(sum(sorted(sizes, reverse=True)[:budget]), budget)


class GenerationTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name))
        self.dst = self.p.path("clip.mp4")
        self.api = Mock()
        class GenerationFailed(RuntimeError):
            timed_out = False

            @property
            def generation(inner):
                return {"generation_id": self.api.wait.call_args.args[0]}

        self.api.GenerationFailed = GenerationFailed
        self.api.result_urls.return_value = ["local"]
        net = Mock()
        net.download.side_effect = lambda url, dst, timeout: dst.write_bytes(b"result")
        service = SimpleNamespace(lumos=self.api, net=net)
        modules = patch.dict(sys.modules, {"lumos_api": service})
        modules.start()
        self.addCleanup(modules.stop)
        self.submit = Mock(return_value={"generation_id": "new"})

        self.sleep = patch.object(render.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def run_clip(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return render._wait_download(self.p, "clip", self.submit, self.dst, fingerprint="same", **kwargs)

    def test_forced_retry_after_network_error_keeps_same_generation(self):
        self.api.wait.side_effect = [TimeoutError(), {}]
        self.assertEqual(self.run_clip(reroll=True).read_bytes(), b"result")
        self.submit.assert_called_once()
        self.assertEqual(self.api.wait.call_args_list[-1].args, ("new",))
        self.assertEqual(self.api.wait.call_args.kwargs, {"timeout": None, "poll": 60})
        self.assertTrue(self.p.state()["clip"]["done"])
        self.sleep.assert_called_once_with(180)

    def test_failed_generation_is_resubmitted_three_minutes_apart_then_skipped(self):
        self.submit.side_effect = [{"generation_id": f"g{n}"} for n in range(5)]
        self.api.wait.side_effect = self.api.GenerationFailed("moderation")
        with self.assertRaisesRegex(RuntimeError, "clip: Lumos failed 5 times, skipped.*#5 GenerationFailed"):
            self.run_clip()
        self.assertEqual(self.submit.call_count, 5)
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(180,)] * 4)
        self.assertFalse(self.dst.exists())
        self.assertIsNone(read(self.p.path("state.json"))["clip"])

    def test_timeout_budget_survives_network_errors_and_restart(self):
        failure = self.api.GenerationFailed("server timeout")
        failure.timed_out = True
        self.api.wait.side_effect = [TimeoutError()] + [failure] * 5
        with self.assertRaisesRegex(RuntimeError, "failed 6 times"):
            self.run_clip()
        with self.assertRaisesRegex(ValueError, "timeout retries exhausted"):
            self.run_clip()
        self.assertEqual(self.submit.call_count, 5)
        self.assertEqual(self.sleep.call_count, 5)

    def test_recovers_within_retries(self):
        self.submit.side_effect = [RuntimeError("network error"), {"generation_id": "g1"}, {"generation_id": "g2"}]
        self.api.wait.side_effect = [self.api.GenerationFailed(), {}]
        self.assertEqual(self.run_clip().read_bytes(), b"result")
        self.assertEqual(self.submit.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(self.p.state()["clip"], {"generation_id": "g2", "fingerprint": "same", "done": True})

    def test_own_checks_are_not_retried(self):
        self.submit.side_effect = ValueError("参考图待检查")
        with self.assertRaises(ValueError):
            self.run_clip()
        self.submit.assert_called_once()
        self.sleep.assert_not_called()

    def test_failed_image_is_not_automatically_paid_for_again(self):
        with patch.object(codex_image, "_generate_once", side_effect=codex_image.ImageFailed("no image")) as run:
            with self.assertRaises(codex_image.ImageFailed):
                codex_image.generate("test", self.p.path("image.png"))
            run.assert_called_once()

    def test_new_jobs_check_used_images_before_upload_but_resume_does_not(self):
        self.api.SEEDANCE_LIMITS = {"images": 30, "image_edge": (300, 6000), "image_aspect": (0.4, 2.5)}
        write(self.p.path("brief.json"), {"aspect": "16:9"})
        first, second = shot("A", location="L"), shot("B", location="L")
        s = {"shots": [first, second]}
        group = render.clip_groups(s)[0]
        paths = ["plates/L.png", "masters/L.png", "keyframes/A.png", "keyframes/B.png"]
        for name in paths:
            write(self.p.path(name), name)
        records = {name: {"note": "身高与门框协调", "sha256": hashlib.sha256(name.encode()).hexdigest()}
                   for name in paths}
        notes = self.p.path("review", "references.json")
        self.p.path("clips", "groups").mkdir(parents=True)
        with patch.object(render, "_upload") as upload, patch.object(render, "split_group"), redirect_stdout(io.StringIO()):
            for missing in paths:
                write(notes, {k: v for k, v in records.items() if k != missing})
                with self.assertRaisesRegex(ValueError, missing):
                    render._shoot(self.p, s, group, True)
            upload.assert_not_called()
            write(notes, records)
            self.api.submit_seedance_reference.return_value = {"id": "started"}
            self.api.wait.side_effect = [TimeoutError()] * 5 + [{}]
            with self.assertRaisesRegex(RuntimeError, "Lumos failed 5 times"):
                render._shoot(self.p, s, group, True)
            notes.unlink()
            render._shoot(self.p, s, group, True)
            self.assertEqual(upload.call_count, len(paths))
            self.api.submit_seedance_reference.assert_called_once()

    def test_quality_reshoots_stop_after_four(self):
        self.api.SEEDANCE_LIMITS = {"images": 30, "image_edge": (300, 6000), "image_aspect": (0.4, 2.5)}
        write(self.p.path("brief.json"), {"aspect": "16:9"})
        s = {"shots": [shot("A")]}
        group = {"id": "A", "shots": s["shots"]}
        write(self.p.path("keyframes", "A.png"), "frame")
        write(self.p.path("review", "references.json"),
              {"keyframes/A.png": {"note": "比例协调", "sha256": hashlib.sha256(b"frame").hexdigest()}})
        self.api.submit_seedance_reference.side_effect = [{"id": f"g{n}"} for n in range(6)]
        self.api.wait.return_value = {}
        with patch.object(render, "_upload"), patch.object(render, "_discard_review"), redirect_stdout(io.StringIO()):
            render._shoot(self.p, s, group, True)        # the first take replaces nothing
            self.assertNotIn("reshoot:A", self.p.state())
            for n in range(1, 5):
                render._shoot(self.p, s, group, True)
                self.assertEqual(self.p.state()["reshoot:A"], n)
            with self.assertRaisesRegex(ValueError, "A 已质量返工 4 次"):
                render._shoot(self.p, s, group, True)
            render._shoot(self.p, s, group, False)       # a resume or plain rerun is not a reshoot
        self.assertEqual(self.api.submit_seedance_reference.call_count, 5)
        self.sleep.assert_not_called()

    def test_changed_prompt_or_finished_reroll_gets_new_id(self):
        for fingerprint, done in (("different", False), ("same", True)):
            self.p.remember("clip", {"generation_id": "old", "fingerprint": fingerprint, "done": done})
            self.run_clip(reroll=done)
            self.assertEqual(self.p.state()["clip"]["generation_id"], "new")
        self.assertEqual(self.submit.call_count, 2)
