import sys
import unittest
from unittest.mock import patch

from boomer import cli


class VideoCommandTest(unittest.TestCase):
    def setUp(self):
        self.upload = self.enterContext(patch.object(cli.lumos, "upload", return_value={"media_id": "a"}))
        self.post = self.enterContext(patch.object(cli.lumos, "call", return_value={"generation_id": "job"}))

    def invoke(self, *args, expected=0):
        with patch.object(sys, "argv", ["boomer", *args, "--no-wait"]), \
                patch.object(sys, "stdout"), patch.object(sys, "stderr"), self.assertRaises(SystemExit) as exit:
            cli.main()
        self.assertEqual(exit.exception.code, expected)

    def test_v2v_defaults_to_edit_and_accepts_explicit_edit(self):
        for options in ([], ["--mode", "edit"]):
            with self.subTest(options=options):
                self.post.reset_mock()
                self.invoke("v2v", "edit clip", "--video", "src.mp4", *options)
                self.post.assert_called_once()
                method, path, body = self.post.call_args.args
                self.assertEqual((method, path), ("POST", "/generations/video-to-video"))
                self.assertEqual(body["generation_mode"], "edit")
                self.assertEqual((body["duration"], body["aspect_ratio"]), (-1, "adaptive"))

    def test_v2v_rejects_other_modes_before_upload(self):
        for mode in ("reference", "extend"):
            with self.subTest(mode=mode):
                self.invoke("v2v", "prompt", "--video", "src.mp4", "--mode", mode, expected=2)
        self.upload.assert_not_called()
        self.post.assert_not_called()

    def test_i2v_keeps_duration_and_aspect(self):
        self.invoke("i2v", "prompt", "--image", "a.png", "--duration", "8", "--aspect", "9:16")
        method, path, body = self.post.call_args.args
        self.assertEqual((method, path), ("POST", "/generations/image-to-video"))
        self.assertEqual((body["model"], body["generation_mode"]), ("magi-2", "image"))
        self.assertEqual((body["duration"], body["aspect_ratio"], body["resolution"]), (8, "9:16", "1080p"))

    def test_i2v_rejects_what_magi_cannot_take_before_upload(self):
        for options in (["--duration", "3"], ["--duration", "31"], ["--duration", "auto"], ["--aspect", "adaptive"],
                        ["--resolution", "720P"]):
            with self.subTest(options=options), patch.object(sys, "argv", ["boomer", "i2v", "p", "--image", "a.png",
                                                                          *options]), \
                    patch.object(sys, "stderr"), self.assertRaises(SystemExit) as exit:
                cli.main()
            self.assertEqual(exit.exception.code, 2)
        self.invoke("i2v", "p", "--image", *[f"{n}.png" for n in range(11)], expected=2)
        self.upload.assert_not_called()
        self.post.assert_not_called()
