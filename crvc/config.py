"""Configuration and screen calibration.

All pixel coordinates are stored in the coordinate space of the *capture
backend's screenshots* (device pixels for ADB, captured-region pixels for a
desktop window).  If the screenshot size later differs from the calibrated
size, coordinates are rescaled proportionally.
"""

from __future__ import annotations

import json
import os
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


class ConfigError(ValueError):
    """config.json has a value the controller cannot use."""


@dataclass
class Layout:
    """Pixel positions of the arena grid, hand slots and elixir bar for one screen size."""

    width: int
    height: int
    arena: list[float]
    hand_slots: list[list[float]]
    slot_size: list[float]
    elixir_bar: list[float]

    @classmethod
    def default_for(cls, width: int, height: int) -> "Layout":
        """Starting-point layout for a portrait 9:16 screen of this size."""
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


BACKENDS = ("sim", "adb", "window")
TAP_MODES = ("tap", "drag")
# (min, max) for numeric settings; out-of-range values are rejected with a clear message
RANGES: dict[str, tuple[float, float]] = {
    "stable_partial_s": (0.05, 3.0),
    "elixir_wait_s": (0.0, 60.0),
    "settle_s": (0.0, 2.0),
    "elixir_margin": (0.0, 2.0),
    "match_threshold": (0.1, 0.99),
    "poll_interval_s": (0.0, 1.0),
    "overlay_port": (1024, 65535),
    "drag_hold_s": (0.0, 2.0),
    "drag_move_s": (0.0, 3.0),
    "drag_drop_s": (0.0, 2.0),
    "tap_delay_s": (0.0, 1.0),
    "voice_db": (-120.0, 0.0),
}
SLOW_SPEECH_PAUSE_S = 0.8  # --slow-speech: wait this long for the next word before acting


@dataclass
class Config:
    """All settings, loaded from config.json (unknown keys are ignored)."""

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
        """Read and validate config.json; a missing file gives the defaults."""
        path = Path(path or DEFAULT_CONFIG_PATH)
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise ConfigError(f"{path} is not valid JSON: {e}") from e
        if not isinstance(data, dict):
            raise ConfigError(f"{path} must contain a JSON object")
        layout = data.pop("layout", None)
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        cfg = cls(**known)
        if layout:
            try:
                cfg.layout = Layout(**layout)
            except TypeError as e:
                raise ConfigError(f"layout in {path} is incomplete: {e}") from e
        cfg.validate()
        return cfg

    def validate(self) -> "Config":
        """Raise ConfigError naming the first unusable setting."""
        if self.backend not in BACKENDS:
            raise ConfigError(f"backend must be one of {BACKENDS}, not {self.backend!r}")
        if self.tap_mode not in TAP_MODES:
            raise ConfigError(f"tap_mode must be one of {TAP_MODES}, not {self.tap_mode!r}")
        for name, (lo, hi) in RANGES.items():
            v = getattr(self, name)
            if v is None and name == "voice_db":
                continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ConfigError(f"{name} must be a number from {lo:g} to {hi:g}, not {v!r}")
        if not isinstance(self.deck, list) or not all(isinstance(c, str) for c in self.deck):
            raise ConfigError("deck must be a list of card names")
        if not isinstance(self.macros, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                        for k, v in self.macros.items()):
            raise ConfigError("macros must map spoken phrases to command text")
        bb = self.battle_button
        if not (isinstance(bb, list) and len(bb) == 2 and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in bb)):
            raise ConfigError("battle_button must be [x, y] fractions of the screen, each from 0 to 1")
        wr = self.window_region
        if wr is not None and not (isinstance(wr, list) and len(wr) == 4 and all(isinstance(v, int) for v in wr)
                                   and wr[2] > 0 and wr[3] > 0):
            raise ConfigError("window_region must be [left, top, width, height] in whole pixels")
        if self.cr_api_base and not self.cr_api_base.startswith("https://"):
            raise ConfigError("cr_api_base must be an https:// URL (it carries your API token)")
        return self

    def save(self, path: str | Path | None = None) -> Path:
        """Write config.json (owner-only permissions where the OS supports it)."""
        path = Path(path or DEFAULT_CONFIG_PATH)
        data = asdict(self)
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(path, 0o600)  # it may hold an API token
        except OSError:
            pass
        return path

    def layout_for(self, width: int, height: int) -> Layout:
        """The calibrated layout scaled to this screenshot size (or the default)."""
        if self.layout is None:
            return Layout.default_for(width, height)
        return self.layout.scaled_to(width, height)
