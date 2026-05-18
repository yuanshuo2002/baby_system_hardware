import unittest

from services.audio.wake_word import WakeWordMatcher, normalize_wake_text


class WakeWordMatcherTest(unittest.TestCase):
    def setUp(self):
        self.matcher = WakeWordMatcher(
            ["小宝助手", "小度小度", "小杜小杜", "小保助手"],
            max_prefix_chars=4,
            fuzzy_distance=1,
        )

    def test_normalizes_spaces_and_punctuation(self):
        self.assertEqual(normalize_wake_text("小度，小度").text, "小度小度")
        self.assertEqual(normalize_wake_text("小 宝 助 手").text, "小宝助手")

    def test_matches_exact_wake_word(self):
        match = self.matcher.match("小宝助手")
        self.assertTrue(match.matched)
        self.assertEqual(match.command, "")

    def test_matches_punctuated_wake_word_with_command(self):
        match = self.matcher.match("小宝，助手，讲个故事")
        self.assertTrue(match.matched)
        self.assertEqual(match.command, "讲个故事")

    def test_matches_split_repeated_wake_word(self):
        match = self.matcher.match("小度 小度 播放音乐")
        self.assertTrue(match.matched)
        self.assertEqual(match.command, "播放音乐")

    def test_matches_alias_from_asr_homophone(self):
        match = self.matcher.match("小杜小杜")
        self.assertTrue(match.matched)
        self.assertEqual(match.wake_word, "小杜小杜")

    def test_matches_fuzzy_one_character_error(self):
        match = self.matcher.match("小宝助守")
        self.assertTrue(match.matched)
        self.assertEqual(match.reason, "fuzzy")

    def test_does_not_match_late_mention(self):
        match = self.matcher.match("请你转告一下小宝助手")
        self.assertFalse(match.matched)


if __name__ == "__main__":
    unittest.main()
