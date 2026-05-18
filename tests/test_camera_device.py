from __future__ import annotations

import unittest

from services.vision.camera_device import (
    CameraOpenConfig,
    is_usable_v4l2_capture_info,
    parse_v4l2_device_list,
)


UVC_CAPTURE_INFO = """
Driver Info:
\tDriver name      : uvcvideo
\tCard type        : USB Camera: USB Camera
\tDevice Caps      : 0x04200001
\t\tVideo Capture
\t\tStreaming
\t\tExtended Pix Format
"""


UVC_METADATA_INFO = """
Driver Info:
\tDriver name      : uvcvideo
\tCard type        : USB Camera: USB Camera
\tDevice Caps      : 0x04a00000
\t\tMetadata Capture
\t\tStreaming
\t\tExtended Pix Format
"""


RKISP_MULTIPLANAR_INFO = """
Driver Info:
\tDriver name      : rkisp_v10
\tCard type        : rkisp_mainpath
\tDevice Caps      : 0x04201000
\t\tVideo Capture Multiplanar
\t\tStreaming
\t\tExtended Pix Format
"""


class CameraDeviceConfigTests(unittest.TestCase):
    def test_config_reads_linux_camera_fields(self) -> None:
        config = CameraOpenConfig.from_vision_config(
            {
                "camera_device": "/dev/video65",
                "camera_candidates": ["/dev/video31", 0],
                "camera_width": 9999,
                "camera_height": 120,
                "preview_fps": 99,
                "camera_fourcc": "mjpg",
                "camera_buffer_size": 99,
            }
        )

        self.assertEqual(config.source, "/dev/video65")
        self.assertIsNone(config.camera_index)
        self.assertEqual(config.candidates, ("/dev/video31", 0))
        self.assertEqual(config.width, 1280)
        self.assertEqual(config.height, 240)
        self.assertEqual(config.fps, 30)
        self.assertEqual(config.fourcc, "MJPG")
        self.assertEqual(config.buffer_size, 4)

    def test_config_does_not_default_to_video_zero(self) -> None:
        config = CameraOpenConfig.from_vision_config({})

        self.assertIsNone(config.source)
        self.assertIsNone(config.camera_index)

    def test_v4l2_list_parser_keeps_device_groups(self) -> None:
        output = """USB Camera: USB Camera (usb-xhci):
\t/dev/video65
\t/dev/video66

rkisp_mainpath (platform:rkisp-vir2):
\t/dev/video31
\t/dev/media3
"""

        groups = parse_v4l2_device_list(output)

        self.assertEqual(groups[0], ("USB Camera: USB Camera (usb-xhci)", ["/dev/video65", "/dev/video66"]))
        self.assertEqual(groups[1], ("rkisp_mainpath (platform:rkisp-vir2)", ["/dev/video31"]))

    def test_v4l2_info_accepts_only_single_plane_capture(self) -> None:
        self.assertTrue(is_usable_v4l2_capture_info(UVC_CAPTURE_INFO))
        self.assertFalse(is_usable_v4l2_capture_info(UVC_METADATA_INFO))
        self.assertFalse(is_usable_v4l2_capture_info(RKISP_MULTIPLANAR_INFO))


if __name__ == "__main__":
    unittest.main()
