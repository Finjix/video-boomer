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

    def test_wait_resubmits_only_after_server_timeout(self):
        self.post.side_effect = [{"generation_id": "first"}, {"generation_id": "second"}]
        with patch.object(sys, "argv", ["boomer", "i2v", "prompt", "--image", "a.png", "--out", "."]), \
                patch.object(sys, "stdout"), patch.object(sys, "stderr"), patch.object(cli.time, "sleep") as sleep, \
                patch.object(cli.lumos, "generation", side_effect=[
                    {"generation_id": "first", "status": "Failed", "error_message": "生成超时"},
                    {"generation_id": "second", "status": "Succeeded"}]), \
                patch.object(cli.lumos, "result_urls", return_value=["url"]), \
                patch.object(cli.net, "download") as download, self.assertRaises(SystemExit) as exit:
            cli.main()
        self.assertEqual(exit.exception.code, 0)
        sleep.assert_called_once_with(180)
        self.assertEqual(self.post.call_count, 2)
        self.upload.assert_called_once()
        self.assertEqual(download.call_args.args[1].name, "second-1.mp4")

    def test_v2v_generates_with_seedance(self):
        self.invoke("v2v", "restyle clip", "--video", "src.mp4", "--image", "a.png", "--duration", "6",
                    "--aspect", "9:16")
        self.post.assert_called_once()
        method, path, body = self.post.call_args.args
        self.assertEqual((method, path), ("POST", "/generations/video-to-video"))
        self.assertEqual((body["model"], body["generation_mode"]), ("doubao-seedance-2-6-261215", "reference_video"))
        self.assertEqual((body["duration"], body["aspect_ratio"], body["resolution"]), (6, "9:16", "720p"))
        self.assertEqual(len(body["reference_videos"]), 1)
        self.assertEqual(len(body["reference_images"]), 1)

    def test_v2v_rejects_what_seedance_cannot_take_before_upload(self):
        for options in (["--mode", "edit"], ["--resolution", "720P"], ["--duration", "auto"]):
            with self.subTest(options=options), patch.object(sys, "argv", ["boomer", "v2v", "p", "--video", "v.mp4",
                                                                          *options]), \
                    patch.object(sys, "stderr"), self.assertRaises(SystemExit) as exit:
                cli.main()
            self.assertEqual(exit.exception.code, 2)
        self.invoke("v2v", "p", "--video", *[f"{n}.mp4" for n in range(11)], expected=2)
        self.invoke("v2v", "p", "--video", "v.mp4", "--audio", *[f"{n}.mp3" for n in range(11)], expected=2)
        self.upload.assert_not_called()
        self.post.assert_not_called()

    def test_i2v_keeps_duration_and_aspect(self):
        self.invoke("i2v", "prompt", "--image", "a.png", "--duration", "8", "--aspect", "9:16")
        method, path, body = self.post.call_args.args
        self.assertEqual((method, path), ("POST", "/generations/image-to-video"))
        self.assertEqual((body["model"], body["generation_mode"]), ("doubao-seedance-2-6-261215", "image"))
        self.assertEqual((body["duration"], body["aspect_ratio"], body["resolution"]), (8, "9:16", "720p"))
        self.invoke("i2v", "prompt", "--image", "a.png", "--resolution", "1080p", "--aspect", "adaptive")
        self.assertEqual(self.post.call_args.args[2]["resolution"], "1080p")

    def test_i2v_rejects_what_seedance_cannot_take_before_upload(self):
        for options in (["--duration", "3"], ["--duration", "31"], ["--duration", "auto"], ["--aspect", "2:1"],
                        ["--resolution", "720P"]):
            with self.subTest(options=options), patch.object(sys, "argv", ["boomer", "i2v", "p", "--image", "a.png",
                                                                          *options]), \
                    patch.object(sys, "stderr"), self.assertRaises(SystemExit) as exit:
                cli.main()
            self.assertEqual(exit.exception.code, 2)
        self.invoke("i2v", "p", "--image", *[f"{n}.png" for n in range(31)], expected=2)
        self.upload.assert_not_called()
        self.post.assert_not_called()
