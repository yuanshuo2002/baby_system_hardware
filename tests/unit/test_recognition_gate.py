import unittest

from services.vision.recognition_gate import RecognitionGateConfig, RecognitionRequestGate


class RecognitionRequestGateTest(unittest.TestCase):
    def test_realtime_gate_allows_next_request_after_release(self):
        gate = RecognitionRequestGate(RecognitionGateConfig(min_interval_sec=0.0))

        self.assertTrue(gate.try_acquire(now=10.0))
        self.assertFalse(gate.try_acquire(now=10.01))
        gate.release()
        self.assertTrue(gate.try_acquire(now=10.02))

    def test_min_interval_is_optional(self):
        gate = RecognitionRequestGate(RecognitionGateConfig(min_interval_sec=0.5))

        self.assertTrue(gate.try_acquire(now=10.0))
        gate.release()
        self.assertFalse(gate.try_acquire(now=10.2))
        self.assertTrue(gate.try_acquire(now=10.5))

    def test_failure_backoff_is_configurable(self):
        gate = RecognitionRequestGate(
            RecognitionGateConfig(
                min_interval_sec=0.0,
                error_backoff_initial_sec=0.25,
                error_backoff_max_sec=1.0,
            )
        )

        self.assertEqual(gate.record_failure(now=10.0), 0.25)
        self.assertFalse(gate.try_acquire(now=10.1))
        self.assertTrue(gate.try_acquire(now=10.25))

    def test_disabled_backoff_keeps_realtime_retry(self):
        gate = RecognitionRequestGate(RecognitionGateConfig(error_backoff_initial_sec=0.0))

        self.assertEqual(gate.record_failure(now=10.0), 0.0)
        self.assertTrue(gate.try_acquire(now=10.0))


if __name__ == "__main__":
    unittest.main()
