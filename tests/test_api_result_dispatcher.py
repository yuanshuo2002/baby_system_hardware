from __future__ import annotations

import unittest

from api_client import ApiClientConfig, BabyBackendApiClient
from api_result_dispatcher import ApiResultDispatcher


class ApiResultDispatcherTests(unittest.TestCase):
    def test_disabled_client_does_not_enqueue(self):
        dispatcher = ApiResultDispatcher(BabyBackendApiClient(ApiClientConfig(base_url="")))
        self.assertFalse(dispatcher.start())
        self.assertFalse(dispatcher.enqueue_ai_result({"category": "熟睡"}))

    def test_ai_result_payload_keeps_raw_result(self):
        dispatcher = ApiResultDispatcher(BabyBackendApiClient(ApiClientConfig(base_url="http://127.0.0.1")))
        payload = dispatcher._normalize_ai_result(
            {
                "category": "危险动作",
                "description": "宝宝靠近床边",
                "confidence": 0.92,
                "image_url": "http://example/image.jpg",
            }
        )
        self.assertEqual(payload["event_type"], "危险动作")
        self.assertEqual(payload["device_id"], "CAM001")
        self.assertEqual(payload["raw_result"]["confidence"], 0.92)


if __name__ == "__main__":
    unittest.main()
