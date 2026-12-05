"""Match lifecycle (home -> battle -> over) and post-match analysis.

The phase comes from the screen: while the hand cards can be read we are in a
battle; when they stay unreadable for a few seconds the battle has ended.

Analysis (numpy only):
  * k-means groups 10-second windows of the match into play phases
    (pushing / defending / sitting on elixir)
  * logistic regression learns win probability from your own past matches
    (labelled by the Clash Royale API, or by the Won / Lost buttons)
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MATCHES_PATH = ROOT / "matches.json"

START_S = 1.0  # hand readable this long = battle started
END_S = 5.0  # hand unreadable this long = battle over
MIN_BATTLE_S = 20.0  # shorter "battles" are glitches, not matches
SAMPLE_S = 0.5  # elixir sampling period
WINDOW_S = 10.0  # k-means window
ELIXIR_REGEN_S = 2.8
MIN_TRAIN = 6  # labelled matches needed before the win model is trained

FEATURES = ["plays_per_min", "spent_per_min", "leak_share", "avg_elixir", "attack_share", "lane_balance",
            "voice_accuracy"]


@dataclass
class Play:
    t: float
    card: str
    cost: int
    tx: float
    ty: float
    early: bool
    reaction_ms: int | None


@dataclass
class MatchLog:
    t0: float
    t1: float = 0.0
    plays: list[Play] = field(default_factory=list)
    elixir: list[tuple[float, float]] = field(default_factory=list)
    heard: int = 0
    errors: int = 0
    failed: int = 0
    missed_words: dict[str, int] = field(default_factory=dict)


class MatchTracker:
    """Feed it every screen snapshot; it reports phase changes and the finished match."""

    def __init__(self, on_phase=None, on_report=None):
        self.phase = "home"
        self.log: MatchLog | None = None
        self.on_phase = on_phase or (lambda phase: None)
        self.on_report = on_report or (lambda report: None)
        self._seen_since: float | None = None
        self._last_seen = 0.0
        self._last_sample = 0.0
        self._need_gap = False  # after a match, the hand must leave the screen before a new one counts
        self._lock = threading.Lock()

    def set_phase(self, phase: str) -> None:
        if phase != self.phase:
            self.phase = phase
            self.on_phase(phase)

    def update(self, hand_known: int, elixir: float, now: float | None = None) -> None:
        now = time.perf_counter() if now is None else now
        # a real battle shows the whole hand; one stray match on the home screen is not a battle
        seen = hand_known >= (2 if self.phase == "battle" else 3)
        with self._lock:
            if seen:
                self._last_seen = now
                self._seen_since = self._seen_since or now
            else:
                self._seen_since = None
                self._need_gap = False
            if self.phase != "battle":
                if self._need_gap:
                    return
                if seen and now - self._seen_since >= START_S:
                    self.log = MatchLog(t0=self._seen_since)
                    self.set_phase("battle")
                return
            if seen and now - self._last_sample >= SAMPLE_S:
                self._last_sample = now
                self.log.elixir.append((now, float(elixir)))
            if not seen and now - self._last_seen >= END_S:
                self._end(self._last_seen)

    def end_now(self) -> None:
        """Spoken "match over" / overlay button."""
        with self._lock:
            if self.phase == "battle":
                self._end(time.perf_counter())

    def _end(self, t1: float) -> None:
        log, self.log = self.log, None
        self._need_gap = True
        self.set_phase("over")
        if log is None:
            return
        log.t1 = t1
        if t1 - log.t0 >= MIN_BATTLE_S:
            report = analyse(log)
            if log.plays:  # empty matches would only confuse the win model
                save_match(report)
            self.on_report(report)

    # ---- events from the controller (only counted during a battle)
    def play(self, p: Play) -> None:
        if self.phase == "battle" and self.log:
            self.log.plays.append(p)

    def heard(self, ok: bool, text: str = "") -> None:
        if self.phase == "battle" and self.log:
            self.log.heard += 1
            if not ok:
                self.log.errors += 1
                for w in text.split():
                    self.log.missed_words[w] = self.log.missed_words.get(w, 0) + 1

    def failed(self) -> None:
        if self.phase == "battle" and self.log:
            self.log.failed += 1


# ------------------------------------------------------------------ analysis
def kmeans(x: np.ndarray, k: int, iters: int = 50, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """Plain k-means with k-means++ start; returns (labels, centroids)."""
    rng = np.random.default_rng(seed)
    cent = [x[rng.integers(len(x))]]
    for _ in range(1, k):
        d = np.min([((x - c) ** 2).sum(1) for c in cent], axis=0)
        cent.append(x[rng.choice(len(x), p=d / d.sum())] if d.sum() > 0 else x[rng.integers(len(x))])
    cent = np.array(cent, dtype=float)
    labels = np.zeros(len(x), dtype=int)
    for _ in range(iters):
        labels = ((x[:, None, :] - cent[None]) ** 2).sum(2).argmin(1)
        new = np.array([x[labels == j].mean(0) if (labels == j).any() else cent[j] for j in range(k)])
        if np.allclose(new, cent):
            break
        cent = new
    return labels, cent


def _windows(log: MatchLog) -> list[dict]:
    out = []
    t = log.t0
    while t < log.t1:
        e = [v for (ts, v) in log.elixir if t <= ts < t + WINDOW_S]
        p = [q for q in log.plays if t <= q.t < t + WINDOW_S]
        out.append({
            "t": t - log.t0,
            "elixir": float(np.mean(e)) if e else 0.0,
            "full": float(np.mean([v >= 9.8 for v in e])) if e else 0.0,
            "spent": float(sum(q.cost for q in p)),
            "attack": float(np.mean([q.ty < 20 for q in p])) if p else 0.0,
        })
        t += WINDOW_S
    return out


def _name(elixir: float, spent: float, attack: float) -> str:
    if spent < 0.5:  # (centroid) almost nothing played in these windows
        return "sitting on elixir" if elixir >= 7 else "defending"
    return "pushing" if attack >= 0.5 else "defending"


def phases(log: MatchLog) -> list[dict]:
    """Cluster the 10 s windows with k-means and name each cluster from its centroid."""
    win = _windows(log)
    if not win:
        return []
    x = np.array([[w["elixir"] / 10, w["full"], w["spent"] / 10, w["attack"]] for w in win])
    k = min(3, len({tuple(r) for r in x.round(3)}))
    if k > 1:
        z = (x - x.mean(0)) / (x.std(0) + 1e-9)  # equal weight per feature
        runs = [kmeans(z, k, seed=s) for s in range(8)]
        labels = min(runs, key=lambda r: ((z - r[1][r[0]]) ** 2).sum())[0]
    else:
        labels = np.zeros(len(x), dtype=int)
    cent = np.array([x[labels == j].mean(0) for j in range(labels.max() + 1)])
    names = {j: _name(cent[j, 0] * 10, cent[j, 2] * 10, cent[j, 3]) for j in range(len(cent))}
    return [{"t": round(w["t"]), "phase": names[int(l)]} for w, l in zip(win, labels)]


def features(log: MatchLog) -> dict[str, float]:
    mins = max((log.t1 - log.t0) / 60, 1e-6)
    e = [v for _, v in log.elixir]
    lanes = [q.tx < 9 for q in log.plays]
    left = sum(lanes)
    ok = log.heard - log.errors
    return {
        "plays_per_min": len(log.plays) / mins,
        "spent_per_min": sum(q.cost for q in log.plays) / mins,
        "leak_share": float(np.mean([v >= 9.8 for v in e])) if e else 0.0,
        "avg_elixir": float(np.mean(e)) if e else 0.0,
        "attack_share": float(np.mean([q.ty < 20 for q in log.plays])) if log.plays else 0.0,
        "lane_balance": 1 - abs(2 * left - len(lanes)) / len(lanes) if lanes else 0.0,
        "voice_accuracy": ok / log.heard if log.heard else 1.0,
    }


def train_logistic(x: np.ndarray, y: np.ndarray, l2: float = 0.5, iters: int = 2000, lr: float = 0.1):
    """L2-regularised logistic regression by gradient descent on standardised features."""
    mu, sd = x.mean(0), x.std(0) + 1e-9
    z = (x - mu) / sd
    w, b = np.zeros(x.shape[1]), 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-(z @ w + b)))
        w -= lr * (z.T @ (p - y) / len(y) + l2 * w / len(y))
        b -= lr * float(np.mean(p - y))
    return w, b, mu, sd


def win_model(f: dict[str, float]) -> dict:
    past = [m for m in load_matches() if m.get("result") in (0, 1)]
    need = MIN_TRAIN - len(past)
    if need > 0 or len({m["result"] for m in past}) < 2:
        return {"ready": False, "need": max(need, 1), "labelled": len(past)}
    x = np.array([[m["features"][k] for k in FEATURES] for m in past])
    y = np.array([m["result"] for m in past], dtype=float)
    w, b, mu, sd = train_logistic(x, y)
    z = (np.array([f[k] for k in FEATURES]) - mu) / sd
    prob = float(1 / (1 + np.exp(-(z @ w + b))))
    contrib = sorted(zip(FEATURES, (z * w).tolist()), key=lambda t: t[1])
    acc = float(np.mean(((1 / (1 + np.exp(-(((x - mu) / sd) @ w + b)))) > 0.5) == y))
    return {"ready": True, "win_prob": round(prob, 2), "labelled": len(past), "train_accuracy": round(acc, 2),
            "hurt": [k for k, v in contrib[:2] if v < 0], "helped": [k for k, v in contrib[::-1][:2] if v > 0]}


NICE = {"plays_per_min": "play rate", "spent_per_min": "elixir spent per minute",
        "leak_share": "time at full elixir", "avg_elixir": "elixir held", "attack_share": "attacking",
        "lane_balance": "using both lanes", "voice_accuracy": "voice accuracy"}


def insights(log: MatchLog, f: dict[str, float], ph: list[dict]) -> list[str]:
    out = []
    dur = log.t1 - log.t0
    leak_s = f["leak_share"] * dur
    if leak_s >= 5:
        out.append(f"You sat at 10 elixir for {leak_s:.0f} s, about {leak_s / ELIXIR_REGEN_S:.0f} elixir wasted. "
                   "Play a cheap card when the bar is full.")
    if log.plays and f["attack_share"] < 0.3:
        out.append(f"Only {f['attack_share']:.0%} of your plays were attacks. Counter-push after a good defence.")
    elif log.plays and f["attack_share"] > 0.8:
        out.append(f"{f['attack_share']:.0%} of your plays were attacks. Keep a defender back for their push.")
    if len(log.plays) >= 6 and f["lane_balance"] < 0.3:
        lane = "left" if sum(q.tx < 9 for q in log.plays) > len(log.plays) / 2 else "right"
        out.append(f"Almost everything went {lane}. Pressure the other lane to split their elixir.")
    if log.heard and f["voice_accuracy"] < 0.85:
        top = sorted(log.missed_words.items(), key=lambda t: -t[1])[:3]
        words = ", ".join(w for w, _ in top)
        out.append(f"{log.errors} of {log.heard} callouts were not understood"
                   + (f" (often: {words})" if words else "") + ". Say card + place in one breath.")
    if ph and len(ph) >= 3:
        late = [p["phase"] for p in ph[-6:]]
        if late.count("sitting on elixir") >= 3:
            out.append("You slowed down in the last minute, which is double elixir time. That is when to spend fastest.")
    if not log.plays:
        out.insert(0, "No card plays were recorded by voice this match, so there is nothing to grade yet.")
    if not out:
        out.append("Clean match: steady elixir use and no big leaks.")
    return out


def analyse(log: MatchLog) -> dict:
    f = features(log)
    ph = phases(log)
    counts: dict[str, int] = {}
    for q in log.plays:
        counts[q.card] = counts.get(q.card, 0) + 1
    reactions = sorted(q.reaction_ms for q in log.plays if q.reaction_ms is not None)
    share = {}
    for p in ph:
        share[p["phase"]] = share.get(p["phase"], 0) + 1
    return {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "duration_s": round(log.t1 - log.t0),
        "plays": len(log.plays),
        "elixir_spent": sum(q.cost for q in log.plays),
        "leak_s": round(f["leak_share"] * (log.t1 - log.t0)),
        "cards": counts,
        "median_reaction_ms": reactions[len(reactions) // 2] if reactions else None,
        "early_share": round(float(np.mean([q.early for q in log.plays])), 2) if log.plays else 0.0,
        "heard": log.heard,
        "voice_errors": log.errors,
        "failed_plays": log.failed,
        "features": {k: round(v, 3) for k, v in f.items()},
        "phases": ph,
        "phase_share": {k: round(v / len(ph), 2) for k, v in share.items()} if ph else {},
        "model": win_model(f),
        "insights": insights(log, f, ph),
        "result": None,
    }


# ------------------------------------------------------------------ storage
def load_matches() -> list[dict]:
    try:
        return json.loads(MATCHES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save_match(report: dict) -> None:
    data = load_matches() + [report]
    MATCHES_PATH.write_text(json.dumps(data[-200:], indent=1), encoding="utf-8")


def label_last(result: int) -> dict | None:
    """1 = won, 0 = lost (draws are not used for training)."""
    data = load_matches()
    if not data:
        return None
    data[-1]["result"] = result
    MATCHES_PATH.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data[-1]


def fetch_result(cfg, since: float = 0.0) -> int | None:
    """Result of the newest battle (played after ``since``, epoch seconds) from the Clash Royale API."""
    if not (cfg.player_tag and (cfg.cr_token or __import__("os").environ.get("CR_API_TOKEN"))):
        return None
    from .coach import CoachError, _get, parse_battles

    try:
        battles = parse_battles(_get(cfg, "/battlelog"), cfg.player_tag)
    except CoachError:
        return None
    if not battles:
        return None
    import calendar

    newest = max(battles, key=lambda b: b["time"])
    try:
        played = calendar.timegm(time.strptime(newest["time"][:15], "%Y%m%dT%H%M%S"))
    except ValueError:
        return None
    if played < since:
        return None  # the match just played is not in the log yet
    r = newest["result"]
    return None if r == 0 else int(r > 0)
