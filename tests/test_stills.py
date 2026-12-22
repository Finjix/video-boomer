"""Reference stills: asked for in the script, drawn one image at a time, accepted by the agent, then given to takes."""
import io
import itertools
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from boomer.drama import __main__ as cli
from boomer.drama import creative, render, stage, stills
from boomer.drama.project import Project, read, write


def picture(path: Path, size=(640, 360), colour="orange") -> Path:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, colour).save(path)
    return path


class StillsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "测试")
        sheet = picture(self.p.path("assets", "a.png"), (1536, 1024), "white")
        write(self.p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60,
                                          "assets": [{"id": "a", "path": str(sheet)}]})
        self.still = {"id": "tent", "prompt": "一顶小帐篷只到大人的腰，胖小伙站在旁边", "use": "帐篷的大小，人和帐篷的位置关系",
                      "shots": ["B", "C"], "cast": ["a"]}
        self.write_script()
        self.api = Mock()

        class GenerationFailed(RuntimeError):
            def __init__(self, generation=None):
                super().__init__("failed")
                self.generation, self.timed_out = generation or {}, False
        self.api.GenerationFailed = GenerationFailed
        self.api.SEEDANCE_LIMITS = {"images": 30, "image_edge": (300, 6000), "image_aspect": (0.4, 2.5)}
        self.api.upload.return_value = {"media_id": "ref"}
        self.api.submit_nano_banana.return_value = {"generation_id": "img"}
        self.api.submit_seedance_reference.return_value = {"generation_id": "vid"}
        self.api.wait.return_value = {}
        self.api.result_urls.return_value = ["u1"]
        colours = itertools.cycle(["red", "green", "blue", "yellow", "purple", "cyan", "gray", "pink"])
        net = Mock()
        net.download.side_effect = lambda url, dst, timeout: (
            picture(dst, (1360, 765), next(colours)) if dst.suffix == ".png" else dst.write_bytes(b"video"))
        modules = patch.dict(sys.modules, {"lumos_api": SimpleNamespace(lumos=self.api, net=net)})
        modules.start()
        self.addCleanup(modules.stop)
        patch.object(render.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def write_script(self, **still):
        def shot(sid):
            return {"id": sid, "seconds": 2, "location": "L", "cast": ["a"], "video_prompt": "胖小伙走过来"}
        script = {"title": "示例", "cast": [{"id": "a", "asset": "a", "look_zh": "胖小伙", "name": "宅男"}],
                  "locations": [{"id": "L", "place": "雪地空地", "stage": {"marks": [{"who": "a", "x": 0.5, "z": 0.5}]}}],
                  "shots": [shot("A"), shot("B"), shot("C")], "stills": [dict(self.still, **still)]}
        write(self.p.path("script.json"), script)
        return script

    def generate(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return stills.generate(self.p, **kwargs)

    def test_script_errors_name_the_still_and_the_field(self):
        s = self.write_script()
        self.assertEqual(stills.problems(s), [])
        cases = [({"id": "a b"}, "id must be letters"), ({"use": " "}, "use must say in words"),
                 ({"shots": []}, "shots must list"), ({"shots": ["Z"]}, "unknown shot Z"),
                 ({"cast": ["b"]}, "unknown cast b"), ({"stills": ["later"]}, "must be a still listed before it"),
                 ({"from": "B"}, "from B must come before every shot"), ({"from": "A@x"}, "from must be a shot id"),
                 ({"keyframe": "x"}, "unknown field 'keyframe'"), ({"stills": 1}, "stills must be a list")]
        for change, message in cases:
            with self.subTest(change=change):
                self.assertTrue(any(message in e for e in stills.problems(self.write_script(**change))),
                                stills.problems(self.write_script(**change)))
        s = self.write_script()
        s["cast"][0].pop("asset")
        self.assertTrue(any("has no character sheet" in e for e in stills.problems(s)))
        s = self.write_script(cast=["a"] * 5)
        self.assertTrue(any("at most 4" in e for e in stills.problems(s)))

    def accept(self, *ids):
        with redirect_stdout(io.StringIO()):
            return stills.accept(self.p, list(ids))

    def test_a_take_is_shot_only_with_an_accepted_still_of_the_current_script(self):
        s = self.p.script()
        stage.draw_all(self.p, s)
        take = render.clip_groups(s)[0]
        self.assertEqual(stills.status(self.p, s, s["stills"][0]), (False, "not generated yet"))
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "参考照还不能用，未提交：tent"):
            render._shoot(self.p, s, take, False)
        self.api.submit_seedance_reference.assert_not_called()

        rec = self.generate()["tent"]
        prompt = self.api.submit_nano_banana.call_args.args[0]
        self.assertIn("[图片1]是胖小伙（宅男）的定妆照", prompt)
        self.assertIn("地点：雪地空地", prompt)
        self.assertIn("一顶小帐篷只到大人的腰", prompt)
        self.assertIn("横构图（16:9）", prompt)
        self.assertEqual(self.api.submit_nano_banana.call_args.kwargs,
                         {"aspect_ratio": "16:9", "resolution": "2K", "sample_count": 1})
        self.assertEqual([c.args[1] for c in self.api.upload.call_args_list], ["image-to-image"])
        self.assertEqual(rec["content"], render._content(stills.path(self.p, "tent")))
        self.assertTrue(Path(rec["board"]).exists())
        self.assertIn("人脸和文字检测已关", rec["hints"][0])
        self.assertEqual(stills.status(self.p, s, s["stills"][0]), (False, "generated, not checked yet"))

        self.assertIn("the takes of B, C get it", self.accept("tent")[0])
        self.assertEqual(stills.status(self.p, s, s["stills"][0]), (True, "checked and accepted"))
        self.generate()                                     # the same script and references: no new generation
        self.assertEqual(self.api.submit_nano_banana.call_count, 1)

        images = render.reference_images(self.p, s, take["shots"])
        self.assertEqual([i["kind"] for i in images], ["sheet", "stage", "still"])
        self.assertEqual(images[2]["text"], "参考照（镜头2、3用）：帐篷的大小，人和帐篷的位置关系照这张图，人物的长相和衣着仍以定妆照为准")
        prompt = render.take_prompt(self.p, s, take["shots"], images)
        self.assertIn("[图片3]是参考照（镜头2、3用）", prompt)
        self.assertIn("参考照只照它说明的内容，画面质感按真实电影实拍", prompt)
        with redirect_stdout(io.StringIO()), patch.object(render, "split_group", return_value={}):
            render._shoot(self.p, s, take, False)
        self.api.submit_seedance_reference.assert_called_once()
        self.assertEqual(read(self.p.path("clips", "groups", f"{take['id']}.refs.json"))["stills"],
                         {"tent": render._content(stills.path(self.p, "tent"))})

        s = self.write_script(prompt="帐篷只到膝盖")      # a changed still: the old acceptance no longer counts
        self.assertIn("changed since it was generated", stills.status(self.p, s, s["stills"][0])[1])
        with self.assertRaisesRegex(ValueError, "generate it again"):
            stills.accept(self.p, ["tent"])
        picture(stills.path(self.p, "tent"), colour="white")       # the image is not the one generated
        self.write_script()
        with self.assertRaisesRegex(ValueError, "the image changed after it was generated"):
            stills.accept(self.p, ["tent"])

    def test_a_still_over_a_clip_frame_waits_for_the_clip_and_one_over_a_still_for_its_acceptance(self):
        self.still = {"id": "prop", "prompt": "一顶橙色小帐篷", "use": "帐篷的样子", "shots": ["C"]}
        s = self.write_script()
        s["stills"].append({"id": "after", "prompt": "帐篷塌了", "use": "塌了以后的样子", "shots": ["C"],
                            "stills": ["prop"], "from": "A@1"})
        write(self.p.path("script.json"), s)
        self.assertEqual(stills.problems(s), [])
        results = self.generate()
        self.assertIn("make prop usable first", str(results["after"]))
        self.assertEqual(self.api.submit_nano_banana.call_count, 1)         # only prop
        self.accept("prop")
        self.assertIn("which has no clip yet", str(self.generate(only=["after"])["after"]))
        write(self.p.path("clips", "A.mp4"), "clip of A")
        with patch.object(render, "_grab", side_effect=lambda clip, t, dst: picture(dst, colour="black")) as grab:
            self.generate(only=["after"])
        self.assertEqual(grab.call_args.args[1], 1.0)
        prompt, uploaded = self.api.submit_nano_banana.call_args.args
        self.assertEqual(len(uploaded), 2)
        self.assertIn("[图片1]是参考照 prop：帐篷的样子照这张", prompt)
        self.assertIn("[图片2]是片中镜头 A 的一帧：在这张画面上改", prompt)
        self.assertNotIn("地点：", prompt)
        self.accept("after")
        after = s["stills"][1]
        self.assertTrue(stills.status(self.p, s, after)[0])
        write(self.p.path("clips", "A.mp4"), "A shot again")                 # the frame it was drawn over is gone
        self.assertIn("changed since", stills.status(self.p, s, after)[1])
        write(self.p.path("clips", "A.mp4"), "clip of A")
        self.generate(only=["prop"], force=True)                              # a redrawn still it builds on
        self.accept("prop")
        self.assertIn("changed since", stills.status(self.p, s, after)[1])

    def test_check_notes_and_stale_takes(self):
        self.assertEqual(creative.check(self.p), [])
        self.assertIn("still tent: not generated yet -- B, C are not shot until it is accepted",
                      " ".join(creative.notes(self.p)))
        s = self.p.script()
        self.generate()
        self.accept("tent")
        for sid in "ABC":
            write(self.p.path("clips", f"{sid}.mp4"), sid)
            write(self.p.path("clips", f"{sid}.src.json"), {"group": "A-C"})
        write(self.p.path("clips", "groups", "A-C.refs.json"),
              {"images": [], "relay": {}, "stills": {"tent": render._content(stills.path(self.p, "tent"))}})
        self.assertEqual(render.stale(self.p, s), [])
        self.generate(only=["tent"], force=True)
        self.assertIn("A-C: 用的参考照 tent 现在不能用（generated, not checked yet）", render.stale(self.p, s)[0])
        self.assertIn("already shot: B, C", self.accept("tent")[0])
        self.assertEqual(render.stale(self.p, s), ["A-C: 用的是参考照 tent 的旧版（已重新生成），看是否还合适，不行就重拍"])
        s = self.write_script(prompt="帐篷只到膝盖")      # the still the takes were shot from no longer counts
        self.assertEqual(len(render.stale(self.p, s)), 1)
        self.assertIn("A-C: 用的参考照 tent 现在不能用（the script or a reference image changed", render.stale(self.p, s)[0])
        self.assertIn("B, C were shot without it", " ".join(creative.notes(self.p)))
        self.assertNotIn("are not shot until", " ".join(creative.notes(self.p)))
        write(self.p.path("clips", "groups", "A-C.refs.json"), {"images": [], "relay": {}, "stills": {}})
        self.generate()
        self.accept("tent")
        self.assertEqual(render.stale(self.p, s), ["A-C: 拍的时候还没有参考照 tent（脚本给 B、C），看是否要重拍"])

    def test_a_shot_given_a_still_drawn_over_an_earlier_shot_is_never_in_that_shots_take(self):
        self.still = {"id": "after", "prompt": "帐篷塌了", "use": "塌了以后的样子", "shots": ["C"], "from": "A@1"}
        s = self.write_script()
        self.assertEqual([g["id"] for g in render.clip_groups(s)], ["A-B", "C"])
        self.assertFalse(any("能并成一条" in n for n in render.plan_notes(s, render.clip_groups(s))))  # no merging back
        s["clip_groups"] = [["A", "B", "C"]]
        self.assertEqual(render.group_problems(s), ["clip group ['A', 'B', 'C']: C get a still drawn over a frame of A, "
                                                    "which must be shot first -- end the group after A"])
        # A still built on that one waits for the same clip: B, given it, leaves A's take too.
        s = self.write_script()
        s["stills"].append({"id": "close", "prompt": "塌帐篷近景", "use": "塌了的样子", "shots": ["B"], "stills": ["after"]})
        self.assertEqual(stills.problems(s), [])
        self.assertEqual([g["id"] for g in render.clip_groups(s)], ["A", "B-C"])
        s["clip_groups"] = [["A", "B"]]
        self.assertIn("B get a still drawn over a frame of A", " ".join(render.group_problems(s)))
        s.pop("clip_groups")
        s["stills"][0]["from"] = "B"                     # B would need its own clip to be shot: never possible
        self.assertEqual(stills.problems(s), ["still close: builds on after, drawn over a frame of B, so B must come "
                                              "before every shot that gets it"])

    def test_takes_are_not_suggested_to_merge_when_that_hands_a_still_to_other_shots(self):
        s = self.write_script(shots=["B"])
        s["clip_groups"] = [["A", "B"], ["C"]]
        relay = patch.object(render, "waits_for", side_effect=lambda s, takes, g: ["A-B"] if g["id"] == "C" else [])
        with relay:                                  # C waits for A-B, but merging would hand C the still kept to B
            self.assertFalse(any("能并成一条" in n for n in render.plan_notes(s, render.clip_groups(s))))
            s["stills"][0]["shots"] = ["B", "C"]          # both takes get it already
            self.assertTrue(any("能并成一条" in n for n in render.plan_notes(s, render.clip_groups(s))))
            s["stills"] = []
            self.assertTrue(any("能并成一条" in n for n in render.plan_notes(s, render.clip_groups(s))))

    def test_the_board_shows_every_reference_and_vertical_stills_keep_the_safe_area(self):
        names = ["a", "b", "c", "d"]
        colours = {"a": "red", "b": "lime", "c": "blue", "d": "yellow"}
        assets = [{"id": n, "path": str(picture(self.p.path("assets", f"{n}.png"), (1450, 816), colours[n]))}
                  for n in names]
        write(self.p.path("brief.json"), dict(self.p.brief, assets=assets, aspect="9:16"))
        s = self.write_script(cast=names)
        s["cast"] = [{"id": n, "asset": n, "name": n} for n in names]
        for x in s["shots"]:
            x["cast"] = names
        write(self.p.path("script.json"), s)
        self.assertEqual(stills.problems(s), [])
        rec = self.generate()["tent"]
        self.assertIn(render.VERTICAL_SAFE, self.api.submit_nano_banana.call_args.args[0])
        self.assertEqual(self.api.submit_nano_banana.call_args.kwargs["aspect_ratio"], "9:16")
        from PIL import Image
        with Image.open(rec["board"]) as board:
            seen = {board.getpixel((x, y)) for x in range(0, 1440, 16) for y in range(0, 700, 8)}
        self.assertTrue(all(any(abs(a - b) < 40 for a, b in zip(px, want)) for want in
                            [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)] for px in [
                                min(seen, key=lambda q: sum(abs(a - b) for a, b in zip(q, want)))]))

    def test_text_clues_skip_window_shapes_and_name_text_on_people(self):
        import numpy as np
        from boomer.drama import faces, glyphs
        face = {"who": "a", "near": "a", "sim": 0.9, "second": 0.1, "print": False, "box": [600, 100, 60, 60]}
        boxes = [{"box": [100, 100, 120, 110], "score": 0.95},       # a window pane: square, not a line of text
                 {"box": [100, 400, 300, 40], "score": 0.95},        # a sign off the people
                 {"box": [580, 250, 120, 30], "score": 0.95}]        # a print on the shirt under the face
        with patch.dict("os.environ", {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(faces, "read_image", return_value=np.zeros((720, 1280, 3), np.uint8)), \
                patch.object(faces, "gallery", return_value=({"a": []}, [])), \
                patch.object(faces, "scan", return_value=[face]), patch.object(glyphs, "detect", return_value=boxes):
            clues, drawn = stills.hints(self.p, self.p.script(), self.p.script()["stills"][0], Path("x.png"))
        self.assertEqual(clues, ["可能有字 1 处（对照图上框出）：脚本没写明的字要重新生成",
                                 "人身上或身后可能有字 1 处（框出）：定妆照上就有的印花不算，看是不是乱码"])
        self.assertEqual(drawn, [[100, 400, 300, 40], [580, 250, 120, 30]])

    def test_forced_regeneration_needs_ids_and_waits_for_the_still_it_builds_on(self):
        run = subprocess.run([sys.executable, "-m", "boomer.drama", "stills", str(self.p.dir), "--force"],
                             capture_output=True, text=True, encoding="utf-8", cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(run.returncode, 2)
        self.assertIn("name them with --ids", run.stderr)
        s = self.write_script()
        s["stills"].append({"id": "scene", "prompt": "帐篷在雪地里", "use": "场景", "shots": ["C"], "stills": ["tent"]})
        write(self.p.path("script.json"), s)
        self.generate(only=["tent"])
        self.accept("tent")
        results = self.generate(force=True)
        self.assertIn("drawn again in this run", str(results["scene"]))
        self.assertEqual(self.api.submit_nano_banana.call_count, 2)     # tent twice, scene never
        # Two levels down, and with the still in between left out of --ids: still not drawn over the old images.
        s["stills"].append({"id": "close", "prompt": "帐篷近景", "use": "近景", "shots": ["C"], "stills": ["scene"]})
        write(self.p.path("script.json"), s)
        for ids in (["tent", "scene", "close"], ["tent", "close"]):
            with self.subTest(ids=ids):
                self.accept("tent")
                self.generate(only=["scene"])
                self.accept("scene")
                calls = self.api.submit_nano_banana.call_count
                results = self.generate(only=ids, force=True)
                self.assertIn("drawn again in this run", str(results["close"]))
                self.assertEqual(self.api.submit_nano_banana.call_count, calls + 1)      # tent only

    def test_one_prompt_is_drawn_at_most_five_times_and_free_redownloads_do_not_count(self):
        self.generate()
        for _ in range(3):                          # stopped mid-swap: the finished job is downloaded again, not paid
            write(self.p.path("stills", "tent.json"), {})
            self.generate()
        picture(stills.path(self.p, "tent"), colour="white")       # an image changed by hand is drawn again too
        self.generate()
        self.assertEqual(self.api.submit_nano_banana.call_count, 1)
        for _ in range(stills.MAX_DRAWS - 1):
            self.assertNotIsInstance(self.generate(only=["tent"], force=True)["tent"], Exception)
        self.assertRegex(str(self.generate(only=["tent"], force=True)["tent"]), "已生成 5 次，未提交。别再重抽，换个做法")
        self.assertEqual(self.api.submit_nano_banana.call_count, stills.MAX_DRAWS)
        self.write_script(prompt="帐篷只到膝盖，帐篷里没有灯")      # another way of asking starts again
        self.assertNotIsInstance(self.generate()["tent"], Exception)
        self.assertEqual(self.api.submit_nano_banana.call_count, stills.MAX_DRAWS + 1)

    def test_a_redraw_whose_submission_fails_once_is_still_a_new_image(self):
        self.generate()
        self.accept("tent")
        old = stills.path(self.p, "tent").read_bytes()
        self.api.submit_nano_banana.side_effect = [ConnectionError("reset"), {"generation_id": "img2"}]
        self.generate(only=["tent"], force=True)
        self.assertEqual(self.api.submit_nano_banana.call_count, 3)
        self.assertNotEqual(stills.path(self.p, "tent").read_bytes(), old)

    def test_an_interrupted_redraw_keeps_the_old_image_and_its_acceptance(self):
        self.generate()
        self.accept("tent")
        old = stills.path(self.p, "tent").read_bytes()
        self.api.wait.side_effect = RuntimeError("network error")       # every retry fails: the run gives up
        self.assertIsInstance(self.generate(only=["tent"], force=True)["tent"], RuntimeError)
        s = self.p.script()
        self.assertEqual(stills.status(self.p, s, s["stills"][0]), (True, "checked and accepted"))
        self.assertEqual(stills.path(self.p, "tent").read_bytes(), old)

    def test_a_stop_before_the_new_image_is_swapped_in_leaves_the_old_one_current(self):
        self.generate()
        self.accept("tent")
        old = stills.path(self.p, "tent").read_bytes()
        with patch.object(stills, "_board", side_effect=PermissionError("board.jpg is open")):
            self.assertIsInstance(self.generate(only=["tent"], force=True)["tent"], PermissionError)
        s = self.p.script()
        self.assertEqual(stills.status(self.p, s, s["stills"][0]), (True, "checked and accepted"))
        self.assertEqual(stills.path(self.p, "tent").read_bytes(), old)           # what the board shows
        self.generate(only=["tent"], force=True)
        self.assertNotEqual(stills.path(self.p, "tent").read_bytes(), old)
        self.assertEqual(stills.status(self.p, s, s["stills"][0]), (False, "generated, not checked yet"))
        self.assertEqual(sorted(x.name for x in self.p.path("stills").glob("tent.*")),
                         ["tent.board.jpg", "tent.json", "tent.png", "tent.prompt.txt"])

    def test_a_take_keeps_its_copy_of_the_still_until_a_reshoot_lands(self):
        s = self.p.script()
        stage.draw_all(self.p, s)
        take = render.clip_groups(s)[0]
        self.generate()
        self.accept("tent")
        refs = self.p.path("clips", "groups", f"{take['id']}.refs.json")
        with redirect_stdout(io.StringIO()), patch.object(render, "split_group", return_value={}):
            render._shoot(self.p, s, take, False)
        first = Path(next(i for i in read(refs)["images"] if ".still-" in i))
        shot_from = first.read_bytes()
        self.generate(only=["tent"], force=True)
        self.accept("tent")
        self.api.submit_seedance_reference.side_effect = ValueError("reshoot cap reached")
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "reshoot cap"):
            render._shoot(self.p, s, take, True)
        self.assertEqual(Path(next(i for i in read(refs)["images"] if ".still-" in i)), first)
        self.assertEqual(first.read_bytes(), shot_from)          # the copy the existing take was shot from
        self.api.submit_seedance_reference.side_effect = None
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(PermissionError, "open in a player"), \
                patch.object(render, "split_group", side_effect=PermissionError("B.mp4 is open in a player")):
            render._shoot(self.p, s, take, True)              # the take came back but its shots were not replaced
        self.assertEqual(Path(next(i for i in read(refs)["images"] if ".still-" in i)), first)
        self.assertEqual(first.read_bytes(), shot_from)
        with redirect_stdout(io.StringIO()), patch.object(render, "split_group", return_value={}):
            render._shoot(self.p, s, take, True)
        now = Path(next(i for i in read(refs)["images"] if ".still-" in i))
        self.assertNotEqual(now, first)
        self.assertEqual(sorted(x.name for x in now.parent.glob(f"{take['id']}.still-*")), [now.name])

    def test_ok_needs_a_generated_still(self):
        with self.assertRaisesRegex(SystemExit, "nothing generated yet"):
            cli._stills(Namespace(ok=["tent"], ids=None, force=False), self.p)
        with self.assertRaisesRegex(SystemExit, "unknown stills nope"):
            cli._stills(Namespace(ok=["nope"], ids=None, force=False), self.p)
        with self.assertRaisesRegex(SystemExit, "unknown stills: nope"):
            cli._stills(Namespace(ok=None, ids=["nope"], force=False), self.p)


if __name__ == "__main__":
    unittest.main()
