import asyncio
import threading
import unittest

from services.audio import CommandUnderstandingService, VoiceIdentityCommandService


class VoiceIdentityCommandServiceTest(unittest.TestCase):
    def setUp(self):
        self.service = VoiceIdentityCommandService()

    def assert_identity(self, text, identity_id):
        intent = self.service.detect(text)
        self.assertIsNotNone(intent, text)
        self.assertEqual(intent.identity_id, identity_id, text)

    def test_understands_father_voice_synonyms(self):
        for text in (
            "切换为父亲音色",
            "换成爸爸的声音",
            "改用老爸声线",
            "使用爹地说话",
            "爸爸音色",
        ):
            with self.subTest(text=text):
                self.assert_identity(text, "father")

    def test_understands_mother_voice_synonyms(self):
        for text in (
            "切换成母亲音色",
            "换为妈妈声音",
            "用妈咪说话",
            "改成老妈的声线",
            "母亲音色",
        ):
            with self.subTest(text=text):
                self.assert_identity(text, "mother")

    def test_understands_nanny_voice_synonyms(self):
        for text in (
            "切换到保姆音色",
            "换成智能保姆",
            "使用保姆阿姨的声音",
            "改用育儿嫂角色",
            "保姆音色",
        ):
            with self.subTest(text=text):
                self.assert_identity(text, "nanny")

    def test_tolerates_one_character_asr_errors(self):
        samples = (
            ("切换为父琴音色", "father"),
            ("切换为母琴音色", "mother"),
        )
        for text, identity_id in samples:
            with self.subTest(text=text):
                intent = self.service.detect(text)
                self.assertIsNotNone(intent)
                self.assertEqual(intent.identity_id, identity_id)
                self.assertTrue(intent.fuzzy)

    def test_does_not_switch_without_control_intent(self):
        for text in (
            "爸爸什么时候回来",
            "爸爸什么时候回来，声音小点",
            "妈妈讲个故事",
            "保姆今天辛苦了",
            "换下一首",
            "换个声音",
        ):
            with self.subTest(text=text):
                self.assertIsNone(self.service.detect(text))

    def test_merges_configured_aliases(self):
        service = VoiceIdentityCommandService.from_config(
            {
                "switch_commands": ["转换成"],
                "identity_keywords": {"father": ["父王"]},
            }
        )

        intent = service.detect("转换成父王音色")

        self.assertIsNotNone(intent)
        self.assertEqual(intent.identity_id, "father")

    def test_command_understanding_keeps_identity_and_volume_intents(self):
        understanding = CommandUnderstandingService(identity_command_service=self.service)

        result = understanding.understand("切换成妈妈音色并把声音调低")

        self.assertEqual([action.action for action in result.actions], ["switch_identity", "volume_down"])
        self.assertEqual(result.actions[0].target, "mother")
        self.assertEqual(result.actions[0].domain, "identity")


class VoiceIdentityCommandIntegrationTest(unittest.TestCase):
    def _assistant(self):
        from agents.voice_agent import IntegratedVoiceAssistant

        assistant = IntegratedVoiceAssistant.__new__(IntegratedVoiceAssistant)
        assistant.identity_command_service = VoiceIdentityCommandService()
        assistant.identities = {
            "nanny": {"name": "智能保姆", "voice_id": "001", "system_prompt": "nanny"},
            "mother": {"name": "母亲", "voice_id": "longxiaoxia", "system_prompt": "mother"},
            "father": {"name": "父亲", "voice_id": "father-voice", "system_prompt": "father"},
        }
        assistant.current_identity_id = "nanny"
        assistant.current_identity_name = "智能保姆"
        assistant.current_voice_id = "001"
        assistant.current_system_prompt = "nanny"
        assistant.target_voice = "001"
        assistant.command_understanding = CommandUnderstandingService(
            identity_command_service=assistant.identity_command_service
        )
        assistant.music_default_scene = "sleep"
        assistant.master_volume = 1.0
        assistant.master_volume_step = 0.12
        assistant._master_volume_lock = threading.Lock()
        assistant.user_task_hooks = None
        assistant.command_callback = None
        assistant._log_voice_latency = lambda *args, **kwargs: None
        assistant.log = lambda message: None
        assistant.notified = []
        assistant.identity_switch_notify = assistant.notified.append
        assistant.spoken = []

        async def speak_async(text, trace=None):
            assistant.spoken.append(text)

        assistant.speak_async = speak_async
        return assistant

    def test_direct_command_path_switches_voice_and_notifies_ui(self):
        assistant = self._assistant()

        handled = asyncio.run(assistant._try_handle_direct_command("切换为父亲音色并且声音低点"))

        self.assertTrue(handled)
        self.assertEqual(assistant.current_identity_id, "father")
        self.assertEqual(assistant.current_voice_id, "father-voice")
        self.assertEqual(assistant.notified, ["father"])
        self.assertLess(assistant.master_volume, 1.0)
        self.assertEqual(len(assistant.spoken), 1)
        self.assertIn("已切换为父亲音色", assistant.spoken[0])
        self.assertIn("系统提示音量低一些", assistant.spoken[0])

    def test_fuzzy_mother_command_switches_voice(self):
        assistant = self._assistant()

        handled = asyncio.run(assistant._try_handle_direct_command("换成母琴声音"))

        self.assertTrue(handled)
        self.assertEqual(assistant.current_identity_id, "mother")
        self.assertEqual(assistant.notified, ["mother"])


if __name__ == "__main__":
    unittest.main()
