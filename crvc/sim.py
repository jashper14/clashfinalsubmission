"""A tiny simulated match screen used for demos and automated tests.

It draws an 18x32 arena, a 4-card hand (+ next card), and an elixir bar that
refills at the real rate (1 elixir / 2.8 s), and it reacts to taps exactly
like the game: tap a card to select it, tap the arena to deploy it.  Card
faces are procedurally generated (colour + initials), not game art.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

from .arena import COLS, OWN_HALF_MIN_TY, ROWS
from .cards import Card, get_card
from .config import Layout

DEFAULT_DECK = ["Valkyrie", "Fireball", "Hog Rider", "Musketeer", "The Log", "Ice Spirit", "Cannon", "Skeletons"]
ELIXIR_PER_SEC = 1 / 2.8
# one command per lane zone, all playable with DEFAULT_DECK
ZONE_DEMO = ["valkyrie left attack", "musketeer right defence", "fireball right attack", "the log left defence"]


@dataclass
class Deployed:
    card: Card
    tx: float
    ty: float
    at: float


def _card_face(card: Card, w: int, h: int) -> np.ndarray:
    digest = hashlib.sha1(card.name.encode()).digest()
    c1 = tuple(int(b) for b in digest[0:3])
    c2 = tuple(int(b) for b in digest[3:6])
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = c1
    # a few deterministic shapes so every card has a distinct texture
    for k in range(4):
        x = int(digest[6 + k] / 255 * w)
        y = int(digest[10 + k] / 255 * h)
        r = int(6 + digest[14 + k] / 255 * w / 4)
        cv2.circle(img, (x, y), r, c2 if k % 2 else (255 - c1[0], 255 - c1[1], 255 - c1[2]), -1)
    words = card.name.replace(".", "").split()
    initials = "".join(wd[0] for wd in words)[:3].upper()
    cv2.putText(img, initials, (int(w * 0.12), int(h * 0.55)), cv2.FONT_HERSHEY_SIMPLEX,
                w / 70, (255, 255, 255), 3, cv2.LINE_AA)
    cv2.putText(img, initials, (int(w * 0.12), int(h * 0.55)), cv2.FONT_HERSHEY_SIMPLEX,
                w / 70, (20, 20, 20), 1, cv2.LINE_AA)
    cv2.circle(img, (w // 2, int(h * 0.88)), int(w * 0.11), (200, 40, 210), -1)
    cv2.putText(img, str(card.cost), (w // 2 - int(w * 0.05), int(h * 0.92)), cv2.FONT_HERSHEY_SIMPLEX,
                w / 160, (255, 255, 255), 2, cv2.LINE_AA)
    cv2.rectangle(img, (0, 0), (w - 1, h - 1), (30, 30, 30), 2)
    return img


@dataclass
class Enemy:
    kind: str  # unit | swarm
    tx: float
    at: float
    from_ty: float = 9.0

    def ty(self, now: float) -> float:
        return self.from_ty + (now - self.at) * 1.1


class Simulator:
    def __init__(self, deck: list[str] | None = None, width: int = 720, height: int = 1280,
                 clock=time.monotonic, start_elixir: float = 5.0,
                 enemy_every_s: float | None = None):
        names = deck if deck and len(deck) == 8 else DEFAULT_DECK
        self.deck = [get_card(n) for n in names]
        if any(c is None for c in self.deck):
            raise ValueError(f"unknown card in deck {names}")
        self.width, self.height = width, height
        self.layout = Layout.default_for(width, height)
        self.clock = clock
        self.hand: list[Card] = self.deck[:4]
        self.queue: list[Card] = self.deck[4:]
        self._elixir = start_elixir
        self._t = clock()
        self.selected: int | None = None
        self.deployed: list[Deployed] = []  # shown on screen (recent)
        self.played: list[Deployed] = []  # full history
        self.rejected: list[str] = []
        self.enemies: list[Enemy] = []
        self.enemy_every_s = enemy_every_s  # None = no opponent
        self._next_enemy = clock() + 4.0
        self._wave = 0
        self._lock = threading.Lock()
        w, h = (int(v) for v in self.layout.slot_size)
        self._faces = {c.key: _card_face(c, w, h) for c in self.deck}
        self._bg = self._draw_arena()

    # ------------------------------------------------------------- state
    @property
    def elixir(self) -> float:
        now = self.clock()
        self._elixir = min(10.0, self._elixir + (now - self._t) * ELIXIR_PER_SEC)
        self._t = now
        return self._elixir

    def set_elixir(self, value: float) -> None:
        with self._lock:
            self._elixir = float(value)
            self._t = self.clock()

    def tap(self, x: int, y: int) -> None:
        with self._lock:
            for i in range(4):
                x0, y0, x1, y1 = self.layout.slot_box(i)
                if x0 <= x < x1 and y0 <= y < y1:
                    self.selected = i
                    return
            tx, ty = self.layout.arena_rect.to_tile(x, y)
            if not (0 <= tx < COLS and 0 <= ty < ROWS) or self.selected is None:
                return
            card = self.hand[self.selected]
            if self.elixir < card.cost:
                self.rejected.append(f"{card.name}: not enough elixir")
                return
            if not card.can_deploy_anywhere and ty < OWN_HALF_MIN_TY:
                self.rejected.append(f"{card.name}: cannot deploy on enemy side")
                return
            self._elixir -= card.cost
            d = Deployed(card, tx, ty, self.clock())
            self.deployed.append(d)
            self.played.append(d)
            # cycle: played card goes to the back of the queue
            self.hand[self.selected] = self.queue.pop(0)
            self.queue.append(card)
            self.selected = None

    def _step_enemies(self, img: np.ndarray, now: float) -> None:
        if self.enemy_every_s and now >= self._next_enemy:
            kind, tx = (("unit", 3.5), ("swarm", 14.5), ("unit", 14.5), ("swarm", 3.5))[self._wave % 4]
            self.enemies.append(Enemy(kind, tx, now))
            self._wave += 1
            self._next_enemy = now + self.enemy_every_s
        rect = self.layout.arena_rect
        alive = []
        for e in self.enemies:
            ty = e.ty(now)
            beaten = any(d.at > e.at and now - d.at > 1.0 and abs(d.tx - e.tx) < 7 and abs(d.ty - ty) < 7
                         for d in self.deployed)
            if beaten or ty > 24:
                continue
            alive.append(e)
            for dx, dy in ((0, 0),) if e.kind == "unit" else ((-1, -0.6), (1, -0.6), (-1, 0.8), (1, 0.8)):
                x, y = rect.to_pixel(e.tx + dx, ty + dy)
                cv2.circle(img, (x, y + 14), 11 if e.kind == "unit" else 7, (60, 60, 60), -1)
                cv2.rectangle(img, (x - 14, y - 6), (x + 14, y), (40, 30, 230), -1)
        self.enemies = alive

    # ------------------------------------------------------------ render
    def _draw_arena(self) -> np.ndarray:
        img = np.zeros((self.height, self.width, 3), np.uint8)
        img[:] = (40, 30, 25)
        rect = self.layout.arena_rect
        for j in range(ROWS):
            for i in range(COLS):
                p0 = rect.to_pixel(i, j)
                p1 = rect.to_pixel(i + 1, j + 1)
                color = (70, 150, 80) if (i + j) % 2 else (60, 140, 72)
                if j in (15, 16):
                    color = (190, 120, 40) if i not in (2, 3, 4, 13, 14, 15) else (60, 110, 150)
                cv2.rectangle(img, p0, (p1[0] - 1, p1[1] - 1), color, -1)

        def tower(tx, ty, size, color):
            p0 = rect.to_pixel(tx - size / 2, ty - size / 2)
            p1 = rect.to_pixel(tx + size / 2, ty + size / 2)
            cv2.rectangle(img, p0, p1, color, -1)
            cv2.rectangle(img, p0, p1, (20, 20, 20), 2)

        for tx in (3.5, 14.5):
            tower(tx, 6.5, 3, (60, 60, 200))
            tower(tx, 25.5, 3, (200, 120, 60))
        tower(9.0, 3.0, 4, (40, 40, 170))
        tower(9.0, 29.0, 4, (170, 100, 40))
        return img

    def render(self) -> np.ndarray:
        with self._lock:
            img = self._bg.copy()
            elixir = self.elixir
            rect = self.layout.arena_rect
            now = self.clock()
            self.deployed = [d for d in self.deployed if now - d.at < 6.0]
            for d in self.deployed:
                p = rect.to_pixel(d.tx, d.ty)
                color = (0, 200, 255) if d.card.is_spell else (255, 255, 255)
                cv2.circle(img, p, 14, color, -1)
                cv2.circle(img, p, 14, (0, 0, 0), 2)
                cv2.putText(img, d.card.name[:10], (p[0] - 30, p[1] - 18), cv2.FONT_HERSHEY_SIMPLEX,
                            0.45, (255, 255, 255), 1, cv2.LINE_AA)
            self._step_enemies(img, now)
            # hand
            for i, card in enumerate(self.hand):
                x0, y0, x1, y1 = self.layout.slot_box(i)
                face = self._faces[card.key]
                face = cv2.resize(face, (x1 - x0, y1 - y0))
                if elixir < card.cost:  # the game greys out unaffordable cards
                    gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
                    face = (cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR) * 0.6).astype(np.uint8)
                img[y0:y1, x0:x1] = face
                if self.selected == i:
                    cv2.rectangle(img, (x0, y0), (x1 - 1, y1 - 1), (0, 255, 255), 3)
            # next card preview
            nx0 = int(self.width * 0.04)
            ny0 = int(self.layout.hand_slots[0][1] - self.layout.slot_size[1] * 0.25)
            small = cv2.resize(self._faces[self.queue[0].key],
                               (int(self.layout.slot_size[0] * 0.5), int(self.layout.slot_size[1] * 0.5)))
            img[ny0:ny0 + small.shape[0], nx0:nx0 + small.shape[1]] = small
            # elixir bar
            x0, y, x1 = (int(v) for v in self.layout.elixir_bar)
            cv2.rectangle(img, (x0, y - 12), (x1, y + 12), (30, 20, 30), -1)
            fill = x0 + int((x1 - x0) * elixir / 10)
            cv2.rectangle(img, (x0, y - 10), (fill, y + 10), (224, 59, 217), -1)  # magenta (BGR)
            seg = (x1 - x0) / 10
            for k in range(1, 10):
                xx = int(x0 + seg * k)
                cv2.line(img, (xx, y - 12), (xx, y + 12), (30, 20, 30), 1)
            cv2.putText(img, str(int(elixir)), (x0 - 40, y + 10), cv2.FONT_HERSHEY_SIMPLEX, 0.9,
                        (255, 255, 255), 2, cv2.LINE_AA)
            return img
