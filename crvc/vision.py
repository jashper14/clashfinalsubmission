"""Screen understanding: which cards are in hand, and how much elixir we have.

Hand reading uses per-user card templates (learned from your own screen with
`python -m crvc learn` or by saying "slot two is hog rider" mid-match), so no
game art ships with this project.  Matching is normalized cross-correlation on
grayscale, which is robust to the dimming the game applies to cards you cannot
afford yet.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .cards import Card, card_key, get_card
from .config import Layout

CARD_W, CARD_H = 48, 60  # normalized size every hand card is resized to
_INNER = 0.08  # fraction trimmed from each edge of the template for shift tolerance
LIFT = 0.25  # how far (card heights) a selected card may rise above its slot


def _prep(img: np.ndarray) -> np.ndarray:
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    img = cv2.resize(img, (CARD_W, CARD_H), interpolation=cv2.INTER_AREA)
    return img.astype(np.float32)


def _inner(img: np.ndarray) -> np.ndarray:
    dx, dy = int(CARD_W * _INNER), int(CARD_H * _INNER)
    return img[dy:CARD_H - dy, dx:CARD_W - dx]


@dataclass
class HandSlot:
    card: Card | None
    score: float


class HandReader:
    def __init__(self, templates_dir: str | Path, threshold: float = 0.55, deck: list[str] | None = None):
        self.dir = Path(templates_dir)
        self.threshold = threshold
        self.deck_keys = {card_key(d) for d in deck} if deck else None
        self.templates: dict[str, list[np.ndarray]] = {}
        self.reload()

    # ------------------------------------------------------------ templates
    def reload(self) -> None:
        self.templates.clear()
        if not self.dir.exists():
            return
        for sub in sorted(self.dir.iterdir()):
            if not sub.is_dir() or get_card(sub.name) is None:
                continue
            if self.deck_keys and sub.name not in self.deck_keys:
                continue
            imgs = []
            for f in sorted(sub.glob("*.png")):
                img = cv2.imread(str(f), cv2.IMREAD_COLOR)
                if img is not None:
                    imgs.append(_inner(_prep(img)))
            if imgs:
                self.templates[sub.name] = imgs

    def learn(self, slot_img: np.ndarray, card: Card, max_samples: int = 6) -> Path:
        """Store a crop of ``card`` as a template (keeps the newest samples)."""
        d = self.dir / card.key
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{int(time.time() * 1000)}.png"
        cv2.imwrite(str(path), slot_img)
        files = sorted(d.glob("*.png"))
        for old in files[:-max_samples]:
            old.unlink(missing_ok=True)
        self.templates[card.key] = [
            _inner(_prep(cv2.imread(str(f), cv2.IMREAD_COLOR))) for f in sorted(d.glob("*.png"))
        ]
        return path

    @property
    def known_cards(self) -> list[str]:
        return sorted(get_card(k).name for k in self.templates)

    # -------------------------------------------------------------- reading
    def score_slot(self, slot_img: np.ndarray, lift: float = 0.0) -> dict[str, float]:
        """``slot_img`` may include ``lift`` (fraction of a card height) of
        extra space above the slot, so a selected (raised) card still matches."""
        if slot_img.size == 0:
            return {}
        if lift > 0:
            g = cv2.cvtColor(slot_img, cv2.COLOR_BGR2GRAY) if slot_img.ndim == 3 else slot_img
            probe = cv2.resize(g, (CARD_W, int(round(CARD_H * (1 + lift)))), interpolation=cv2.INTER_AREA)
            probe = probe.astype(np.float32)
        else:
            probe = _prep(slot_img)
        scores = {}
        for key, tmpls in self.templates.items():
            best = -1.0
            for t in tmpls:
                r = cv2.matchTemplate(probe, t, cv2.TM_CCOEFF_NORMED)
                v = float(r.max())
                if np.isfinite(v) and v > best:
                    best = v
            scores[key] = best
        return scores

    def read(self, frame: np.ndarray, layout: Layout) -> list[HandSlot]:
        all_scores = []
        for i in range(4):
            x0, y0, x1, y1 = layout.slot_box(i)
            ext = int(round((y1 - y0) * LIFT))  # selected cards pop up
            ya = max(0, y0 - ext)
            lift = (y0 - ya) / max(1, (y1 - y0))
            all_scores.append(self.score_slot(frame[ya:y1, x0:x1], lift))
        # greedy unique assignment: a card can only be in one slot at a time
        pairs = sorted(
            ((s, i, k) for i, sc in enumerate(all_scores) for k, s in sc.items() if s >= self.threshold),
            reverse=True,
        )
        result = [HandSlot(None, max(sc.values(), default=0.0)) for sc in all_scores]
        used_slots, used_cards = set(), set()
        for s, i, k in pairs:
            if i in used_slots or k in used_cards:
                continue
            result[i] = HandSlot(get_card(k), s)
            used_slots.add(i)
            used_cards.add(k)
        return result


def crop(frame: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    x0, y0, x1, y1 = box
    return frame[y0:y1, x0:x1]


class ElixirReader:
    """Counts the filled (pink/magenta) segments of the elixir bar."""

    def __init__(self, hue=(128, 172), min_sat=80, min_val=90):
        self.hue = hue
        self.min_sat = min_sat
        self.min_val = min_val

    def mask(self, frame: np.ndarray, layout: Layout) -> np.ndarray:
        x0, y, x1 = layout.elixir_bar
        x0, x1, y = int(round(x0)), int(round(x1)), int(round(y))
        y0, y1 = max(y - 2, 0), min(y + 3, frame.shape[0])
        strip = frame[y0:y1, max(x0, 0):min(x1, frame.shape[1])]
        if strip.size == 0:
            return np.zeros(0, dtype=bool)
        hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
        h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        pink = (h >= self.hue[0]) & (h <= self.hue[1]) & (s >= self.min_sat) & (v >= self.min_val)
        return pink.mean(axis=0) >= 0.5  # per column

    def read(self, frame: np.ndarray, layout: Layout) -> float:
        """Elixir as a float in [0, 10], measured from how far the pink fill
        reaches along the bar (segment separators are bridged)."""
        cols = self.mask(frame, layout)
        n = cols.size
        if n == 0 or not cols[: max(2, n // 40)].any():
            return 0.0
        # bridge segment separators AND text drawn over the bar ("Max: 10")
        max_gap = max(2, int(n * 0.15))
        end, gap = 0, 0
        for i, on in enumerate(cols):
            if on:
                end, gap = i + 1, 0
            else:
                gap += 1
                if gap > max_gap:
                    break
        return round(min(10.0, end / n * 10.0), 2)
