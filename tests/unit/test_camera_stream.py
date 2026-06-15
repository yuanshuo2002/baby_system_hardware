import time
import unittest

import numpy as np

from services.vision.camera_device import CameraOpenResult
from services.vision.camera_stream import LatestFrameVideoStream


class FakeCapture:
    def __init__(self):
        self.released = False
        self.count = 0

    def isOpened(self):
        return not self.released

    def read(self):
        self.count += 1
        frame = np.full((2, 3, 3), self.count % 255, dtype=np.uint8)
        return True, frame

    def release(self):
        self.released = True


class LatestFrameVideoStreamTests(unittest.TestCase):
    def test_keeps_latest_frame_without_queueing(self):
        capture = FakeCapture()
        result = CameraOpenResult(
            capture=capture,
            source="/dev/video-test",
            backend_name="fake",
            width=3,
            height=2,
            fps=30.0,
            attempted=(),
        )
        stream = LatestFrameVideoStream(result, read_sleep_sec=0.001).start()
        try:
            time.sleep(0.03)
            first = stream.read(wait_timeout_sec=0.1)
            time.sleep(0.03)
            second = stream.read(wait_timeout_sec=0.1)
        finally:
            stream.stop()

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertGreaterEqual(stream.stats().frames_read, 2)
        self.assertFalse(np.array_equal(first, second))
        self.assertTrue(capture.released)


if __name__ == "__main__":
    unittest.main()
