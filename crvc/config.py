"""Configuration and screen calibration.

All pixel coordinates are stored in the coordinate space of the *capture
backend's screenshots* (device pixels for ADB, captured-region pixels for a
desktop window).  If the screenshot size later differs from the calibrated
size, coordinates are rescaled proportionally.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .arena import ArenaRect

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config.json"
DEFAULT_MODEL_DIR = ROOT / "models" / "vosk-model-small-en-us-0.15"
TEMPLATE_DIR = ROOT / "templates"

# Default layout as fractions of a portrait 9:16 game screen.  These are a
# starting point only - run `python -m crvc calibrate` for your device.
DEFAULT_LAYOUT = {
    "arena": [0.072, 0.147, 0.928, 0.837],  # x0, y0, x1, y1 of the 18x32 grid
    "hand_slots": [[0.315, 0.900], [0.488, 0.900], [0.661, 0.900], [0.834, 0.900]],
    "slot_size": [0.150, 0.110],  # width, height of one hand card
    "elixir_bar": [0.285, 0.968, 0.965],  # x0, y, x1
}


@dataclass
class Layout:
    width: int
    height: int
    arena: list[float]
    hand_slots: list[list[float]]
    slot_size: list[float]
    elixir_bar: list[float]

    @classmethod
    def default_for(cls, width: int, height: int) -> "Layout":
        d = DEFAULT_LAYOUT
        a = d["arena"]
        return cls(
            width=width,
            height=height,
            arena=[a[0] * width, a[1] * height, a[2] * width, a[3] * height],
            hand_slots=[[x * width, y * height] for x, y in d["hand_slots"]],
            slot_size=[d["slot_size"][0] * width, d["slot_size"][1] * height],
            elixir_bar=[d["elixir_bar"][0] * width, d["elixir_bar"][1] * height, d["elixir_bar"][2] * width],
        )

    def scaled_to(self, width: int, height: int) -> "Layout":
        """Rescale if the live screenshot size differs from calibration."""
        if (width, height) == (self.width, self.height):
            return self
        sx, sy = width / self.width, height / self.height
        return Layout(
            width=width,
            height=height,
            arena=[self.arena[0] * sx, self.arena[1] * sy, self.arena[2] * sx, self.arena[3] * sy],
            hand_slots=[[x * sx, y * sy] for x, y in self.hand_slots],
            slot_size=[self.slot_size[0] * sx, self.slot_size[1] * sy],
            elixir_bar=[self.elixir_bar[0] * sx, self.elixir_bar[1] * sy, self.elixir_bar[2] * sx],
        )

    @property
    def arena_rect(self) -> ArenaRect:
        return ArenaRect(*self.arena)

    def slot_box(self, i: int) -> tuple[int, int, int, int]:
        """(x0, y0, x1, y1) pixel box of hand slot ``i``."""
        cx, cy = self.hand_slots[i]
        w, h = self.slot_size
        x0, y0 = int(round(cx - w / 2)), int(round(cy - h / 2))
        x0, y0 = max(x0, 0), max(y0, 0)
        x1 = min(int(round(cx + w / 2)), self.width)
        y1 = min(int(round(cy + h / 2)), self.height)
        return x0, y0, x1, y1


@dataclass
class Config:
    backend: str = "sim"  # sim | adb | window
    adb_serial: str | None = None
    window_region: list[int] | None = None  # [left, top, width, height] in screen pixels
    layout: Layout | None = None
    deck: list[str] = field(default_factory=list)
    player_tag: str = ""  # your Clash Royale tag, e.g. "#ABC123"
    cr_token: str = ""  # official API token (or set the CR_API_TOKEN environment variable)
    cr_api_base: str = "https://api.clashroyale.com/v1"
    voice_db: float | None = None  # your voice level, measured by `mic-setup`; quieter voices are ignored
    card_costs: dict[str, int] = field(default_factory=dict)
    macros: dict[str, str] = field(default_factory=dict)  # voice combos: phrase -> commands
    speculative: bool = True  # fire finished commands before you stop speaking
    stable_partial_s: float = 0.3  # transcript unchanged this long = speaker paused
    vosk_model: str = str(DEFAULT_MODEL_DIR)
    elixir_wait_s: float = 6.0  # how long to wait for elixir before giving up
    settle_s: float = 0.15  # wait this long after a tap before trusting the screen again
    elixir_margin: float = 0.1  # require this much extra fill before tapping (read noise)
    match_threshold: float = 0.55  # min template correlation to trust a card
    poll_interval_s: float = 0.05
    overlay_port: int = 8765
    tap_mode: str = "tap"  # "tap" = tap card then tap arena; "drag" = drag card onto the arena
    drag_hold_s: float = 0.10  # drag mode: press on the card this long before moving
    drag_move_s: float = 0.30  # drag mode: time to slide from card to target
    drag_drop_s: float = 0.12  # drag mode: rest on the target before releasing
    tap_delay_s: float = 0.05  # pause between selecting a card and tapping the arena
    templates_dir: str = str(TEMPLATE_DIR)
    battle_button: list[float] = field(default_factory=lambda: [0.5, 0.80])  # home-screen Battle button, fraction of the screen

    # ----------------------------------------------------------------- io
    @classmethod
    def load(cls, path: str | Path | None = None) -> "Config":
        path = Path(path or DEFAULT_CONFIG_PATH)
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        layout = data.pop("layout", None)
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        cfg = cls(**known)
        if layout:
            cfg.layout = Layout(**layout)
        return cfg

    def save(self, path: str | Path | None = None) -> Path:
        path = Path(path or DEFAULT_CONFIG_PATH)
        data = asdict(self)
        path.write_text(json.dumps(data, indent=2))
        return path

    def layout_for(self, width: int, height: int) -> Layout:
        if self.layout is None:
            return Layout.default_for(width, height)
        return self.layout.scaled_to(width, height)
