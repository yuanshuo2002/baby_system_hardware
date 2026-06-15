import unittest

from services.radar import MmWaveMemoryEventService, MmWaveStateService, MmWaveUploadPolicyService


def sleeping_sample(timestamp):
    return {
        "timestamp": timestamp,
        "presence": 1,
        "motion_status": 1,
        "movement": 2,
        "breath_rate": 18,
        "heart_rate": 82,
        "system_initialized": True,
        "radar_in_range": True,
    }


def absent_sample(timestamp):
    return {
        "timestamp": timestamp,
        "presence": 0,
        "motion_status": 0,
        "movement": 0,
        "system_initialized": True,
        "radar_in_range": True,
    }


class MmWaveUploadPolicyTest(unittest.TestCase):
    def _services(self, **overrides):
        cfg = {
            "sleep_confirm_sec": 10,
            "absence_confirm_sec": 5,
            "stable_upload_interval_sec": 60,
            "risk_upload_interval_sec": 5,
            "unknown_upload_interval_sec": 300,
            "log_decisions": False,
        }
        cfg.update(overrides)
        return (
            MmWaveStateService.from_mapping(cfg),
            MmWaveMemoryEventService.from_mapping(cfg),
            MmWaveUploadPolicyService.from_mapping(cfg),
        )

    def _decide(self, state_service, memory_service, policy_service, sample):
        result = state_service.update(sample)
        event = memory_service.build_event(result)
        return result, policy_service.decide(sample, result, event)

    def test_sleep_state_requires_window_before_uploading_event(self):
        state, memory, policy = self._services()

        first_result, first_decision = self._decide(state, memory, policy, sleeping_sample(1000.0))
        self.assertEqual(first_result.confirmed_state_id, "unknown")
        self.assertFalse(first_decision.should_upload)

        mid_result, mid_decision = self._decide(state, memory, policy, sleeping_sample(1005.0))
        self.assertEqual(mid_result.confirmed_state_id, "unknown")
        self.assertFalse(mid_decision.should_upload)

        final_result, final_decision = self._decide(state, memory, policy, sleeping_sample(1010.0))
        self.assertEqual(final_result.confirmed_state_id, "sleeping")
        self.assertTrue(final_decision.should_upload)
        self.assertEqual(final_decision.reason, "state_change")
        self.assertEqual(final_decision.upload_data["pose_status"], "sleeping")
        self.assertEqual(final_decision.memory_event["state_id"], "sleeping")

    def test_stable_state_is_throttled_after_state_change(self):
        state, memory, policy = self._services()
        for ts in (1000.0, 1005.0, 1010.0):
            self._decide(state, memory, policy, sleeping_sample(ts))

        _, throttled = self._decide(state, memory, policy, sleeping_sample(1020.0))
        self.assertFalse(throttled.should_upload)
        self.assertEqual(throttled.reason, "stable_throttled")

        _, heartbeat = self._decide(state, memory, policy, sleeping_sample(1071.0))
        self.assertTrue(heartbeat.should_upload)
        self.assertEqual(heartbeat.reason, "stable_heartbeat")

    def test_absence_is_confirmed_after_shorter_window(self):
        state, memory, policy = self._services()

        _, first = self._decide(state, memory, policy, absent_sample(2000.0))
        self.assertFalse(first.should_upload)

        result, decision = self._decide(state, memory, policy, absent_sample(2005.0))
        self.assertEqual(result.confirmed_state_id, "absent")
        self.assertTrue(decision.should_upload)
        self.assertEqual(decision.upload_data["pose_status"], "absent")

    def test_missing_optional_initialization_report_does_not_block_state(self):
        state, memory, policy = self._services()
        first = sleeping_sample(2500.0)
        first["system_initialized"] = None
        final = sleeping_sample(2510.0)
        final["system_initialized"] = None

        first_result, first_decision = self._decide(state, memory, policy, first)
        self.assertEqual(first_result.candidate.state_id, "sleeping")
        self.assertFalse(first_decision.should_upload)

        final_result, final_decision = self._decide(state, memory, policy, final)
        self.assertEqual(final_result.confirmed_state_id, "sleeping")
        self.assertTrue(final_decision.should_upload)
        self.assertEqual(final_decision.reason, "state_change")

    def test_explicit_not_ready_status_still_blocks_state(self):
        state, memory, policy = self._services()
        sample = sleeping_sample(2600.0)
        sample["system_initialized"] = False

        result, decision = self._decide(state, memory, policy, sample)

        self.assertEqual(result.candidate.state_id, "unknown")
        self.assertEqual(result.candidate.reason, "radar_not_ready")
        self.assertFalse(decision.should_upload)

    def test_live_measurements_override_unreliable_range_flag(self):
        state, memory, policy = self._services()
        first = sleeping_sample(2700.0)
        first["radar_in_range"] = False
        final = sleeping_sample(2710.0)
        final["radar_in_range"] = False

        first_result, first_decision = self._decide(state, memory, policy, first)
        self.assertEqual(first_result.candidate.state_id, "sleeping")
        self.assertFalse(first_decision.should_upload)

        final_result, final_decision = self._decide(state, memory, policy, final)
        self.assertEqual(final_result.confirmed_state_id, "sleeping")
        self.assertTrue(final_decision.should_upload)
        self.assertEqual(final_decision.reason, "state_change")

    def test_out_of_range_without_live_measurements_remains_unknown(self):
        state, memory, policy = self._services()
        sample = absent_sample(2800.0)
        sample["radar_in_range"] = False

        result, decision = self._decide(state, memory, policy, sample)

        self.assertEqual(result.candidate.state_id, "unknown")
        self.assertEqual(result.candidate.reason, "radar_not_ready")
        self.assertFalse(decision.should_upload)

    def test_risk_signal_uploads_immediately_with_cooldown(self):
        state, memory, policy = self._services()
        risky = sleeping_sample(3000.0)
        risky.update({"breath_status": 4})

        result, decision = self._decide(state, memory, policy, risky)
        self.assertEqual(result.candidate.state_id, "no_breath")
        self.assertTrue(decision.should_upload)
        self.assertEqual(decision.reason, "state_change")

        risky2 = dict(risky, timestamp=3002.0)
        _, cooldown = self._decide(state, memory, policy, risky2)
        self.assertFalse(cooldown.should_upload)
        self.assertIn(cooldown.reason, {"risk_cooldown", "stable_throttled"})

        risky3 = dict(risky, timestamp=3006.0)
        _, allowed = self._decide(state, memory, policy, risky3)
        self.assertTrue(allowed.should_upload)
        self.assertEqual(allowed.reason, "risk_signal")

    def test_disabled_policy_preserves_legacy_raw_upload_behavior(self):
        state, memory, policy = self._services(enabled=False)
        result = state.update(sleeping_sample(4000.0))
        event = memory.build_event(result)
        decision = policy.decide(sleeping_sample(4000.0), result, event)

        self.assertTrue(decision.should_upload)
        self.assertEqual(decision.reason, "policy_disabled")
        self.assertNotIn("pose_status", decision.upload_data)


if __name__ == "__main__":
    unittest.main()
