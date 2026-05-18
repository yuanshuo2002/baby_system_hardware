import unittest

import numpy as np

from services.vision.text_overlay import CachedTextOverlayRenderer


class CachedTextOverlayRendererTest(unittest.TestCase):
    def test_draw_text_modifies_frame(self):
        renderer = CachedTextOverlayRenderer(font_size=14)
        frame = np.zeros((90, 160, 3), dtype=np.uint8)

        rendered = renderer.draw_text(frame, "宝宝熟睡", (5, 5))

        self.assertIs(rendered, frame)
        self.assertGreater(int(rendered.sum()), 0)

    def test_same_text_reuses_cached_overlay(self):
        renderer = CachedTextOverlayRenderer(font_size=14)
        frame = np.zeros((90, 160, 3), dtype=np.uint8)

        renderer.draw_text(frame, "宝宝熟睡", (5, 5))
        first_key = renderer._cache_key
        renderer.draw_text(np.zeros_like(frame), "宝宝熟睡", (5, 5))

        self.assertIs(renderer._cache_key, first_key)

    def test_default_color_matches_historical_cyan_overlay(self):
        renderer = CachedTextOverlayRenderer(font_size=14)
        frame = np.zeros((90, 160, 3), dtype=np.uint8)

        renderer.draw_text(frame, "宝宝熟睡", (5, 5))

        self.assertGreater(int(frame[:, :, 0].sum()), 0)
        self.assertGreater(int(frame[:, :, 1].sum()), 0)
        self.assertEqual(int(frame[:, :, 2].sum()), 0)


if __name__ == "__main__":
    unittest.main()
