import asyncio
import threading
import unittest

from services.audio.command_understanding import CommandUnderstandingService


class CommandUnderstandingServiceTest(unittest.TestCase):
    def setUp(self):
        self.service = CommandUnderstandingService()

    def _actions(self, text: str):
        return self.service.understand(text, default_scene="sleep").actions

    def test_understands_disliked_song_and_lower_volume(self):
        actions = self._actions("不好听换一个，声音低点")

        self.assertEqual([action.action for action in actions], ["next", "volume_down"])

    def test_understands_next_song_and_lower_volume(self):
        actions = self._actions("切换下一首歌并且声音降低")

        self.assertEqual([action.action for action in actions], ["next", "volume_down"])

    def test_keeps_natural_order_for_volume_set_then_next(self):
        actions = self._actions("声音调到30然后换一首")

        self.assertEqual([action.action for action in actions], ["volume_set", "next"])
        self.assertEqual(actions[0].value, 30)

    def test_understands_ordinal_song_selection(self):
        samples = ["换第二首", "切到第2首", "播放第二首", "跳到第二首"]
        for sample in samples:
            with self.subTest(sample=sample):
                actions = self._actions(sample)

                self.assertEqual([action.action for action in actions], ["play_scene"])
                self.assertEqual(actions[0].index, 1)

    def test_understands_contextual_ordinal_item_selection(self):
        actions = self._actions("换到第二个")

        self.assertEqual([action.action for action in actions], ["play_scene"])
        self.assertEqual(actions[0].index, 1)

    def test_understands_ordinal_selection_and_volume(self):
        actions = self._actions("换2首并且小点声")

        self.assertEqual([action.action for action in actions], ["play_scene", "volume_down"])
        self.assertEqual(actions[0].index, 1)

    def test_understands_chinese_percent_volume(self):
        actions = self._actions("音量调到百分之三十")

        self.assertEqual([action.action for action in actions], ["volume_set"])
        self.assertEqual(actions[0].value, 30)

    def test_understands_scene_play_and_lower_volume(self):
        actions = self._actions("放点睡觉音乐，声音小一点")

        self.assertEqual([action.action for action in actions], ["play_scene", "volume_down"])
        self.assertEqual(actions[0].scene, "sleep")

    def test_scene_media_name_can_play_without_extra_verb(self):
        actions = self._actions("睡眠音乐")

        self.assertEqual([action.action for action in actions], ["play_scene"])
        self.assertEqual(actions[0].scene, "sleep")

    def test_long_memory_questions_do_not_trigger_music(self):
        samples = [
            "最近一次睡眠记录是什么时间？",
            "最近一次宝宝是什么状态？",
            "之前有没有危险记录？",
            "最近一次睡眠。",
            "最近想听一下睡眠记录。",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertEqual(self._actions(sample), [])

    def test_context_query_bypasses_direct_command(self):
        self.assertTrue(self.service.should_bypass_direct_command("最近一次睡眠记录是什么时间？"))
        self.assertTrue(self.service.should_bypass_direct_command("最近一次睡眠。"))
        self.assertFalse(self.service.should_bypass_direct_command("睡眠音乐"))
        self.assertFalse(self.service.should_bypass_direct_command("放点睡觉音乐"))

    def test_strips_wake_word_prefix(self):
        result = self.service.understand("小宝助手，不好听换一个，声音低点")

        self.assertEqual(result.normalized_text, "不好听换一个声音低点")
        self.assertEqual([action.action for action in result.actions], ["next", "volume_down"])


class DirectCommandExecutionTest(unittest.TestCase):
    def _assistant(self):
        from agents.voice_agent import IntegratedVoiceAssistant

        assistant = IntegratedVoiceAssistant.__new__(IntegratedVoiceAssistant)
        assistant.command_understanding = CommandUnderstandingService()
        assistant.music_default_scene = "sleep"
        assistant.master_volume = 1.0
        assistant.master_volume_step = 0.12
        assistant._master_volume_lock = threading.Lock()
        assistant.user_task_hooks = None
        assistant._log_voice_latency = lambda *args, **kwargs: None
        assistant.log = lambda message: None
        assistant.spoken = []

        async def speak_async(text, trace=None):
            assistant.spoken.append(text)

        assistant.speak_async = speak_async
        return assistant

    def test_voice_agent_executes_music_and_volume_actions(self):
        assistant = self._assistant()
        executed = []

        def command_callback(command):
            executed.append(command)
            return f"执行{command['action']}"

        assistant.command_callback = command_callback

        handled = asyncio.run(assistant._try_handle_direct_command("不好听换一个，声音低点"))

        self.assertTrue(handled)
        self.assertEqual([command["action"] for command in executed], ["next"])
        self.assertLess(assistant.master_volume, 1.0)
        self.assertEqual(len(assistant.spoken), 1)
        self.assertIn("执行next", assistant.spoken[0])
        self.assertIn("系统提示音量低一些", assistant.spoken[0])

    def test_voice_agent_executes_ordinal_music_and_volume_actions(self):
        assistant = self._assistant()
        executed = []

        def command_callback(command):
            executed.append(command)
            return f"执行{command['action']}"

        assistant.command_callback = command_callback

        handled = asyncio.run(assistant._try_handle_direct_command("换第二首并且小点声"))

        self.assertTrue(handled)
        self.assertEqual([command["action"] for command in executed], ["play_scene"])
        self.assertEqual(executed[0]["index"], 1)
        self.assertLess(assistant.master_volume, 1.0)
        self.assertIn("系统提示音量低一些", assistant.spoken[0])

    def test_voice_agent_does_not_call_music_fallback_for_context_query(self):
        assistant = self._assistant()
        executed = []
        assistant.command_callback = lambda command: executed.append(command) or "不应该执行"

        handled = asyncio.run(assistant._try_handle_direct_command("最近一次睡眠记录是什么时间？"))

        self.assertFalse(handled)
        self.assertEqual(executed, [])


class LegacyMusicParserTest(unittest.TestCase):
    def test_context_queries_do_not_trigger_scene_music(self):
        from services.music.voice_control import parse_music_command

        samples = [
            "最近一次睡眠记录是什么时间？",
            "最近一次睡眠。",
            "之前有没有危险记录？",
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertEqual(parse_music_command(sample, "sleep")["action"], "unknown")

    def test_explicit_sleep_music_still_plays(self):
        from services.music.voice_control import parse_music_command

        parsed = parse_music_command("放点睡觉音乐", "sleep")

        self.assertEqual(parsed["action"], "play_scene")
        self.assertEqual(parsed["scene"], "sleep")


if __name__ == "__main__":
    unittest.main()
