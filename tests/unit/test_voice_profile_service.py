from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from services.audio import VoiceProfileService


class VoiceProfileServiceTest(unittest.TestCase):
    def _service(self, root: Path) -> VoiceProfileService:
        return VoiceProfileService.from_app_config(
            {
                "tts": {"api_url": "http://tts.example/v1/audio/generate_speech"},
                "identity_voice_mapping": {
                    "mapping_file": "config/voice_identity_mappings.json",
                },
                "identities": {
                    "list": [
                        {"id": "nanny", "voice_id": "001"},
                        {"id": "mother", "voice_id": "old-mother"},
                        {"id": "father", "voice_id": "father-voice"},
                    ]
                },
            },
            project_root=root,
        )

    def test_derives_catalog_url_and_marks_deleted_voice(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            service = self._service(Path(tmp_dir))
            response = Mock()
            response.raise_for_status.return_value = None
            response.json.return_value = {"voices": ["mother-new", "father-voice"]}

            with patch("services.audio.voice_profile_service.requests.get", return_value=response):
                snapshot = service.snapshot(refresh=True)

            self.assertEqual(
                service.catalog_api_url,
                "http://tts.example/v1/audio/get_voices",
            )
            self.assertEqual(
                snapshot.missing_identity_ids,
                ("nanny", "mother"),
            )
            self.assertEqual(
                [option.voice_id for option in snapshot.options],
                ["father-voice", "mother-new"],
            )

    def test_saves_partial_mapping_and_preserves_other_roles(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            service = self._service(root)
            service._cached_voices = ("mother-new", "father-voice")

            mappings = service.save_mappings({"mother": "mother-new"})

            self.assertEqual(mappings["nanny"], "001")
            self.assertEqual(mappings["mother"], "mother-new")
            self.assertEqual(mappings["father"], "father-voice")
            saved = json.loads(service.mapping_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["mappings"], mappings)

    def test_rejects_voice_missing_from_remote_catalog(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            service = self._service(Path(tmp_dir))
            service._cached_voices = ("father-voice",)

            with self.assertRaisesRegex(ValueError, "不在远端音色库"):
                service.save_mappings({"mother": "deleted-voice"})

    def test_applies_local_mapping_without_mutating_source_config(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            service = self._service(root)
            service._cached_voices = ("mother-new",)
            service.save_mappings({"mother": "mother-new"})
            source = {
                "identities": {
                    "list": [
                        {"id": "mother", "voice_id": "old-mother"},
                    ]
                }
            }

            applied = service.apply_to_config(source)

            self.assertEqual(
                applied["identities"]["list"][0]["voice_id"],
                "mother-new",
            )
            self.assertEqual(
                source["identities"]["list"][0]["voice_id"],
                "old-mother",
            )


if __name__ == "__main__":
    unittest.main()
