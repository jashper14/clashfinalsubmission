"""Offline speech recognition with Vosk, constrained to Clash Royale vocabulary.

Restricting the recognizer to a small grammar (card names, locations, numbers)
makes it both faster and far more accurate than open dictation, and it runs
fully on-device - no cloud round trip.
"""

from __future__ import annotations

import itertools
import json
import queue
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SAMPLE_RATE = 16000
BLOCK = 800  # 50 ms of audio per callback

MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"


@dataclass
class Utterance:
    text: str
    heard_at: float  # wall clock (perf_counter) when the final result arrived
    speech_end: float | None  # estimated perf_counter when the speaker stopped
    confidence: float
    utt_id: int | None = None


def _load_model(model_dir: str):
    import vosk

    vosk.SetLogLevel(-1)
    path = Path(model_dir)
    if not (path / "am").exists() and not (path / "conf").exists():
        raise FileNotFoundError(
            f"Vosk model not found at {path}. Run: python -m crvc download-model"
        )
    return vosk.Model(str(path))


def _model_words(model_dir: str) -> set[str] | None:
    for cand in (Path(model_dir) / "graph" / "words.txt", Path(model_dir) / "words.txt"):
        if cand.exists():
            return {line.split()[0] for line in cand.read_text(errors="ignore").splitlines() if line.strip()}
    return None


def build_grammar(model_dir: str, vocabulary: list[str]) -> tuple[list[str], list[str]]:
    """Returns (grammar, words_missing_from_model)."""
    known = _model_words(model_dir)
    if known is None:
        return vocabulary + ["[unk]"], []
    kept = [w for w in vocabulary if w in known]
    missing = [w for w in vocabulary if w not in known]
    return kept + ["[unk]"], missing


def _probe_missing_words(model, grammar: list[str]) -> list[str]:
    """Vosk only *logs* grammar words that are not in the model's lexicon, so
    capture its stderr once to learn which words to drop."""
    import os
    import re
    import tempfile

    import vosk

    vosk.SetLogLevel(0)  # warnings must be on for the probe
    sys_fd = 2
    saved = os.dup(sys_fd)
    with tempfile.TemporaryFile(mode="w+b") as tmp:
        try:
            os.dup2(tmp.fileno(), sys_fd)
            vosk.KaldiRecognizer(model, SAMPLE_RATE, json.dumps(grammar))
        finally:
            os.dup2(saved, sys_fd)
            os.close(saved)
            vosk.SetLogLevel(-1)
        tmp.seek(0)
        log = tmp.read().decode(errors="ignore")
    return re.findall(r"missing in vocabulary: '([^']+)'", log)


class Recognizer:
    def __init__(self, model_dir: str, vocabulary: list[str]):
        import vosk

        self.model = _load_model(model_dir)
        grammar, missing = build_grammar(model_dir, vocabulary)
        try:
            probed = set(_probe_missing_words(self.model, grammar))
        except Exception:
            probed = set()
        self.missing = sorted(set(missing) | probed)
        self.grammar = [w for w in grammar if w not in probed]
        self._vosk = vosk

    def new(self):
        rec = self._vosk.KaldiRecognizer(self.model, SAMPLE_RATE, json.dumps(self.grammar))
        rec.SetWords(True)
        # Shorter end-of-speech detection = faster reactions (newer Vosk only)
        try:
            rec.SetEndpointerDelays(5.0, 0.3, 10.0)
        except Exception:
            pass
        return rec


def _parse_result(raw: str, t_stream0: float, heard_at: float) -> Utterance | None:
    res = json.loads(raw)
    text = " ".join(w for w in res.get("text", "").split() if w != "[unk]").strip()
    if not text:
        return None
    words = res.get("result") or []
    end = t_stream0 + words[-1]["end"] if words else None
    conf = sum(w.get("conf", 1.0) for w in words) / len(words) if words else 1.0
    return Utterance(text, heard_at, end, conf)


_UTT_IDS = itertools.count(1)  # globally unique utterance ids


class StreamDecoder:
    """Feeds audio chunks to Vosk and reports partial/final results with
    utterance ids.  Shared by the microphone and by WAV streaming, so tests
    exercise exactly the code path used live."""

    def __init__(self, recognizer: Recognizer, on_utterance: Callable[[Utterance], None],
                 on_partial: Callable[[str, int], None] | None = None):
        self.rec = recognizer.new()
        self.on_utterance = on_utterance
        self.on_partial = on_partial
        self.t0: float | None = None
        self.fed = 0
        self.utt_id = next(_UTT_IDS)
        self.last_partial = ""

    def feed(self, data: bytes, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        n = len(data) // 2
        if self.t0 is None:
            self.t0 = now - n / SAMPLE_RATE
        self.fed += n
        # anchor recognizer time to wall time; keep the earliest estimate
        self.t0 = min(self.t0, now - self.fed / SAMPLE_RATE)
        if self.rec.AcceptWaveform(data):
            self._final(self.rec.Result())
        elif self.on_partial:
            p = json.loads(self.rec.PartialResult()).get("partial", "")
            p = " ".join(w for w in p.split() if w != "[unk]")
            if p and p != self.last_partial:
                self.last_partial = p
                self.on_partial(p, self.utt_id)

    def flush(self) -> None:
        self._final(self.rec.FinalResult())

    def _final(self, raw: str) -> None:
        utt = _parse_result(raw, self.t0 or time.perf_counter(), time.perf_counter())
        if utt:
            utt.utt_id = self.utt_id
            self.on_utterance(utt)
        if utt or self.last_partial:
            self.utt_id = next(_UTT_IDS)
        self.last_partial = ""


class MicListener:
    """Streams the microphone into Vosk on a background thread."""

    def __init__(self, recognizer: Recognizer, on_utterance: Callable[[Utterance], None],
                 on_partial: Callable[[str, int], None] | None = None, device=None):
        self.recognizer = recognizer
        self.on_utterance = on_utterance
        self.on_partial = on_partial
        self.device = device
        self._q: queue.Queue[bytes] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.muted = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="mic", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _run(self) -> None:
        import sounddevice as sd

        dec = StreamDecoder(self.recognizer, self.on_utterance, self.on_partial)

        def cb(indata, frames, t, status):
            self._q.put(bytes(indata))

        with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=BLOCK, dtype="int16",
                               channels=1, callback=cb, device=self.device):
            while not self._stop.is_set():
                try:
                    data = self._q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if not self.muted:
                    dec.feed(data)


def stream_wav(recognizer: Recognizer, path: str, on_utterance, on_partial=None, realtime: bool = True,
               tail_silence_s: float = 1.0) -> None:
    """Play a 16 kHz mono WAV through the live decoder, optionally at real
    speed (as if spoken into the mic), followed by some silence."""
    with wave.open(path, "rb") as wf:
        if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != SAMPLE_RATE:
            raise ValueError("WAV must be 16 kHz, mono, 16-bit PCM")
        frames = wf.readframes(wf.getnframes())
    frames += b"\x00\x00" * int(SAMPLE_RATE * tail_silence_s)
    dec = StreamDecoder(recognizer, on_utterance, on_partial)
    step = BLOCK * 2
    start = time.perf_counter()
    for k, off in enumerate(range(0, len(frames), step)):
        if realtime:
            due = start + (k + 1) * BLOCK / SAMPLE_RATE  # chunk is available once recorded
            delay = due - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
        dec.feed(frames[off:off + step])
    dec.flush()


def transcribe_wav(recognizer: Recognizer, path: str) -> list[Utterance]:
    """Decode a 16 kHz mono 16-bit WAV file as fast as possible (final results only)."""
    out: list[Utterance] = []
    stream_wav(recognizer, path, out.append, None, realtime=False, tail_silence_s=0.0)
    return out


def download_model(dest_dir: Path) -> Path:
    import io
    import urllib.request
    import zipfile

    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / "vosk-model-small-en-us-0.15"
    if target.exists():
        return target
    print(f"Downloading {MODEL_URL} (~40 MB)...")
    with urllib.request.urlopen(MODEL_URL) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(dest_dir)
    return target
