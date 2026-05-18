from __future__ import annotations

import datetime as dt
import time
import unittest

from adapters.radar_api import RadarDataClient


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


class FakeSession:
    def __init__(self, response: FakeResponse):
        self.response = response
        self.calls = 0

    def get(self, url: str, timeout: float):
        self.calls += 1
        return self.response


def _radar_payload(timestamp: str) -> dict:
    return {
        "success": True,
        "code": 0,
        "data_list": [
            {
                "timestamp": timestamp,
                "heart_rate": 88,
                "breath_rate": 23,
                "distance": 70,
                "movement": 1,
                "presence": 1,
            }
        ],
    }


class RadarDataClientTests(unittest.TestCase):
    def test_fetch_once_stores_latest_snapshot(self) -> None:
        timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
        session = FakeSession(FakeResponse(_radar_payload(timestamp)))
        client = RadarDataClient(session=session, error_log_interval_sec=0, log_callback=lambda _message: None)

        data = client.fetch_once()

        self.assertIsNotNone(data)
        self.assertEqual(data["heart_rate"], 88)
        self.assertFalse(data["is_historical"])
        self.assertEqual(client.get_last_data()["breath_rate"], 23)
        self.assertEqual(session.calls, 1)

    def test_old_timestamp_is_marked_historical(self) -> None:
        timestamp = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)).isoformat()
        session = FakeSession(FakeResponse(_radar_payload(timestamp)))
        client = RadarDataClient(session=session, historical_after_sec=3600, log_callback=lambda _message: None)

        data = client.fetch_once()

        self.assertIsNotNone(data)
        self.assertTrue(data["is_historical"])

    def test_failure_uses_exponential_backoff(self) -> None:
        session = FakeSession(FakeResponse({"success": False, "code": 1}, status_code=200))
        client = RadarDataClient(
            session=session,
            update_interval_sec=1,
            max_update_interval_sec=10,
            error_log_interval_sec=0,
            log_callback=lambda _message: None,
        )

        self.assertIsNone(client.fetch_once())
        self.assertEqual(client.status().consecutive_failures, 1)
        self.assertEqual(client.status().current_interval_sec, 2)

    def test_start_stop_worker_with_fake_session(self) -> None:
        timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
        session = FakeSession(FakeResponse(_radar_payload(timestamp)))
        client = RadarDataClient(
            session=session,
            update_interval_sec=0.1,
            request_timeout_sec=0.1,
            stop_join_timeout_sec=1,
            log_callback=lambda _message: None,
        )

        self.assertTrue(client.start())
        time.sleep(0.25)
        self.assertTrue(client.is_running())
        client.stop()

        self.assertFalse(client.is_running())
        self.assertFalse(client.worker_alive())
        self.assertGreaterEqual(session.calls, 1)

    def test_parse_performance_budget_without_network(self) -> None:
        timestamp = dt.datetime.now(dt.timezone.utc).isoformat()
        session = FakeSession(FakeResponse(_radar_payload(timestamp)))
        client = RadarDataClient(session=session, log_callback=lambda _message: None)

        start = time.perf_counter()
        for _ in range(500):
            client.fetch_once()
        elapsed = time.perf_counter() - start

        self.assertLess(elapsed, 1.0)


if __name__ == "__main__":
    unittest.main()
