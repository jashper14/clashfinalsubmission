"""Input/output backends.

  adb     Android phone (USB debugging) or any ADB-reachable emulator
          (BlueStacks/LDPlayer/MuMu expose ADB on localhost).
  window  Any window on this computer: a PC emulator or a scrcpy mirror of
          your phone.  Captured with `mss`, clicked with `pyautogui`.
  sim     Built-in simulated match for demos and tests (no phone needed).
"""

from __future__ import annotations

import shutil
import subprocess
import threading

import numpy as np


class Device:
    name = "device"

    def screenshot(self) -> np.ndarray:  # BGR uint8
        raise NotImplementedError

    def tap(self, x: int, y: int) -> None:
        raise NotImplementedError

    def drag(self, x0: int, y0: int, x1: int, y1: int, duration_s: float = 0.15) -> None:
        """Press at (x0, y0), slide to (x1, y1), release (drag a card onto the arena)."""
        self.tap(x0, y0)
        self.tap(x1, y1)

    def close(self) -> None:
        pass


# --------------------------------------------------------------------- ADB
class AdbDevice(Device):
    name = "adb"

    def __init__(self, serial: str | None = None):
        if not shutil.which("adb"):
            raise RuntimeError("adb not found - install Android platform-tools (brew install android-platform-tools)")
        self.base = ["adb"] + (["-s", serial] if serial else [])
        devices = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=10).stdout
        lines = [l for l in devices.splitlines()[1:] if l.strip().endswith("device")]
        if not lines:
            raise RuntimeError("no ADB device connected - enable USB debugging and run `adb devices`")
        if serial is None and len(lines) > 1:
            raise RuntimeError("several ADB devices connected - set adb_serial in config.json")
        # one persistent shell keeps tap latency low (no process spawn per tap)
        self._shell = subprocess.Popen(
            self.base + ["shell"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, text=True, bufsize=1,
        )
        self._lock = threading.Lock()

    def screenshot(self) -> np.ndarray:
        # raw RGBA is much faster than PNG (no on-device compression)
        raw = subprocess.run(self.base + ["exec-out", "screencap"], capture_output=True, timeout=10).stdout
        if len(raw) < 16:
            raise RuntimeError("screencap returned no data")
        w = int.from_bytes(raw[0:4], "little")
        h = int.from_bytes(raw[4:8], "little")
        header = len(raw) - w * h * 4  # 12 bytes on old Android, 16 on new
        if header not in (12, 16):
            raise RuntimeError(f"unexpected screencap size ({len(raw)} bytes for {w}x{h})")
        rgba = np.frombuffer(raw, dtype=np.uint8, offset=header).reshape(h, w, 4)
        return np.ascontiguousarray(rgba[..., 2::-1])  # RGBA -> BGR

    def tap(self, x: int, y: int) -> None:
        with self._lock:
            self._shell.stdin.write(f"input tap {int(x)} {int(y)}\n")
            self._shell.stdin.flush()

    def drag(self, x0, y0, x1, y1, duration_s=0.15) -> None:
        with self._lock:
            self._shell.stdin.write(f"input swipe {int(x0)} {int(y0)} {int(x1)} {int(y1)} {int(duration_s * 1000)}\n")
            self._shell.stdin.flush()

    def close(self) -> None:
        try:
            self._shell.stdin.write("exit\n")
            self._shell.stdin.flush()
            self._shell.wait(timeout=2)
        except Exception:
            self._shell.kill()


# ------------------------------------------------------------------ window
class WindowDevice(Device):
    """Capture a screen region and click inside it.

    ``region`` is [left, top, width, height] in *screenshot* pixels of the
    full monitor (on Retina Macs that is 2x the logical point size; we
    convert when clicking).
    """

    name = "window"

    def __init__(self, region: list[int] | None, monitor_index: int = 1):
        import mss
        import pyautogui

        pyautogui.PAUSE = 0
        pyautogui.FAILSAFE = True  # slam the mouse into a corner to abort
        self._pg = pyautogui
        self._mss_factory = mss.mss
        self._local = threading.local()
        with mss.mss() as sct:
            mon = sct.monitors[monitor_index]
            full = np.array(sct.grab(mon))
        self.monitor = mon
        # pixels-per-point (2.0 on Retina)
        pts_w, _ = pyautogui.size()
        self.scale = full.shape[1] / float(pts_w)
        self.region = region or [0, 0, full.shape[1], full.shape[0]]
        self.hold_s = 0.06
        self.drag_hold_s, self.drag_move_s, self.drag_drop_s = 0.10, 0.30, 0.12
        if not accessibility_ok():
            print("! macOS is blocking synthetic clicks: give your terminal app Accessibility permission\n"
                  "  (System Settings > Privacy & Security > Accessibility), then quit and reopen it.")

    def _sct(self):
        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = self._local.sct = self._mss_factory()
        return sct

    def full_screenshot(self) -> np.ndarray:
        img = np.array(self._sct().grab(self.monitor))
        return np.ascontiguousarray(img[..., :3])

    def screenshot(self) -> np.ndarray:
        l, t, w, h = self.region
        s = self.scale
        box = {
            "left": int(self.monitor["left"] + l / s), "top": int(self.monitor["top"] + t / s),
            "width": int(w / s), "height": int(h / s),
        }
        img = np.array(self._sct().grab(box))[..., :3]
        if img.shape[1] != w or img.shape[0] != h:
            import cv2
            img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
        return np.ascontiguousarray(img)

    def tap(self, x: int, y: int) -> None:
        import time

        l, t, _, _ = self.region
        px = self.monitor["left"] + (l + x) / self.scale
        py = self.monitor["top"] + (t + y) / self.scale
        # a real press: move, settle, hold briefly, release. iPhone Mirroring
        # (and some emulators) drop zero-duration synthetic clicks.
        self._pg.moveTo(px, py)
        time.sleep(0.02)
        self._pg.mouseDown()
        time.sleep(self.hold_s)
        self._pg.mouseUp()

    def _to_screen(self, x, y):
        l, t, _, _ = self.region
        return (self.monitor["left"] + (l + x) / self.scale, self.monitor["top"] + (t + y) / self.scale)

    def drag(self, x0, y0, x1, y1, duration_s=0.15) -> None:
        import time

        ax, ay = self._to_screen(x0, y0)
        bx, by = self._to_screen(x1, y1)
        self._pg.moveTo(ax, ay)
        time.sleep(0.03)
        self._pg.mouseDown(button="left")
        time.sleep(self.drag_hold_s)  # finger rests on the card: game picks it up
        # dragTo posts genuine "left mouse dragged" events (plain moveTo with the
        # button held does not, and iPhone Mirroring then sees no swipe)
        self._pg.dragTo(bx, by, duration=self.drag_move_s, button="left", mouseDownUp=False)
        time.sleep(self.drag_drop_s)  # rest on the target so the drop registers
        self._pg.mouseUp(button="left")


def accessibility_ok() -> bool:
    """On macOS, clicks we post are silently dropped unless the app running
    Python (Terminal, iTerm, VS Code...) has Accessibility permission."""
    import sys

    if sys.platform != "darwin":
        return True
    try:
        import ctypes

        lib = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception:
        return True


# --------------------------------------------------------------------- sim
class SimDevice(Device):
    name = "sim"

    def __init__(self, sim=None):
        from .sim import Simulator

        self.sim = sim or Simulator()

    def screenshot(self) -> np.ndarray:
        return self.sim.render()

    def tap(self, x: int, y: int) -> None:
        self.sim.tap(x, y)


def open_device(cfg) -> Device:
    if cfg.backend == "adb":
        return AdbDevice(cfg.adb_serial)
    if cfg.backend == "window":
        dev = WindowDevice(cfg.window_region)
        dev.drag_hold_s, dev.drag_move_s, dev.drag_drop_s = cfg.drag_hold_s, cfg.drag_move_s, cfg.drag_drop_s
        return dev
    if cfg.backend == "sim":
        return SimDevice()
    raise ValueError(f"unknown backend {cfg.backend!r} (use adb, window or sim)")
