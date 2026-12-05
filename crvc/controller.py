"""The brain: keeps a live view of hand + elixir and executes spoken commands.

Two background threads:
  * vision loop   - screenshots the game continuously and updates the hand and
                    elixir snapshot, so when a command arrives the answer to
                    "where is Fireball?" is already known (no capture latency).
  * executor      - runs commands in order, waits for elixir when needed, and
                    taps card-slot -> arena.
"""

from __future__ import annotations

import itertools
import queue
import threading
import time
from dataclasses import asdict, dataclass, field

import cv2
import numpy as np

from .advisor import Advice, Threat, advise, find_threats
from .arena import LEFT_X, RIGHT_X, ROWS, ZONE_FEATURES, resolve
from .cards import Card, normalize_phrase
from .coach import load_history, suggest_deck
from .config import Config, Layout
from .devices import Device
from .match import MatchTracker, Play, fetch_result, label_last
from .parser import Command, CommandParser, awaits_zone_word
from .vision import ElixirReader, HandReader, HandSlot, crop

ZONE_WAIT_S = 0.4  # extra pause after "card left" so "attack" / "defence" can still follow
SLOT_COOLDOWN_S = 0.35  # a played slot shows the next card after this animation
CONFIRM_TIMEOUT_S = 1.5  # how long to watch the elixir bar for proof that a play landed
CONFIRM_TOLERANCE = 0.6  # elixir read noise allowed when checking the drop after a play
THREAT_EVERY_N_FRAMES = 3  # enemy detection is the costliest vision step; ~6 times a second is plenty
STATE_EMIT_S = 0.1  # overlay hand / elixir refresh interval
STABLE_POLL_S = 0.03  # how often the stable-partial loop checks for a pause
HISTORY_MAX = 2000  # finished plays kept in memory (the overlay and tests read the recent ones)
MAX_TAP_MARKS = 12


@dataclass
class Snapshot:
    t: float = 0.0
    frame: np.ndarray | None = None
    layout: Layout | None = None
    hand: list[HandSlot] = field(default_factory=list)
    elixir: float = 0.0
    capture_ms: float = 0.0


class EventBus:
    """Fan-out of controller events to every overlay tab (one bounded queue each)."""

    def __init__(self):
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def emit(self, kind: str, **data) -> None:
        msg = {"type": kind, "ts": time.time(), **data}
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass


@dataclass
class Job:
    id: int
    cmd: Command
    t_speech_end: float
    t_heard: float
    t_parsed: float
    group: int
    early: bool = False  # fired from a partial transcript
    utt: int | None = None


def _unfired(cmds: list[Command], fired: list[Command]) -> list[Command]:
    """Commands not yet executed early.  Matched by card, not by position: the
    final transcript may insert or drop a word the live one had."""
    left = [(c.card, c.slot, c.role) for c in fired]
    out = []
    for c in cmds:
        who = (c.card, c.slot, c.role)
        if who in left:
            left.remove(who)
        else:
            out.append(c)
    return out


ADVICE_HOLD_S = 2.5  # keep advice on screen long enough to read and confirm it
REPORT_S = 6.0  # how long a spoken "enemy tank left" stays valid


class Controller:
    """Turns parsed voice commands into taps, using a continuously refreshed
    view of the hand and elixir.  Thread-safe entry points: submit_text,
    submit_partial, cancel, start_battle, home, set_result."""

    def __init__(self, cfg: Config, device: Device, hand_reader: HandReader,
                 bus: EventBus | None = None, verbose: bool = True):
        self.cfg = cfg
        self.device = device
        self.hand = hand_reader
        self.elixir_reader = ElixirReader()
        self.parser = CommandParser(deck=cfg.deck or None, macros=cfg.macros)
        self.bus = bus or EventBus()
        self.verbose = verbose
        self.snap = Snapshot()
        self._snap_lock = threading.Lock()
        self._snap_cond = threading.Condition(self._snap_lock)
        self._jobs: queue.Queue[Job] = queue.Queue()
        self._ids = itertools.count(1)
        self._groups = itertools.count(1)
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._slot_busy_until = [0.0] * 4  # slot cycling after a play
        self._last_plays: list[Command] = []
        self.history: list[dict] = []
        self._n_submitted = 0
        self._n_finished = 0
        self._frame_no = 0
        self._last_threats: list[Threat] = []
        self.mic_live: bool | None = None
        self._fresh_after = 0.0
        self.paused = False
        self._spec: dict[int, list[Command]] = {}  # utterance -> commands already fired early
        self._partial_lock = threading.RLock()
        self._last_partial: tuple[str, int, float] | None = None
        self._finalized: set[int] = set()
        self._utt_group: dict[int, int] = {}
        self.taps: list[dict] = []
        self.advice: Advice | None = None
        self._advice_t = 0.0
        self._report: tuple[float, Threat] | None = None
        self._seen: list[Threat] = []
        self._threads: list[threading.Thread] = []
        self.phase_listeners: list = []  # called with "home" | "battle" | "over" (the mic follows this)
        self.match = MatchTracker(on_phase=self._on_phase, on_report=self._on_report)
        self.last_report: dict | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        for target, name in ((self._vision_loop, "vision"), (self._executor, "executor"),
                             (self._stable_partial_loop, "stable-partial")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self._cancel.set()
        for t in self._threads:
            t.join(timeout=2)

    def log(self, msg: str) -> None:
        if self.verbose:
            print(msg, flush=True)
        self.bus.emit("log", msg=msg)

    # --------------------------------------------------------------- vision
    def refresh(self) -> Snapshot:
        """Take a screenshot, read hand + elixir and publish the new snapshot."""
        t0 = time.perf_counter()
        frame = self.device.screenshot()
        t1 = time.perf_counter()
        layout = self.cfg.layout_for(frame.shape[1], frame.shape[0])
        hand = self.hand.read(frame, layout)
        elixir = self.elixir_reader.read(frame, layout)
        snap = Snapshot(t=t0, frame=frame, layout=layout, hand=hand, elixir=elixir,
                        capture_ms=(t1 - t0) * 1000)
        with self._snap_cond:
            self.snap = snap
            self._snap_cond.notify_all()
        return snap

    def _vision_loop(self) -> None:
        last_emit = 0.0
        frames, fps_t0, fps = 0, time.perf_counter(), 0.0
        while not self._stop.is_set():
            try:
                snap = self.refresh()
            except Exception as e:  # device hiccup - keep going
                self.log(f"capture error: {e}")
                time.sleep(0.5)
                continue
            self._update_advice(snap)
            self.match.update(sum(1 for s in snap.hand if s.card), snap.elixir)
            frames += 1
            now = time.perf_counter()
            if now - fps_t0 >= 1.0:
                fps, frames, fps_t0 = frames / (now - fps_t0), 0, now
            if now - last_emit >= STATE_EMIT_S:
                last_emit = now
                self.bus.emit(
                    "state",
                    hand=[{"card": s.card.name if s.card else None, "score": round(s.score, 2)} for s in snap.hand],
                    elixir=snap.elixir,
                    fps=round(fps, 1),
                    capture_ms=round(snap.capture_ms, 1),
                )
            time.sleep(self.cfg.poll_interval_s)

    def wait_snapshot_after(self, t: float, timeout: float) -> Snapshot:
        """Block until a snapshot newer than ``t`` exists (or ``timeout``), return the latest."""
        deadline = time.perf_counter() + timeout
        with self._snap_cond:
            while self.snap.t <= t and not self._stop.is_set():
                left = deadline - time.perf_counter()
                if left <= 0:
                    break
                self._snap_cond.wait(left)
            return self.snap

    # --------------------------------------------------------------- advice
    def _threats(self, snap: Snapshot, force: bool = False) -> list[Threat]:
        self._frame_no += 1
        if not force and self._frame_no % THREAT_EVERY_N_FRAMES:
            steady = self._last_threats
        else:
            now_seen = find_threats(snap.frame, snap.layout)
            # must be visible in two scans in a row, which drops flashes and effects
            steady = [t for t in now_seen
                      if any(abs(t.tx - p.tx) < 2 and abs(t.ty - p.ty) < 2 for p in self._seen)]
            self._seen = now_seen
            self._last_threats = steady
        if self._report and time.perf_counter() - self._report[0] < REPORT_S:
            said = self._report[1]
            same = next((t for t in steady if t.lane == said.lane), said)
            steady = [Threat(said.kind, said.lane, same.tx, max(same.ty, said.ty))] + [t for t in steady if t is not same]
        return steady

    def _update_advice(self, snap: Snapshot, force: bool = False) -> None:
        new = advise([s.card for s in snap.hand], snap.elixir, self._threats(snap, force))
        now = time.perf_counter()
        old = self.advice
        if old and not force and now - self._advice_t < ADVICE_HOLD_S and any(s.card is old.card for s in snap.hand):
            return
        if new and old and (new.card, new.where, new.reason) == (old.card, old.where, old.reason) and not force:
            self.advice = new
            return
        if new is None and old is None and not force:
            return
        self.advice, self._advice_t = new, now
        self.bus.emit("advice", highlight=force, card=new.card.name if new else None,
                      where=new.where if new else None, reason=new.reason if new else None,
                      affordable=new.affordable if new else None)

    def _advisor_command(self, c: Command) -> None:
        if c.kind == "threat":
            x = LEFT_X if c.location.lateral == "left" else RIGHT_X
            self._report = (time.perf_counter(), Threat(c.role, c.location.lateral, x, 17.0))
        if c.kind in ("threat", "suggest"):
            if self.snap.frame is not None:
                self._update_advice(self.snap, force=True)
            self.log(f"advice: {self.advice.card.name} {self.advice.where} ({self.advice.reason})"
                     if self.advice else "advice: nothing urgent, save elixir")
        elif c.kind == "confirm":
            a = self.advice
            if a is None:
                self.log("nothing to confirm")
                return
            now = time.perf_counter()
            play = Command("play", card=a.card, location=a.location, text=c.text)
            self._last_plays = [play]
            self._enqueue(Job(next(self._ids), play, now, now, now, next(self._groups)))
            self.advice = None
            self.bus.emit("advice", highlight=False, card=None, where=None, reason=None, affordable=None)
        elif c.kind == "deck":
            d = suggest_deck(load_history())
            if d is None:
                self.log("no match history yet: run `python -m crvc coach`")
            else:
                self.bus.emit("deck", **asdict(d))

    # ------------------------------------------------------------- commands
    def submit_partial(self, text: str, utt_id: int, stable: bool = False) -> None:
        """Speculative execution: fire commands that are already complete in
        the live (unfinished) transcript, before the speaker stops talking."""
        if not stable:
            self.bus.emit("partial", text=text)
            with self._partial_lock:
                self._last_partial = (text, utt_id, time.perf_counter())
        if not self.cfg.speculative or self.paused:
            return
        cmds, n = self.parser.parse_partial(text, stable=stable)
        with self._partial_lock:
            if utt_id in self._finalized:
                return
            fired = self._spec.setdefault(utt_id, [])
            todo = _unfired(cmds[:n], fired)
            if not todo:
                return
            t = time.perf_counter()
            group = self._utt_group.setdefault(utt_id, next(self._groups))
            for c in todo:
                self.log(f'early: "{text}" -> {c.describe()}')
                self._enqueue(Job(next(self._ids), c, t, t, t, group, early=True, utt=utt_id))
            fired += todo

    def _stable_partial_loop(self) -> None:
        """If the live transcript stops changing for a moment, the speaker has
        paused: fire the trailing command without waiting for end-of-speech."""
        while not self._stop.wait(STABLE_POLL_S):
            if not self.cfg.speculative:
                continue
            with self._partial_lock:
                lp = self._last_partial
                wait = self.cfg.stable_partial_s + (ZONE_WAIT_S if lp and awaits_zone_word(lp[0]) else 0.0)
                if not lp or time.perf_counter() - lp[2] < wait:
                    continue
                self._last_partial = None
                if lp[1] in self._finalized:
                    continue
                self.submit_partial(lp[0], lp[1], stable=True)

    def submit_text(self, text: str, t_speech_end: float | None = None, t_heard: float | None = None,
                    utt_id: int | None = None) -> list[Command]:
        """Entry point for recognized speech (final result) or typed commands."""
        t_heard = t_heard or time.perf_counter()
        cmds = self.parser.parse(text)
        t_parsed = time.perf_counter()
        with self._partial_lock:
            if self._last_partial and self._last_partial[1] == utt_id:
                self._last_partial = None
            fired = self._spec.pop(utt_id, []) if utt_id is not None else []
            if utt_id is not None:
                self._finalized.add(utt_id)
        group = self._utt_group.pop(utt_id, None) if utt_id is not None else None
        group = group or next(self._groups)
        self.bus.emit("heard", text=text, group=group, commands=[c.describe() for c in cmds],
                      parse_ms=round((t_parsed - t_heard) * 1000, 2), paused=self.paused,
                      asr_ms=round((t_heard - t_speech_end) * 1000) if t_speech_end else None)
        self.log(f'heard: "{text}" -> ' + "; ".join(c.describe() for c in cmds)
                 + (f"  ({len(fired)} already fired early)" if fired else ""))
        if fired:
            self._report_early(utt_id, t_heard, t_speech_end)
        if t_speech_end is not None:  # spoken, not typed
            self.match.heard(ok=any(c.kind != "error" for c in cmds), text=normalize_phrase(text))
        if any(c.kind == "battle" for c in cmds):
            self.start_battle()
            return cmds
        if any(c.kind == "over" for c in cmds):
            self.match.end_now()
            return cmds

        if any(c.kind == "resume" for c in cmds):
            self.paused = False
            self.bus.emit("paused", paused=False)
            self.log("listening again")
            return cmds
        if self.paused:
            return cmds
        if any(c.kind == "pause" for c in cmds):
            self.paused = True
            self.cancel()
            self.bus.emit("paused", paused=True)
            self.log("paused - say 'resume' to continue")
            return cmds
        if any(c.kind == "cancel" for c in cmds):
            self.cancel()
            return cmds
        if any(c.kind == "repeat" for c in cmds):
            cmds = list(self._last_plays)
            if not cmds:
                self.log("nothing to repeat")
        plays = [c for c in cmds if c.kind == "play"]
        if plays:
            self._last_plays = plays
        for c in _unfired(cmds, fired):
            if c.kind == "learn":
                self.learn(c.slot, c.card)
            elif c.kind in ("suggest", "confirm", "threat", "deck"):
                self._advisor_command(c)
            elif c.kind == "error":
                self.bus.emit("job", id=next(self._ids), group=group, desc=c.describe(), status="failed",
                              detail=c.error)
            elif c.kind == "play":
                self._enqueue(Job(next(self._ids), c, t_speech_end or t_heard, t_heard, t_parsed, group))
        return cmds

    def _enqueue(self, job: "Job") -> None:
        self.bus.emit("job", id=job.id, group=job.group, desc=job.cmd.describe(), status="queued", early=job.early)
        self._n_submitted += 1
        self._jobs.put(job)

    def _report_early(self, utt_id: int, t_heard: float, t_speech_end: float | None) -> None:
        """How much sooner early-fired plays landed than waiting for the final transcript."""
        for rec in self.history[-50:]:  # early plays of this utterance are among the last few
            if rec.get("utt") == utt_id and rec.get("t_done"):
                rec["ahead_ms"] = round((t_heard - rec["t_done"]) * 1000)
                if t_speech_end and rec.get("latency"):
                    rec["latency"]["reaction_ms"] = round((rec["t_done"] - t_speech_end) * 1000)
                self.bus.emit("job", **{k: v for k, v in rec.items() if k != "t_done"})

    def cancel(self) -> None:
        """Drop every queued play and abort the one waiting for elixir."""
        self._cancel.set()
        dropped = 0
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                break
            dropped += 1
            self._finish(job, "cancelled", "")
        self.log(f"cancelled ({dropped} queued)")

    def learn(self, slot: int, card: Card) -> None:
        """Save what hand slot ``slot`` looks like right now as ``card``'s template."""
        snap = self.wait_snapshot_after(time.perf_counter(), 1.0)
        if snap.frame is None:
            self.log("learn failed: no screenshot yet")
            return
        img = crop(snap.frame, snap.layout.slot_box(slot)).copy()
        self.hand.learn(img, card)
        self.log(f"learned slot {slot + 1} = {card.name}")
        self.bus.emit("learned", slot=slot + 1, card=card.name, known=self.hand.known_cards)

    def card_cost(self, card: Card | None) -> int | None:
        """Elixir cost, honouring per-card overrides in config.json."""
        if card is None:
            return None
        return self.cfg.card_costs.get(card.name, card.cost)

    # ------------------------------------------------------------- executor
    def _executor(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            self._cancel.clear()
            try:
                self._run_job(job)
            except Exception as e:
                self._finish(job, "failed", f"error: {e}")

    def _find_slot(self, snap: Snapshot, card: Card, now: float) -> int | None:
        for i, s in enumerate(snap.hand):
            if s.card is not None and s.card.key == card.key and now >= self._slot_busy_until[i]:
                return i
        return None

    def _pick_role(self, snap: Snapshot, role: str, now: float):
        cands = []
        for i, s in enumerate(snap.hand):
            c = s.card
            if c is None or now < self._slot_busy_until[i]:
                continue
            if (role == "spell" and c.is_spell) or (role == "building" and c.kind == "building") \
                    or (role == "tank" and c.kind == "troop") or role == "cheapest":
                cands.append((i, c))
        if not cands:
            return None, None
        cost = lambda ic: self.card_cost(ic[1])
        if role == "cheapest":
            return min(cands, key=cost)
        if role == "tank":
            return max(cands, key=cost)
        affordable = [ic for ic in cands if cost(ic) <= snap.elixir]
        return max(affordable, key=cost) if affordable else min(cands, key=cost)

    def _run_job(self, job: Job) -> None:
        cmd = job.cmd
        deadline = time.perf_counter() + self.cfg.elixir_wait_s
        self.bus.emit("job", id=job.id, group=job.group, desc=cmd.describe(), status="running")
        waited = False
        while True:
            if self._cancel.is_set() or self._stop.is_set():
                return self._finish(job, "cancelled", "")
            now = time.perf_counter()
            snap = self.snap
            if snap.frame is None:
                snap = self.wait_snapshot_after(0, 2.0)
                if snap.frame is None:
                    return self._finish(job, "failed", "no screen capture")
            if snap.t < self._fresh_after:
                # never decide from a screenshot taken before our previous tap
                self.wait_snapshot_after(self._fresh_after, 1.0)
                continue

            # 1. which hand slot?
            if cmd.card is not None:
                slot = self._find_slot(snap, cmd.card, now)
                card = cmd.card
                if slot is None:
                    if now > deadline:
                        seen = ", ".join(s.card.name if s.card else "?" for s in snap.hand)
                        return self._finish(job, "failed", f"{card.name} not in hand [{seen}]")
                    self._wait_status(job, waited, f"waiting for {card.name} to cycle in")
                    waited = True
                    self.wait_snapshot_after(snap.t, 0.5)
                    continue
            elif cmd.role is not None:
                slot, card = self._pick_role(snap, cmd.role, now)
                if slot is None:
                    if now > deadline:
                        return self._finish(job, "failed", f"no {cmd.role} card in hand")
                    self._wait_status(job, waited, f"waiting for a {cmd.role} card")
                    waited = True
                    self.wait_snapshot_after(snap.t, 0.5)
                    continue
            else:
                slot = cmd.slot
                if now < self._slot_busy_until[slot]:
                    self.wait_snapshot_after(snap.t, 0.5)
                    continue
                card = snap.hand[slot].card if slot < len(snap.hand) else None

            # 2. enough elixir?
            cost = self.card_cost(card)
            if cost is not None and snap.elixir < cost + self.cfg.elixir_margin:
                if now > deadline:
                    return self._finish(job, "failed", f"not enough elixir ({snap.elixir:.1f}/{cost})")
                self._wait_status(job, waited, f"waiting for elixir {snap.elixir:.1f}/{cost}")
                waited = True
                self.wait_snapshot_after(snap.t, 0.5)
                continue

            # 3. tap card, tap arena
            target = resolve(cmd.location, card)
            px, py = snap.layout.arena_rect.to_pixel(target.tx, target.ty)
            sx, sy = (int(round(v)) for v in snap.layout.hand_slots[slot])
            t_tap0 = time.perf_counter()
            if self.cfg.tap_mode == "drag":
                self.device.drag(sx, sy, px, py)
            else:
                self.device.tap(sx, sy)
                if self.cfg.tap_delay_s > 0:
                    time.sleep(self.cfg.tap_delay_s)
                self.device.tap(px, py)
            t_done = time.perf_counter()
            self._slot_busy_until[slot] = t_done + SLOT_COOLDOWN_S
            self._fresh_after = t_done + self.cfg.settle_s
            self.taps.append({"t": time.time(), "x": px, "y": py, "slot": slot, "label": card.name if card else f"slot {slot + 1}"})
            del self.taps[:-MAX_TAP_MARKS]
            detail = f"slot {slot + 1} -> ({px},{py})" + (" [clamped to your side]" if target.clamped else "")
            if cmd.location.feature in ZONE_FEATURES:
                self.bus.emit("zone", card=card.name if card else None, zone=target.label,
                              tile=[int(target.tx) + 1, ROWS - int(target.ty)])
            # confirm the game accepted it: elixir must drop by ~the card's cost
            confirmed = None
            if cost is not None:
                after = self.wait_snapshot_after(self._fresh_after, CONFIRM_TIMEOUT_S)
                confirmed = after.t >= self._fresh_after and after.elixir <= snap.elixir - cost + CONFIRM_TOLERANCE
                if not confirmed:
                    detail += " [not confirmed on screen]"
            lat = {
                "reaction_ms": round((t_done - job.t_speech_end) * 1000),
                "asr_ms": round((job.t_heard - job.t_speech_end) * 1000),
                "decide_ms": round((t_tap0 - job.t_parsed) * 1000, 1),
                "tap_ms": round((t_done - t_tap0) * 1000, 1),
            }
            return self._finish(job, "done" if confirmed is not False else "unconfirmed", detail, card=card,
                                latency=lat, pixel=(px, py), slot=slot, target=target.label,
                                early=job.early, utt=job.utt, t_done=t_done, tx=target.tx, ty=target.ty)

    def _wait_status(self, job: Job, already: bool, msg: str) -> None:
        if not already:
            self.bus.emit("job", id=job.id, group=job.group, desc=job.cmd.describe(), status="waiting", detail=msg)
            self.log(f"  #{job.id} {msg}")

    def _finish(self, job: Job, status: str, detail: str, card: Card | None = None, latency=None, **extra):
        rec = {"id": job.id, "group": job.group, "desc": job.cmd.describe(), "status": status,
               "detail": detail, "card": card.name if card else None, "latency": latency, **extra}
        self.history.append(rec)
        if len(self.history) > HISTORY_MAX:
            del self.history[:len(self.history) - HISTORY_MAX // 2]
        self._n_finished += 1
        if status in ("done", "unconfirmed") and card is not None and "tx" in extra:
            lat = latency or {}
            self.match.play(Play(time.perf_counter(), card.name, self.card_cost(card) or 0, extra["tx"], extra["ty"],
                                 bool(extra.get("early")), lat.get("reaction_ms")))
        elif status == "failed":
            self.match.failed()
        self.bus.emit("job", **{k: v for k, v in rec.items() if k != "t_done"})
        lat = f"  reaction {latency['reaction_ms']} ms" if latency else ""
        self.log(f"  #{job.id} {status}: {job.cmd.describe()} {detail}{lat}")

    # ---------------------------------------------------------------- match
    def _on_phase(self, phase: str) -> None:
        self.log({"battle": "battle started - listening", "over": "match over - microphone off",
                  "home": "home screen - say \"battle\" to start"}.get(phase, phase))
        if phase == "over":
            threading.Thread(target=self.cancel, daemon=True).start()
        self.bus.emit("phase", phase=phase)
        for fn in list(self.phase_listeners):
            threading.Thread(target=fn, args=(phase,), daemon=True).start()

    def _on_report(self, report: dict) -> None:
        self.last_report = report
        self.bus.emit("report", **report)
        threading.Thread(target=self._fetch_result, args=(time.time(),), daemon=True).start()

    def _fetch_result(self, ended: float) -> None:
        for delay in (15, 45, 90):  # the battle log takes a little while to update
            if self._stop.wait(delay):
                return
            r = fetch_result(self.cfg, since=ended - 600)
            if r is not None:
                self.set_result(r, source="Clash Royale API")
                return

    def set_result(self, result: int, source: str = "you") -> None:
        """Label the last saved match as won (1) or lost (0) for the win model."""
        rec = label_last(result)
        if rec:
            self.log(f"match labelled {'won' if result else 'lost'} ({source})")
            self.bus.emit("result", result=result, source=source)

    def home(self) -> None:
        """Back to the home screen: microphone on, waiting for "battle"."""
        if self.match.phase != "battle":
            self.match.set_phase("home")

    def start_battle(self) -> None:
        """Tap the home-screen Battle button (unless a battle is already on screen)."""
        snap = self.snap
        hand_up = sum(1 for s in snap.hand if s.card) >= 3
        if self.match.phase == "battle" and hand_up:
            self.log("already in a battle")
            return
        if snap.frame is None:
            self.log("no screen capture yet")
            return
        h, w = snap.frame.shape[:2]
        fx, fy = self.cfg.battle_button
        x, y = int(fx * w), int(fy * h)
        self.device.tap(x, y)
        self.taps.append({"t": time.time(), "x": x, "y": y, "slot": -1, "label": "Battle"})
        self.log(f"tapped Battle at ({x},{y})")
        self.bus.emit("phase", phase="starting")

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Block until every submitted job has finished (used by tests/CLI)."""
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if self._n_finished >= self._n_submitted:
                return True
            time.sleep(0.02)
        return False


def encode_jpeg(frame: np.ndarray, max_h: int = 640) -> bytes:
    """Downscale to at most ``max_h`` rows and JPEG-encode (overlay preview)."""
    h, w = frame.shape[:2]
    if h > max_h:
        frame = cv2.resize(frame, (int(w * max_h / h), max_h), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return buf.tobytes() if ok else b""
