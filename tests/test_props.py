"""Props of the script: one drawn picture each, given to every image that names it and every shot that lists it, kept
by a variant; the notes on the story, and a take's line on how the shot before it ended."""
import copy
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from boomer.drama import creative, listen, look, media, render, stills
from boomer.drama.project import Project, read, version, write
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


class SizeTest(unittest.TestCase):
    """A prop's size: given to every picture and take, noted when missing, and judged alike in every shot."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Project(Path(folder.name) / "测试")
        write(self.p.path("brief.json"), {"aspect": "9:16", "max_seconds": 60})
        self.s = base()
        self.s["props"][0]["size"] = "两米长，坐垫到大人的膝盖。"
        write(self.p.path("script.json"), self.s)

    def test_the_size_is_told_wherever_the_prop_is_given(self):
        self.assertEqual(creative.check(self.p), [])
        accept_all_images(self.p)
        said = render.take_prompt(self.p, self.s, self.s["shots"][2:])
        self.assertIn("真实大小：两米长，坐垫到大人的膝盖，每个镜头里都是这么大", said)
        key = next(e for e in stills.entries(self.s) if e["id"] == "key-S01")
        texts = [r["text"] for r in stills._sources(self.p, self.s, key) if r["kind"] == "prop"]
        self.assertIn("真实大小：两米长", texts[0])
        self.assertIn("是同一件；大小、位置和角度按下面写的来", texts[1])           # no size: worded as before
        self.assertTrue(any("雪橇 sled（两米长" in r for r in look.checklist(self.s, self.s["shots"][0])))
        self.s["props"][0]["size"] = 2
        write(self.p.path("script.json"), self.s)
        self.assertIn("prop sled: size must be text", creative.check(self.p))

    def test_props_without_a_size_and_big_things_that_are_no_props_are_noted(self):
        del self.s["props"][0]["size"]
        self.assertIn("雪橇 没写 size", "\n".join(creative._size_notes(self.s)))
        self.s["props"][0]["size"] = "两米长"
        self.assertEqual(creative._size_notes(self.s), [])                       # the cup is in one shot only
        self.s["locations"][0]["stage"] = {"width": 8, "marks": [
            {"item": "大白熊", "x": 0.5, "z": 0.5, "w": 0.3}, {"item": "木门", "x": 0.9, "z": 0.9, "h": 2.2},
            {"item": "水桶", "x": 0.1, "z": 0.5, "h": 0.4}]}
        for x in self.s["shots"][:2]:
            x["video_prompt"] += "，白熊、水桶在木门旁边"
        self.assertEqual([n.split("是几镜")[0] for n in creative._size_notes(self.s)], ["白熊（S01、S02）"])

    def shown(self, *ids):
        for sid in ids:
            clip = self.p.path("clips", f"{sid}.mp4")
            clip.parent.mkdir(exist_ok=True)
            clip.write_bytes(sid.encode())
            write(look.record_path(self.p, sid), {"source": version(clip), "shown": version(clip), "hints": []})

    def test_a_shot_passes_only_with_a_size_that_agrees_with_the_others(self):
        self.shown("S01", "S03")
        good = {"picture_ok": True, "touch": ["手扶在雪橇外沿"]}
        for update, why in ((good, "scale 写量出的米数"), ({**good, "scale": {"sled": "大"}}, "metres"),
                            ({**good, "scale": {"cup": 1}}, "metres"), ({**good, "scale": {"sled": 0}}, "metres")):
            with self.subTest(update=update), self.assertRaisesRegex(ValueError, why):
                look.note(self.p, "S01", update)
        with redirect_stdout(io.StringIO()):
            listen.note(self.p, {"S01": {**good, "scale": {"sled": 2.0}}})
            with self.assertRaisesRegex(ValueError, "S03: 雪橇在这镜量出 1.2 米，S01 2 米：同一件东西大小变了"):
                listen.note(self.p, {"S03": {**good, "scale": {"sled": 1.2}}})
            listen.note(self.p, {"S03": {**good, "scale": {"sled": None}}})         # nothing there to judge it by
            with self.assertRaisesRegex(ValueError, "大小变了"):                     # two of one batch
                listen.note(self.p, {k: {**good, "scale": {"sled": v}} for k, v in (("S01", 1.2), ("S03", 2.0))})
            # the wrong one is recorded as a fault: the other passes with it, in one batch
            listen.note(self.p, {"S01": {"picture_issues": ["雪橇小了一半"]}, "S03": {**good, "scale": {"sled": 1.2}}})
        self.assertEqual(read(look.record_path(self.p, "S03"))["scale"], {"sled": 1.2})

    def test_the_scale_board_shows_each_sized_prop_from_start_to_end(self):
        import shutil
        if not shutil.which("ffmpeg"):
            self.skipTest("requires ffmpeg")
        self.assertIsNone(look.scale_board(self.p, self.s))
        accept_all_images(self.p)
        self.p.path("clips").mkdir(exist_ok=True)
        for sid in ("S01", "S03"):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24:d=1",
                            "-pix_fmt", "yuv420p", str(self.p.path("clips", f"{sid}.mp4"))], check=True)
        with patch.object(look, "draw_rows", wraps=look.draw_rows) as drawn:
            self.assertTrue(look.scale_board(self.p, self.s).is_file())
        rows = drawn.call_args.args[0]
        self.assertEqual(len(rows), 1)
        self.assertEqual([label for _, label in rows[0][1]],
                         ["道具图", "master-L", "key-S01", "key-S03"]
                         + [f"{sid} {t}" for sid in ("S01", "S03") for t in ("开头", "中间", "结尾")])


class SpeedTest(unittest.TestCase):
    """Fast shots that would come out as slow motion."""

    def test_a_fast_shot_needs_something_passing_and_no_spare_time(self):
        shot = {"id": "S01", "seconds": 4, "camera": "在车前方后退跟拍，慢慢推近", "video_prompt": "车高速冲下坡",
                "dialogue": [{"who": "a", "line": "快跑快跑快跑快跑"}]}
        notes = lambda **new: [n for n in creative._speed_notes({"shots": [{**shot, **new}]})]
        self.assertEqual(len(notes()), 1)
        self.assertIn("拍出来像慢放", notes()[0])
        self.assertEqual(notes(camera="后退跟拍，两旁的木桩唰唰掠过"), [])
        self.assertEqual(notes(camera="固定"), [])
        self.assertEqual(notes(video_prompt="两人慢慢走"), [])
        self.assertIn("高速动作留了 6 秒，台词和动作约 4 秒就够", notes(camera="固定", gen_seconds=6)[0])

    def test_the_take_is_measured_only_when_the_script_wants_it_fast(self):
        import shutil
        if not shutil.which("ffmpeg"):
            self.skipTest("requires ffmpeg")
        with tempfile.TemporaryDirectory() as folder:
            clips = {}
            for name, step in (("slow", 2), ("fast", 16)):                        # px a frame at 640 px high
                clips[name] = Path(folder) / f"{name}.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                                "testsrc2=size=1440x640:rate=1:d=1,noise=alls=60:allf=0,gblur=3,loop=loop=30:size=1,fps=24,"
                                f"crop=360:640:x='n*{step}':y=0", "-frames:v", "24", "-pix_fmt", "yuv420p",
                                str(clips[name])], check=True)
            fast = {"video_prompt": "车高速冲下坡"}
            self.assertLess(max(media.pace(clips["slow"])), look.SLOW_PACE)
            self.assertEqual([h["kind"] for h in look._pace_hint(fast, clips["slow"])], ["slow"])
            self.assertEqual(look._pace_hint(fast, clips["fast"]), [])
            self.assertEqual(look._pace_hint({"video_prompt": "车停着"}, clips["slow"]), [])
            with patch.object(media, "pace", return_value=[0.05] * 18 + [0.4] * 30):     # only its start is slow
                [hint] = look._pace_hint(fast, clips["fast"])
            self.assertEqual((hint["t"], hint["until"]), (0.0, 2.0 - 1 / 12))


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
