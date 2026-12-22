import tempfile
import unittest
from pathlib import Path

from boomer.drama import creative, look, render
from boomer.drama.project import Project, write


class OffScreenLineTest(unittest.TestCase):
    """A line said by a character the shot does not show is an off-screen voice: heard, not lip-synced."""
    S = {"cast": [{"id": "a", "name": "甲", "look_zh": "穿棕大衣的男人"}, {"id": "b", "name": "乙"}]}
    SHOT = {"id": "S01", "seconds": 4, "cast": ["a"], "video_prompt": "甲抱着胳膊听着。",
            "dialogue": [{"who": "b", "line": "这也太小了吧！", "emotion": "闷声大喊"},
                         {"who": "a", "line": "就这么大。"},
                         {"who": "extra", "speaker": "路人", "line": "让一让。"}]}

    def test_who_is_off_screen(self):
        self.assertEqual([creative.off_screen(self.SHOT, d) for d in self.SHOT["dialogue"]], [True, False, False])
        self.assertTrue(creative.off_screen({"id": "S02", "cast": []}, {"who": "a", "line": "喂"}))
        self.assertTrue(creative.off_screen({"id": "S02"}, {"who": "a", "line": "喂"}))    # no cast: nobody in frame

    def test_the_prompt_says_the_voice_is_heard_and_the_speaker_stays_out(self):
        action = render.shot_action(self.S, self.SHOT)
        self.assertIn("乙在画外闷声大喊说（画外音：只出声音，人不入画，画面里的人不对这句口型）：“这也太小了吧！”", action)
        plain = dict(self.SHOT, dialogue=[{"who": "b", "line": "开门！"}])
        self.assertIn("乙在画外说（画外音：", render.shot_action(self.S, plain))
        self.assertIn("穿棕大衣的男人说：“就这么大。”", action)
        self.assertIn("路人说：“让一让。”", action)

    def test_a_one_take_never_turns_to_the_off_screen_speaker(self):
        timed = dict(self.SHOT, dialogue=[dict(d, at=[0.5, 1.5]) for d in self.SHOT["dialogue"]])
        tail = render._style_tail(self.S, [timed], "16:9")
        self.assertIn("跟着画面里说话的人，说画外音的人始终不入画，镜头不去找他。", tail)
        self.assertNotIn("说画外音", render._style_tail(self.S, [dict(timed, dialogue=timed["dialogue"][1:])], "16:9"))

    def test_the_review_does_not_ask_for_lips_on_an_off_screen_line(self):
        rows = look.checklist(self.S, self.SHOT)
        self.assertIn("台词：乙「这也太小了吧！」，画外音：乙不入画，画面里的人不对这句口型", rows)
        self.assertIn("台词：甲「就这么大。」，口型对上说话人", rows)

    def test_check_notes_an_off_screen_line(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Project(Path(folder) / "off")
            write(p.path("brief.json"), {"aspect": "16:9", "max_seconds": 60})
            write(p.path("script.json"), dict(self.S, shots=[self.SHOT]))
            self.assertIn("S01: 乙不在本镜 cast 里，「这也太小了吧！」按画外音拍（只出声音、人不入画）-- 要他出镜就把他加进 cast",
                          creative.notes(p))


if __name__ == "__main__":
    unittest.main()
