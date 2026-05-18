import unittest

from ui.vision_panel import (
    format_vision_timestamp,
    resolve_vision_category,
    vision_item_display_signature,
)


class VisionPanelHelpersTest(unittest.TestCase):
    def test_format_vision_timestamp_gmt_string(self):
        self.assertEqual(
            format_vision_timestamp("Thu, 14 May 2026 11:30:05 GMT"),
            "11:30:05",
        )

    def test_resolve_vision_category_uses_shared_classifier(self):
        self.assertEqual(
            resolve_vision_category({"imgcontent": "宝宝正在熟睡，状态平稳"}),
            "熟睡",
        )

    def test_display_signature_changes_when_content_changes(self):
        first = {"id": 1, "timestamp": "t1", "imgcontent": "宝宝熟睡"}
        second = {"id": 1, "timestamp": "t1", "imgcontent": "宝宝刚睡醒"}

        self.assertNotEqual(
            vision_item_display_signature(first),
            vision_item_display_signature(second),
        )


if __name__ == "__main__":
    unittest.main()
