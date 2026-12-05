"""Live advice: spots enemy troops pushing at you and picks the best answer
from the cards in your hand.

Enemy units carry red level badges / health bars, so they can be located
without knowing which card they are.  Several badges close together mean a
swarm.  The player can add what the screen cannot tell: "enemy air left"."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .arena import COLS, LEFT_X, MID_X, RIGHT_X, ROWS, LocationSpec
from .cards import Card
from .config import Layout
from .roles import has_role

WATCH_FROM_TY = 10.5  # below the enemy towers, whose own health bars are red
DANGER_TY = 13.0

ANSWERS = {  # threat kind -> value of each role against it
    "tank": {"tank_killer": 5, "building": 4, "anti_air": 2, "body": 1},
    "swarm": {"splash": 5, "small_spell": 4, "body": 1},
    "air": {"anti_air": 5},
    "unit": {"body": 4, "building": 3, "tank_killer": 3, "anti_air": 3, "splash": 2},
}


@dataclass(frozen=True)
class Threat:
    kind: str  # tank | swarm | air | unit
    lane: str  # left | right
    tx: float
    ty: float


@dataclass(frozen=True)
class Advice:
    card: Card
    location: LocationSpec
    where: str
    reason: str
    affordable: bool
    threat: Threat | None = None


def find_threats(frame: np.ndarray, layout: Layout) -> list[Threat]:
    rect = layout.arena_rect
    x0, y0 = rect.to_pixel(0, WATCH_FROM_TY)
    x1, y1 = rect.to_pixel(COLS, ROWS)
    x0, y0 = max(x0, 0), max(y0, 0)
    roi = frame[y0:y1, x0:x1]
    if roi.size == 0:
        return []
    h, s, v = cv2.split(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV))
    red = (((h <= 6) | (h >= 174)) & (s >= 150) & (v >= 130)).astype(np.uint8)
    tile_w, tile_h = (rect.x1 - rect.x0) / COLS, (rect.y1 - rect.y0) / ROWS
    _, _, stats, centres = cv2.connectedComponentsWithStats(red)
    badges = []
    for (_, _, w, hh, area), (cx, cy) in zip(stats[1:], centres[1:]):
        if 0.4 <= w / tile_w <= 3.5 and 0.15 <= hh / tile_h <= 1.0 and area >= 0.5 * w * hh:
            badges.append(rect.to_tile(cx + x0, cy + y0))
    groups: list[list[tuple[float, float]]] = []
    for b in sorted(badges, key=lambda p: -p[1]):
        for g in groups:
            if any(abs(b[0] - p[0]) < 2.5 and abs(b[1] - p[1]) < 2.5 for p in g):
                g.append(b)
                break
        else:
            groups.append([b])
    out = []
    for g in groups:
        tx, ty = (float(v) for v in np.mean(g, axis=0))
        out.append(Threat("swarm" if len(g) >= 3 else "unit", "left" if tx < MID_X else "right", tx, ty))
    return sorted(out, key=lambda t: -t.ty)


def _tile(tx: float, ty: float) -> LocationSpec:
    return LocationSpec("tile", tile=(int(np.clip(tx, 0, COLS - 1)) + 1, ROWS - int(np.clip(ty, 0, ROWS - 1))))


def _defend(card: Card, t: Threat) -> tuple[LocationSpec, str]:
    lane_x = LEFT_X if t.lane == "left" else RIGHT_X
    if card.is_spell:
        return _tile(t.tx, min(t.ty + 1, ROWS - 1)), f"on the {t.lane} push"
    if card.kind == "building":
        return _tile(MID_X - 1 if t.lane == "left" else MID_X, 21), "centre, to pull them in"
    if has_role(card, "anti_air") and not has_role(card, "cycle"):
        return _tile(lane_x + (2 if t.lane == "left" else -2), 27), f"behind your {t.lane} tower"
    return _tile(lane_x, min(max(t.ty + 2, 18), 23)), f"in front of your {t.lane} tower"


def advise(hand: list[Card | None], elixir: float, threats: list[Threat]) -> Advice | None:
    cards = [c for c in hand if c]
    danger = next((t for t in threats if t.ty >= DANGER_TY), None)
    if danger:
        options = []
        for c in cards:
            worth = max((v for role, v in ANSWERS[danger.kind].items() if has_role(c, role)), default=0)
            if worth:
                options.append((worth - 0.4 * c.cost - 1.5 * max(0.0, c.cost - elixir), c))
        if not options:
            return None
        card = max(options, key=lambda o: o[0])[1]
        loc, where = _defend(card, danger)
        name = {"unit": "troop", "air": "air troop"}.get(danger.kind, danger.kind)
        return Advice(card, loc, where, f"enemy {name} on the {danger.lane}", elixir >= card.cost, danger)
    attackers = [c for c in cards if has_role(c, "win") and c.kind != "building"]
    if attackers and elixir >= 7:
        card = min(attackers, key=lambda c: c.cost)
        lane = "right" if any(t.lane == "left" for t in threats) else "left"
        feature = "tower" if card.can_deploy_anywhere else "bridge"
        return Advice(card, LocationSpec(feature, lane), f"{lane} {feature}", "elixir lead, attack now", elixir >= card.cost)
    return None
