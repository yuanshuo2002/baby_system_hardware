from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from services.vision.periodic_video_uploader import (
    PeriodicVideoUploadConfig,
    PeriodicVideoUploader,
)


class FakeVideoClient:
    def __init__(self):
        self.uploads: list[str] = []
        self.content_texts: list[str] = []
        self.file_existed_during_upload = False

    def upload_file_path_sync(self, file_path, *, video_content_text=""):
        self.uploads.append(str(file_path))
        self.content_texts.append(video_content_text)
        self.file_existed_during_upload = Path(file_path).exists()
        return SimpleNamespace(ok=True, status_code=200, video_url="http://example.test/video.mp4")


class PeriodicVideoUploaderTests(unittest.TestCase):
    def test_uploads_one_event_segment_without_keeping_temp_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeVideoClient()
            uploader = PeriodicVideoUploader(
                client,
                PeriodicVideoUploadConfig(
                    enabled=True,
                    interval_sec=0.05,
                    fps=10,
                    max_width=120,
                    output_dir=tmpdir,
                ),
            )
            frame = np.full((80, 160, 3), 255, dtype=np.uint8)

            self.assertTrue(
                uploader.trigger(
                    "哭闹",
                    {"description": "宝宝持续哭闹，可能需要安抚"},
                )
            )
            uploader.add_frame(frame)
            time.sleep(0.06)
            uploader.add_frame(frame)
            uploader.wait_until_idle(timeout=2.0)

            self.assertEqual(len(client.uploads), 1)
            self.assertEqual(client.content_texts, ["宝宝持续哭闹，可能需要安抚"])
            self.assertTrue(client.file_existed_during_upload)
            self.assertFalse(Path(client.uploads[0]).exists())

    def test_frames_do_not_upload_without_critical_trigger(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeVideoClient()
            uploader = PeriodicVideoUploader(
                client,
                PeriodicVideoUploadConfig(
                    enabled=True,
                    interval_sec=0.05,
                    fps=10,
                    output_dir=tmpdir,
                ),
            )
            frame = np.zeros((20, 20, 3), dtype=np.uint8)

            uploader.add_frame(frame)
            time.sleep(0.06)
            uploader.add_frame(frame)
            uploader.wait_until_idle(timeout=0.2)

            self.assertEqual(client.uploads, [])

    def test_ignores_non_critical_trigger(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeVideoClient()
            uploader = PeriodicVideoUploader(
                client,
                PeriodicVideoUploadConfig(enabled=True, output_dir=tmpdir),
            )

            self.assertFalse(uploader.trigger("高兴玩耍"))

    def test_disabled_config_does_not_upload(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            client = FakeVideoClient()
            uploader = PeriodicVideoUploader(
                client,
                PeriodicVideoUploadConfig(enabled=False, output_dir=tmpdir),
            )

            uploader.add_frame(np.zeros((20, 20, 3), dtype=np.uint8))
            uploader.wait_until_idle(timeout=0.1)

            self.assertEqual(client.uploads, [])


if __name__ == "__main__":
    unittest.main()
