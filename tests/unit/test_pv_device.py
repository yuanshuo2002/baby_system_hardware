from __future__ import annotations

import unittest

from services.audio.pv_device import choose_pvrecorder_device_index


class PvRecorderDeviceSelectionTests(unittest.TestCase):
    def test_prefers_named_usb_camera_after_reboot_index_shift(self) -> None:
        devices = [
            "EMEET SmartCam S600 Analog Stereo",
            "Monitor of Built-in Audio Stereo",
            "Built-in Audio Stereo",
            "Monitor of Built-in Audio Stereo",
        ]

        self.assertEqual(
            choose_pvrecorder_device_index(devices, configured_index=4),
            0,
        )

    def test_keeps_valid_configured_camera_index(self) -> None:
        devices = [
            "Monitor of Built-in Audio Stereo",
            "Built-in Audio Stereo",
            "USB Camera Analog Stereo",
        ]

        self.assertEqual(
            choose_pvrecorder_device_index(devices, configured_index=2),
            2,
        )


if __name__ == "__main__":
    unittest.main()
