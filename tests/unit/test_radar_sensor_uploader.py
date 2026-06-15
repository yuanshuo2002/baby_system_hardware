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

        self.assertEqual(
            payload,
            {
                "device_sn": "BB20240003",
                "baby_id": 92,
                "collected_at": "2025-10-09 08:53:20",
                "timestamp": "1760000000",
                "presence": 1,
                "movement": 2,
                "distance": 150,
                "motion_param": 85,
                "orientation_x": 120,
                "orientation_y": -45,
                "orientation_z": 90,
                "breath_info": 1,
                "breath_rate": 18,
                "heart_rate": 72,
                "heartbeat": "1",
                "body_movement": 85,
                "distance_cm": 150,
            },
        )

    def test_preserves_explicit_heartbeat_value(self):
        mapper = RadarSensorPayloadMapper()

        payload = mapper.to_payload(
            {
                "timestamp": "1779883817",
                "heart_rate": 6,
                "heartbeat": "nostrud in laborum",
            }
        )

        self.assertEqual(payload["timestamp"], "1779883817")
        self.assertEqual(payload["heartbeat"], "nostrud in laborum")

    def test_uses_dynamic_baby_id_and_omits_it_before_binding(self):
        current_baby_id = {"value": None}
        mapper = RadarSensorPayloadMapper(
            device_sn="BB20240003",
            baby_id_provider=lambda: current_baby_id["value"],
        )

        payload_before_binding = mapper.to_payload({"timestamp": "1779883817"})
        self.assertNotIn("baby_id", payload_before_binding)

        current_baby_id["value"] = 111
        payload_after_binding = mapper.to_payload({"timestamp": "1779883817"})
        self.assertEqual(payload_after_binding["baby_id"], 111)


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
                "timestamp": "1760000000.123",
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
        self.assertEqual(session.calls[0]["json"]["collected_at"], "2025-10-09 08:53:20")
        self.assertEqual(session.calls[0]["json"]["timestamp"], "1760000000")
        self.assertEqual(session.calls[0]["json"]["presence"], 1)
        self.assertEqual(session.calls[0]["json"]["movement"], 2)
        self.assertEqual(session.calls[0]["json"]["motion_param"], 85)
        self.assertEqual(session.calls[0]["json"]["body_movement"], 85)
        self.assertEqual(session.calls[0]["json"]["distance_cm"], 150)
        self.assertEqual(session.calls[0]["json"]["heart_rate"], 72)


if __name__ == "__main__":
    unittest.main()
