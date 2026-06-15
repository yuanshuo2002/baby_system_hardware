from __future__ import annotations

import unittest

from adapters.external_api import ExternalApiClientFactory


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = "{}"

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def request(self, method, url, headers=None, params=None, timeout=None):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "params": params,
                "timeout": timeout,
            }
        )
        return self.response


class QueryEndpointTest(unittest.TestCase):
    def test_query_endpoint_filters_none_and_accepts_code_zero(self):
        session = FakeSession(FakeResponse({"code": 0, "message": "success"}))
        endpoint = ExternalApiClientFactory(session=session).query_endpoint(
            name="heartbeat",
            url="http://example.test/api/v1/hardware/heartbeat",
            timeout_sec=3,
        )

        result = endpoint.request(
            {
                "device_sn": "BB20240003",
                "online_status": 1,
                "work_mode": None,
            }
        )

        self.assertTrue(result.ok)
        self.assertEqual(
            session.calls[0]["params"],
            {
                "device_sn": "BB20240003",
                "online_status": 1,
            },
        )

    def test_nonzero_business_code_is_failure(self):
        session = FakeSession(FakeResponse({"code": 500, "message": "failed"}))
        endpoint = ExternalApiClientFactory(session=session).query_endpoint(
            name="heartbeat",
            url="http://example.test/api/v1/hardware/heartbeat",
        )

        self.assertFalse(endpoint.request({"device_sn": "BB20240003"}).ok)


if __name__ == "__main__":
    unittest.main()
