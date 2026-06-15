from __future__ import annotations

import unittest
from types import SimpleNamespace

from services.device import (
    DeviceBindingState,
    DeviceLifecycleConfig,
    DeviceLifecycleService,
)


class FakeHardwareApiClient:
    def __init__(self):
        self.register_calls = []
        self.heartbeat_calls = []

    def register_device(self, **payload):
        self.register_calls.append(payload)
        return SimpleNamespace(
            ok=True,
            status_code=200,
            payload={"code": 0},
            error="",
            text="",
        )

    def heartbeat(self, **payload):
        self.heartbeat_calls.append(payload)
        return SimpleNamespace(
            ok=True,
            status_code=200,
            payload={
                "code": 0,
                "data": {
                    "device_sn": "BB20240003",
                    "is_bound": True,
                    "baby_id": 111,
                    "family_id": 28,
                    "work_mode": "co_sleep",
                    "online_status": 1,
                    "last_bind_at": "2026-06-12T16:47:04",
                },
            },
            error="",
            text="",
        )


class DeviceLifecycleServiceTest(unittest.TestCase):
    def test_heartbeat_updates_thread_safe_binding_state(self):
        client = FakeHardwareApiClient()
        state = DeviceBindingState("BB20240003")
        service = DeviceLifecycleService(
            client=client,
            binding_state=state,
            device_sn="BB20240003",
            config=DeviceLifecycleConfig(
                register_enabled=False,
                heartbeat_enabled=True,
            ),
        )

        self.assertTrue(service.heartbeat_once())
        snapshot = state.snapshot()
        self.assertEqual(snapshot.baby_id, 111)
        self.assertEqual(snapshot.family_id, 28)
        self.assertEqual(snapshot.work_mode, "co_sleep")
        self.assertEqual(
            client.heartbeat_calls,
            [{"device_sn": "BB20240003"}],
        )

    def test_register_failure_does_not_block_heartbeat(self):
        client = FakeHardwareApiClient()
        client.register_device = lambda **payload: SimpleNamespace(
            ok=False,
            status_code=500,
            payload={"code": 500},
            error="",
            text="register failed",
        )
        state = DeviceBindingState("BB20240003")
        service = DeviceLifecycleService(
            client=client,
            binding_state=state,
            device_sn="BB20240003",
            config=DeviceLifecycleConfig(),
        )

        self.assertFalse(service._register_once())
        self.assertTrue(service.heartbeat_once())
        self.assertEqual(state.get_baby_id(), 111)


if __name__ == "__main__":
    unittest.main()
