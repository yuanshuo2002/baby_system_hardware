import unittest

from core.vision_api_client import VisionAPIClient


class VisionAPIClientTest(unittest.TestCase):
    def test_check_interval_accepts_subsecond_values(self):
        client = VisionAPIClient(log_callback=lambda msg: None)

        client.set_check_interval(0.5)

        self.assertEqual(client._check_interval, 0.5)
        self.assertEqual(client._current_interval, 0.5)

    def test_update_ui_skips_unchanged_vision_list(self):
        updates = []
        client = VisionAPIClient(
            log_callback=lambda msg: None,
            ui_update_callback=lambda items: updates.append(items),
        )
        vision_list = [{"id": 1, "imgcontent": "宝宝熟睡", "timestamp": "t1"}]

        client._update_ui(vision_list)
        client._update_ui(list(vision_list))

        self.assertEqual(len(updates), 1)

    def test_update_ui_allows_changed_vision_list(self):
        updates = []
        client = VisionAPIClient(
            log_callback=lambda msg: None,
            ui_update_callback=lambda items: updates.append(items),
        )

        client._update_ui([{"id": 1, "imgcontent": "宝宝熟睡"}])
        client._update_ui([{"id": 2, "imgcontent": "宝宝醒来"}])

        self.assertEqual(len(updates), 2)


if __name__ == "__main__":
    unittest.main()
