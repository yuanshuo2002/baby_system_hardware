import unittest

from adapters.external_api import ExternalApiClientFactory
from adapters.radar_api import RadarSensorPayloadMapper, RadarSensorUploadWorker


class FakeResponse:
    status_code = 200
    text = '{"code":0,"message":"数据插入成功","success":true}'

    def json(self):
        return {"code": 0, "message": "数据插入成功", "success": True}


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "json": json,
                "timeout": timeout,
            }
        )
        return FakeResponse()


class RadarSensorPayloadMapperTest(unittest.TestCase):
    def test_maps_serial_snapshot_to_backend_contract(self):
        mapper = RadarSensorPayloadMapper(device_id=22, baby_id=92, device_sn="BB20240003")

        payload = mapper.to_payload(
            {
                "timestamp": 1760000000.123,
                "presence": 1,
                "motion_status": 2,
                "movement": 85,
                "distance": 150,
                "position": {"x": 120, "y": -45, "z": 90},
                "breath_status": 1,
                "breath_rate": 18,
                "heart_rate": 72,
            }
        )

        self.assertEqual(payload["device_sn"], "BB20240003")
        self.assertEqual(payload["baby_id"], 92)
        self.assertEqual(payload["collected_at"], "2025-10-09 08:53:20")
        self.assertEqual(payload["timestamp"], "2025-10-09 08:53:20")
        self.assertEqual(payload["breath_rate"], 18)
        self.assertEqual(payload["heart_rate"], 72)
        self.assertEqual(payload["body_movement"], 85)
        self.assertEqual(payload["distance_cm"], 150)
        self.assertIsNone(payload["pose_status"])
        self.assertIsNone(payload["sound_db"])
        self.assertIsNone(payload["face_detected"])


class RadarSensorUploadWorkerTest(unittest.TestCase):
    def test_uploads_latest_payload_once(self):
        session = FakeSession()
        endpoint = ExternalApiClientFactory(session=session).json_endpoint(
            name="radar upload",
            url="http://example.test/api/v1/sensor/upload",
            timeout_sec=3,
        )
        worker = RadarSensorUploadWorker(
            endpoint=endpoint,
            mapper=RadarSensorPayloadMapper(device_id=22, baby_id=92, device_sn="BB20240003"),
            interval_sec=1,
        )

        worker.submit(
            {
                "timestamp": "2025-08-28 10:43:30.123",
                "presence": 1,
                "motion_status": 2,
                "movement": 85,
                "distance": 150,
                "position": {"x": 120, "y": -45, "z": 90},
                "breath_status": 1,
                "breath_rate": 18,
                "heart_rate": 72,
            }
        )

        self.assertTrue(worker._upload_latest())
        self.assertFalse(worker._upload_latest())
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]["url"], "http://example.test/api/v1/sensor/upload")
        self.assertEqual(session.calls[0]["json"]["device_sn"], "BB20240003")
        self.assertEqual(session.calls[0]["json"]["baby_id"], 92)
        self.assertEqual(session.calls[0]["json"]["timestamp"], "2025-08-28 10:43:30")
        self.assertEqual(session.calls[0]["json"]["heart_rate"], 72)


if __name__ == "__main__":
    unittest.main()
