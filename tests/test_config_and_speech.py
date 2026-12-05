"""Config validation, the noise gate, microphone failures, offline TTS and the
noise benchmark helpers."""

import json
import sys
import types

import numpy as np
import pytest

from crvc import tts
from crvc.__main__ import main
from crvc.benchmark import Case, cases, correct, mix, spoken
from crvc.cards import get_card
from crvc.config import SLOW_SPEECH_PAUSE_S, Config, ConfigError
from crvc.parser import CommandParser
from crvc.speech import BLOCK, VOICE_MARGIN_DB, MicListener, NoiseGate


# ----------------------------------------------------------------- config
def write(tmp_path, data):
    p = tmp_path / "config.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data))
    return p


def test_defaults_are_valid():
    assert Config().validate().backend == "sim"


def test_missing_file_gives_defaults(tmp_path):
    assert Config.load(tmp_path / "none.json") == Config()


def test_round_trip(tmp_path):
    cfg = Config(backend="adb", deck=["Knight"], stable_partial_s=0.5)
    path = cfg.save(tmp_path / "c.json")
    assert Config.load(path) == cfg


def test_unknown_keys_are_ignored(tmp_path):
    assert Config.load(write(tmp_path, {"backend": "window", "colour": "blue"})).backend == "window"


@pytest.mark.parametrize("data,word", [
    ("{broken", "JSON"),
    ("[1, 2]", "object"),
    ({"backend": "cloud"}, "backend"),
    ({"tap_mode": "swipe"}, "tap_mode"),
    ({"stable_partial_s": -1}, "stable_partial_s"),
    ({"stable_partial_s": "fast"}, "stable_partial_s"),
    ({"overlay_port": 80}, "overlay_port"),
    ({"match_threshold": True}, "match_threshold"),
    ({"deck": "hog, valk"}, "deck"),
    ({"macros": {"pig push": 3}}, "macros"),
    ({"battle_button": [1.5, 0.5]}, "battle_button"),
    ({"window_region": [0, 0, -5, 10]}, "window_region"),
    ({"cr_api_base": "http://api.clashroyale.com/v1"}, "https"),
    ({"layout": {"width": 10}}, "layout"),
])
def test_bad_values_are_rejected_with_a_clear_message(tmp_path, data, word):
    with pytest.raises(ConfigError, match=word):
        Config.load(write(tmp_path, data))


def test_cli_reports_config_problems_instead_of_crashing(tmp_path, capsys):
    p = write(tmp_path, {"backend": "cloud"})
    assert main(["--config", str(p), "deck"]) == 2
    assert "config problem" in capsys.readouterr().err


def test_slow_speech_option(tmp_path):
    from crvc.__main__ import _cfg

    args = types.SimpleNamespace(config=str(tmp_path / "none.json"), backend=None, slow_speech=True, pause=None)
    assert _cfg(args).stable_partial_s == SLOW_SPEECH_PAUSE_S
    args.pause = 1.2
    assert _cfg(args).stable_partial_s == 1.2
    args.pause = 99
    with pytest.raises(ConfigError):
        _cfg(args)


# ------------------------------------------------------------- noise gate
def tone(db: float, n: int = BLOCK) -> bytes:
    amp = 10 ** (db / 20) * np.sqrt(2) * 32768
    x = amp * np.sin(np.arange(n) * 2 * np.pi * 300 / 16000)
    return np.clip(x, -32768, 32767).astype(np.int16).tobytes()


def test_gate_drops_quiet_crowd_and_passes_the_player():
    g = NoiseGate(voice_db=-20)
    assert g.min_db == -20 - VOICE_MARGIN_DB
    for _ in range(30):  # steady crowd 15 dB below the player
        out = g.process(tone(-35))
        assert out == b"" or not any(out)  # held back or zeros, never crowd audio
    out = g.process(tone(-20))
    assert len(out) > BLOCK * 2 and any(out)  # opens and releases the pre-roll


def test_gate_keeps_word_onsets_and_tails():
    g = NoiseGate(voice_db=-20)
    for _ in range(10):
        g.process(tone(-70))
    out = g.process(tone(-18))
    assert len(out) == (NoiseGate.PREROLL + 1) * BLOCK * 2  # soft onset before the loud block survives
    tail = [g.process(tone(-70)) for _ in range(NoiseGate.HANGOVER - 1)]
    assert all(len(t) == BLOCK * 2 for t in tail)  # hangover: the end of the word is not clipped


def test_gate_without_calibration_follows_the_noise_floor():
    g = NoiseGate()
    for _ in range(40):
        g.process(tone(-50))
    assert g.process(tone(-25))  # clearly louder than the floor


# ------------------------------------------------------------ microphone
def test_mic_failure_is_reported_not_silent(monkeypatch):
    class Broken:
        def __init__(self, *a, **k):
            raise OSError("no input device")

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(RawInputStream=Broken))
    errors = []

    class FakeRecognizer:
        def new(self):
            return types.SimpleNamespace(AcceptWaveform=lambda d: False, PartialResult=lambda: "{}")

    mic = MicListener(FakeRecognizer(), lambda u: None, on_error=errors.append)
    mic.start()
    mic._thread.join(2)
    assert not mic.alive
    assert errors and "no input device" in errors[0] and mic.error == errors[0]


# ------------------------------------------------------------ TTS / bench
def test_tts_passes_text_by_environment_not_command_line(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw.get("env", {})

    monkeypatch.setattr(tts.shutil, "which", lambda name: None if name == "say" else "powershell")
    monkeypatch.setattr(tts.sys, "platform", "win32")
    monkeypatch.setattr(tts.subprocess, "run", fake_run)
    evil = 'hog"; Remove-Item C:\\ -Recurse; "'
    tts.speak_to_wav(evil, tmp_path / "x.wav")
    assert evil not in " ".join(seen["cmd"])
    assert seen["env"]["CRVC_TTS_TEXT"] == evil


def test_benchmark_cases_and_scoring():
    deck = [get_card(n) for n in ("Valkyrie", "Fireball", "Mini P.E.K.K.A", "The Log")]
    cs = cases(deck)
    assert sum(c.kind == "play" for c in cs) == 8 and any(c.kind == "battle" for c in cs)
    assert spoken(get_card("Mini P.E.K.K.A")) == "Mini Pekka"
    p = CommandParser(deck=[c.name for c in deck])
    case = Case("Valkyrie left attack", "play", ("Valkyrie", "attack", "left"))
    assert correct(p, case, "valkyrie left attack")
    assert not correct(p, case, "valkyrie right attack")
    assert not correct(p, case, "valkyrie left attack fireball middle")  # an extra play is wrong too
    assert correct(p, Case("cancel", "cancel", None), "cancel")
    assert not correct(p, Case("cancel", "cancel", None), "")


def test_mix_hits_the_requested_snr():
    rng = np.random.default_rng(0)
    voice = rng.standard_normal(16000).astype(np.float32) * 3000
    other = rng.standard_normal(8000).astype(np.float32) * 3000
    clean = mix(voice, [other], None, 1)
    noisy = mix(voice, [other], 10.0, 1)
    noise = noisy - clean
    snr = 10 * np.log10(np.mean(voice ** 2) / np.mean(noise ** 2))
    assert abs(snr - 10.0) < 1.0
