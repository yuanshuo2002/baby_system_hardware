import time
import unittest
from unittest.mock import patch

from services.audio.audio_input import MicMonitor


class FakeAssistant:
    def __init__(self):
        self.messages = []

    def log(self, message):
        self.messages.append(str(message))

    def _silero_vad_process(self, _audio):
        return None


class FailingRecorder:
    instances = []

    def __init__(self, **_kwargs):
        self.stopped = False
        self.deleted = False
        self.__class__.instances.append(self)

    def start(self):
        return None

    def read(self):
        raise RuntimeError("Failed to read from device.")

    def stop(self):
        self.stopped = True

    def delete(self):
        self.deleted = True


class MicMonitorRecoveryTest(unittest.TestCase):
    def test_releases_broken_recorder_after_consecutive_failures(self):
        FailingRecorder.instances.clear()
        assistant = FakeAssistant()
        monitor = MicMonitor(
            device_index=1,
            assistant=assistant,
            frame_length=512,
            read_error_limit=3,
            read_error_log_interval_sec=5.0,
        )

        with patch("services.audio.audio_input.PvRecorder", FailingRecorder):
            self.assertTrue(monitor.start())
            deadline = time.time() + 2.0
            while monitor.is_running() and time.time() < deadline:
                time.sleep(0.02)

        self.assertFalse(monitor.is_running())
        self.assertTrue(FailingRecorder.instances[0].stopped)
        self.assertTrue(FailingRecorder.instances[0].deleted)
        self.assertTrue(
            any("下一轮将自动重连" in message for message in assistant.messages)
        )
        self.assertLessEqual(
            sum("MicMonitor 读取失败" in message for message in assistant.messages),
            2,
        )


if __name__ == "__main__":
    unittest.main()
