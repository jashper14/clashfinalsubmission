"""Reproducible voice-accuracy benchmark in crowd noise: `python -m crvc bench --noise`.

Each test phrase is synthesized offline (every installed voice), mixed with
artificial hall noise at several signal-to-noise ratios, sent through the
same noise gate and decoder used live, and parsed.  A phrase counts as
correct only if the card, the placement and the lane all match.

The noise is synthetic (pink noise plus overlapping "babble" made from other
phrases), so these numbers compare settings and versions; they are not a
measurement of a real hall or a real human voice.
"""

from __future__ import annotations

import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import tts
from .cards import Card, get_card
from .parser import CommandParser, grammar_phrases
from .speech import BLOCK, SAMPLE_RATE, NoiseGate, Recognizer, StreamDecoder, block_db

SNRS: tuple[float | None, ...] = (None, 15.0, 10.0, 5.0, 0.0)  # None = clean
PLACEMENTS = [("left bridge", "bridge", "left"), ("right bridge", "bridge", "right"),
              ("left attack", "attack", "left"), ("right defence", "defence", "right")]
CONTROLS = {"cancel": "cancel", "again": "repeat", "pause": "pause", "resume": "resume",
            "suggest": "suggest", "confirm": "confirm", "battle": "battle"}


@dataclass
class Case:
    text: str
    kind: str  # "play" or a control kind
    want: tuple | None  # (card name, feature, lateral) for plays


def spoken(card: Card) -> str:
    """How a player says the card (a synthesizer would spell out "P.E.K.K.A")."""
    return card.name.replace("P.E.K.K.A", "Pekka").replace(".", "")


def cases(deck: list[Card]) -> list[Case]:
    out = []
    for i, card in enumerate(deck):
        for j in (i % len(PLACEMENTS), (i + 2) % len(PLACEMENTS)):
            words, feature, lateral = PLACEMENTS[j]
            out.append(Case(f"{spoken(card)} {words}", "play", (card.name, feature, lateral)))
    out += [Case(text, kind, None) for text, kind in CONTROLS.items()]
    return out


def _read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        return np.frombuffer(wf.readframes(wf.getnframes()), np.int16).astype(np.float32)


def _pink(n: int, rng: np.random.Generator) -> np.ndarray:
    spec = np.fft.rfft(rng.standard_normal(n))
    spec /= np.sqrt(np.arange(1, len(spec) + 1))
    x = np.fft.irfft(spec, n)
    return x / (np.sqrt(np.mean(x * x)) + 1e-9)


def _rms(x: np.ndarray) -> float:
    loud = x[np.abs(x) > 0.02 * (np.abs(x).max() + 1e-9)]
    return float(np.sqrt(np.mean(loud * loud))) if len(loud) else 1.0


def mix(voice: np.ndarray, others: list[np.ndarray], snr_db: float | None, seed: int) -> np.ndarray:
    """Voice with 0.6 s of lead-in and 0.6 s of tail, plus crowd noise at ``snr_db``."""
    pad = np.zeros(int(0.6 * SAMPLE_RATE), np.float32)
    x = np.concatenate([pad, voice, pad])
    if snr_db is None:
        return x
    rng = np.random.default_rng(seed)
    babble = np.zeros_like(x)
    for o in others:  # several other people talking at once
        start = int(rng.integers(0, max(1, len(x) - len(o)))) if len(o) < len(x) else 0
        seg = o[:len(x) - start]
        babble[start:start + len(seg)] += seg / _rms(o)
    noise = _pink(len(x), rng) + babble / max(1, len(others)) * 1.5
    noise /= np.sqrt(np.mean(noise * noise)) + 1e-9
    return x + noise * _rms(voice) * 10 ** (-snr_db / 20)


def decode(rec: Recognizer, pcm: np.ndarray, voice_db: float | None) -> str:
    """Run the live path (noise gate -> streaming decoder) over one clip."""
    gate = NoiseGate(voice_db)
    texts: list[str] = []
    dec = StreamDecoder(rec, lambda u: texts.append(u.text))
    data = np.clip(pcm, -32768, 32767).astype(np.int16)
    for i in range(0, len(data), BLOCK):
        chunk = gate.process(data[i:i + BLOCK].tobytes())
        if chunk:
            dec.feed(chunk, now=i / SAMPLE_RATE)
    dec.flush()
    return " ".join(texts)


def correct(parser: CommandParser, case: Case, text: str) -> bool:
    cmds = parser.parse(text) if text else []
    if case.kind != "play":
        return bool(cmds) and cmds[0].kind == case.kind
    plays = [c for c in cmds if c.kind == "play" and c.card]
    return len(plays) == 1 and (plays[0].card.name, plays[0].location.feature, plays[0].location.lateral) == case.want


def run(model_dir: str, deck_names: list[str], snrs=SNRS, out=print) -> dict[str, list[float]]:
    """Returns {"cards": [accuracy per SNR], "controls": [...]} and prints a table."""
    deck = [get_card(n) for n in deck_names]
    parser = CommandParser(deck=deck_names)
    rec = Recognizer(model_dir, grammar_phrases(deck))
    voices = tts.voices() or [None]
    all_cases = cases(deck)
    with tempfile.TemporaryDirectory() as tmp:
        clips = []
        for v_i, voice in enumerate(voices):
            for c_i, case in enumerate(all_cases):
                path = Path(tmp) / f"{v_i}_{c_i}.wav"
                tts.speak_to_wav(case.text, path, voice=voice)
                clips.append((case, _read(path)))
    scores: dict[str, list[float]] = {"cards": [], "controls": []}
    for snr in snrs:
        hits = {"cards": [0, 0], "controls": [0, 0]}
        for k, (case, pcm) in enumerate(clips):
            others = [clips[(k + d) % len(clips)][1] for d in (3, 7, 11)]
            noisy = mix(pcm, others, snr, seed=k)
            level = float(np.percentile([block_db(pcm[i:i + BLOCK] / 32768) for i in range(0, len(pcm) - BLOCK, BLOCK)], 85))
            ok = correct(parser, case, decode(rec, noisy, level))
            group = "cards" if case.kind == "play" else "controls"
            hits[group][0] += ok
            hits[group][1] += 1
        for g in scores:
            scores[g].append(hits[g][0] / max(1, hits[g][1]))
    labels = ["clean" if s is None else f"{s:g} dB" for s in snrs]
    n_cards = sum(1 for c in all_cases if c.kind == "play") * len(voices)
    n_ctrl = sum(1 for c in all_cases if c.kind != "play") * len(voices)
    out(f"Voices: {', '.join(v or 'default' for v in voices)}   deck: {', '.join(deck_names)}")
    out("SNR                " + "".join(f"{lab:>9}" for lab in labels))
    out(f"card commands ({n_cards:>3})" + "".join(f"{a:>9.1%}" for a in scores["cards"]))
    out(f"control words ({n_ctrl:>3})" + "".join(f"{a:>9.1%}" for a in scores["controls"]))
    return scores
