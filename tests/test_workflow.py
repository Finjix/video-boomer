import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from boomer.common import DATA_ENV
from boomer.drama import __main__ as cli
from boomer.drama import creative, edit, faces, listen, look, media, render, stage, stills
from boomer.drama.project import Project, read, version, write
from tests import accept_all_images


def shot(sid, line="", **fields):
    dialogue = [{"who": "extra", "line": line}] if line else []
    return dict(id=sid, seconds=2, dialogue=dialogue, **fields)


def key(text="中景，人物站在画面中间"):
    """A keyframe_prompt: the first shot of every take needs one."""
    return {"keyframe_prompt": text}


def room(*marks, **fields):
    """A location with a stage of the given marks."""
    return dict(id=fields.pop("id", "L"), place=fields.pop("place", "冰屋里"), stage={"marks": list(marks)}, **fields)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "测试")
        write(self.p.path("brief.json"), {"max_seconds": 60, "aspect": "16:9"})
        self.script = self.p.path("script.json")

    def sheets(self, *names):
        for name in names:
            write(self.p.path("assets", f"{name}.png"), name)
        write(self.p.path("brief.json"), dict(self.p.brief, assets=[
            {"id": name, "path": str(self.p.path("assets", f"{name}.png"))} for name in names]))

    def test_no_creative_quota_or_review_file_required(self):
        s = {"locations": [room({"item": "桌", "x": 0.5, "z": 0.5})],
             "shots": [shot("S01", "第一站到哪儿？", location="L", **key()), shot("S02", location="L"),
                       shot("S03", **key()), shot("S04")]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        self.assertTrue(creative.notes(self.p))  # no brand mention, informational only
        with redirect_stdout(io.StringIO()) as out:
            self.assertTrue(cli._print_check(self.p))
            self.assertTrue(cli._print_check(self.p))
        self.assertIn("stage:", out.getvalue())
        self.assertTrue(stage.path(self.p, "L").is_file())
        self.assertEqual(len(list(self.p.dir.glob("script.v*.json"))), 1)
        self.assertIn("第一站到哪儿", self.p.path("script.md").read_text(encoding="utf8"))

    def test_input_errors_are_actionable(self):
        for shots, problem in [
            ([], "no shots"), ([shot("S"), shot("S")], "duplicate"),
            ([shot("S", location="missing")], "unknown location"),
            ([shot("S", window=0)], "window"), ([shot("S", gen_seconds=2.1)], "gen_seconds"),
            ([shot("S", cast=["nobody"])], "unknown cast"),
            ([shot("S", keyframe_prompt=["old"])], "S: keyframe_prompt must be text"),
            ([shot("S", prompt="old")], "unknown field 'prompt' (no longer used, delete it"),
            ([shot("S", mode="frames")], "unknown field 'mode'"),
            ([shot("S", camra="推")], "unknown field 'camra'"),
            ([shot("A", continue_from="B"), shot("B")], "continue_from 'B' must be an earlier shot"),
            ([shot("S", "开门！", video_prompt="他喊“开门！”")], "lines belong in dialogue only"),
        ]:
            with self.subTest(problem=problem):
                write(self.script, {"locations": [room({"item": "桌", "x": 0.5, "z": 0.5})],
                                    "shots": [dict(x, location=x.get("location", "L")) for x in shots]})
                self.assertIn(problem, " ".join(creative.check(self.p)))
        for script, problem in [
            ({"locations": [{"id": "L", "plate_prompt": "igloo"}]}, "unknown field 'plate_prompt'"),
            ({"locations": [{"id": "L", "blocking": "门在左"}]}, "place must describe"),
            ({"cast": [{"id": "a", "look_en": "a man"}]}, "unknown field 'look_en'"),
            ({"stills": [{"id": "tent"}]}, "script: unknown field 'stills' (no longer used, delete it"),
            ({"cover": {"title": "t", "prompt": "draw"}}, "unknown field 'prompt'"),
            ({"cover": {"subtitle": "t"}}, "title is required"),
            ({"cover": {"title": "t", "shot": "S9"}}, "unknown shot S9"),
            ({"cover": {"title": "t", "at": 1.0}}, "cover: at needs shot"),
        ]:
            with self.subTest(problem=problem):
                write(self.script, dict({"shots": [shot("S", location="L")], "locations": [room(
                    {"item": "桌", "x": 0.5, "z": 0.5})]}, **script))
                self.assertIn(problem, " ".join(creative.check(self.p)))

    def test_variant_keeps_story_and_music(self):
        write(self.p.path("brief.json"), dict(self.p.brief, variant_of="original"))
        s = {"locations": [room({"item": "门", "x": 0, "z": 0.5})],
             "shots": [shot("S01", "走吧", music="epic", camera="推", location="L", **key())]}
        write(self.p.path("source_script.json"), s)
        s["shots"][0].update(camera="横移", video_prompt="来到门口")
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        s["shots"][0]["music"] = "silence"
        write(self.script, s)
        self.assertIn("music", " ".join(creative.check(self.p)))

    def test_dialogue_and_voice_reach_solo_and_group_prompts_once(self):
        line = "火又烧起来了！"
        first = shot("S01", line, video_prompt="伸手。", cast=["a"])           # the speaker is in frame
        first["dialogue"][0].update(who="a", emotion="笑着")
        s = {"cast": [{"id": "a", "look_zh": "红衣人", "voice": "低沉男声"}], "shots": [first, shot("S02")]}
        for shots in ([first], render.clip_groups(s)[0]["shots"]):
            result = render.take_prompt(self.p, s, shots, images=[])
            self.assertEqual(result.count(line), 1)
            self.assertEqual(result.count("低沉男声"), 1)
            self.assertIn("红衣人笑着说", result)

    def test_one_take_lines_carry_their_time(self):
        take = dict(shot("S01", "让一让！", camera="从左慢慢横移到右", location="L", **key()), seconds=12)
        take["dialogue"].append({"who": "extra", "speaker": "胖婶", "line": "挤什么挤！", "at": [4, 6.5]})
        take["dialogue"][0]["at"] = [0.5, 2]
        s = {"locations": [room({"item": "门", "x": 0, "z": 0.5})], "shots": [take]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        prompt = render.take_prompt(self.p, s, [take])
        self.assertIn("0.5–2秒，画面中的人说：“让一让！”", prompt)
        self.assertIn("4–6.5秒，胖婶说：“挤什么挤！”", prompt)
        self.assertIn("镜头一直不切", prompt)
        for bad in ([6, 4], [0, 99], "4秒"):
            take["dialogue"][1]["at"] = bad
            write(self.script, s)
            with self.subTest(at=bad):
                self.assertIn("dialogue at", " ".join(creative.check(self.p)))

    def test_group_plan_does_not_shorten_long_dialogue(self):
        s = {"shots": [shot("A", "一" * 28), shot("B", window=7), shot("C"), shot("D", solo=True, gen_seconds=5)]}
        groups = render.clip_groups(s)
        self.assertEqual([g["id"] for g in groups], ["A-B", "C", "D"])
        self.assertEqual(render.group_timing(groups[0]["shots"])[0], 15)
        self.assertEqual(render.group_timing(groups[-1]["shots"]), (5, [(0, 5)]))
        self.assertEqual(render.group_problems(s), [])

    def test_takes_get_sheets_stage_and_drawn_images_but_no_frames_of_earlier_takes(self):
        self.sheets("a", "b")
        s = {"cast": [{"id": "a", "asset": "a", "name": "小胖", "look_zh": "穿蓝棉袄的胖小伙"},
                      {"id": "b", "asset": "b", "name": "金少"}, {"id": "c", "name": "路人"}],
             "locations": [room({"who": "a", "x": 0.3, "z": 0.5, "facing": "b"},
                                {"who": "b", "x": 0.7, "z": 0.5, "facing": "a"}, {"item": "门", "x": 0, "z": 0.5}),
                           {"id": "M", "place": "屋外雪地"}],
             "shots": [shot("A", location="L", cast=["a"], shot="中景", **key()),
                       shot("B", location="L", cast=["a", "b", "c"], shot="全景"),
                       shot("C", location="L", cast=["b"], shot="近景"),
                       shot("D", location="L", cast=["a"], solo=True, shot="特写", **key("特写，小胖的脸")),
                       shot("E", location="M", shot="全景", **key("屋外雪地的全景，没有人"))]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        takes = render.clip_groups(s)
        self.assertEqual([g["id"] for g in takes], ["A-C", "D", "E"])
        first, solo, outside = takes

        def listed(images):
            return [(i["kind"], i["path"].relative_to(self.p.dir).as_posix()) for i in images]

        # Every take at a place: its people's sheets, the staging diagram and the drawn plate, staging master and
        # the keyframe of its first shot.
        self.assertEqual(listed(render.reference_images(self.p, s, first["shots"])),
                         [("sheet", "assets/a.png"), ("sheet", "assets/b.png"), ("stage", "stage/L.png"),
                          ("still", "stills/plate-L.png"), ("still", "stills/master-L.png"),
                          ("still", "stills/key-A.png")])
        # A later take there gets the same plate and master, not frames of the takes before it, so it waits for none.
        self.assertEqual(listed(render.reference_images(self.p, s, solo["shots"])),
                         [("sheet", "assets/a.png"), ("stage", "stage/L.png"), ("still", "stills/plate-L.png"),
                          ("still", "stills/master-L.png"), ("still", "stills/key-D.png")])
        # A take with nobody in it has the plate and keyframe of its own place: no frame of the first shot for the look.
        self.assertEqual(listed(render.reference_images(self.p, s, outside["shots"])),
                         [("still", "stills/plate-M.png"), ("still", "stills/key-E.png")])
        self.assertEqual([render.waits_for(s, takes, g) for g in takes], [[], [], []])

        prompt = render.take_prompt(self.p, s, solo["shots"])
        self.assertIn("图1是穿蓝棉袄的胖小伙（小胖）的定妆照（三视图和脸部特写）", prompt)
        self.assertIn("图2是这个地点的站位示意图", prompt)
        self.assertIn("画面里不出现这张图的线条", prompt)
        self.assertIn("图3是这个地点的空景", prompt)
        self.assertIn("图4是这个地点的站位母版", prompt)
        self.assertIn("图5是这个镜头开头的画面", prompt)
        self.assertNotIn("已经拍好的同一地点的画面", prompt)
        self.assertNotIn("上一个镜头结束时的画面", prompt)
        self.assertIn("地点：冰屋里", prompt)
        self.assertIn("图6是镜头1开头的画面", render.take_prompt(self.p, s, first["shots"]))
        # someone standing at the place but not in the shot is kept out of the frame
        self.assertIn("本镜画面里只有穿蓝棉袄的胖小伙，金少在画外，不入画。", prompt)
        self.assertEqual(render.in_frame(s, s["shots"][1]), "")              # everyone there is in it
        self.assertEqual(render.in_frame(s, s["shots"][4]), "")              # no stage, nobody to keep out
        self.assertNotIn("只参考画风", render.take_prompt(self.p, s, outside["shots"]))
        # A take that names a shot to continue from gets its end frame too, and waits for it.
        s["shots"][4]["continue_from"] = "B"
        self.assertEqual(listed(render.reference_images(self.p, s, outside["shots"])),
                         [("still", "stills/plate-M.png"), ("still", "stills/key-E.png"),
                          ("relay", "clips/relay/B-end.png")])
        self.assertEqual([render.waits_for(s, takes, g) for g in takes], [[], [], ["A-C"]])

    def test_lasting_changes_follow_through_diagrams_frames_and_prompts(self):
        self.sheets("a")
        s = {"cast": [{"id": "a", "asset": "a", "name": "小胖", "look_zh": "胖小伙"}],
             "locations": [room({"who": "a", "x": 0.5, "z": 0.4, "facing": "镜头"},
                                {"item": "墙", "x": 0.4, "z": 0.5, "w": 0.02, "d": 1},
                                blocking="两道墙分三间")],
             "shots": [shot("A", location="L", cast=["a"], changes="两道墙右移，右屋只剩一半",
                            stage={"marks": [{"item": "墙", "x": 0.7}]}, **key()),
                       shot("B", location="L", cast=["a"]),
                       shot("C", location="L", cast=["a"], changes="第二道墙推到隧道口"),
                       shot("D", location="L", cast=["a"], solo=True, **key()),
                       shot("E", location="L", cast=["a"], changes="小胖钻进隧道",
                            stage={"marks": [{"who": "a", "gone": True}]}, **key())]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        a, b, c, d, e = s["shots"]
        self.assertEqual(stage.states(s), [("L", None), ("L", "A"), ("L", "E")])
        self.assertEqual([stage.current(s, x) for x in s["shots"]], [None, "A", "A", "A", "A"])
        self.assertEqual(next(m for m in stage.marks_at(s, b) if m.get("item") == "墙")["x"], 0.7)
        self.assertFalse(any(m.get("who") for m in stage._after(s, "E")))
        drawn = stage.draw_all(self.p, s)
        self.assertEqual([x.name for x in drawn], ["L.png", "L@A.png", "L@E.png"])
        made = drawn[0].stat().st_mtime_ns
        stage.draw_all(self.p, s)                                    # unchanged marks are not drawn again
        self.assertEqual(drawn[0].stat().st_mtime_ns, made)

        g = render.clip_groups(s)[0]
        self.assertEqual(g["id"], "A-C")
        images = render.reference_images(self.p, s, g["shots"])
        self.assertEqual([i["path"].name for i in images],
                         ["a.png", "L.png", "L@A.png", "plate-L.png", "master-L.png", "master-L@A.png", "key-A.png"])
        prompt = render.take_prompt(self.p, s, g["shots"], images)
        self.assertIn("图3是镜头1之后的站位示意图（两道墙右移，右屋只剩一半），镜头2起照这张", prompt)
        self.assertIn("开场站位（左右以主机位为准", prompt)
        self.assertIn("两道墙分三间", prompt)
        self.assertIn("镜头1结束时两道墙右移，右屋只剩一半，镜头2起保持。", prompt)
        self.assertIn("镜头3结束时第二道墙推到隧道口。", prompt)
        self.assertIn("图6是镜头1之后的场景状态母版（两道墙右移，右屋只剩一半），镜头2起照这张", prompt)
        # A later take starts from the latest state: the latest diagram and the stage master after the latest change
        # (C's, drawn although C moved no mark), not a frame of the take before it.
        solo = render.reference_images(self.p, s, [d])
        self.assertEqual([(i["kind"], i["path"].name) for i in solo],
                         [("sheet", "a.png"), ("stage", "L@A.png"), ("still", "plate-L.png"),
                          ("still", "master-L@C.png"), ("still", "key-D.png")])
        self.assertIn("这个镜头之前的场景状态母版（第二道墙推到隧道口）", solo[3]["text"])
        self.assertIn("只是开场的布局，后面的变化以状态母版为准", solo[2]["text"])
        prompt = render.take_prompt(self.p, s, [d], solo)
        self.assertIn("这段开始前已经两道墙右移，右屋只剩一半。这段开始前已经第二道墙推到隧道口。", prompt)
        self.assertIn("这里已经发生、不能复原：两道墙右移，右屋只剩一半；第二道墙推到隧道口",
                      "\n".join(look.checklist(s, d)))
        for change, problem in [({"changes": " "}, "changes must describe"),
                                ({"changes": None}, "say it in changes too"),
                                ({"stage": {"marks": [{"who": "a", "facing": "nobody"}]}}, "facing 'nobody'"),
                                ({"stage": {"marks": [{"item": "墙", "x": 2}]}}, "x must be 0-1")]:
            with self.subTest(problem=problem):
                bad = {k: v for k, v in dict(a, **change).items() if v is not None}
                write(self.script, dict(s, shots=[bad] + s["shots"][1:]))
                self.assertIn(problem, " ".join(creative.check(self.p)))

    def test_stage_opens_in_its_own_state_and_new_marks_need_a_place(self):
        s = {"cast": [{"id": "a", "name": "小胖"}, {"id": "b", "name": "金少"}],
             "locations": [room({"who": "a", "x": 0.3, "z": 0.5}, {"who": "b", "x": 0.7, "z": 0.5},
                                {"item": "墙", "x": 0.4, "z": 0.5})],
             "shots": [shot("A", location="L", cast=["a", "b"], changes="墙右移",
                            stage={"marks": [{"item": "墙", "x": 0.8}]}, **key()),
                       shot("B", location="L", cast=["b"], changes="小胖出门", stage={"marks": [{"who": "a", "gone": True}]}),
                       shot("C", location="L", cast=["b"])]}
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        # the opening diagram shows the location before any shot changed it
        self.assertEqual(next(m for m in stage.marks_at(s, None, "L") if m.get("item") == "墙")["x"], 0.4)
        self.assertEqual(next(m for m in stage.marks_at(s, s["shots"][2]) if m.get("item") == "墙")["x"], 0.8)
        # a person keeps one colour in every state of the location (cast order), even after others leave
        from PIL import Image
        opening, _, after_b = stage.draw_all(self.p, s)
        self.assertEqual(after_b.name, "L@B.png")

        def has(path, colour):
            rgb = tuple(int(colour[k:k + 2], 16) for k in (1, 3, 5))
            with Image.open(path) as im:
                return rgb in {c for _, c in im.convert("RGB").getcolors(1 << 20)}
        self.assertTrue(has(opening, stage.PEOPLE_COLORS[0]) and has(opening, stage.PEOPLE_COLORS[1]))
        self.assertFalse(has(after_b, stage.PEOPLE_COLORS[0]))
        self.assertTrue(has(after_b, stage.PEOPLE_COLORS[1]))
        for change, problem in [
                ({"stage": {"marks": [{"item": "箱子", "x": 0.5}]}, "changes": "搬来箱子"},
                 "箱子 is new on the stage here (or back after gone) and needs x and z"),
                ({"stage": {"marks": [{"item": "墙", "x": 0.6}], "width": 4}, "changes": "墙又移"},
                 "stage has unknown fields ['width']"),
                ({"stage": "墙在左", "changes": "墙又移"}, "stage must be an object with marks")]:
            with self.subTest(problem=problem):
                write(self.script, dict(s, shots=s["shots"][:2] + [dict(s["shots"][2], **change)]))
                self.assertIn(problem, " ".join(creative.check(self.p)))
        back = dict(s["shots"][2], changes="小胖回来", stage={"marks": [{"who": "a", "facing": "b"}]})
        write(self.script, dict(s, shots=s["shots"][:2] + [back]))
        self.assertIn("stage mark a is new on the stage here (or back after gone)", " ".join(creative.check(self.p)))
        for bad, problem in [({"marks": []}, "stage.marks must be a list of marks"),
                             ({"marks": s["locations"][0]["stage"]["marks"], "depth": "5"}, "depth must be metres"),
                             ({"marks": s["locations"][0]["stage"]["marks"], "size": 3}, "unknown fields ['size']")]:
            with self.subTest(problem=problem):
                write(self.script, dict(s, locations=[dict(s["locations"][0], stage=bad)]))
                self.assertIn(problem, " ".join(creative.check(self.p)))

    def test_people_moving_to_a_new_place_are_told_how_to_carry_their_look(self):
        self.sheets("a")
        s = {"cast": [{"id": "a", "asset": "a", "name": "小胖"}],
             "locations": [room({"who": "a", "x": 0.5, "z": 0.5}), {"id": "M", "place": "屋外雪地"}],
             "shots": [shot("A", location="L", cast=["a"]), shot("B", location="M", cast=["a"]),
                       shot("C", location="L", cast=["a"])]}
        write(self.script, s)
        notes = [n for n in creative.notes(self.p) if "新地点" in n]
        self.assertEqual(len(notes), 1)                                  # back at L is not a new place
        self.assertTrue(notes[0].startswith("B: 小胖从 A 来到新地点 M"))
        self.assertIn('continue_from: "A"', notes[0])
        s["shots"][1]["continue_from"] = "A"
        write(self.script, s)
        self.assertFalse([n for n in creative.notes(self.p) if "新地点" in n])
        images = render.reference_images(self.p, s, [s["shots"][1]])
        self.assertEqual([(i["kind"], i.get("drawn"), i["shot"]) for i in images],
                         [("sheet", None, None), ("still", "plate", None), ("relay", None, "A")])
        self.assertIn("前面另一个地点的镜头结束时的画面：只接人物的衣着", images[2]["text"])
        self.assertIn("背景、陈设和光线按这个地点来，不照搬", images[2]["text"])
        same = render.reference_images(self.p, dict(s, shots=[s["shots"][0], dict(s["shots"][2], continue_from="A")]),
                                       [dict(s["shots"][2], continue_from="A")])
        self.assertNotIn("另一个地点", " ".join(i["text"] for i in same))

    def test_scale_and_no_text_in_every_prompt(self):
        s = {"shots": [shot("A", video_prompt="一个人坐进木桶")]}
        prompt = render.take_prompt(self.p, s, s["shots"], images=[])
        self.assertIn(render.SCALE, prompt)
        self.assertIn(render.NO_TEXT, prompt)
        write(self.p.path("brief.json"), dict(self.p.brief, aspect="9:16"))
        self.assertIn(render.VERTICAL_SAFE, render.take_prompt(Project(self.p.dir), s, s["shots"], images=[]))

    def test_empty_shot_is_flagged_as_a_note_only(self):
        self.sheets("a")
        write(self.script, {"cast": [{"id": "a", "asset": "a"}], "locations": [{"id": "L", "place": "屋里"}],
                            "shots": [shot("A", "无尽冬日", location="L", cast=["a"], **key()), shot("B", location="L")]})
        notes = creative.notes(self.p)
        self.assertTrue(any(n.startswith("B: no cast in frame") for n in notes))
        self.assertFalse(any(n.startswith("A: no cast") for n in notes))
        self.assertEqual(creative.check(self.p), [])

    def test_takes_magi_would_refuse_are_caught_by_check(self):
        # A take with no image of its own: its first shot needs a keyframe, which is then the image it gets.
        write(self.script, {"shots": [shot("A")]})
        self.assertIn("A: the first shot of a take needs a keyframe_prompt", " ".join(creative.check(self.p)))
        write(self.script, {"shots": [shot("A", **key())]})
        self.assertEqual(creative.check(self.p), [])
        s = self.p.script()
        self.assertEqual([i.get("still") for i in render.reference_images(self.p, s, s["shots"])], ["key-A"])
        names = [f"p{i}" for i in range(10)]                      # 10 sheets and the keyframe
        self.sheets(*names)
        crowd = {"cast": [{"id": n, "asset": n} for n in names], "shots": [shot("A", cast=names, **key())]}
        write(self.script, crowd)
        self.assertIn("11 reference images", " ".join(creative.check(self.p)))
        crowd = dict(crowd, shots=[shot("A", cast=names[:2], video_prompt="走" * 15001, **key())])
        write(self.script, crowd)
        self.assertIn("Magi-2 takes 15000", " ".join(creative.check(self.p)))

    def test_one_take_shot_is_never_grouped(self):
        take = dict(shot("S02", "你来了", camera="跟拍"), seconds=14)
        take["dialogue"][0]["at"] = [1, 2]
        s = {"shots": [shot("S01", "开门"), take, shot("S03")]}
        self.assertEqual([g["id"] for g in render.clip_groups(s)], ["S01", "S02", "S03"])
        self.assertEqual(render.group_problems(s), [])
        self.assertIn("one-take", " ".join(render.group_problems(dict(s, clip_groups=[["S01", "S02"]]))))
        plain = {"shots": [shot("S01", "开门"), shot("S02", "你来了"), shot("S03")]}
        group = render.clip_groups(plain)[0]
        prompt = render.take_prompt(self.p, plain, group["shots"], images=[])
        self.assertNotIn("镜头一直不切", prompt)
        self.assertIn("按标注时间硬切", prompt)
        self.assertIn("镜头1（0–", prompt)

    def test_projects_share_one_queue_with_no_cap_by_default(self):
        other = Project(self.p.dir.parent / "第二条")
        write(other.path("brief.json"), self.p.brief)
        write(self.script, {"locations": [room({"item": "门", "x": 0, "z": 0.5}, id=f"L{n}") for n in (1, 2, 3)],
                            "shots": [shot("A", location="L1"), shot("B", location="L2"), shot("C", location="L3")]})
        write(other.path("script.json"), {"shots": [shot("A")]})
        running, peak, lock = [0], [0], threading.Lock()

        def take(p, s, g, force, **kw):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.2)
            with lock:
                running[0] -= 1
            return f"{p.name}:{g['id']}"

        with patch.object(render, "_shoot", side_effect=take), redirect_stdout(io.StringIO()):
            results = render.clips_many([self.p, other], check=False)
            self.assertEqual(peak[0], 4)                    # every take of both projects at once
            self.assertEqual(results[self.p.dir], {k: f"测试:{k}" for k in "ABC"})
            self.assertEqual(results[other.dir], {"A": "第二条:A"})
            peak[0] = 0
            render.clips_many([self.p, other], check=False, workers=2)
            self.assertEqual(peak[0], 2)

    def test_takes_given_earlier_frames_wait_for_them_and_others_do_not(self):
        s = {"locations": [room({"item": "门", "x": 0, "z": 0.5}), room({"item": "树", "x": 0.5, "z": 0.5}, id="M")],
             "shots": [shot("A", location="L", solo=True), shot("B", location="L", solo=True, continue_from="A"),
                       shot("C", location="M")]}
        write(self.script, s)
        # takes at one place no longer hand frames on: only B, which continues from A, waits for it
        self.assertEqual([render.waits_for(s, render.clip_groups(s), g) for g in render.clip_groups(s)],
                         [[], ["A"], []])
        alone = dict(s, shots=[dict(x, continue_from=None) if x["id"] == "B" else x for x in s["shots"]])
        self.assertEqual([render.waits_for(alone, render.clip_groups(alone), g) for g in render.clip_groups(alone)],
                         [[], [], []])
        events, lock, calls = [], threading.Lock(), {}

        def take(p, s, g, force, **kw):
            with lock:
                events.append(("start", g["id"]))
                calls[g["id"]] = kw
            time.sleep(0.3 if g["id"] == "A" else 0.05)
            if g["id"] == "A" and fail:
                raise RuntimeError("moderation")
            with lock:
                events.append(("end", g["id"]))
            write(p.path("clips", f"{g['id']}.mp4"), "clip")
            return g["id"]

        fail = False
        with patch.object(render, "_shoot", side_effect=take), redirect_stdout(io.StringIO()):
            results = render.clips(self.p, check=False)
        self.assertEqual(set(results), {"A", "B", "C"})
        self.assertLess(events.index(("end", "A")), events.index(("start", "B")))
        self.assertLess(events.index(("start", "C")), events.index(("end", "A")))   # another place: not held up
        # the take others wait for is polled more often; a single take is shown its old opening unless --fresh
        self.assertEqual(calls["A"], {"poll": render.LUMOS_POLL_SOURCE, "opening": True})
        self.assertEqual(calls["C"], {"poll": render.LUMOS_POLL, "opening": True})
        takes = render.clip_groups(s)
        self.assertEqual(render.plan_notes(s, takes), ["最长要一条接一条拍 2 轮（到 B，约 10 分钟）"])
        merged = dict(s, shots=[dict(x, solo=False) for x in s["shots"]], clip_groups=[["A"], ["B"]])
        self.assertIn("A 和 B 同一地点，合起来 4s，能并成一条（少等一轮）",
                      render.plan_notes(merged, render.clip_groups(merged)))
        # one generation slot: a take waiting for frames does not hold it, so nothing deadlocks
        for name in "ABC":
            self.p.path("clips", f"{name}.mp4").unlink()
        events.clear()
        with patch.object(render, "_shoot", side_effect=take), redirect_stdout(io.StringIO()):
            results = render.clips(self.p, check=False, workers=1, fresh=True)
        self.assertEqual(results, {"A": "A", "B": "B", "C": "C"})
        self.assertLess(events.index(("end", "A")), events.index(("start", "B")))
        self.assertFalse(calls["B"]["opening"])
        for name in "ABC":
            self.p.path("clips", f"{name}.mp4").unlink()
        events.clear()
        fail = True
        with patch.object(render, "_shoot", side_effect=take), redirect_stdout(io.StringIO()), \
                patch.object(render.traceback, "print_exception"):
            results = render.clips(self.p, check=False)
        self.assertIsInstance(results["A"], RuntimeError)
        self.assertIn("B 要接 A 的画面，A 没拍成，未提交", str(results["B"]))
        self.assertNotIn(("start", "B"), events)
        self.assertEqual(results["C"], "C")
        # A take whose source clip already exists does not wait for anything.
        write(self.p.path("clips", "A.mp4"), "clip")
        events.clear()
        with patch.object(render, "_shoot", side_effect=take), redirect_stdout(io.StringIO()):
            render.clips(self.p, only=["B"], check=False)
        self.assertEqual(events, [("start", "B"), ("end", "B")])

    def test_paid_reshoots_need_named_shots(self):
        for flags in (["--force"], ["--solo"], ["--solo", "--force"], ["--fresh"]):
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

    def test_automatic_groups_stop_at_ten_reference_images(self):
        names = [f"p{i}" for i in range(9)]
        self.sheets(*names)
        s = {"cast": [{"id": n, "asset": n} for n in names],
             "locations": [room({"item": "门", "x": 0, "z": 0.5}, place="")],
             "props": [{"id": "car", "name": "车", "asset": "p0"}, {"id": "bag", "name": "包", "look_zh": "红布包"}],
             "shots": [shot("A", location="L", cast=names[:4], stage=[{"item": "门", "x": 1, "z": 0.5}], **key()),
                       shot("B", location="L", cast=names[4:6], props=["car"]),        # 6 sheets, 2 diagrams, key, car: 10
                       shot("C", location="L", cast=names[:1], props=["bag"], **key()),
                       shot("D", location="L", cast=names[:2], continue_from="A")]}
        groups = render.clip_groups(s)
        self.assertEqual([g["id"] for g in groups], ["A-B", "C-D"])
        for g in groups + [{"shots": s["shots"]}] + [{"shots": [x]} for x in s["shots"]]:
            with self.subTest(shots=[x["id"] for x in g["shots"]]):
                self.assertEqual(render.image_count(s, g["shots"]), len(render.reference_images(self.p, s, g["shots"])))
        self.assertEqual(render.image_count(s, groups[0]["shots"]), 10)
        # a plan written by hand is kept as it is; check says what is wrong with it
        s["clip_groups"] = [["A", "B", "C", "D"]]
        self.assertEqual([g["id"] for g in render.clip_groups(s)], ["A-D"])
        self.assertIn("A-D: 12 reference images", " ".join(render.take_problems(self.p, s)))

    def test_groups_stop_at_15_seconds_and_single_shots_at_30(self):
        s = {"locations": [room({"item": "门", "x": 0, "z": 0.5})],
             "shots": [shot("A", window=8, location="L", **key()), shot("B", window=7, location="L")]}
        s["clip_groups"] = [["A", "B"]]
        write(self.script, s)
        self.assertEqual(creative.check(self.p), [])
        s["shots"][1]["window"] = 8
        write(self.script, s)
        self.assertIn("16s exceeds the 15s", " ".join(creative.check(self.p)))
        self.assertEqual(render.gen_seconds({"seconds": 30}), 30)
        write(self.script, dict(s, clip_groups=None, shots=[shot("A", gen_seconds=30, location="L", **key())]))
        self.assertEqual(creative.check(self.p), [])
        write(self.script, dict(s, clip_groups=None, shots=[shot("A", gen_seconds=31, location="L", **key())]))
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

    def test_cover_frame_is_the_named_moment_or_the_fullest_shot(self):
        s = {"shots": [shot("A", cast=["a"]), shot("B", cast=["a", "b"]), shot("C", cast=["b", "a"])]}
        edl = {"shots": [{"id": "A", "in": 0.2, "out": 2.0}, {"id": "B", "in": 0.5, "out": 3.0},
                         {"id": "C", "in": 0.0, "out": 1.0}]}
        row, t = edit.cover_frame(s, edl)
        self.assertEqual((row["id"], t), ("B", 1.75))                  # most people, first such shot, its middle
        row, t = edit.cover_frame(dict(s, cover={"title": "x", "shot": "A", "at": 1.2}), edl)
        self.assertEqual((row["id"], t), ("A", 1.2))
        row, t = edit.cover_frame(dict(s, cover={"title": "x", "shot": "A", "at": 9}), edl)
        self.assertEqual(row["id"], "A")
        self.assertAlmostEqual(t, 2.0 - 1 / edit.FPS)                 # never past the cut's out-point
        # a shot cut into pieces: the piece holding the moment, else the nearest piece
        edl["shots"][1:2] = [{"id": "B.1", "in": 0.0, "out": 1.0}, {"id": "B.2", "in": 2.0, "out": 3.0}]
        for at, piece, frame in ((2.5, "B.2", 2.5), (0.5, "B.1", 0.5), (1.7, "B.2", 2.0), (1.2, "B.1", 1.0 - 1 / edit.FPS)):
            with self.subTest(at=at):
                row, t = edit.cover_frame(dict(s, cover={"title": "x", "shot": "B", "at": at}), edl)
                self.assertEqual(row["id"], piece)
                self.assertAlmostEqual(t, frame)

    def test_final_listen_gives_each_slice_the_subtitles_that_start_in_it(self):
        write(self.p.path("review", "final_review.json"), {"audio": {"shots": [
            {"id": "S01", "start": 0.0417, "end": 1.5, "audio": "a.wav"},   # one cover frame, rounded to 0.1 ms
            {"id": "S02", "start": 1.5, "end": 3.0, "audio": "b.wav"}]}})
        write(self.p.path("edl.json"), {"shots": []})
        events = [(1 / 24, 1.2, "开门"), (1.5 - 1e-4, 2.4, "快走")]
        heard = [{"phrases": [{"text": t, "start": 0.1, "end": 0.9, "suspect": False, "pitch": None}]}
                 for t in ("开门", "快走")]
        with patch.object(edit, "subtitle_events", return_value=events), \
                patch.object(listen, "hear", return_value=heard), redirect_stdout(io.StringIO()):
            shots = listen.final(self.p)
        self.assertEqual([x["subtitles"] for x in shots], [["开门"], ["快走"]])
        self.assertEqual([x["differences"] for x in shots], [[], []])

    def test_face_hints_name_extra_twin_stranger_and_missing_people(self):
        s = {"cast": [{"id": "a", "name": "小胖"}, {"id": "b", "name": "金少"}, {"id": "c", "name": "路人"}]}
        gallery = {"a": [1], "b": [1]}

        def face(t, who, sim, h=120, near=None, frame=None):
            return {"t": t, "frame": frame if frame is not None else int(t * 4), "box": (10, 10, h, h), "who": who,
                    "near": near or who, "sim": sim, "second": 0.1, "print": False}

        found = [face(0.25, "a", 0.7), face(0.5, "b", 0.6), face(0.75, "b", 0.62),
                 face(1.0, "a", 0.55, frame=9), face(1.0, "a", 0.5, frame=9),
                 face(1.5, None, 0.1, near="b"), face(1.75, None, 0.12, near="b")]
        hints = look._face_hints(s, shot("X", cast=["a"]), found, gallery)
        kinds = {h["kind"]: h["text"] for h in hints}
        self.assertEqual(set(kinds), {"extra", "twin", "stranger"})
        self.assertIn("金少", kinds["extra"])
        self.assertIn("小胖", kinds["twin"])
        hints = look._face_hints(s, shot("X", cast=["a", "c"]),
                                 [face(t, None, 0.35, near="a") for t in (0.25, 0.5, 0.75)], gallery)
        self.assertEqual([h["kind"] for h in hints], ["missing"])      # c has no sheet: never reported missing
        self.assertIn("没认出小胖", hints[0]["text"])
        one = [face(0.25, "b", 0.6), face(1.5, None, 0.1)]               # single sightings are not reported
        self.assertEqual(look._face_hints(s, shot("X", cast=["a"]), one, gallery), [])

    def test_motion_hints_find_cuts_freezes_and_flashes(self):
        diffs = [0.0] + [3.0] * 20 + [80.0] + [3.0] * 20 + [0.0] * 10 + [3.0] * 10
        levels = [100.0] * len(diffs)
        levels[30] = 130.0
        hints = look._motion_hints(diffs, levels, [255.0] * len(diffs), 24)
        self.assertEqual([(h["kind"], h["t"]) for h in hints],
                         [("cut", round(21 / 24, 2)), ("freeze", round(42 / 24, 2)), ("flash", round(30 / 24, 2))])
        periodic = [0.0] + [3.0, 3.0, 3.0, 0.1] * 12                    # 18 fps padded to 24: not a freeze
        self.assertEqual(look._motion_hints(periodic, [100.0] * len(periodic), [255.0] * len(periodic), 24), [])

    def test_black_fade_and_still_hints(self):
        n = 72
        diffs, levels, spreads = [0.0] + [3.0] * (n - 1), [100.0] * n, [200.0] * n
        for i in range(4):                                       # black opening
            levels[i], spreads[i] = 16.0, 5.0
        for i in (30, 31, 32):                                   # black for three frames in the middle
            levels[i], spreads[i] = 16.0, 5.0
        diffs[30], diffs[33] = 60.0, 60.0
        for k, i in enumerate(range(n - 10, n)):                 # fades out to black over the last ten frames
            levels[i] = 100.0 - 8.4 * (k + 1)
        spreads[n - 1] = 5.0
        hints = look._motion_hints(diffs, levels, spreads, 24)
        black = [(h["t"], h["until"]) for h in hints if h["kind"] == "black"]
        self.assertEqual(black, [(0.0, round(4 / 24, 2)), (round((n - 10) / 24, 2), 3.0), (1.25, round(33 / 24, 2))])
        self.assertNotIn("cut", [h["kind"] for h in hints])        # the cuts into and out of black are not more cuts
        self.assertEqual(media.dark_edges(levels, spreads), (4, 10))
        # a take that hardly moves anywhere reads as a still picture
        hints = look._motion_hints([0.0] + [0.1] * 47, [100.0] * 48, [200.0] * 48, 24)
        self.assertEqual([(h["kind"], h["t"], h["until"]) for h in hints], [("still", 0.0, 2.0)])
        # a night shot that is dark throughout is the picture, not black
        self.assertEqual(media.dark_edges([18.0] * 48, [10.0] * 48), (0, 0))

    def test_count_size_and_speaker_hints(self):
        s = {"cast": [{"id": "a", "name": "小胖"}, {"id": "b", "name": "金少"}]}
        gallery = {"a": [1], "b": [1]}

        def face(frame, who, sim, h=120):
            return {"t": frame / 4, "frame": frame, "box": (10, 10, h, h), "who": who, "near": who or "b",
                    "sim": sim, "second": 0.1, "print": False}

        # two faces in a one-person shot; the second resembles nobody enough to be named, nor is a stranger
        found = [f for k in range(4) for f in (face(k, "a", 0.7), face(k, None, 0.36))]
        hints = look._face_hints(s, shot("X", cast=["a"]), found, gallery)
        self.assertEqual([h["kind"] for h in hints], ["count"])
        self.assertIn("画面里有 2 张脸，脚本这一镜只有 1 人", hints[0]["text"])
        self.assertEqual(look._face_hints(s, shot("X", cast=["a"], background="门口排队的路人"), found, gallery), [])
        # the largest face against the scripted shot size (720 px high frames)
        close = [face(k, "a", 0.7, h=300) for k in range(6)]
        self.assertIn("拍得比全景近很多", look._size_hint(shot("X", shot="全景"), close, 6, 720)[0]["text"])
        self.assertEqual(look._size_hint(shot("X", shot="近景"), close, 6, 720), [])
        self.assertEqual(look._size_hint(shot("X", shot="过肩全景"), close, 6, 720), [])
        small = [face(k, "a", 0.7, h=40) for k in range(6)]
        self.assertIn("拍得比特写远很多", look._size_hint(shot("X", shot="特写"), small, 6, 720)[0]["text"])
        self.assertEqual(look._size_hint(shot("X", shot="特写"), small[:1], 6, 720), [])   # too few faces to say
        # whose mouth moves while the line is spoken
        line = dict(shot("X", cast=["a", "b"]), dialogue=[{"who": "a", "line": "开门"}])
        heard = [{"text": "开门", "start": 1.0, "end": 2.0}]
        quiet = [(1.0 + k / 12, 0.1) for k in range(12)]
        busy = [(1.0 + k / 12, 0.4) for k in range(12)]
        hints = look._speaker_hints(s, line, heard, {"a": quiet, "b": busy})
        self.assertEqual([(h["kind"], h["t"], h["until"]) for h in hints], [("speaker", 1.0, 2.0)])
        self.assertIn("该小胖说，金少的嘴动得更多", hints[0]["text"])
        self.assertEqual(look._speaker_hints(s, line, heard, {"a": busy, "b": quiet}), [])
        self.assertEqual(look._speaker_hints(s, line, heard, {"a": quiet[:3], "b": busy}), [])   # speaker not in view

    def test_faces_compared_across_the_shots_of_a_place(self):
        import numpy as np
        s = {"cast": [{"id": "a", "name": "小胖"}],
             "shots": [shot(k, location="L") for k in ("A", "B", "C")] + [shot("D", location="M")]}
        same, other = np.array([1.0, 0.0]), np.array([0.0, 1.0])

        def seen(feature, count=6):
            return {"people": {"a": {"count": count, "best": 0.7, "feature": list(feature)}}}
        records = {"A": seen(same), "B": seen(same), "C": seen(other), "D": seen(other)}
        self.assertEqual(look.across(s, records), ["C: 小胖的脸和同一地点其他镜头不太像（0.00）：看是不是换了长相、发型"])
        records["C"] = seen(other, count=2)                                  # too few samples to say
        self.assertEqual(look.across(s, records), [])

    def test_picture_and_sound_verdicts_need_the_current_take(self):
        write(self.script, {"shots": [shot("A", "开门")]})
        clip = self.p.path("clips", "A.mp4")
        write(clip, "take one")
        qa = clip.with_suffix(".qa.json")
        write(qa, {"source": "an older take", "audio": None, "draft_lines": []})
        with redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "还没看过"):
                listen.note(self.p, {"A": {"picture_ok": True}})
            # prepared but never shown by look: still not seen
            write(look.record_path(self.p, "A"), {"source": version(clip), "hints": [], "picture_ok": None})
            with self.assertRaisesRegex(ValueError, "还没看过"):
                listen.note(self.p, {"A": {"picture_ok": True}})
            write(look.record_path(self.p, "A"), {"source": version(clip), "shown": version(clip), "hints": [],
                                                  "picture_ok": None})
            for bad in ({"picture_issues": "脸变了"}, {"picture_issues": [" "]}, {"picture_ok": False},
                        {"picture_ok": "yes"}, {"picture_ok": True, "picture_issues": ["手指多了"]}, "看过了"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    listen.note(self.p, {"A": bad})
            listen.note(self.p, {"A": {"picture_issues": ["门把手消失"]}})
            self.assertEqual(look.status(read(look.record_path(self.p, "A"))), "画面有问题")
            # `true` does not wipe recorded issues, and a heard verdict needs this take to have been heard
            with self.assertRaisesRegex(ValueError, "已记录画面问题"):
                listen.note(self.p, {"A": True})
            with self.assertRaisesRegex(ValueError, "还没听过"):
                listen.note(self.p, {"A": {"matches_script": True}})
            write(qa, {"source": version(clip), "audio": None, "draft_lines": []})
            # every entry is checked before any is written
            with self.assertRaises(ValueError):
                listen.note(self.p, {"A": {"picture_ok": True}, "B": True})
            self.assertEqual(read(look.record_path(self.p, "A"))["picture_issues"], ["门把手消失"])
            listen.note(self.p, {"A": {"picture_ok": True, "matches_script": True}})
            rec = read(look.record_path(self.p, "A"))
            self.assertEqual((rec["picture_ok"], rec["picture_issues"]), (True, []))
            self.assertTrue(read(qa)["matches_script"])
            listen.note(self.p, {"A": True})
            write(clip, "take two, a new clip")
            with self.assertRaisesRegex(ValueError, "还没看过"):
                listen.note(self.p, {"A": {"picture_ok": False, "picture_issues": ["x"]}})
            with self.assertRaisesRegex(ValueError, "还没听过"):
                listen.note(self.p, {"A": {"matches_script": True}})

    def test_stale_relay_frames_are_reported(self):
        s = {"locations": [room({"item": "门", "x": 0, "z": 0.5})],
             "shots": [shot("A", location="L", solo=True), shot("B", location="L", solo=True)]}
        write(self.p.path("clips", "A.mp4"), "first take of A")
        write(self.p.path("clips", "B.mp4"), "take of B")
        write(self.p.path("clips", "B.refs.json"),
              {"images": [], "relay": {"A": render._content(self.p.path("clips", "A.mp4"))}})
        self.assertEqual(render.stale(self.p, s), [])
        write(self.p.path("clips", "A.mp4"), "A shot again")
        self.assertIn("B: 接的是 A 的旧画面", render.stale(self.p, s)[0])
        # shots cut from a group take answer for the group's references, a shot reshot alone for its own
        s = {"locations": [room({"item": "门", "x": 0, "z": 0.5})],
             "shots": [shot("A", location="L"), shot("B", location="L"), shot("C", location="L", solo=True)]}
        for sid in "AB":
            write(self.p.path("clips", f"{sid}.src.json"), {"group": "A-B", "index": "AB".index(sid)})
        write(self.p.path("clips", "groups", "A-B.refs.json"), {"images": [], "relay": {}})
        write(self.p.path("clips", "C.mp4"), "take of C")
        write(self.p.path("clips", "C.refs.json"),
              {"images": [], "relay": {"B": render._content(self.p.path("clips", "B.mp4"))}})
        self.assertEqual(render.stale(self.p, s), [])
        self.p.path("clips", "B.src.json").unlink()                       # B reshot alone, from A's frames
        write(self.p.path("clips", "B.mp4"), "B shot again")
        write(self.p.path("clips", "B.refs.json"),
              {"images": [], "relay": {"A": render._content(self.p.path("clips", "A.mp4"))}})
        self.assertEqual(render.stale(self.p, s), ["C: 接的是 B 的旧画面（B 已换片），看是否还接得上，不行就重拍"])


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
        self.api.upload.return_value = {"id": "ref"}
        net = Mock()
        net.download.side_effect = lambda url, dst, timeout: dst.write_bytes(b"result")
        service = SimpleNamespace(lumos=self.api, net=net)
        modules = patch.dict(sys.modules, {"lumos_api": service})
        modules.start()
        self.addCleanup(modules.stop)
        self.submit = Mock(return_value={"generation_id": "new"})

        patch.object(render.media, "drop_repeats").start()          # the takes here are not videos
        self.sleep = patch.object(render.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def run_clip(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return render._wait_download(self.p, "clip", self.submit, self.dst, fingerprint="same", **kwargs)

    def picture(self, path, size=(640, 360), colour="orange"):
        from PIL import Image
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, colour).save(path)
        return path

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
        self.submit.side_effect = ValueError("参考图不合格")
        with self.assertRaises(ValueError):
            self.run_clip()
        self.submit.assert_called_once()
        self.sleep.assert_not_called()

    def test_take_uploads_its_images_and_remembers_the_frames_it_was_given(self):
        sheet = self.picture(self.p.path("assets", "a.png"), (1536, 1024))
        write(self.p.path("brief.json"), {"aspect": "16:9", "assets": [{"id": "a", "path": str(sheet)}]})
        s = {"cast": [{"id": "a", "asset": "a", "look_zh": "胖小伙"}],
             "locations": [room({"who": "a", "x": 0.5, "z": 0.5})],
             "shots": [shot("A", location="L", cast=["a"], solo=True),
                       shot("B", location="L", cast=["a"], solo=True, continue_from="A")]}
        stage.draw_all(self.p, s)
        self.assertEqual(accept_all_images(self.p, s), ["plate-L", "master-L"])
        write(self.p.path("clips", "A.mp4"), "clip of A")

        def extract(p, images):
            out = []
            for i in images:
                if i["kind"] == "relay":
                    self.picture(i["path"], colour="blue")
                    i = dict(i, source=render._content(p.path("clips", f"{i['shot']}.mp4")))
                out.append(i)
            return out

        self.api.submit_image_to_video.return_value = {"id": "g"}
        self.api.wait.return_value = {}
        with patch.object(render, "materialize", side_effect=extract), redirect_stdout(io.StringIO()):
            render._shoot(self.p, s, render.clip_groups(s)[1], False)
        prompt, uploaded = self.api.submit_image_to_video.call_args.args
        self.assertEqual([c.args[1] for c in self.api.upload.call_args_list], ["image-to-video"] * 5)
        plate, master = (render._content(stills.path(self.p, sid)) for sid in ("plate-L", "master-L"))
        self.assertEqual([Path(c.args[0]).name for c in self.api.upload.call_args_list],
                         ["a.png", "L.png", f"B.still-plate-L.{plate[:8]}.jpg", f"B.still-master-L.{master[:8]}.jpg",
                          "A-end.png"])
        self.assertEqual(len(uploaded), 5)
        self.assertIn("图5是前面一个镜头结束时的画面：人物的衣着、手里的东西和状态照这张接上", prompt)
        self.assertEqual(self.api.submit_image_to_video.call_args.kwargs,
                         {"duration": 4, "aspect_ratio": "16:9"})
        self.assertEqual(self.p.path("clips", "B.prompt.txt").read_text(encoding="utf8"), prompt)
        refs = read(self.p.path("clips", "B.refs.json"))
        self.assertEqual(refs["relay"], {"A": render._content(self.p.path("clips", "A.mp4"))})
        self.assertEqual(refs["stills"], {"plate-L": plate, "master-L": master})

    def test_reference_images_outside_magi_limits_stop_before_submission(self):
        sheet = self.picture(self.p.path("assets", "a.png"), (4100, 4000))
        write(self.p.path("brief.json"), {"aspect": "16:9", "assets": [{"id": "a", "path": str(sheet)}]})
        s = {"cast": [{"id": "a", "asset": "a"}], "shots": [shot("A", cast=["a"])]}
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "Magi-2 reference images"):
            render._shoot(self.p, s, render.clip_groups(s)[0], False)
        self.api.submit_image_to_video.assert_not_called()

    def test_quality_reshoots_of_one_shot_stop_after_four(self):
        sheet = self.picture(self.p.path("assets", "a.png"))
        write(self.p.path("brief.json"), {"aspect": "16:9", "assets": [{"id": "a", "path": str(sheet)}]})
        s = {"cast": [{"id": "a", "asset": "a"}], "shots": [shot("A", cast=["a"])]}
        group = {"id": "A", "shots": s["shots"]}
        self.api.submit_image_to_video.side_effect = [{"id": f"g{n}"} for n in range(6)]
        self.api.wait.return_value = {}
        with patch.object(render, "_upload"), patch.object(render, "_discard_review"), \
                patch.object(render, "opening_frame", side_effect=lambda p, sid: self.picture(
                    p.path("clips", f"{sid}.first.png"))), redirect_stdout(io.StringIO()):
            render._shoot(self.p, s, group, True)        # the first take replaces nothing
            self.assertNotIn("reshoot:A", self.p.state())
            for n in range(1, 5):
                render._shoot(self.p, s, group, True)
                self.assertEqual(self.p.state()["reshoot:A"], n)
            with self.assertRaisesRegex(ValueError, "A 已单镜返工 4 次"):
                render._shoot(self.p, s, group, True)
            render._shoot(self.p, s, group, False)       # a resume or plain rerun is not a reshoot
        self.assertEqual(self.api.submit_image_to_video.call_count, 5)
        # a solo reshoot is shown the opening of the clip it replaces
        self.assertIn("这个镜头上一版的开头画面", self.api.submit_image_to_video.call_args.args[0])
        self.sleep.assert_not_called()

    def test_group_reshoots_stop_after_four_and_are_counted_apart_from_the_shots(self):
        sheet = self.picture(self.p.path("assets", "a.png"))
        write(self.p.path("brief.json"), {"aspect": "16:9", "assets": [{"id": "a", "path": str(sheet)}]})
        s = {"cast": [{"id": "a", "asset": "a"}], "shots": [shot("A", cast=["a"]), shot("B", cast=["a"])]}
        for sid in "AB":
            write(self.p.path("clips", f"{sid}.mp4"), "old")
        self.p.remember("reshoot:A", 4)                  # a shot at its own limit does not hold its group back
        self.api.submit_image_to_video.side_effect = [{"id": f"g{n}"} for n in range(5)]
        self.api.wait.return_value = {}
        with patch.object(render, "_upload"), patch.object(render, "split_group"), redirect_stdout(io.StringIO()):
            for _ in range(4):
                render._shoot(self.p, s, {"id": "A-B", "shots": s["shots"]}, True)
            with self.assertRaisesRegex(ValueError, "A-B 已整组返工 4 次"):
                render._shoot(self.p, s, {"id": "A-B", "shots": s["shots"]}, True)
        self.assertEqual(self.api.submit_image_to_video.call_count, 4)
        self.assertEqual({k: v for k, v in self.p.state().items() if k.startswith("reshoot:")}, {"reshoot:A": 4, "reshoot:A-B": 4})

    def test_changed_prompt_or_finished_reroll_gets_new_id(self):
        for fingerprint, done in (("different", False), ("same", True)):
            self.p.remember("clip", {"generation_id": "old", "fingerprint": fingerprint, "done": done})
            self.run_clip(reroll=done)
            self.assertEqual(self.p.state()["clip"]["generation_id"], "new")
        self.assertEqual(self.submit.call_count, 2)


class FacesTest(unittest.TestCase):
    def test_match_needs_a_clear_margin(self):
        import numpy as np
        a, b = np.array([1.0, 0.0]), np.array([0.0, 1.0])
        gallery = {"a": [a], "b": [b]}
        self.assertEqual(faces.match(np.array([0.9, 0.1]), gallery)[0], "a")
        near, sim, second = faces.match(np.array([0.7, 0.7]) / np.sqrt(0.98), gallery)
        self.assertLess(sim - second, faces.MARGIN)                     # equally like both: nobody for sure
