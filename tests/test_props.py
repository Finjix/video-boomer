"""Props of the script: one drawn picture each, given to every image that names it and every shot that lists it, kept
by a variant; the notes on the story, and a take's line on how the shot before it ended."""
import copy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from boomer.drama import creative, look, render, stills
from boomer.drama.project import Project, read, write
from tests import accept_all_images


def base() -> dict:
    """Two locations, one take each: a sled that is in both, a cup only named in the first shot, a flag nobody uses."""
    return {
        "style": "真人电影", "cast": [{"id": "a", "name": "阿明", "look_zh": "穿灰棉袄的男人"}],
        "props": [{"id": "sled", "name": "雪橇", "look_zh": "旧木雪橇，红漆掉了一半。"},
                  {"id": "cup", "name": "搪瓷杯", "look_zh": "白底蓝边，杯口磕掉一块"},
                  {"id": "flag", "name": "旗子", "look_zh": "黄旗"}],
        "locations": [{"id": "L", "place": "雪坡，坡顶停着雪橇", "blocking": "阿明站在左边"},
                      {"id": "M", "place": "木屋门口"}],
        "shots": [
            {"id": "S01", "seconds": 4, "location": "L", "cast": ["a"], "props": ["sled", "cup"],
             "keyframe_prompt": "中景，阿明端着搪瓷杯站在雪橇旁", "video_prompt": "阿明喝一口", "end_state": "阿明右手端着搪瓷杯。"},
            {"id": "S02", "seconds": 4, "location": "L", "cast": ["a"], "video_prompt": "阿明坐下"},
            {"id": "S03", "seconds": 4, "location": "M", "cast": ["a"], "props": ["sled"],
             "keyframe_prompt": "全景，雪橇停在门口", "video_prompt": "阿明拖着雪橇进来"}]}


class PropsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.p = Project(self.root / "测试")
        write(self.p.path("brief.json"), {"aspect": "9:16", "max_seconds": 60})
        self.s = base()
        write(self.p.path("script.json"), self.s)

    def entry(self, sid: str, s: dict | None = None) -> dict:
        return next(e for e in stills.entries(s or self.s) if e["id"] == sid)

    def test_a_prop_is_drawn_once_and_given_to_what_shows_it(self):
        self.assertEqual(creative.check(self.p), [])
        ids = [e["id"] for e in stills.entries(self.s)]
        self.assertEqual(ids[:2], ["prop-sled", "prop-cup"])
        self.assertNotIn("prop-flag", ids)                                              # no shot uses it
        self.assertEqual(self.entry("prop-sled")["shots"], ["S01", "S03"])
        self.assertEqual(self.entry("plate-L")["deps"], ["prop-sled"])                  # its place names the sled
        self.assertEqual(self.entry("plate-M")["deps"], [])
        self.assertEqual(self.entry("master-L")["deps"], ["plate-L", "prop-sled"])      # the plate stays [图片1]
        self.assertEqual(self.entry("key-S01")["deps"], ["plate-L", "master-L", "prop-sled", "prop-cup"])
        self.assertEqual(self.entry("key-S03")["deps"], ["plate-M", "prop-sled"])
        self.s["shots"][2]["keyframe_prompt"] = "全景，空荡荡的门口"                       # it comes in during the shot
        self.assertEqual(self.entry("key-S03")["deps"], ["plate-M"])
        self.assertEqual([i["still"] for i in render.reference_images(self.p, self.s, self.s["shots"][2:])
                          if i.get("still")], ["plate-M", "key-S03", "prop-sled"])

    def test_prompts_name_the_prop_and_its_picture_has_no_people_style_or_aspect(self):
        accept_all_images(self.p)
        e = self.entry("prop-sled")
        prompt = stills.image_prompt(self.p, self.s, e, [])
        self.assertIn("旧木雪橇，红漆掉了一半", prompt)
        self.assertIn("16:9", prompt)
        self.assertNotIn("真人电影", prompt)
        key = self.entry("key-S03")
        refs = stills._sources(self.p, self.s, key)
        self.assertEqual([r["kind"] for r in refs], ["plate", "prop"])
        self.assertIn("[图片2]是道具「雪橇」", stills.image_prompt(self.p, self.s, key, refs))
        for take, props in ((self.s["shots"][:2], ["雪橇", "搪瓷杯"]), (self.s["shots"][2:], ["雪橇"])):
            images = render.reference_images(self.p, self.s, take)
            self.assertEqual([i["text"].split("」")[0][3:] for i in images if i.get("drawn") == "prop"], props)
            self.assertTrue(all(i["path"].exists() for i in images))
            self.assertIn("每次出现都是同一件", render.take_prompt(self.p, self.s, take, images))

    def test_a_new_look_undoes_everything_drawn_with_the_prop(self):
        accept_all_images(self.p)
        self.s["props"][1]["look_zh"] = "铁杯子"
        state = {e["id"]: stills.status(self.p, self.s, e)[0] for e in stills.entries(self.s)}
        self.assertEqual({k for k, ready in state.items() if not ready}, {"prop-cup", "key-S01"})

    def test_a_prop_with_an_asset_is_not_drawn(self):
        from PIL import Image
        photo = self.p.path("sled.png")
        Image.new("RGB", (800, 600), "red").save(photo)
        write(self.p.path("brief.json"), {"aspect": "9:16", "max_seconds": 60, "assets": [{"id": "photo", "path": str(photo)}]})
        self.s["props"][0] = {"id": "sled", "name": "雪橇", "asset": "photo"}
        write(self.p.path("script.json"), self.s)
        self.p = Project(self.p.dir)
        self.assertEqual(creative.check(self.p), [])
        self.assertNotIn("prop-sled", [e["id"] for e in stills.entries(self.s)])
        accept_all_images(self.p)
        self.assertEqual([r["path"] for r in stills._sources(self.p, self.s, self.entry("key-S03"))][-1], photo)
        images = render.reference_images(self.p, self.s, self.s["shots"][2:])
        self.assertEqual([i["path"] for i in images if i["kind"] == "prop"], [photo])
        photo.unlink()
        self.assertIn("is not there", " ".join(creative.check(self.p)))

    def test_mistakes_are_reported(self):
        for change, message in (
                (lambda s: s["props"][0].pop("look_zh"), "prop sled: look_zh"),
                (lambda s: s["props"][0].pop("name"), "prop sled: name"),
                (lambda s: s["props"][0].update(asset="x"), "asset 'x' not in brief"),
                (lambda s: s["props"][0].update(colour="红"), "unknown field 'colour'"),
                (lambda s: s["props"][1].update(id="sled"), "props: duplicate id"),
                (lambda s: s["shots"][0].update(props=["sleds"]), "S01: unknown prop sleds"),
                (lambda s: s["shots"][0].update(props="sled"), "S01: props must be a list")):
            s = copy.deepcopy(self.s)
            change(s)
            write(self.p.path("script.json"), s)
            with self.subTest(message=message):
                self.assertIn(message, " ".join(creative.check(self.p)))

    def test_a_variant_keeps_the_pictures(self):
        accept_all_images(self.p)
        subprocess.run([sys.executable, "-m", "boomer.drama", "variant", str(self.p.dir), str(self.root / "横版"),
                        "--aspect", "16:9"], check=True, capture_output=True, cwd=Path(__file__).resolve().parents[1])
        other = Project(self.root / "横版")
        ready = {e["id"]: stills.status(other, other.script(), e)[0] for e in stills.entries(other.script())}
        self.assertEqual({k for k, ok in ready.items() if ok}, {"prop-sled", "prop-cup"})
        self.assertIn("横版", read(other.path("stills", "prop-sled.json"))["board"])

    def test_the_checklist_names_the_props(self):
        rows = look.checklist(self.s, self.s["shots"][2])
        self.assertTrue(any(r.startswith("道具") and "雪橇（旧木雪橇" in r and "搪瓷杯" not in r for r in rows), rows)


class StoryNotesTest(unittest.TestCase):
    def test_people_at_the_place_whom_a_shot_leaves_out(self):
        def film(*casts, **fields):
            return {"cast": [{"id": w, "name": n} for w, n in (("a", "阿明"), ("b", "老周"), ("c", "小雨"))],
                    "shots": [dict({"id": f"S{k}", "seconds": 2, "location": "L", "shot": "中景", "cast": list(c)},
                                   **(fields if k == 2 else {})) for k, c in enumerate(casts, 1)]}
        s = film("abc", "ab", "abc")
        self.assertEqual(creative.left_out(s, s["shots"][1]), ["c"])
        self.assertIn("会拍成没有这个人：S2 小雨。", "\n".join(creative._story_notes(s)))
        self.assertIn("阿明、老周（小雨）", creative.script_markdown(s))
        self.assertIn("在场但没写进 cast：小雨", "\n".join(look.checklist(s, s["shots"][1])))
        for fields in ({"shot": "特写"}, {"background": "小雨在画外"}):         # not expected in the picture
            self.assertNotIn("这时也在场", "\n".join(creative._story_notes(film("abc", "ab", "abc", **fields))))
        for casts in (("ab", "ab", "abc"), ("abc", "ab", "ab")):            # not come yet, or gone
            s = film(*casts)
            self.assertEqual(creative.left_out(s, s["shots"][1]), [])
        s = film("ab", "ab")                        # the stage says who stands there, and who left
        s["locations"] = [{"id": "L", "stage": {"marks": [{"who": w, "x": 0.5, "z": 0.5} for w in "abc"]}}]
        self.assertEqual(creative.left_out(s, s["shots"][1]), ["c"])
        s["shots"][0]["stage"] = {"marks": [{"who": "c", "gone": True}]}
        self.assertEqual(creative.left_out(s, s["shots"][1]), [])

    def notes(self, change=None) -> str:
        s = base()
        if change:
            change(s)
        return "\n".join(creative._story_notes(s))

    def test_missing_causes_props_people_and_hand_overs_are_noted(self):
        text = self.notes()
        self.assertIn("没写 story", text)
        self.assertIn("S01, S02, S03 没写 logic", text)

        def told(s):
            s["story"] = ["阿明想喝水"]
            for x in s["shots"]:
                x["logic"] = "因为渴"
        self.assertEqual(self.notes(told), "")

        def gaps(s):
            told(s)
            s["shots"][1]["video_prompt"] = "阿明把搪瓷杯递出去"
            s["shots"][1]["solo"] = True
            s["shots"][2]["cast"] = []
            s["shots"][0].pop("end_state")
            for loc in s["locations"]:
                loc["stage"] = {"marks": [{"item": "油桶", "x": 0.2, "z": 0.2}, {"item": "雪橇", "x": 0.5, "z": 0.2}]}
        text = self.notes(gaps)
        self.assertIn("S02: 写到了搪瓷杯，没列进 props", text)
        self.assertIn("S03: 动作里写到阿明，cast 里没有", text)
        self.assertIn("S01: 下一条 S02 接着在这里拍，写 end_state", text)
        self.assertIn("油桶在 L、M 都出现", text)
        self.assertNotIn("雪橇在 L、M 都出现", text)

    def test_a_take_is_told_how_the_shot_before_it_there_ended(self):
        s = base()
        s["shots"][1]["solo"] = True
        with tempfile.TemporaryDirectory() as folder:
            p = Project(Path(folder))
            write(p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60})
            write(p.path("script.json"), s)
            said = [render.take_prompt(p, s, [x], images=[]) for x in s["shots"]]
        self.assertIn("这段开始前：阿明右手端着搪瓷杯。手里的东西", said[1])
        self.assertNotIn("这段开始前", said[0])
        self.assertNotIn("这段开始前", said[2])                  # another place, and not continued from
        s["shots"][2]["continue_from"] = "S01"
        self.assertEqual(render._before(s, s["shots"][2:]), [
            "这段开始前：阿明右手端着搪瓷杯。手里的东西、衣着和人物状态从这里接着来，除非镜头里写了变化。"])

    def test_a_batch_is_read_side_by_side(self):
        films = []
        for name, line in (("甲", "行，我懂规矩了。"), ("乙", "行，我懂规矩了！"), ("丙", "今天的柴火归我了。")):
            s = base()
            s["shots"][0]["dialogue"] = [{"who": "a", "line": line}]
            films.append((name, s))
        rows = creative.batch_notes(films)
        self.assertEqual(len(rows), 4)
        self.assertIn("在 甲、乙 里几乎一样", rows[3])


class PlacesBoardTest(unittest.TestCase):
    def test_each_place_and_prop_gets_a_row(self):
        import shutil
        if not shutil.which("ffmpeg"):
            self.skipTest("requires ffmpeg")
        with tempfile.TemporaryDirectory() as folder:
            p = Project(Path(folder) / "测试")
            write(p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60})
            s = base()
            write(p.path("script.json"), s)
            self.assertIsNone(look.places_board(p, s))
            accept_all_images(p)
            p.path("clips").mkdir()
            for x in s["shots"]:
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24:d=1",
                                "-pix_fmt", "yuv420p", str(p.path("clips", f"{x['id']}.mp4"))], check=True)
            with patch.object(look, "draw_rows", side_effect=lambda rows, dst, width: rows) as drawn:
                rows = look.places_board(p, s)
            self.assertEqual([[label for _, label in cells] for _, cells in rows],
                             [["空镜", "站位母版", "S01", "S02"], ["空镜", "S03"], ["道具图", "S01", "S03"], ["道具图", "S01"]])
            drawn.assert_called_once()
            self.assertTrue(look.places_board(p, s).exists())


if __name__ == "__main__":
    unittest.main()
