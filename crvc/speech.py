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
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

SAMPLE_RATE = 16000
BLOCK = 800  # 50 ms of audio per callback
VOICE_MARGIN_DB = 6.0  # the gate passes sound at most this much quieter than your measured voice
ENDPOINT_DELAYS = (5.0, 0.3, 10.0)  # Vosk end-of-speech timing: shorter = faster reactions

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


def build_grammar(model, phrases: list[str]) -> tuple[list[str], list[str]]:
    """Returns (phrases the model can hear, words missing from the model)."""
    words = {w for p in phrases for w in p.split()}
    missing = {w for w in words if model.vosk_model_find_word(w) < 0}
    kept = [p for p in phrases if not missing & set(p.split())]
    return kept + ["[unk]"], sorted(missing)


def block_db(x: np.ndarray) -> float:
    """Loudness of a block of float samples (-1..1) in dB full scale."""
    return float(10 * np.log10(np.mean(x * x) + 1e-9))


class NoiseGate:
    """Silences everything clearly quieter than the player, so a crowd neither
    adds words to a command nor delays the end-of-speech detection.

    While closed, the newest PREROLL blocks are held back and released when the
    gate opens, so soft word onsets survive and no latency is added to speech."""

    PREROLL = 4
    HANGOVER = 8
    HISTORY = 160

    def __init__(self, voice_db: float | None = None, open_db: float = 4.0, below_voice_db: float = VOICE_MARGIN_DB):
        self.open_db = open_db
        self.min_db = -60.0 if voice_db is None else voice_db - below_voice_db
        self.levels: deque[float] = deque(maxlen=self.HISTORY)
        self.held: deque[bytes] = deque()
        self.hang = 0
        self.level = self.floor = -90.0

    def process(self, data: bytes) -> bytes:
        x = np.frombuffer(data, np.int16).astype(np.float32) / 32768
        self.level = block_db(x)
        self.levels.append(self.level)
        self.floor = float(np.percentile(self.levels, 25))
        if self.level > max(self.floor + self.open_db, self.min_db):
            self.hang = self.HANGOVER
        elif self.hang:
            self.hang -= 1
        self.held.append(data)
        if self.hang:
            out = b"".join(self.held)
            self.held.clear()
            return out
        if len(self.held) > self.PREROLL:
            return bytes(len(self.held.popleft()))
        return b""


class Recognizer:
    """Loads the Vosk model once and builds recognizers limited to ``phrases``."""

    def __init__(self, model_dir: str, phrases: list[str]):
        import vosk

        self.model = _load_model(model_dir)
        self.grammar, self.missing = build_grammar(self.model, phrases)
        self._vosk = vosk

    def new(self):
        """A fresh streaming recognizer (one per microphone session or WAV file)."""
        rec = self._vosk.KaldiRecognizer(self.model, SAMPLE_RATE, json.dumps(self.grammar))
        rec.SetWords(True)
        if hasattr(rec, "SetEndpointerDelays"):  # newer Vosk only
            rec.SetEndpointerDelays(*ENDPOINT_DELAYS)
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
    """Streams the microphone into Vosk on a background thread.

    If the microphone cannot be opened (unplugged, busy, no permission) the
    thread does not die silently: ``error`` is set and ``on_error`` is called
    with a readable message, so the overlay can show it."""

    def __init__(self, recognizer: Recognizer, on_utterance: Callable[[Utterance], None],
                 on_partial: Callable[[str, int], None] | None = None, device=None,
                 voice_db: float | None = None, on_error: Callable[[str], None] | None = None):
        self.gate = NoiseGate(voice_db)
        self.recognizer = recognizer
        self.on_utterance = on_utterance
        self.on_partial = on_partial
        self.on_error = on_error
        self.device = device
        self.error: str | None = None
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=200)  # 10 s of audio at most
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

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        try:
            import sounddevice as sd

            dec = StreamDecoder(self.recognizer, self.on_utterance, self.on_partial)

            def cb(indata, frames, t, status):
                try:
                    self._q.put_nowait(bytes(indata))
                except queue.Full:  # decoder fell behind: drop audio rather than lag further
                    pass

            with sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=BLOCK, dtype="int16",
                                   channels=1, callback=cb, device=self.device):
                while not self._stop.is_set():
                    try:
                        data = self._q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    if self.muted:
                        continue
                    data = self.gate.process(data)
                    if data:
                        dec.feed(data)
        except Exception as e:  # sounddevice raises PortAudioError, OSError, ValueError...
            self.error = f"microphone unavailable: {e}"
            if self.on_error:
                self.on_error(self.error)


def record_levels(seconds: float, device=None) -> np.ndarray:
    """Loudness (dB) of every 50 ms block heard by the microphone."""
    import sounddevice as sd

    x = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="int16", device=device)
    sd.wait()
    x = x[:, 0].astype(np.float32) / 32768
    return np.array([block_db(x[i:i + BLOCK]) for i in range(0, len(x) - BLOCK, BLOCK)])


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
    """Download and unpack the small English Vosk model into ``dest_dir`` (once)."""
    import io
    import urllib.request
    import zipfile

    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / "vosk-model-small-en-us-0.15"
    if target.exists():
        return target
    print(f"Downloading {MODEL_URL} (~40 MB)...")
    with urllib.request.urlopen(MODEL_URL, timeout=60) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(dest_dir)
    return target
