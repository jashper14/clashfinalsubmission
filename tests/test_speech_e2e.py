"""Real audio -> offline ASR -> controller -> simulated game.

Uses macOS `say` to synthesize speech; skipped where that or the Vosk model
is unavailable.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from crvc.config import DEFAULT_MODEL_DIR, Config
from crvc.controller import Controller, EventBus
from crvc.devices import SimDevice
from crvc.parser import grammar_vocabulary
from crvc.sim import Simulator
from crvc.vision import HandReader

pytestmark = pytest.mark.skipif(
    not shutil.which("say") or not Path(DEFAULT_MODEL_DIR).exists(),
    reason="needs macOS `say` and the Vosk model (python -m crvc download-model)",
)


@pytest.fixture(scope="module")
def recognizer():
    from crvc.speech import Recognizer

    return Recognizer(str(DEFAULT_MODEL_DIR), grammar_vocabulary())


def _say(tmp_path, text) -> str:
    out = tmp_path / "u.wav"
    subprocess.run(["say", "-o", str(out), "--data-format=LEI16@16000", f"[[slnc 300]] {text}"], check=True)
    return str(out)


def _controller(tmp_path):
    sim = Simulator(start_elixir=10)
    reader = HandReader(tmp_path / "tpl")
    for card in sim.deck:
        reader.learn(sim._faces[card.key], card)
    cfg = Config(backend="sim", tap_delay_s=0.0, poll_interval_s=0.01)
    ctrl = Controller(cfg, SimDevice(sim), reader, EventBus(), verbose=False)
    ctrl.start()
    ctrl.wait_snapshot_after(0, 2.0)
    return ctrl, sim


def test_spoken_scenario_with_early_fire(tmp_path, recognizer):
    from crvc.speech import stream_wav

    ctrl, sim = _controller(tmp_path)
    try:
        wav = _say(tmp_path, "Drop Valkyrie in the middle, then Fireball the right bridge.")
        stream_wav(recognizer, wav, lambda u: ctrl.submit_text(u.text, u.speech_end, u.heard_at, u.utt_id),
                   ctrl.submit_partial, realtime=True)
        assert ctrl.wait_idle(5)
        assert [d.card.name for d in sim.played] == ["Valkyrie", "Fireball"]
        assert not sim.rejected
        done = [h for h in ctrl.history if h["status"] == "done"]
        assert len(done) == 2
        # Valkyrie must have been played while the sentence was still being spoken
        assert done[0]["early"] is True
        assert done[0].get("ahead_ms", 0) > 0
    finally:
        ctrl.stop()


def test_spoken_commands_recognized(tmp_path, recognizer):
    from crvc.parser import CommandParser
    from crvc.speech import transcribe_wav

    p = CommandParser()
    cases = {
        "Hog rider left bridge": ("Hog Rider", "bridge"),
        "Lightning their king": ("Lightning", "king"),
        "Zap my right tower": ("Zap", "tower"),
        "Spell their king": ("[spell]", "king"),
        "Golem behind the king": ("Golem", "back"),
    }
    for said, (who, feature) in cases.items():
        text = " ".join(u.text for u in transcribe_wav(recognizer, _say(tmp_path, said)))
        c = p.parse(text)[0]
        assert c.kind == "play", (said, text)
        assert (c.card.name if c.card else f"[{c.role}]") == who, (said, text)
        assert c.location.feature == feature, (said, text)
