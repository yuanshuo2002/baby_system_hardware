import base64
import platform
import subprocess
import threading


_SPEAK_LOCK = threading.Lock()


def speak_text_locally(text: str, log_func=None, rate: int = 0, volume: int = 90) -> bool:
    """Use the operating system's local TTS as a fallback when remote TTS fails."""
    text = (text or "").strip()
    if not text:
        return False

    if platform.system().lower() == "windows" and _speak_windows_sapi(text, log_func, rate=rate, volume=volume):
        return True

    try:
        import pyttsx3  # type: ignore

        with _SPEAK_LOCK:
            engine = pyttsx3.init()
            engine.setProperty("rate", 170)
            engine.setProperty("volume", max(0.0, min(1.0, volume / 100.0)))
            engine.say(text)
            engine.runAndWait()
        return True
    except Exception as e:
        if log_func:
            log_func(f"本地TTS兜底失败: {e}")
        return False


def _speak_windows_sapi(text: str, log_func=None, rate: int = 0, volume: int = 90) -> bool:
    encoded_text = base64.b64encode(text.encode("utf-8")).decode("ascii")
    command = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$voice = $s.GetInstalledVoices() | Where-Object { "
        "$_.Enabled -and ($_.VoiceInfo.Culture.Name -like 'zh*' -or $_.VoiceInfo.Name -match 'Huihui|Yaoyao|Kangkang|Hanhan') "
        "} | Select-Object -First 1; "
        "if ($voice) { $s.SelectVoice($voice.VoiceInfo.Name) }; "
        f"$s.Rate = {int(rate)}; "
        f"$s.Volume = {max(0, min(100, int(volume)))}; "
        "$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"
        f"{encoded_text}"
        "')); "
        "$s.Speak($text)"
    )
    try:
        with _SPEAK_LOCK:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command", command],
                text=True,
                capture_output=True,
                timeout=max(8, min(60, len(text) // 3 + 8)),
            )
        if result.returncode == 0:
            return True
        if log_func:
            log_func(f"Windows本地TTS失败: {result.stderr.strip() or result.stdout.strip()}")
    except Exception as e:
        if log_func:
            log_func(f"Windows本地TTS异常: {e}")
    return False
