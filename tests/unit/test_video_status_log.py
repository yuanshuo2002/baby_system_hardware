from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from services.vision.status_log import (
    VideoRecognitionStatusLogConfig,
    VideoRecognitionStatusLogger,
    VideoRecognitionStatusUploadConfig,
    VideoRecognitionStatusUploadWorker,
)


class FakeJsonEndpoint:
    def __init__(self):
        self.payloads = []

    def request(self, payload):
        self.payloads.append(payload)
        return SimpleNamespace(ok=True, status_code=200, error="", text="", payload={})


class VideoRecognitionStatusLogTest(unittest.TestCase):
    def test_status_log_merges_latest_radar_context(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            log_path = Path(tmp_dir) / "video_status.jsonl"
            logger = VideoRecognitionStatusLogger(
                VideoRecognitionStatusLogConfig(enabled=True, path=str(log_path)),
                baby_id_provider=lambda: 111,
                sensor_data_provider=lambda: {
                    "heart_rate": 78,
                    "breath_rate": 13,
                    "sound_db": 9.5,
                    "distance": 71,
                    "movement": 13,
                },
            )

            written = logger.append(
                {
                    "category": "\u5371\u9669\u52a8\u4f5c",
                    "description": "\u68c0\u6d4b\u5230\u5b9d\u5b9d\u7ffb\u8eab\u5e45\u5ea6\u8fc7\u5927",
                    "detected_at": 1779676879.75,
                    "scene_signature": "abc",
                },
                published_to_langgraph=True,
                same_state_retrigger=False,
            )

            self.assertTrue(written)
            records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record["baby_id"], 111)
            self.assertEqual(record["device_sn"], "BB20240003")
            self.assertEqual(record["status_type"], "danger")
            self.assertEqual(record["status_level"], 2)
            self.assertEqual(record["heart_rate"], 78)
            self.assertEqual(record["breath_rate"], 13)
            self.assertEqual(record["pose_status"], "danger")
            self.assertEqual(record["expression"], "danger")
            self.assertNotIn("sound_db", record)

    def test_status_log_upload_payload_matches_status_api_contract(self):
        endpoint = FakeJsonEndpoint()
        worker = VideoRecognitionStatusUploadWorker(
            endpoint=endpoint,
            config=VideoRecognitionStatusUploadConfig(
                enabled=True,
                timeout_sec=5,
            ),
            baby_id_provider=lambda: 111,
        )

        submitted = worker.submit(
            {
                "status_type": "playing",
                "status_level": 1,
                "started_at": "2026-05-25T06:25:33Z",
                "breath_rate": 24,
                "heart_rate": 85,
                "pose_status": "playing",
                "expression": "happy",
            }
        )
        flushed = worker.flush_once()

        self.assertTrue(submitted)
        self.assertTrue(flushed)
        self.assertEqual(
            endpoint.payloads,
            [
                {
                    "baby_id": 111,
                    "device_sn": "BB20240003",
                    "status_type": "playing",
                    "status_level": 1,
                    "started_at": "2026-05-25T06:25:33",
                    "breath_rate": 24,
                    "heart_rate": 85,
                    "pose_status": "playing",
                    "expression": "happy",
                }
            ],
        )

    def test_unsupported_status_is_not_logged_or_uploaded(self):
        endpoint = FakeJsonEndpoint()
        worker = VideoRecognitionStatusUploadWorker(
            endpoint=endpoint,
            config=VideoRecognitionStatusUploadConfig(enabled=True),
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            log_path = Path(tmp_dir) / "video_status.jsonl"
            logger = VideoRecognitionStatusLogger(
                VideoRecognitionStatusLogConfig(enabled=True, path=str(log_path)),
                upload_worker=worker,
            )

            written = logger.append(
                {"category": "sitting", "description": "normal sitting"},
                published_to_langgraph=False,
            )

            self.assertFalse(written)
            self.assertFalse(log_path.exists())
            self.assertFalse(worker.flush_once())
        self.assertEqual(endpoint.payloads, [])

    def test_status_upload_omits_baby_id_before_binding(self):
        endpoint = FakeJsonEndpoint()
        worker = VideoRecognitionStatusUploadWorker(
            endpoint=endpoint,
            config=VideoRecognitionStatusUploadConfig(enabled=True),
            baby_id_provider=lambda: None,
        )

        self.assertTrue(
            worker.submit(
                {
                    "status_type": "awake",
                    "started_at": "2026-06-12T16:50:00",
                }
            )
        )
        self.assertTrue(worker.flush_once())
        self.assertNotIn("baby_id", endpoint.payloads[0])


if __name__ == "__main__":
    unittest.main()
