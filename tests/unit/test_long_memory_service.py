import tempfile
import unittest
from pathlib import Path

from services.memory.long_memory_service import LongMemoryService


class LongMemoryServiceTest(unittest.TestCase):
    def _app_config(self, cache_root: str, **overrides):
        cfg = {
            "system": {"cache_root_dir": cache_root},
            "long_memory": {
                "enabled": True,
                "api_url": "http://example.test/memory",
                "device_sn_param": "device_sn",
                "timeout": 1,
                "cache_ttl_sec": 0,
                "max_items": 2,
                "max_context_chars": 1000,
                "cache_file": "long_memory/test_memory.json",
            },
        }
        cfg["long_memory"].update(overrides)
        return cfg

    def test_formats_events_from_backend_payload(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            payload = {
                "data": {
                    "l0_events": [
                        {
                            "event_id": "old",
                            "timestamp": "2026-01-01T10:00:00",
                            "state": "sleeping",
                            "sentence": "旧睡眠记录",
                        },
                        {
                            "event_id": "new",
                            "timestamp": "2026-01-01T11:00:00",
                            "state": "crying",
                            "emotion": "crying",
                            "risk_level": "medium",
                            "sentence": "新哭闹记录",
                        },
                    ]
                }
            }
            service = LongMemoryService.from_app_config(
                self._app_config(temp_dir, max_items=1),
                project_root=Path(temp_dir),
                fetch_json=lambda url, timeout: payload,
            )

            context = service.context_text(force_refresh=True)

            self.assertIn("【长期记忆参考】", context)
            self.assertIn("新哭闹记录", context)
            self.assertNotIn("旧睡眠记录", context)
            self.assertTrue((Path(temp_dir) / "long_memory/test_memory.json").exists())

    def test_uses_cache_when_backend_fetch_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            payload = {"data": {"l0_events": [{"event_id": "cached", "timestamp": "2026-01-01", "sentence": "缓存记录"}]}}
            config = self._app_config(temp_dir)
            ok_service = LongMemoryService.from_app_config(
                config,
                project_root=Path(temp_dir),
                fetch_json=lambda url, timeout: payload,
            )
            ok_service.load_payload(force_refresh=True)

            def fail_fetch(url, timeout):
                raise TimeoutError("offline")

            fallback_service = LongMemoryService.from_app_config(
                config,
                project_root=Path(temp_dir),
                fetch_json=fail_fetch,
            )

            context = fallback_service.context_text(force_refresh=True)

            self.assertIn("缓存记录", context)

    def test_request_url_uses_device_sn_from_identity_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "config"
            config_dir.mkdir()
            (config_dir / "device_identity.txt").write_text("device_sn=BB20240003\n", encoding="utf-8")
            captured = []

            def fetch(url, timeout):
                captured.append(url)
                return {"data": {"l0_events": [{"event_id": "sn", "timestamp": "2026-01-01", "sentence": "SN记录"}]}}

            service = LongMemoryService.from_app_config(
                self._app_config(temp_dir),
                project_root=Path(temp_dir),
                fetch_json=fetch,
            )

            service.load_payload(force_refresh=True)

            self.assertEqual(service.device_sn, "BB20240003")
            self.assertEqual(captured, ["http://example.test/memory?device_sn=BB20240003"])

    def test_request_url_preserves_existing_query_and_overrides_device_sn(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = LongMemoryService.from_app_config(
                self._app_config(
                    temp_dir,
                    api_url="http://example.test/memory?foo=1&device_sn=OLD",
                    device_sn="BB20240003",
                ),
                project_root=Path(temp_dir),
                fetch_json=lambda url, timeout: {"data": {"l0_events": []}},
            )

            self.assertEqual(service.request_url(), "http://example.test/memory?foo=1&device_sn=BB20240003")

    def test_context_filters_out_events_from_other_device_sn(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "config"
            config_dir.mkdir()
            (config_dir / "device_identity.txt").write_text("device_sn=BB20240003\n", encoding="utf-8")
            payload = {
                "data": {
                    "l0_events": [
                        {
                            "event_id": "wrong",
                            "timestamp": "2026-06-10T00:37:17",
                            "device_sn": "BB20240004",
                            "source": "sensor:BB20240004",
                            "sentence": "other device crying record",
                        },
                        {
                            "event_id": "right",
                            "timestamp": "2026-06-10T00:40:00",
                            "device_sn": "BB20240003",
                            "source": "sensor:BB20240003",
                            "sentence": "local device sleep record",
                        },
                    ]
                }
            }
            service = LongMemoryService.from_app_config(
                self._app_config(temp_dir),
                project_root=Path(temp_dir),
                fetch_json=lambda url, timeout: payload,
            )

            context = service.context_text(force_refresh=True)

            self.assertIn("local device sleep record", context)
            self.assertNotIn("other device crying record", context)

    def test_context_filters_legacy_events_without_device_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "config"
            config_dir.mkdir()
            (config_dir / "device_identity.txt").write_text("device_sn=BB20240003\n", encoding="utf-8")
            payload = {"data": {"l0_events": [{"event_id": "old", "timestamp": "2026-05-17", "source": "camera_audio", "sentence": "legacy record without sn"}]}}
            service = LongMemoryService.from_app_config(
                self._app_config(temp_dir),
                project_root=Path(temp_dir),
                fetch_json=lambda url, timeout: payload,
            )

            self.assertEqual(service.context_text(force_refresh=True), "")

    def test_request_url_can_use_backend_profile_parameter(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "config"
            config_dir.mkdir()
            (config_dir / "device_identity.txt").write_text("device_sn=BB20240003\n", encoding="utf-8")
            service = LongMemoryService.from_app_config(
                self._app_config(temp_dir, device_sn_param="profile"),
                project_root=Path(temp_dir),
                fetch_json=lambda url, timeout: {"data": {"l0_events": []}},
            )

            self.assertEqual(service.request_url(), "http://example.test/memory?profile=BB20240003")

    def test_disabled_service_returns_empty_context(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            service = LongMemoryService.from_app_config(
                self._app_config(temp_dir, enabled=False),
                project_root=Path(temp_dir),
                fetch_json=lambda url, timeout: {"data": {"l0_events": []}},
            )

            self.assertEqual(service.context_text(force_refresh=True), "")

    def test_voice_agent_injects_long_memory_context_into_prompt(self):
        from agents.voice_agent import IntegratedVoiceAssistant

        assistant = IntegratedVoiceAssistant.__new__(IntegratedVoiceAssistant)
        assistant._refresh_identity_from_ui = lambda: None
        assistant.update_status = lambda text, color: None
        assistant.current_system_prompt = "基础系统提示"
        assistant.log_messages = []
        assistant.log = lambda message: assistant.log_messages.append(message)

        class FakeLongMemory:
            def context_text(self):
                return "【长期记忆参考】\n1. 宝宝上一段哭闹记录"

        assistant.long_memory_service = FakeLongMemory()

        prompt = assistant._current_llm_system_prompt()

        self.assertIn("基础系统提示", prompt)
        self.assertIn("宝宝上一段哭闹记录", prompt)


if __name__ == "__main__":
    unittest.main()
