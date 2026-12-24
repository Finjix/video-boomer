"""Drawn reference images: plates, staging and stage masters and keyframes worked out from the script, drawn one
image at a time once what they build on is accepted, accepted by the agent, then given to takes."""
import io
import itertools
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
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
        assets = [{"id": n, "path": str(picture(self.p.path("assets", f"{n}.png"), (1536, 1024), c))}
                  for n, c in (("a", "white"), ("b", "gray"))]
        write(self.p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60, "assets": assets})
        self.write_script()
        self.api = Mock()

        class GenerationFailed(RuntimeError):
            def __init__(self, generation=None):
                super().__init__("failed")
                self.generation, self.timed_out = generation or {}, False
        self.api.GenerationFailed = GenerationFailed
        self.api.upload.return_value = {"media_id": "ref"}
        self.api.submit_nano_banana.return_value = {"generation_id": "img"}
        self.api.submit_image_to_video.return_value = {"generation_id": "vid"}
        self.api.wait.return_value = {}
        self.api.result_urls.return_value = ["u1"]
        colours = itertools.cycle(["red", "green", "blue", "yellow", "purple", "cyan", "gray", "pink"])
        net = Mock()
        net.download.side_effect = lambda url, dst, timeout: (
            picture(dst, (1360, 765), next(colours)) if dst.suffix == ".png" else dst.write_bytes(b"video"))
        modules = patch.dict(sys.modules, {"lumos_api": SimpleNamespace(lumos=self.api, net=net)})
        modules.start()
        self.addCleanup(modules.stop)
        patch.object(render.media, "drop_repeats").start()          # the takes here are not videos
        patch.object(render.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def write_script(self, change=None, **loc):
        """L: A (a), B (a; the tent falls in), C (a and b); M: D (a). Takes A-C and D."""
        def shot(sid, location="L", cast=("a",), **more):
            return {"id": sid, "seconds": 2, "location": location, "cast": list(cast), "video_prompt": "胖小伙走过来",
                    **more}
        script = {"title": "示例",
                  "cast": [{"id": "a", "asset": "a", "look_zh": "胖小伙", "name": "宅男"},
                           {"id": "b", "asset": "b", "look_zh": "瘦高个", "name": "史密斯"}],
                  "locations": [dict({"id": "L", "place": "雪地空地，中间一顶小帐篷", "blocking": "胖小伙站在帐篷左边",
                                      "stage": {"marks": [{"who": "a", "x": 0.4, "z": 0.5},
                                                          {"item": "帐篷", "x": 0.6, "z": 0.5}]}}, **loc),
                                {"id": "M", "place": "雪地摩托的车座上"}],
                  "shots": [shot("A", keyframe_prompt="胖小伙站在帐篷边的中景，皱着眉看帐篷", shot="中景"),
                            shot("B", changes="帐篷被压塌了", stage={"marks": [{"item": "帐篷", "h": 0.2}]}),
                            shot("C", cast=("a", "b")),
                            shot("D", location="M", keyframe_prompt="胖小伙坐在车座上的近景", shot="近景")]}
        if change:
            change(script)
        write(self.p.path("script.json"), script)
        return script

    def generate(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return stills.generate(self.p, **kwargs)

    def edit(self, sid, change):
        with redirect_stdout(io.StringIO()):
            return stills.edit(self.p, sid, change)

    def accept(self, *ids):
        with redirect_stdout(io.StringIO()):
            return stills.accept(self.p, list(ids))

    def entry(self, sid, s=None):
        return next(e for e in stills.entries(s or self.p.script()) if e["id"] == sid)

    def draw_everything(self):
        """Generate and accept layer by layer until every image is accepted."""
        while True:
            drawn = [k for k, v in self.generate().items() if not isinstance(v, Exception)
                     and not stills.status(self.p, self.p.script(), self.entry(k))[0]]
            if not drawn:
                return
            self.accept(*drawn)

    def test_the_images_are_worked_out_from_the_script(self):
        s = self.p.script()
        got = {e["id"]: (e["kind"], e["shots"], e["cast"], e["deps"]) for e in stills.entries(s)}
        self.assertEqual(list(got), ["diagram-L", "diagram-L@B", "plate-L", "master-L", "master-L@B", "plate-M", "key-A",
                                     "key-D"])
        self.assertEqual(got["diagram-L"], ("diagram", ["A", "B"], [], []))
        self.assertEqual(got["diagram-L@B"], ("diagram", ["C"], [], ["diagram-L"]))
        self.assertEqual(got["plate-L"], ("plate", ["A", "B", "C"], [], []))
        # The opening master has only the people of the shots staged from it (b comes in later), the stage master
        # after B's change everyone of the shots after it; each is drawn over the one before.
        self.assertEqual(got["master-L"], ("master", ["A", "B"], ["a"], ["plate-L", "diagram-L"]))
        self.assertEqual(got["master-L@B"], ("stage", ["C"], ["a", "b"], ["master-L", "diagram-L@B"]))
        self.assertEqual(got["plate-M"], ("plate", ["D"], [], []))         # one shot: no master
        self.assertEqual(got["key-A"], ("key", ["A"], ["a"], ["plate-L", "master-L"]))
        self.assertEqual(got["key-D"], ("key", ["D"], ["a"], ["plate-M"]))
        self.assertEqual(creative.check(self.p), [])
        s = self.write_script(lambda s: s["shots"][1].update(cast=["a", "b"]))    # b comes in with B's change
        self.assertEqual(self.entry("master-L", s)["cast"], ["a"])
        self.assertEqual(self.entry("master-L@B", s)["cast"], ["a", "b"])
        s = self.write_script(lambda s: s["shots"][3].pop("keyframe_prompt"))
        self.assertEqual(stills.problems(s), ["D: the first shot of a take needs a keyframe_prompt (its opening frame "
                                              "in words: size and angle, who is where doing what, the expression, what "
                                              "is behind them)"])
        s = self.write_script(lambda s: s.update(stills=[]))
        self.assertIn("unknown field 'stills' (no longer used, delete it", " ".join(creative.check(self.p)))
        s = self.write_script(place="")                       # no place: nothing to draw a plate or master from
        self.assertEqual([e["id"] for e in stills.entries(s)], ["diagram-L", "diagram-L@B", "plate-M", "key-A", "key-D"])
        self.assertEqual(self.entry("key-A", s)["deps"], [])

    def test_who_is_in_each_state_across_changes_and_shots_with_nobody(self):
        def shots(*rows, marks=True):
            def change(s):
                if not marks:
                    s["locations"][0].pop("stage")
                s["cast"].append({"id": "c", "look_zh": "矮个子", "name": "老王"})
                s["shots"] = [{"id": sid, "seconds": 2, "location": "L", "cast": list(cast), "video_prompt": "走过来",
                               **more} for sid, cast, more in rows] + [s["shots"][3]]
            return self.write_script(change)

        def got(s):
            return {e["id"]: (e["shots"], e["cast"] + e["named"], e["deps"]) for e in stills.entries(s)
                    if e["location"] == "L" and e["kind"] != "diagram"}
        # Changes in a row: each arrival is left out of the state before it.
        s = shots(("A", "a", {"keyframe_prompt": "中景"}), ("B", "ab", {"changes": "史密斯进来了"}),
                  ("C", "abc", {"changes": "老王进来了"}), ("E", "abc", {}))
        g = got(s)
        self.assertEqual(g["master-L"][:2], (["A", "B"], ["a"]))
        self.assertEqual(g["master-L@B"][:2], (["C"], ["a", "b"]))
        self.assertEqual(g["master-L@C"][:2], (["E"], ["a", "b", "c"]))
        # A change in a shot with nobody: nobody is there at the opening, so no opening master; the first stage
        # master is drawn over the plate with the people and their blocking.
        s = shots(("A", "", {"changes": "墙塌了", "keyframe_prompt": "墙"}), ("B", "a", {}), ("C", "a", {}), marks=False)
        g = got(s)
        self.assertEqual(list(g), ["plate-L", "master-L@A", "key-A"])
        self.assertEqual(g["master-L@A"], (["B", "C"], ["a"], ["plate-L"]))
        self.assertEqual(g["key-A"][2], ["plate-L"])
        prompt = stills.image_prompt(self.p, s, self.entry("master-L@A", s), [])
        self.assertIn("站位（左右以这个主机位为准）：胖小伙站在帐篷左边", prompt)
        self.assertNotIn("每个人的位置、朝向和姿势不变", prompt)
        # A state seen only in a shot with nobody keeps whoever was there; that shot, and its keyframe, get the
        # stage master of the change before it.
        s = shots(("A", "a", {"keyframe_prompt": "中景"}), ("B", "a", {"changes": "墙塌了"}),
                  ("C", "", {"changes": "地裂了", "keyframe_prompt": "塌了的墙"}), ("E", "a", {}))
        g = got(s)
        self.assertEqual(g["master-L@B"][:2], (["C"], ["a"]))
        self.assertEqual(g["master-L@C"], (["E"], ["a"], ["master-L@B", "diagram-L"]))
        self.assertEqual(g["key-C"][2], ["plate-L", "master-L@B"])
        self.assertEqual([e["id"] for e in stills.for_shots(s, [s["shots"][2]])],
                         ["diagram-L", "plate-L", "master-L@B", "key-C"])
        # A location no shot is at gets no plate.
        s = self.write_script(lambda s: s["locations"].append({"id": "X", "place": "仓库"}))
        self.assertNotIn("plate-X", [e["id"] for e in stills.entries(s)])

    def test_the_plate_is_not_said_to_give_way_to_a_stage_master_the_take_does_not_get(self):
        s = self.write_script(lambda s: s["shots"][0].update(changes="帐篷歪了"))   # A-C, the master of A's
        e = next(i for i in render.reference_images(self.p, s, s["shots"][:3]) if i.get("still") == "plate-L")
        self.assertIn("以状态母版为准", e["text"])                             # change is in the take
        s = self.write_script(lambda s: (s["shots"][2].update(cast=[]), s["shots"][1].update(cast=[]),
                                         s["shots"][0].update(changes="帐篷歪了")))
        e = next(i for i in render.reference_images(self.p, s, s["shots"][:3]) if i.get("still") == "plate-L")
        self.assertIn("持久变化照镜头里写的画", e["text"])                     # one shot with people: no masters

    def test_accepting_is_all_or_none_and_moved_marks_undo_a_master(self):
        self.generate()                                       # the plates and the opening diagram
        self.accept("diagram-L")
        with self.assertRaisesRegex(ValueError, "nothing accepted: master-L: waits for plate-L"):
            self.accept("plate-L", "master-L")
        self.assertFalse(stills.status(self.p, self.p.script(), self.entry("plate-L"))[0])
        self.accept("plate-L")
        self.generate(only=["master-L"])
        self.accept("master-L")
        self.write_script(lambda s: s["locations"][0]["stage"]["marks"][0].update(x=0.2))
        self.assertIn("waits for diagram-L", stills.status(self.p, self.p.script(), self.entry("master-L"))[1])
        self.assertEqual(stills.status(self.p, self.p.script(), self.entry("diagram-L"))[1],
                         "the script or a reference image changed since it was generated: generate it again")

    def test_more_than_four_people_keep_four_sheets_and_the_rest_in_words(self):
        def crowd(s):
            s["cast"] += [{"id": n, "look_zh": f"路人{n}"} for n in "cdef"]
            s["shots"][2]["cast"] = list("abcdef")
        s = self.write_script(crowd)
        e = self.entry("master-L@B", s)
        self.assertEqual((e["cast"], e["named"]), (["a", "b"], list("cdef")))
        prompt = stills.image_prompt(self.p, s, e, [])
        self.assertIn("路人c没有给定妆照，照文字画：路人c。", prompt)

    def test_each_layer_waits_for_the_one_it_builds_on_to_be_accepted(self):
        results = self.generate()
        self.assertEqual(sorted(k for k, v in results.items() if not isinstance(v, Exception)),
                         ["diagram-L", "plate-L", "plate-M"])
        self.assertIn("waits for plate-L to be accepted (plate-L: not generated yet)",
                      str(results["master-L"]))
        plate = next(c for c in self.api.submit_nano_banana.call_args_list if "雪地空地" in c.args[0])
        self.assertEqual(plate.args[1], [])                                    # text to image
        self.assertIn("这个地点的定场空镜：从主机位看过去的大全景，看得到整个场地，画面里没有人。", plate.args[0])
        self.assertIn("地点：雪地空地，中间一顶小帐篷", plate.args[0])
        self.assertEqual(plate.kwargs, {"aspect_ratio": "16:9", "resolution": "2K", "sample_count": 1})
        self.assertTrue(self.p.path("review", "stills.jpg").exists())

        diagram = next(c for c in self.api.submit_nano_banana.call_args_list if "俯视平面图" in c.args[0])
        self.assertEqual((diagram.args[1], diagram.kwargs["aspect_ratio"]), ([], "16:9"))
        self.assertIn("人「宅男」，红色：中心离左边 2.4 米（宽度的 40%）", diagram.args[0])
        self.assertNotIn(render.NO_TEXT, diagram.args[0])                      # the names belong on it
        self.assertEqual(len(results["diagram-L"]["hints"]), 1)

        self.accept("diagram-L", "plate-L", "plate-M")
        results = self.generate()
        self.assertEqual(sorted(k for k, v in results.items() if not isinstance(v, Exception)),
                         ["diagram-L", "diagram-L@B", "key-D", "master-L", "plate-L", "plate-M"])       # the plates are reused, not drawn again
        self.assertEqual(self.api.submit_nano_banana.call_count, 6)
        master = next(c.args[0] for c in self.api.submit_nano_banana.call_args_list if "站位母版：" in c.args[0])
        self.assertIn("[图片1]是这个地点的空镜：场地、陈设、光线和色调都照这张；[图片2]是胖小伙（宅男）的定妆照", master)
        self.assertIn("[图片3]是站位示意图", master)
        self.assertIn("这里的每个人（胖小伙）", master)
        self.assertIn("站位（左右以这个主机位为准）：胖小伙站在帐篷左边", master)

        moved = next(c.args[0] for c in self.api.submit_nano_banana.call_args_list if "只改这次的变化" in c.args[0])
        self.assertIn("[图片1]是这个地点在这次变化之前的站位示意图", moved)
        self.assertIn("只改这次的变化：「帐篷」按下面写的重新画。", moved)

        self.accept("master-L", "key-D", "diagram-L@B")
        self.generate()
        self.assertEqual(self.api.submit_nano_banana.call_count, 8)          # master-L@B and key-A
        prompts = [c.args[0] for c in self.api.submit_nano_banana.call_args_list]
        after = next(x for x in prompts if "状态母版：" in x)
        self.assertIn("[图片1]是这个地点在这次变化之前的样子", after)
        self.assertIn("画出镜头B造成的持久变化，变化已经完成：帐篷被压塌了", after)
        self.assertIn("画面里的人：胖小伙、瘦高个", after)
        self.assertEqual(read(stills._record_path(self.p, "master-L@B"))["refs"][-1],
                         str(stills.path(self.p, "diagram-L@B")))                  # the diagram after the change
        key = next(x for x in prompts if "皱着眉看帐篷" in x)
        self.assertIn("[图片1]是这个地点的空镜", key)
        self.assertIn("[图片2]是这个地点的站位母版", key)
        self.assertIn("固定站位（左右以主机位为准，反打只换机位不换人的位置）：胖小伙站在帐篷左边", key)
        self.assertIn("镜头（中景）：胖小伙站在帐篷边的中景，皱着眉看帐篷", key)
        self.assertIn("这是一个真人电影镜头的第一帧，每个人已经在表演", key)

        self.write_script(place="雪地空地，中间一顶很小的帐篷")    # a changed plate: everything built on it waits
        s = self.p.script()
        self.assertIn("changed since it was generated", stills.status(self.p, s, self.entry("plate-L"))[1])
        self.assertEqual(stills.status(self.p, s, self.entry("master-L@B"))[1], "waits for master-L to be accepted (master-L: it waits for an image it builds on)")

    def test_a_take_is_shot_only_when_all_its_images_are_accepted(self):
        s = self.p.script()
        take = render.clip_groups(s)[0]
        self.assertEqual(take["id"], "A-C")
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "参考图还不能用，未提交：diagram-L"):
            render._shoot(self.p, s, take, False)
        self.draw_everything()
        self.assertEqual(self.api.submit_nano_banana.call_count, 8)
        images = render.reference_images(self.p, s, take["shots"])
        self.assertEqual([(i["kind"], i.get("still")) for i in images],
                         [("sheet", None), ("sheet", None), ("still", "diagram-L"), ("still", "diagram-L@B"),
                          ("still", "plate-L"),
                          ("still", "master-L"), ("still", "master-L@B"), ("still", "key-A")])
        texts = [i["text"] for i in images]
        self.assertEqual(texts[4], "这个地点的空景：场地布局、陈设、光线和色调都照这张（只是开场的布局，后面的变化以状态母版为准）")
        self.assertTrue(texts[5].startswith("这个地点开场时的站位母版："))
        self.assertTrue(texts[6].startswith("镜头2之后的场景状态母版（帐篷被压塌了），镜头3起照这张："))
        self.assertEqual(texts[7], "镜头1开头的画面：构图、景别、机位、人物的位置和神情都照这张")
        prompt = render.take_prompt(self.p, s, take["shots"], images)
        self.assertIn("画出来的参考图（空景、母版、开头画面）是同一部片的设定", prompt)
        with redirect_stdout(io.StringIO()), patch.object(render, "split_group", return_value={}):
            render._shoot(self.p, s, take, False)
        self.api.submit_image_to_video.assert_called_once()
        used = read(self.p.path("clips", "groups", "A-C.refs.json"))["stills"]
        self.assertEqual(sorted(used), ["diagram-L", "diagram-L@B", "key-A", "master-L", "master-L@B", "plate-L"])
        # The other location's take runs without waiting: no relay frames from A-C.
        self.assertEqual(render.relay_sources(s, render.clip_groups(s)[1]["shots"]), [])
        self.assertEqual([i.get("still") for i in render.reference_images(self.p, s, render.clip_groups(s)[1]["shots"])],
                         [None, "plate-M", "key-D"])

    def test_a_solo_reshoot_uses_its_keyframe_and_the_old_opening_only_without_one(self):
        s = self.p.script()
        write(self.p.path("clips", "D.mp4"), "D")
        write(self.p.path("clips", "C.mp4"), "C")
        solo = render.reference_images(self.p, s, [s["shots"][3]], solo=True)
        self.assertNotIn("opening", [i["kind"] for i in solo])
        solo = render.reference_images(self.p, s, [s["shots"][2]], solo=True)
        self.assertEqual(solo[-1]["kind"], "opening")

    def test_check_notes_and_stale_takes(self):
        self.assertIn("plate-L: not generated yet -- A, B, C are not shot until it is accepted",
                      " ".join(creative.notes(self.p)))
        self.draw_everything()
        s = self.p.script()
        self.assertEqual(creative.notes(self.p), [n for n in creative.notes(self.p) if "plate-" not in n])
        for sid in "ABC":
            write(self.p.path("clips", f"{sid}.mp4"), sid)
            write(self.p.path("clips", f"{sid}.src.json"), {"group": "A-C"})
        given = {e["id"]: render._content(stills.path(self.p, e["id"])) for e in stills.for_shots(s, s["shots"][:3])}
        write(self.p.path("clips", "groups", "A-C.refs.json"), {"images": [], "relay": {}, "stills": given})
        self.assertEqual(render.stale(self.p, s), [])
        self.generate(only=["key-A"], force=True)
        self.assertIn("A-C: 用的参考图 key-A 现在不能用（generated, not checked yet）", render.stale(self.p, s)[0])
        self.assertIn("already shot without it: A", self.accept("key-A")[0])
        self.assertEqual(render.stale(self.p, s), ["A-C: 用的是参考图 key-A 的旧版（已重新生成），看是否还合适，不行就重拍"])
        given.pop("master-L@B")
        write(self.p.path("clips", "groups", "A-C.refs.json"),
              {"images": [], "relay": {}, "stills": dict(given, **{"key-A": render._content(stills.path(self.p, "key-A"))})})
        self.assertEqual(render.stale(self.p, s), ["A-C: 拍的时候还没有参考图 master-L@B（给 C），看是否要重拍"])

    def test_the_board_shows_every_reference_and_vertical_images_keep_the_safe_area(self):
        names = ["a", "b", "c", "d"]
        colours = {"a": "red", "b": "lime", "c": "blue", "d": "yellow"}
        assets = [{"id": n, "path": str(picture(self.p.path("assets", f"{n}.png"), (1450, 816), colours[n]))}
                  for n in names]
        write(self.p.path("brief.json"), dict(self.p.brief, assets=assets, aspect="9:16"))

        def four(s):
            s["cast"] = [{"id": n, "asset": n, "name": n} for n in names]
            s["shots"][3]["cast"] = names
        self.write_script(four)
        self.generate(only=["plate-M"])
        self.accept("plate-M")
        rec = self.generate(only=["key-D"])["key-D"]
        self.assertIn(render.VERTICAL_SAFE, self.api.submit_nano_banana.call_args.args[0])
        self.assertEqual(self.api.submit_nano_banana.call_args.kwargs["aspect_ratio"], "9:16")
        self.assertEqual(len(self.api.submit_nano_banana.call_args.args[1]), 5)       # the plate and four sheets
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
            clues, drawn = stills.hints(self.p, self.p.script(), self.entry("key-A"), Path("x.png"))
        self.assertEqual(clues, ["可能有字 1 处（对照图上框出）：脚本没写明的字要重新生成",
                                 "人身上或身后可能有字 1 处（框出）：定妆照上就有的印花不算，看是不是乱码"])
        self.assertEqual(drawn, [[100, 400, 300, 40], [580, 250, 120, 30]])
        stranger = dict(face, who=None, near=None, sim=0.1)
        with patch.dict("os.environ", {"VIDEO_BOOMER_VISION": "1"}), \
                patch.object(faces, "read_image", return_value=np.zeros((720, 1280, 3), np.uint8)), \
                patch.object(faces, "gallery", return_value=({}, [])), \
                patch.object(faces, "scan", return_value=[stranger]), patch.object(glyphs, "detect", return_value=[]):
            clues, _ = stills.hints(self.p, self.p.script(), self.entry("plate-L"), Path("x.png"))
        self.assertEqual(clues, ["画面里有 1 张脸：这张不该有人"])

    def test_forced_regeneration_needs_ids_and_waits_for_the_image_it_builds_on(self):
        run = subprocess.run([sys.executable, "-m", "boomer.drama", "stills", str(self.p.dir), "--force"],
                             capture_output=True, text=True, encoding="utf-8", cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(run.returncode, 2)
        self.assertIn("name them with --ids", run.stderr)
        self.draw_everything()
        calls = self.api.submit_nano_banana.call_count
        results = self.generate(only=["plate-L", "master-L"], force=True)
        self.assertIn("drawn again in this run", str(results["master-L"]))
        self.assertEqual(self.api.submit_nano_banana.call_count, calls + 1)      # plate-L only
        # Two levels down, with the image in between left out of --ids: not drawn over the old images either.
        self.draw_everything()
        calls = self.api.submit_nano_banana.call_count
        results = self.generate(only=["plate-L", "master-L@B"], force=True)
        self.assertIn("drawn again in this run", str(results["master-L@B"]))
        self.assertEqual(self.api.submit_nano_banana.call_count, calls + 1)

    def test_an_image_is_redrawn_at_most_four_times_and_free_redownloads_do_not_count(self):
        jobs = itertools.count(1)
        self.api.submit_nano_banana.side_effect = lambda *a, **k: {"generation_id": f"img{next(jobs)}"}
        self.generate(only=["plate-M"])
        for _ in range(3):                          # stopped mid-swap: the finished job is downloaded again, not paid
            write(self.p.path("stills", "plate-M.json"), {})
            self.generate(only=["plate-M"])
        picture(stills.path(self.p, "plate-M"), colour="white")       # an image changed by hand is drawn again too
        self.generate(only=["plate-M"])
        self.assertEqual(self.api.submit_nano_banana.call_count, 1)
        for _ in range(stills.MAX_REDRAWS):
            self.assertNotIsInstance(self.generate(only=["plate-M"], force=True)["plate-M"], Exception)
        self.assertRegex(str(self.generate(only=["plate-M"], force=True)["plate-M"]), "已返工 4 次，达到上限，未提交。用 pick")
        self.assertEqual(self.api.submit_nano_banana.call_count, stills.MAX_REDRAWS + 1)

        def other(s):
            s["locations"][1]["place"] = "雪地摩托的黑色车座上"          # another way of asking goes on counting
        self.write_script(other)
        self.assertIn("达到上限", str(self.generate(only=["plate-M"])["plate-M"]))
        self.assertIn("达到上限", str(self.edit("plate-M", "去掉车灯")["plate-M"]))
        self.assertEqual(self.api.submit_nano_banana.call_count, stills.MAX_REDRAWS + 1)
        # The best version is picked instead, and holds for the script as it is now.
        first = stills.versions(self.p, "plate-M")[2].read_bytes()
        with redirect_stdout(io.StringIO()) as out:
            cli._pick_still(self.p, "plate-M", 2)
        self.assertIn("* plate-M v2", out.getvalue())
        self.assertEqual(stills.path(self.p, "plate-M").read_bytes(), first)
        self.assertEqual(stills.status(self.p, self.p.script(), self.entry("plate-M")), (True, "checked and accepted"))
        self.assertNotIsInstance(self.generate(only=["key-D"])["key-D"], Exception)
        with self.assertRaisesRegex(ValueError, "no version 99"):
            stills.pick(self.p, "plate-M", 99)

    def test_the_count_starts_again_when_an_image_it_builds_on_is_replaced(self):
        jobs = itertools.count(1)
        self.api.submit_nano_banana.side_effect = lambda *a, **k: {"generation_id": f"img{next(jobs)}"}
        self.generate(only=["plate-M"])
        self.accept("plate-M")
        self.generate(only=["key-D"])
        self.generate(only=["key-D"], force=True)
        self.assertEqual(self.p.state()["still-draws:key-D"]["n"], 2)
        self.generate(only=["plate-M"], force=True)
        with self.assertRaises(stills.NotReady):            # not picked over an image still to be checked
            stills.pick(self.p, "key-D", 1)
        self.accept("plate-M")
        self.generate(only=["key-D"])
        self.assertEqual(self.p.state()["still-draws:key-D"]["n"], 1)

    def test_an_edit_changes_the_current_image_and_counts_as_a_redraw(self):
        jobs = itertools.count(1)
        self.api.submit_nano_banana.side_effect = lambda *a, **k: {"generation_id": f"img{next(jobs)}"}
        self.assertIn("还没有图", str(self.edit("plate-M", "去掉车灯")["plate-M"]))
        self.generate(only=["plate-M"])
        self.accept("plate-M")
        self.generate(only=["key-D"])
        self.accept("key-D")
        old = stills.path(self.p, "key-D").read_bytes()
        self.api.upload.reset_mock()
        rec = self.edit("key-D", "宅男的帽子改成红色")["key-D"]
        prompt, images = self.api.submit_nano_banana.call_args.args
        self.assertIn("修改：宅男的帽子改成红色", prompt)
        self.assertIn("[图片2]是胖小伙（宅男）的定妆照", prompt)            # named in the change; the plate is not given
        self.assertEqual(len(images), 2)
        self.assertEqual(stills.versions(self.p, "key-D")[1].read_bytes(), old)
        self.assertNotEqual(stills.path(self.p, "key-D").read_bytes(), old)
        self.assertEqual(rec["edits"], ["宅男的帽子改成红色"])
        self.assertEqual(stills.status(self.p, self.p.script(), self.entry("key-D")), (False, "generated, not checked yet"))
        self.assertEqual(self.p.state()["still-draws:key-D"]["n"], 2)
        calls = self.api.submit_nano_banana.call_count
        self.generate(only=["key-D"])                       # the edited image is the script's: reused
        self.assertEqual(self.api.submit_nano_banana.call_count, calls)

    def test_an_edited_image_is_not_edited_again(self):
        jobs = itertools.count(1)
        self.api.submit_nano_banana.side_effect = lambda *a, **k: {"generation_id": f"img{next(jobs)}"}
        self.generate(only=["plate-M"])
        self.edit("plate-M", "去掉车灯")
        edited, calls = stills.path(self.p, "plate-M").read_bytes(), self.api.submit_nano_banana.call_count
        self.assertRegex(str(self.edit("plate-M", "背景里的人去掉")["plate-M"]), "已经局部编辑过 1 次，未提交")
        stills.pick(self.p, "plate-M", 2)                   # picking the edited version does not make it a fresh one
        self.assertIn("未提交", str(self.edit("plate-M", "背景里的人去掉")["plate-M"]))
        self.assertEqual(self.api.submit_nano_banana.call_count, calls)
        self.assertEqual(stills.path(self.p, "plate-M").read_bytes(), edited)
        self.assertEqual(self.p.state()["still-draws:plate-M"]["n"], 2)
        stills.pick(self.p, "plate-M", 1)                   # the version before the edit takes one, nothing else given
        self.assertEqual(self.edit("plate-M", "背景里的人去掉")["plate-M"]["edits"], ["背景里的人去掉"])
        self.assertEqual(len(self.api.submit_nano_banana.call_args.args[1]), 1)
        self.generate(only=["plate-M"], force=True)         # and so does an image drawn from scratch
        self.assertEqual(self.edit("plate-M", "去掉车灯")["plate-M"]["edits"], ["去掉车灯"])

    def test_edit_names_one_image(self):
        for args in (["--edit", "去掉车灯"], ["--ids", "a", "b", "--edit", "x"], ["--ids", "a", "--edit", "x", "--force"]):
            with patch.object(sys, "argv", ["drama", "stills", "x", *args]), redirect_stderr(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")) as err, \
                    redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                self.assertRaises(SystemExit, cli.main)
            err.seek(0)
            self.assertIn("--edit changes one image", err.read())

    def test_generations_the_server_failed_do_not_use_up_the_draws(self):
        jobs = itertools.count(1)
        self.api.submit_nano_banana.side_effect = lambda *a, **k: {"generation_id": f"img{next(jobs)}"}
        self.api.wait.side_effect = lambda gid, **k: (_ for _ in ()).throw(self.api.GenerationFailed({"generation_id": gid}))
        self.assertIsInstance(self.generate(only=["plate-M"])["plate-M"], RuntimeError)
        self.assertEqual(self.api.submit_nano_banana.call_count, render.LUMOS_RETRIES + 1)
        self.assertIsNone(self.p.state().get("still-draws:plate-M"))
        self.api.wait.side_effect = None                 # Lumos is back: the image is drawn
        self.assertNotIsInstance(self.generate(only=["plate-M"])["plate-M"], Exception)
        self.assertEqual(self.p.state()["still-draws:plate-M"]["n"], 1)

    def test_a_redraw_whose_submission_fails_once_is_still_a_new_image(self):
        self.generate(only=["plate-M"])
        self.accept("plate-M")
        old = stills.path(self.p, "plate-M").read_bytes()
        self.api.submit_nano_banana.side_effect = [ConnectionError("reset"), {"generation_id": "img2"}]
        self.generate(only=["plate-M"], force=True)
        self.assertEqual(self.api.submit_nano_banana.call_count, 3)
        self.assertNotEqual(stills.path(self.p, "plate-M").read_bytes(), old)

    def test_an_interrupted_redraw_keeps_the_old_image_and_its_acceptance(self):
        self.generate(only=["plate-M"])
        self.accept("plate-M")
        old = stills.path(self.p, "plate-M").read_bytes()
        self.api.wait.side_effect = RuntimeError("network error")       # every retry fails: the run gives up
        self.assertIsInstance(self.generate(only=["plate-M"], force=True)["plate-M"], RuntimeError)
        self.assertEqual(stills.status(self.p, self.p.script(), self.entry("plate-M")), (True, "checked and accepted"))
        self.assertEqual(stills.path(self.p, "plate-M").read_bytes(), old)

    def test_a_stop_before_the_new_image_is_swapped_in_leaves_the_old_one_current(self):
        self.generate(only=["plate-M"])
        self.accept("plate-M")
        old = stills.path(self.p, "plate-M").read_bytes()
        with patch.object(stills, "_board", side_effect=PermissionError("board.jpg is open")):
            self.assertIsInstance(self.generate(only=["plate-M"], force=True)["plate-M"], PermissionError)
        s = self.p.script()
        self.assertEqual(stills.status(self.p, s, self.entry("plate-M")), (True, "checked and accepted"))
        self.assertEqual(stills.path(self.p, "plate-M").read_bytes(), old)           # what the board shows
        self.generate(only=["plate-M"], force=True)
        self.assertNotEqual(stills.path(self.p, "plate-M").read_bytes(), old)
        self.assertEqual(stills.status(self.p, s, self.entry("plate-M")), (False, "generated, not checked yet"))
        self.assertEqual(sorted(x.name for x in self.p.path("stills").glob("plate-M.*")),
                         ["plate-M.board.jpg", "plate-M.json", "plate-M.png", "plate-M.prompt.txt"])

    def test_a_take_keeps_its_copy_of_an_image_until_a_reshoot_lands(self):
        s = self.p.script()
        take = render.clip_groups(s)[1]                              # D: plate-M and key-D
        self.draw_everything()
        refs = self.p.path("clips", f"{take['id']}.refs.json")

        def key_copy():
            return Path(next(i for i in read(refs)["images"] if ".still-key-D." in i))
        with redirect_stdout(io.StringIO()):
            render._shoot(self.p, s, take, False)
        first = key_copy()
        shot_from = first.read_bytes()
        self.generate(only=["key-D"], force=True)
        self.accept("key-D")
        self.api.submit_image_to_video.side_effect = ValueError("reshoot cap reached")
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "reshoot cap"):
            render._shoot(self.p, s, take, True)
        self.assertEqual(key_copy(), first)
        self.assertEqual(first.read_bytes(), shot_from)          # the copy the existing take was shot from
        self.api.submit_image_to_video.side_effect = None
        with redirect_stdout(io.StringIO()):
            render._shoot(self.p, s, take, True)
        now = key_copy()
        self.assertNotEqual(now, first)
        self.assertEqual(sorted(x.name for x in now.parent.glob("D.still-key-D.*")), [now.name])

    def test_ok_needs_a_generated_image(self):
        with self.assertRaisesRegex(SystemExit, "nothing generated yet"):
            cli._stills(Namespace(ok=["plate-L"], ids=None, force=False, edit=None), self.p)
        with self.assertRaisesRegex(SystemExit, "unknown images nope"):
            cli._stills(Namespace(ok=["nope"], ids=None, force=False, edit=None), self.p)
        with self.assertRaisesRegex(SystemExit, "unknown images: nope"):
            cli._stills(Namespace(ok=None, ids=["nope"], force=False, edit=None), self.p)
        out = io.StringIO()
        with redirect_stdout(out):
            cli._stills(Namespace(ok=None, ids=None, force=False, edit=None), self.p)
        self.assertIn("master-L: 还不能生成：waits for plate-L to be accepted", out.getvalue())
        self.assertIn("plate-L: board", out.getvalue())


if __name__ == "__main__":
    unittest.main()
