"""Arena geometry.

The Clash Royale arena is an 18 x 32 tile grid.  Internally we use *tile
space*: floating point (tx, ty) where tx runs 0..18 left->right and ty runs
0..32 from the enemy's back wall (top of the screen) to your back wall
(bottom).  A tile with integer index (i, j) has its centre at (i+0.5, j+0.5).

  rows  0-14  enemy half         rows 15-16  river (bridges at cols 2-4, 13-15)
  rows 17-31  your half          enemy princess towers ~ row 6.5, yours ~ 25.5

Spoken tile coordinates ("tile 4 20") use 1-based columns (1 = far left) and
1-based rows counted from YOUR side (1 = behind your king, 32 = behind theirs).
"""

from __future__ import annotations

from dataclasses import dataclass

from .cards import Card

COLS = 18
ROWS = 32
OWN_HALF_MIN_TY = 17.0  # first tile row on your side of the river

LEFT_X = 3.5
RIGHT_X = 14.5
MID_X = 9.0

# lane zones: "left attack", "right defence" (rows in tile space, 0 = enemy back wall)
ZONE_FEATURES = ("attack", "defence")
ZONE_TROOP_ATTACK_TY = 18.5  # one row behind the bridge tile, still on our side
ZONE_TROOP_DEFENCE_TY = 23.5  # just in front of our princess tower
ZONE_SPELL_ATTACK_TY = 6.5  # the enemy princess tower
ZONE_SPELL_DEFENCE_TY = 20.5  # over our half of the lane, where pushes are met


@dataclass(frozen=True)
class LocationSpec:
    """What the player *said* about a location, before resolving it."""

    feature: str  # bridge | tower | king | back | front | middle | tile
    lateral: str | None = None  # left | right | middle | None
    owner: str | None = None  # own | enemy | None (= default for the card)
    tile: tuple[int, int] | None = None  # spoken (col, row), 1-based

    def describe(self) -> str:
        if self.feature == "tile" and self.tile:
            return f"tile {self.tile[0]},{self.tile[1]}"
        parts = []
        if self.owner == "enemy":
            parts.append("enemy")
        elif self.owner == "own":
            parts.append("my")
        if self.lateral and self.lateral != "middle":
            parts.append(self.lateral)
        parts.append({"middle": "middle", "back": "back", "front": "front"}.get(self.feature, self.feature))
        return " ".join(parts)


@dataclass(frozen=True)
class Target:
    """A resolved placement in tile space."""

    label: str
    tx: float
    ty: float
    clamped: bool = False


def _spell_like(card: Card | None) -> bool:
    return bool(card and card.can_deploy_anywhere)


def resolve(spec: LocationSpec, card: Card | None) -> Target:
    """Turn a spoken location into tile coordinates for ``card``.

    Troops/buildings default to *your* side; spells (and Miner, Goblin
    Barrel, Goblin Drill, ...) default to the *enemy* side for towers and
    king, and to the bridge itself for "left/right bridge".
    """
    spell = _spell_like(card)
    lat_x = {"left": LEFT_X, "right": RIGHT_X, "middle": MID_X, None: MID_X}[spec.lateral]
    side = spec.owner or ("enemy" if spell else "own")
    label = spec.describe()

    if spec.feature == "tile" and spec.tile:
        col, row = spec.tile
        col = min(max(col, 1), COLS)
        row = min(max(row, 1), ROWS)
        tx, ty = col - 0.5, ROWS - row + 0.5
    elif spec.feature == "bridge":
        if spell:
            tx, ty = lat_x, 16.0  # centre of the bridge itself
        else:
            tx, ty = lat_x, 17.5  # first deployable tile in front of it
    elif spec.feature == "tower":
        if side == "enemy":
            tx, ty = lat_x, 6.5  # on the enemy princess tower
        elif spell:
            tx, ty = lat_x, 25.5  # on my own tower (e.g. log/zap defence)
        else:
            tx, ty = lat_x, 22.0  # just in front of my tower
    elif spec.feature == "king":
        if side == "enemy":
            tx, ty = MID_X, 3.0
        elif spell:
            tx, ty = MID_X, 28.5
        else:
            tx, ty = MID_X, 26.0  # in front of my king tower
    elif spec.feature == "back":
        if side == "enemy" and spell:
            tx, ty = lat_x, 1.5
        elif spec.lateral in ("left", "right"):
            tx, ty = lat_x, 28.5  # behind my princess tower
        else:
            tx, ty = MID_X, 31.5  # behind my king
    elif spec.feature == "front":
        tx, ty = lat_x, 21.5
    elif spec.feature in ZONE_FEATURES:
        if spec.feature == "attack":
            ty = ZONE_SPELL_ATTACK_TY if spell else ZONE_TROOP_ATTACK_TY
        else:
            ty = ZONE_SPELL_DEFENCE_TY if spell else ZONE_TROOP_DEFENCE_TY
        tx = lat_x
    else:  # middle
        tx, ty = lat_x if spec.lateral in ("left", "right") else MID_X, 22.0
        if spec.lateral in ("left", "right"):
            ty = 21.5

    clamped = False
    if not spell and card is not None and ty < OWN_HALF_MIN_TY:
        ty, clamped = OWN_HALF_MIN_TY + 0.5, True
    return Target(label, tx, ty, clamped)


@dataclass
class ArenaRect:
    """Pixel rectangle covering the full 18x32 tile grid on the screenshot."""

    x0: float
    y0: float
    x1: float
    y1: float

    def to_pixel(self, tx: float, ty: float) -> tuple[int, int]:
        px = self.x0 + (tx / COLS) * (self.x1 - self.x0)
        py = self.y0 + (ty / ROWS) * (self.y1 - self.y0)
        return int(round(px)), int(round(py))

    def to_tile(self, px: float, py: float) -> tuple[float, float]:
        tx = (px - self.x0) / (self.x1 - self.x0) * COLS
        ty = (py - self.y0) / (self.y1 - self.y0) * ROWS
        return tx, ty
