import unittest

from services.audio.asr_service import should_fallback_http_after_ws


class AsrFallbackPolicyTest(unittest.TestCase):
    def test_empty_ws_result_does_not_fallback_by_default(self):
        self.assertFalse(
            should_fallback_http_after_ws(
                fallback_enabled=True,
                ws_failed=False,
                fallback_on_empty=False,
            )
        )

    def test_ws_error_still_uses_http_fallback(self):
        self.assertTrue(
            should_fallback_http_after_ws(
                fallback_enabled=True,
                ws_failed=True,
                fallback_on_empty=False,
            )
        )

    def test_disabled_fallback_wins(self):
        self.assertFalse(
            should_fallback_http_after_ws(
                fallback_enabled=False,
                ws_failed=True,
                fallback_on_empty=True,
            )
        )


if __name__ == "__main__":
    unittest.main()
