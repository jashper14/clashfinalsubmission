"""Offline text-to-speech into 16 kHz mono WAV files, used by `bench`, `demo`
and the real-audio tests.

* macOS: the built-in `say` command.
* Windows: the built-in System.Speech synthesizer (SAPI), run through PowerShell.

Text and output path are passed to PowerShell through environment variables,
never pasted into the script, so a phrase cannot inject commands.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

_SAPI_SCRIPT = (
    "Add-Type -AssemblyName System.Speech;"
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,"
    " [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono);"
    "if ($env:CRVC_TTS_VOICE) { $s.SelectVoice($env:CRVC_TTS_VOICE) };"
    "$s.SetOutputToWaveFile($env:CRVC_TTS_OUT, $f);"
    "$s.Speak($env:CRVC_TTS_TEXT);"
    "$s.Dispose()"
)


def _powershell() -> str | None:
    if sys.platform != "win32":
        return None
    return shutil.which("powershell") or shutil.which("pwsh")


def available() -> bool:
    """True if this machine can synthesize speech offline."""
    return bool(shutil.which("say") or (_powershell() and voices()))


@lru_cache(maxsize=1)
def voices() -> list[str]:
    """Installed offline voices (Windows), or [] to use the system default."""
    ps = _powershell()
    if not ps or shutil.which("say"):
        return []
    script = ("Add-Type -AssemblyName System.Speech;"
              "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() |"
              " Where-Object { $_.Enabled } | ForEach-Object { $_.VoiceInfo.Name }")
    try:
        res = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [v.strip() for v in res.stdout.splitlines() if v.strip()]


def speak_to_wav(text: str, out: str | Path, voice: str | None = None, timeout_s: float = 30.0) -> Path:
    """Write ``text`` as 16 kHz, mono, 16-bit PCM speech to ``out``."""
    out = Path(out)
    if shutil.which("say"):
        cmd = ["say", "-o", str(out), "--data-format=LEI16@16000"] + (["-v", voice] if voice else [])
        subprocess.run(cmd + [f"[[slnc 300]] {text}"], check=True, timeout=timeout_s)
        return out
    ps = _powershell()
    if ps:
        env = {**os.environ, "CRVC_TTS_TEXT": text, "CRVC_TTS_OUT": str(out.resolve()), "CRVC_TTS_VOICE": voice or ""}
        subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", _SAPI_SCRIPT],
                       check=True, timeout=timeout_s, env=env, capture_output=True)
        return out
    raise RuntimeError("no offline speech synthesizer: needs macOS `say` or Windows PowerShell")


def play(path: str | Path) -> subprocess.Popen | None:
    """Play a WAV through the speakers without blocking (best effort)."""
    if shutil.which("afplay"):
        return subprocess.Popen(["afplay", str(path)])
    if sys.platform == "win32":
        import threading
        import winsound

        threading.Thread(target=winsound.PlaySound, args=(str(path), winsound.SND_FILENAME), daemon=True).start()
    return None
