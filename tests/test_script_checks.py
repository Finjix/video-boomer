"""`check` reports malformed scripts and stages as input errors instead of crashing or drawing a wrong diagram."""
import copy
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from boomer.drama import __main__ as cli
from boomer.drama import creative, stage
from boomer.drama.project import Project, write


def base() -> dict:
    """Two people at one location with a door; three plain shots there (one take, opening on S01's keyframe)."""
    s = {"cast": [{"id": "a"}, {"id": "b"}],
         "locations": [{"id": "L", "place": "屋里", "stage": {"marks": [
             {"who": "a", "x": 0.3, "z": 0.5}, {"item": "门", "x": 0.9, "z": 0.6}]}}],
         "shots": [{"id": f"S0{k}", "seconds": 2, "location": "L", "cast": ["a"]} for k in (1, 2, 3)]}
    s["shots"][0]["keyframe_prompt"] = "屋里的中景，a 站在门左边看着门"
    return s


class ScriptChecksTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "测试")
        write(self.p.path("brief.json"), {"max_seconds": 60, "aspect": "16:9"})

    def check(self, s: dict) -> str:
        write(self.p.path("script.json"), s)
        return " ".join(creative.check(self.p))

    def assertReports(self, s: dict, *problems: str):
        errors = self.check(s)
        for problem in problems:
            self.assertIn(problem, errors)

    def print_check(self, s: dict) -> bool:
        write(self.p.path("script.json"), s)
        with redirect_stdout(io.StringIO()):
            return cli._print_check(self.p)

    def test_base_script_passes_and_draws(self):
        self.assertEqual(self.check(base()), "")
        self.assertTrue(self.print_check(base()))

    def test_the_script_is_planned_within_the_length_limit(self):
        s = base()
        for x in s["shots"]:
            x.update(seconds=1, dialogue=[])
        s["shots"][0]["seconds"] = 61 - len(s["shots"])
        self.assertNotIn("the script plans", self.check(s))                            # exactly 60 s
        s["shots"][0]["seconds"] += 0.5
        self.assertReports(s, "plans 60.5s, over the 60s limit")
        s["shots"][0].update(seconds=1, dialogue=[{"who": "extra", "line": "一" * 240}])     # the lines take longer
        self.assertNotIn("the script plans", self.check(s))                 # an estimate: only noted
        self.assertIn("over the 60s limit", " ".join(creative.notes(self.p)))
        for asked, limit in ((90, 60), (30, 30)):                            # a brief may only ask for less
            write(self.p.path("brief.json"), {"max_seconds": asked, "aspect": "16:9"})
            self.assertEqual(self.p.max_seconds, limit)

    def test_an_empty_cover_is_no_cover(self):
        for cover in (None, [], "", 0):
            with self.subTest(cover=cover):
                self.assertTrue(self.print_check(dict(base(), cover=cover)))

    def test_one_message_per_shot_for_lines_that_are_not_text(self):
        s = base()
        s["shots"][0]["dialogue"] = [{"who": "a"}, {"who": "a", "line": 3}, {"who": "a", "line": None}]
        self.assertEqual(self.check(s).count("S01 dialogue: line must be text"), 1)

    def test_clips_refuses_a_script_that_does_not_check(self):
        s = base()
        s["shots"][0]["cast"] = "a"
        write(self.p.path("script.json"), s)
        with self.assertRaises(SystemExit) as stop:
            cli._clips(cli.argparse.Namespace(names=[str(self.p.dir)], shots=None, force=False, workers=0, solo=False,
                                              no_qa=True, fresh=False))
        self.assertIn("S01: cast must be a list of cast ids", str(stop.exception))

    def test_text_fields_the_prompt_and_cut_read_must_be_text(self):
        s = base()
        s.update(title=["片名"], style=3, cover={"title": "封面", "subtitle": ["副"]})
        s["locations"][0]["blocking"] = ["门在左"]
        s["shots"][0].update(music=["suspense"], dialogue=[{"who": "a", "line": "走", "emotion": None}])
        self.assertReports(s, "script: title must be text", "script: style must be text", "cover: subtitle must be text",
                           "location L: blocking must be text", "S01: music must be text",
                           "S01 dialogue: speaker and emotion must be text")

    def test_sign_text_read_out_may_be_quoted_in_the_prompt(self):
        s = base()
        s["shots"][0].update(video_prompt="门上的牌子写着“禁止入内”，他凑近念出来。", dialogue=[{"who": "a", "line": "禁止入内？"}])
        self.assertEqual(self.check(s), "")
        s["shots"][0]["video_prompt"] = "他小声说“禁止入内”。"
        self.assertIn("video_prompt quotes the line", self.check(s))

    def test_a_retired_field_says_to_delete_it(self):
        s = base()
        s["shots"][0]["prompt"] = "旧的提示词"
        self.assertReports(s, "S01: unknown field 'prompt' (no longer used, delete it: the plates, masters and "
                              "keyframes are drawn from place, blocking, stage, changes and keyframe_prompt)")

    def test_updates_are_checked_after_the_stage_empties(self):
        s = base()
        s["locations"][0]["stage"]["marks"] = [{"who": "a", "x": 0.5, "z": 0.5}]
        s["shots"][0].update(changes="a 离开", stage={"marks": [{"who": "a", "gone": True}]})
        for update, problem in [
                ({"marks": [{"who": "b", "pose": "坐"}]}, "S02: stage mark b is new on the stage here"),
                ({"marks": [{"who": "zz", "x": 5, "z": -1, "colour": "red"}], "mark": 1},
                 "stage has unknown fields ['mark']"),
                ({"marks": [{"who": "zz", "x": 5, "z": 0.5}]}, "who='zz' is not in cast"),
                ({"marks": [{"who": "b", "x": 5, "z": 0.5}]}, "S02: stage mark b x must be 0-1"),
                ("b 进门", "S02: stage must be an object with marks")]:
            with self.subTest(problem=problem):
                t = copy.deepcopy(s)
                t["shots"][1].update(cast=["b"], changes="b 进门", stage=update)
                self.assertReports(t, problem)
                self.assertFalse(self.print_check(t))
        s["shots"][1].update(cast=["b"], changes="b 进门", stage={"marks": [{"who": "b", "x": 0.4, "z": 0.5}]})
        self.assertEqual(self.check(s), "")
        self.assertEqual(stage.states(s), [("L", None), ("L", "S01"), ("L", "S02")])

    def test_dialogue_line_must_be_text(self):
        for entry in ({"who": "a", "emotion": "叹气"}, {"who": "a", "line": 3}, {"who": "a", "line": None}):
            with self.subTest(entry=entry):
                s = base()
                s["shots"][0]["dialogue"] = [entry]
                self.assertReports(s, "S01 dialogue: line must be text")
        s = base()
        s["shots"][0]["dialogue"] = [{"who": ["a"], "line": "走"}]
        self.assertReports(s, "S01: unknown speaker ['a']")
        s["shots"][0].update(dialogue=[{"who": "a", "line": "走", "at": [0, 1]}], gen_seconds="五")
        self.assertReports(s, "S01: gen_seconds must be a positive number")

    def test_wrong_types_are_reported(self):
        for change, problem in [
                ({"clip_groups": ["S01", "S02"]}, "clip_groups: each group is a list of shot ids"),
                ({"clip_groups": {"shots": ["S01", "S02"]}}, "clip_groups: each group"),
                ({"clip_groups": [["S01", 2]]}, "clip_groups: each group"),
                ({"clip_groups": [{"shots": None}]}, "clip_groups: each group"),
                ({"logline": ["一句话"]}, "script: logline must be text"),
                ({"review_notes": None}, "script: review_notes must be text")]:
            with self.subTest(problem=problem):
                self.assertReports(dict(base(), **change), problem)
        for change, problem in [({"name": ["甲"]}, "cast a: name must be text"),
                                ({"asset": ["a"]}, "cast a: asset must be text")]:
            with self.subTest(problem=problem):
                s = base()
                s["cast"][0].update(change)
                self.assertReports(s, problem)
        for change, problem in [
                ({"cast": None}, "S02: cast must be a list of cast ids"),
                ({"cast": "a"}, "S02: cast must be a list of cast ids"),
                ({"location": ["L"]}, "S02: location must be text"),
                ({"video_prompt": None}, "S02: video_prompt must be text"),
                ({"acting": ["抬头"]}, "S02: acting must be text"),
                ({"must_show": 1}, "S02: must_show must be text"),
                ({"end_state": {}}, "S02: end_state must be text"),
                ({"changes": 3}, "S02: changes must be text"),
                ({"background": None}, "S02: background must be text"),
                ({"shot": 3}, "S02: shot must be text"),
                ({"continue_from": 1}, "S02: continue_from must be a shot id or a list of shot ids"),
                ({"continue_from": ["S01", 1]}, "S02: continue_from must be a shot id")]:
            with self.subTest(problem=problem):
                s = base()
                s["shots"][1].update(change)
                self.assertReports(s, problem)
        for mark, problem in [({"who": ["a"], "x": 0.2, "z": 0.2}, "stage mark ['a'] who must be text"),
                              ({"item": ["窗"], "x": 0.2, "z": 0.2}, "stage mark ['窗'] item must be text"),
                              ({"who": "b", "x": 0.2, "z": 0.2, "facing": ["镜头"]}, "stage mark b facing must be text"),
                              ({"who": "b", "x": 0.2, "z": 0.2, "pose": None}, "stage mark b pose must be text"),
                              ({"who": "b", "x": 0.2, "z": 0.2, "pose": 1}, "stage mark b pose must be text")]:
            with self.subTest(problem=problem):
                s = base()
                s["locations"][0]["stage"]["marks"].append(mark)
                self.assertReports(s, problem)
                t = copy.deepcopy(s)                        # the same mark in a shot's update, and later updates
                t["locations"][0]["stage"]["marks"].pop()
                t["shots"][0].update(changes="来人", stage={"marks": [mark]})
                t["shots"][1].update(changes="门开了", stage={"marks": [{"item": "门", "x": 0.8}]})
                self.assertReports(t, "S01: " + problem)
        s = base()
        s["cover"] = {"title": "标题", "shot": ["S01"]}
        self.assertReports(s, "cover: unknown shot")
        s = dict(base(), clip_groups=[["S01", "S02"], {"shots": ["S03"]}])
        s["shots"][2]["keyframe_prompt"] = "屋里的近景，a 回头"        # S03 opens a take of its own
        self.assertEqual(self.check(s), "")

    def test_location_marks_have_no_gone_and_need_a_place(self):
        s = base()
        s["locations"][0]["stage"]["marks"].append({"item": "窗", "gone": True})
        self.assertReports(s, "location L: stage mark 窗: gone only belongs in a shot's stage update",
                           "location L: stage mark 窗 needs x and z")
        self.assertFalse(self.print_check(s))

    def test_gone_names_a_mark_on_the_stage_then(self):
        for mark in ({"item": "大门", "gone": True}, {"who": "b", "gone": True}):
            with self.subTest(mark=mark):
                s = base()
                s["shots"][0].update(changes="有东西没了", stage={"marks": [mark]})
                self.assertReports(s, f"S01: stage mark {stage._name(mark)} is gone but not on the stage here")
        s = base()
        s["shots"][0].update(changes="门拆了", stage={"marks": [{"item": "门", "gone": True}]})
        self.assertEqual(self.check(s), "")
        s["shots"][1].update(changes="门又拆了", stage={"marks": [{"item": "门", "gone": True}]})
        self.assertReports(s, "S02: stage mark 门 is gone but not on the stage here")

    def test_facing_names_a_mark_on_the_stage_in_that_state(self):
        s = base()
        s["locations"][0]["stage"]["marks"][0]["facing"] = "门"
        self.assertEqual(self.check(s), "")
        s["shots"][1].update(changes="门拆了", stage={"marks": [{"item": "门", "gone": True}]})
        errors = self.check(s)
        self.assertIn("S02: stage mark a facing '门' must be 镜头/后/左/右 or the name of another mark on the stage here",
                      errors)
        self.assertEqual(errors.count("facing '门'"), 1)            # once, not again in every later state
        s["shots"][1]["stage"]["marks"].append({"who": "a", "facing": "镜头"})
        self.assertEqual(self.check(s), "")
        s = base()                                                    # a mark that only arrives later
        s["locations"][0]["stage"]["marks"][0]["facing"] = "b"
        s["shots"][1].update(changes="b 进门", stage={"marks": [{"who": "b", "x": 0.6, "z": 0.5}]})
        self.assertReports(s, "location L: stage mark a facing 'b'")
        s["locations"][0]["stage"]["marks"][0].pop("facing")
        s["shots"][1]["stage"]["marks"].append({"who": "a", "facing": "b"})   # added in the same update
        self.assertEqual(self.check(s), "")
        s["shots"][1]["stage"]["marks"][1]["facing"] = "a"
        self.assertReports(s, "S02: stage mark a facing 'a'")

    def test_a_state_in_words_says_where_everyone_stands_and_faces(self):
        s = {"cast": [{"id": "a", "name": "小胖"}, {"id": "b"}],
             "locations": [{"id": "L", "stage": {"width": 10, "depth": 5, "marks": [
                 {"who": "b", "x": 0.7, "z": 0.2, "pose": "坐", "facing": "a"}, {"who": "a", "x": 0.25, "z": 0.6},
                 {"item": "窗", "x": 0.5, "z": 1, "w": 0.2, "d": 0.02, "h": 1.2, "y": 0.9}]}}],
             "shots": [{"id": "A", "location": "L", "changes": "b 走了",
                        "stage": {"marks": [{"who": "b", "gone": True}, {"who": "a", "facing": "后"}]}}]}
        text = "\n".join(stage.describe(s, "L", None))
        self.assertIn("宽 10 米（左右），深 5 米", text)
        self.assertIn("从左到右依次是：「小胖」、「窗」、「b」。", text)
        self.assertIn("到远（靠后墙）依次是：「b」、「小胖」、「窗」。", text)
        self.assertIn("人「b」，蓝色：中心离左边 7 米（宽度的 70%），离前边 1 米（深度的 20%）；姿势：坐；面朝「小胖」。", text)
        self.assertIn("人「小胖」，红色：中心离左边 2.5 米", text)
        self.assertIn("没写朝向，画没有五官的脸", text)
        self.assertIn("宽 2 米、深 0.1 米、高 1.2 米、底边离地 0.9 米", text)
        after = "\n".join(stage.describe(s, "L", "A"))
        self.assertNotIn("「b」", after)
        self.assertIn("背对镜头", after)
        self.assertEqual(stage.updated(s, "A"), "「小胖」按下面写的重新画；去掉「b」")

    def test_must_know_may_be_plain_sentences(self):
        for must_know, row in [(["S01 交代门锁着"], "- S01 交代门锁着"), ("门锁着", "- 门锁着"),
                               ([{"shot": "S01", "fact": "门锁着"}], "- S01 交代 门锁着")]:
            with self.subTest(must_know=must_know):
                s = dict(base(), must_know=must_know)
                self.assertTrue(self.print_check(s))
                self.assertIn(row, self.p.path("script.md").read_text(encoding="utf8"))


if __name__ == "__main__":
    unittest.main()
