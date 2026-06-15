import subprocess
import unittest

from services.audio.hdmi_keepalive import HdmiAudioKeepAliveService


class FakeRunner:
    def __init__(self):
        self.commands = []

    def __call__(self, command):
        command = tuple(command)
        self.commands.append(command)
        if command == ("pactl", "list", "short", "sinks"):
            output = "3\talsa_output.platform-hdmi-sound.stereo-fallback\tmodule-alsa-card.c\n"
        elif command == ("pactl", "list", "short", "modules"):
            output = "16\tmodule-suspend-on-idle\n"
        elif command[:3] == ("pactl", "load-module", "module-suspend-on-idle"):
            output = "19\n"
        else:
            output = ""
        return subprocess.CompletedProcess(command, 0, output, "")


class HdmiAudioKeepAliveServiceTest(unittest.TestCase):
    def test_disables_suspend_and_restores_it(self):
        runner = FakeRunner()
        logs = []
        service = HdmiAudioKeepAliveService.from_app_config(
            {
                "audio_output": {
                    "keep_hdmi_active": True,
                    "hdmi_sink_keyword": "hdmi",
                    "restore_suspend_on_stop": True,
                }
            },
            log_callback=logs.append,
            command_runner=runner,
        )

        self.assertTrue(service.start())
        service.stop()

        self.assertIn(("pactl", "unload-module", "16"), runner.commands)
        self.assertIn(
            (
                "pactl",
                "suspend-sink",
                "alsa_output.platform-hdmi-sound.stereo-fallback",
                "0",
            ),
            runner.commands,
        )
        self.assertIn(
            ("pactl", "load-module", "module-suspend-on-idle"),
            runner.commands,
        )
        self.assertTrue(any("防止首次播报导致屏幕闪黑" in message for message in logs))

    def test_skips_when_disabled(self):
        runner = FakeRunner()
        service = HdmiAudioKeepAliveService.from_app_config(
            {"audio_output": {"keep_hdmi_active": False}},
            command_runner=runner,
        )

        self.assertFalse(service.start())
        self.assertEqual(runner.commands, [])


if __name__ == "__main__":
    unittest.main()
