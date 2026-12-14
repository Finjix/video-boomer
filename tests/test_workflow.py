import io
import os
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
from boomer.drama import creative, render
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

    def test_group_plan_does_not_shorten_long_dialogue(self):
        s = {"shots": [shot("A", "一" * 28), shot("B", window=22), shot("C"), shot("D", solo=True, gen_seconds=5)]}
        groups = render.clip_groups(s)
        self.assertEqual([g["id"] for g in groups], ["A-B", "C", "D"])
        self.assertEqual(render.needed_keyframes(s), {"A", "C", "D"})
        self.assertEqual(render.group_timing(groups[0]["shots"])[0], 30)
        self.assertEqual(render.group_timing(groups[-1]["shots"]), (5, [(0, 5)]))
        self.assertEqual(render.group_problems(s), [])

    def test_bad_groups_reported_without_partial_work(self):
        s = {"shots": [shot("A"), shot("B"), shot("C")]}
        for plan in [[[]], [["A", "C"]], [["A", "B"], ["B", "C"]], [["X"]], [{"shots": ["A"], "mode": "oops"}]]:
            with self.subTest(plan=plan):
                self.assertTrue(render.group_problems(dict(s, clip_groups=plan)))

    def test_long_manual_take_warns_only_until_service_limit(self):
        s = {"shots": [shot("A", window=25), shot("B", window=20)]}
        self.assertEqual(len(render.clip_groups(s)), 2)
        s["clip_groups"] = [["A", "B"]]
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        self.assertTrue(any("45s" in warning for warning in creative.notes(self.p)))
        s["shots"][1]["window"] = 21
        write(self.script, s)
        self.assertIn("46s", " ".join(creative.check(self.p)))
        self.assertEqual(render.gen_seconds({"seconds": 45}), 45)
        write(self.script, {"shots": [shot("A", gen_seconds=41)]})
        self.assertEqual(creative.check(self.p), [])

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
        self.api.GenerationFailed = type("GenerationFailed", (RuntimeError,), {})
        self.api.result_urls.return_value = ["local"]
        net = Mock()
        net.download.side_effect = lambda url, dst, timeout: dst.write_bytes(b"result")
        service = SimpleNamespace(lumos=self.api, net=net)
        modules = patch.dict(sys.modules, {"lumos_api": service})
        modules.start()
        self.addCleanup(modules.stop)
        self.submit = Mock(return_value={"generation_id": "new"})

    def run_clip(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return render._wait_download(self.p, "clip", self.submit, self.dst, fingerprint="same", **kwargs)

    def test_forced_retry_after_network_error_keeps_same_generation(self):
        self.api.wait.side_effect = [TimeoutError(), {}]
        with self.assertRaises(TimeoutError):
            self.run_clip(reroll=True)
        self.assertEqual(self.p.state()["clip"]["generation_id"], "new")
        self.assertEqual(self.run_clip(reroll=True).read_bytes(), b"result")
        self.submit.assert_called_once()
        self.assertTrue(self.p.state()["clip"]["done"])

    def test_failed_image_is_not_automatically_paid_for_again(self):
        with patch.object(codex_image, "_generate_once", side_effect=codex_image.ImageFailed("no image")) as run:
            with self.assertRaises(codex_image.ImageFailed):
                codex_image.generate("test", self.p.path("image.png"))
            run.assert_called_once()

    def test_terminal_failure_does_not_resubmit(self):
        self.api.wait.side_effect = self.api.GenerationFailed()
        with self.assertRaises(self.api.GenerationFailed):
            self.run_clip()
        self.submit.assert_called_once()
        self.assertIsNone(read(self.p.path("state.json"))["clip"])

    def test_changed_prompt_or_finished_reroll_gets_new_id(self):
        for fingerprint, done in (("different", False), ("same", True)):
            self.p.remember("clip", {"generation_id": "old", "fingerprint": fingerprint, "done": done})
            self.run_clip(reroll=done)
            self.assertEqual(self.p.state()["clip"]["generation_id"], "new")
        self.assertEqual(self.submit.call_count, 2)
