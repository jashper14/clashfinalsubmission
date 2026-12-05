"""Command line entry point:  python -m crvc <command>

  run             start the controller (voice + overlay)          [default]
  calibrate       click a few points on your game screen once
  learn           teach the controller what your deck's cards look like
  parse "text"    show how a sentence is understood
  wav FILE        recognize + parse a 16 kHz mono WAV file
  test-mic        live transcription only (no taps)
  deck NAMES      set your 8-card deck by hand, e.g. deck "hog, valk, fireball, ..."
  coach           load deck + match history from your profile, suggest a cheaper deck
  mic-setup       measure hall noise and your voice so other voices are ignored
  bench           measured accuracy + reaction time (synthesized speech, simulator; --noise adds crowd noise)
  demo            hands-free scripted match in the simulator with the overlay
  download-model  fetch the offline Vosk speech model (~40 MB)
  doctor          check that everything is set up
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

from .config import ROOT, SLOW_SPEECH_PAUSE_S, Config, ConfigError, Layout


def templates_dir(cfg: Config) -> Path:
    return Path(cfg.templates_dir) / cfg.backend


def deck_cards(cfg: Config):
    """Card objects for the configured deck (None = all cards)."""
    from .cards import get_card

    if not cfg.deck:
        return None
    cards = [get_card(n) for n in cfg.deck]
    bad = [n for n, c in zip(cfg.deck, cards) if c is None]
    if bad:
        raise SystemExit(f"unknown card(s) in config deck: {bad}")
    return cards


def _cfg(args) -> Config:
    """Config from --config (or config.json) with command-line overrides applied."""
    cfg = Config.load(args.config)
    if getattr(args, "backend", None):
        cfg.backend = args.backend
    if getattr(args, "slow_speech", False):
        cfg.stable_partial_s = max(cfg.stable_partial_s, SLOW_SPEECH_PAUSE_S)
    if getattr(args, "pause", None) is not None:
        cfg.stable_partial_s = args.pause
    return cfg.validate()


# ---------------------------------------------------------------- run
def seed_sim_templates(cfg: Config, sim) -> None:
    from .vision import HandReader

    reader = HandReader(templates_dir(cfg))
    for card in sim.deck:
        if card.key not in reader.templates:
            reader.learn(sim._faces[card.key], card)


def build(cfg: Config, verbose=True, enemy_every_s=None):
    """Controller wired to the configured device (or a fresh simulator)."""
    from .controller import Controller, EventBus
    from .devices import SimDevice, open_device
    from .vision import HandReader

    if cfg.backend == "sim":
        from .sim import Simulator

        cfg.layout = None  # a phone/window calibration does not fit the simulator's screen
        sim = Simulator(deck=cfg.deck or None, enemy_every_s=enemy_every_s)
        cfg.deck = [c.name for c in sim.deck]
        device = SimDevice(sim)
        seed_sim_templates(cfg, device.sim)
    else:
        device = open_device(cfg)
    reader = HandReader(templates_dir(cfg), cfg.match_threshold, cfg.deck or None)
    return Controller(cfg, device, reader, EventBus(), verbose=verbose)


def _setup_warnings(cfg: Config, ctrl) -> list[str]:
    """Things that make a real match unreliable, with the command that fixes each."""
    out = []
    if len(cfg.deck) != 8:
        out.append("YOUR DECK IS NOT SET. Voice accuracy is much lower. Run `python -m crvc coach` or `python -m crvc deck ...`")
    if cfg.backend == "sim":
        return out
    if cfg.voice_db is None:
        out.append("Microphone not set up: other people's voices may play your cards. Run `python -m crvc mic-setup`")
    if not ctrl.hand.templates:
        out.append("No card templates yet. Run `python -m crvc learn` during a match, or say "
                   "\"slot one is <card>\" for each slot while playing.")
    if cfg.layout is None:
        out.append("Not calibrated - using default layout. Run `python -m crvc calibrate` for accuracy.")
    return out


def cmd_run(args) -> int:
    from .overlay import start_overlay
    from .parser import grammar_phrases

    cfg = _cfg(args)
    ctrl = build(cfg, enemy_every_s=12.0)
    for w in _setup_warnings(cfg, ctrl):
        print("! " + w)
    ctrl.start()
    server, _ = start_overlay(ctrl, args.port or cfg.overlay_port, not args.no_browser,
                              "   (OBS: add as Browser Source, append ?transparent)")

    mic = None
    mic_lock = threading.Lock()
    rec = None
    if not args.no_voice:
        try:
            from .speech import MicListener, Recognizer

            rec = Recognizer(cfg.vosk_model, grammar_phrases(deck_cards(cfg), cfg.macros))
        except (OSError, ImportError, RuntimeError) as e:  # model missing, vosk not installed
            print(f"! Voice disabled: {e}")

    def mic_failed(msg: str) -> None:
        nonlocal mic
        with mic_lock:
            mic = None
        ctrl.mic_live = False
        ctrl.bus.emit("mic", on=False, error=msg)
        print(f"! {msg}. Check the microphone, then press Enter or 'Next battle' to retry.")

    def mic_on() -> None:
        nonlocal mic
        with mic_lock:
            if rec is None or mic is not None:
                return
            mic = MicListener(
                rec,
                on_utterance=lambda u: ctrl.submit_text(u.text, u.speech_end, u.heard_at, u.utt_id),
                on_partial=ctrl.submit_partial,
                device=args.mic,
                voice_db=cfg.voice_db,
                on_error=mic_failed,
            )
            mic.start()
            ctrl.mic_live = True
            ctrl.bus.emit("mic", on=True)
            print("Microphone ON")

    def mic_off() -> None:
        nonlocal mic
        with mic_lock:
            if mic is None:
                return
            mic.stop()  # closes the audio stream: nothing is heard or recorded
            mic = None
            ctrl.mic_live = False
            ctrl.bus.emit("mic", on=False)
            print("Microphone OFF (match over). Press Enter here or 'Next battle' in the overlay to listen again.")

    ctrl.phase_listeners.append(lambda ph: mic_off() if ph == "over" else mic_on())
    ctrl.mic_on, ctrl.mic_off = mic_on, mic_off
    if rec is not None:
        mic_on()
        print("Listening... say \"battle\" on the home screen, then commands like \"hog rider left bridge\"")
    print("Type commands here too (Ctrl+C to quit).")
    try:
        while True:
            line = sys.stdin.readline()
            if not line:
                while True:
                    time.sleep(3600)
            if not line.strip() and (ctrl.match.phase == "over" or (rec is not None and mic is None)):
                ctrl.home()
                mic_on()
            elif line.strip():
                ctrl.submit_text(line.strip())
    except KeyboardInterrupt:
        pass
    finally:
        mic_off()
        ctrl.stop()
        server.shutdown()
        ctrl.device.close()
    return 0


# ---------------------------------------------------------- calibrate
def _click_points(img, prompts: list[str], window="CRVC calibrate"):
    import cv2

    h, w = img.shape[:2]
    scale = min(1.0, 900 / h)
    view = cv2.resize(img, (int(w * scale), int(h * scale))) if scale < 1 else img.copy()
    points: list[tuple[float, float]] = []

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN and len(points) < len(prompts):
            points.append((x / scale, y / scale))

    cv2.namedWindow(window)
    cv2.setMouseCallback(window, on_mouse)
    while len(points) < len(prompts):
        canvas = view.copy()
        for p in points:
            cv2.circle(canvas, (int(p[0] * scale), int(p[1] * scale)), 6, (0, 255, 255), -1)
        msg = f"{len(points) + 1}/{len(prompts)}: {prompts[len(points)]}"
        cv2.rectangle(canvas, (0, 0), (canvas.shape[1], 30), (0, 0, 0), -1)
        cv2.putText(canvas, msg, (8, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.imshow(window, canvas)
        key = cv2.waitKey(30) & 0xFF
        if key == 27:
            cv2.destroyAllWindows()
            raise SystemExit("calibration aborted")
        if key in (8, 127) and points:  # backspace = undo
            points.pop()
    cv2.destroyAllWindows()
    cv2.waitKey(1)
    return points


def layout_from_clicks(width, height, pts) -> Layout:
    """pts: enemy-left tower centre, my-right tower centre, card1 top-left,
    card1 bottom-right, card4 centre, elixir bar left end, elixir bar right end."""
    (ex, ey), (mx, my), (c1x0, c1y0), (c1x1, c1y1), (c4x, c4y), (bx0, by0), (bx1, by1) = pts
    # tower centres in tile space: enemy-left (3.5, 6.5), my-right (14.5, 25.5)
    sx = (mx - ex) / (14.5 - 3.5)
    sy = (my - ey) / (25.5 - 6.5)
    if sx <= 0 or sy <= 0:
        raise ValueError("tower clicks are in the wrong order (enemy LEFT first, then YOUR RIGHT)")
    x0, y0 = ex - 3.5 * sx, ey - 6.5 * sy
    arena = [x0, y0, x0 + 18 * sx, y0 + 32 * sy]
    c1 = ((c1x0 + c1x1) / 2, (c1y0 + c1y1) / 2)
    slots = [[c1[0] + (c4x - c1[0]) * k / 3, c1[1]] for k in range(4)]  # the hand is one straight row
    size = [abs(c1x1 - c1x0), abs(c1y1 - c1y0)]
    return Layout(width, height, arena, slots, size, [min(bx0, bx1), (by0 + by1) / 2, max(bx0, bx1)])


def river_offset(img, layout: Layout) -> float:
    """Tower sprites are drawn taller than their tiles, so clicking their
    visual centre puts the grid slightly high.  Find the river (blue water
    between the bridges) and return the pixel shift that centres row 16 on it."""
    import cv2
    import numpy as np

    x0, y0, x1, y1 = layout.arena
    tile_h = (y1 - y0) / 32
    expected = y0 + 16 * tile_h
    w = x1 - x0
    ya, yb = int(max(0, expected - 4 * tile_h)), int(min(img.shape[0], expected + 4 * tile_h))
    xa, xb = int(x0 + w * 0.3), int(x0 + w * 0.7)  # between the bridges
    if yb - ya < 5 or xb - xa < 5:
        return 0.0
    hsv = cv2.cvtColor(img[ya:yb, xa:xb], cv2.COLOR_BGR2HSV)
    water = ((hsv[..., 0] > 88) & (hsv[..., 0] < 118) & (hsv[..., 1] > 110) & (hsv[..., 2] > 110)).mean(axis=1)
    rows = np.where(water > 0.5)[0]
    if len(rows) < 2:
        return 0.0
    centre = ya + (rows.min() + rows.max()) / 2
    shift = centre - expected
    return float(shift) if abs(shift) <= 2.5 * tile_h else 0.0


def draw_layout(img, layout: Layout):
    import cv2

    from .arena import resolve
    from .parser import CommandParser

    out = img.copy()
    rect = layout.arena_rect
    for i in range(19):
        cv2.line(out, rect.to_pixel(i, 0), rect.to_pixel(i, 32), (0, 255, 255), 1)
    for j in range(33):
        cv2.line(out, rect.to_pixel(0, j), rect.to_pixel(18, j), (0, 255, 255), 1)
    for i in range(4):
        x0, y0, x1, y1 = layout.slot_box(i)
        cv2.rectangle(out, (x0, y0), (x1, y1), (0, 255, 0), 2)
    x0, y, x1 = (int(v) for v in layout.elixir_bar)
    cv2.line(out, (x0, y), (x1, y), (255, 0, 255), 3)
    p = CommandParser()
    for phrase in ("left bridge", "right bridge", "middle", "back"):
        loc = p.parse(f"knight {phrase}")[0].location
        t = resolve(loc, p.alias["knight"])
        cv2.circle(out, rect.to_pixel(t.tx, t.ty), 7, (0, 0, 255), -1)
    return out


def cmd_set_battle(args) -> int:
    """Click the Battle button on a home-screen capture once; "battle" then taps there."""
    from .devices import open_device

    cfg = _cfg(args)
    dev = open_device(cfg)
    img = dev.screenshot()
    print("Open the Clash Royale home screen. Click the yellow Battle button.")
    (x, y), = _click_points(img, ["click the Battle button"])
    cfg.battle_button = [round(x / img.shape[1], 4), round(y / img.shape[0], 4)]
    cfg.save(args.config)
    print(f"Saved battle_button = {cfg.battle_button}")
    return 0


def cmd_calibrate(args) -> int:
    import cv2

    from .devices import open_device

    cfg = _cfg(args)
    if cfg.backend == "sim":
        print("The simulator is already calibrated. Use --backend adb or --backend window.")
        return 1
    if cfg.backend == "window":
        from .devices import WindowDevice

        dev = WindowDevice(None)
        full = dev.full_screenshot()
        print("Drag a box around the game area (just the game, portrait), then press ENTER.")
        scale = min(1.0, 900 / full.shape[0])
        small = cv2.resize(full, (int(full.shape[1] * scale), int(full.shape[0] * scale)))
        x, y, w, h = cv2.selectROI("Select the game area", small, showCrosshair=False)
        cv2.destroyAllWindows()
        cv2.waitKey(1)
        if w == 0 or h == 0:
            raise SystemExit("no region selected")
        cfg.window_region = [int(x / scale), int(y / scale), int(w / scale), int(h / scale)]
        dev.region = cfg.window_region
    else:
        dev = open_device(cfg)
    print("\nNow, with a match showing (Training Camp is ideal: hand + elixir bar visible),")
    input(">>> click this Terminal window and press ENTER to take the screenshot <<< ")
    img = dev.screenshot()
    prompts = [
        "click the CENTRE of the ENEMY LEFT princess tower",
        "click the CENTRE of YOUR RIGHT princess tower",
        "click the TOP-LEFT corner of hand card 1 (leftmost big card)",
        "click the BOTTOM-RIGHT corner of hand card 1",
        "click the CENTRE of hand card 4 (rightmost)",
        "click the LEFT end of the pink elixir bar",
        "click the RIGHT end of the elixir bar",
    ]
    pts = _click_points(img, prompts)
    cfg.layout = layout_from_clicks(img.shape[1], img.shape[0], pts)
    shift = river_offset(img, cfg.layout)
    if shift:
        cfg.layout.arena[1] += shift
        cfg.layout.arena[3] += shift
        print(f"Auto-aligned the grid to the river ({shift:+.0f} px).")
    path = cfg.save(args.config)
    preview = draw_layout(img, cfg.layout)
    out = ROOT / "calibration_preview.png"
    cv2.imwrite(str(out), preview)
    print(f"Saved {path}\nPreview with grid + sample targets: {out}")
    dev.close()
    return 0


# --------------------------------------------------------------- learn
def cmd_learn(args) -> int:
    import cv2

    from .cards import get_card
    from .devices import open_device
    from .parser import CommandParser
    from .vision import HandReader, crop

    cfg = _cfg(args)
    if cfg.backend == "sim":
        print("The simulator seeds its own templates automatically.")
        return 0
    dev = open_device(cfg)
    reader = HandReader(templates_dir(cfg), cfg.match_threshold)
    parser = CommandParser()
    print("During a match: each round we screenshot your hand and you type the 4 card names.")
    print("Press ENTER on an empty name to skip a slot; type 'q' to finish.")
    while True:
        if input("\nENTER = capture hand, q = quit: ").strip().lower() == "q":
            break
        img = dev.screenshot()
        layout = cfg.layout_for(img.shape[1], img.shape[0])
        current = reader.read(img, layout)
        crops = [crop(img, layout.slot_box(i)).copy() for i in range(4)]
        strip = cv2.hconcat([cv2.resize(c, (120, 150)) for c in crops])
        cv2.imwrite(str(ROOT / "hand_capture.png"), strip)
        print(f"(saved {ROOT / 'hand_capture.png'} so you can check the crops)")
        for i, c in enumerate(crops):
            guess = current[i].card.name if current[i].card else "?"
            name = input(f"  slot {i + 1} [currently recognized: {guess}] = ").strip()
            if name.lower() == "q":
                return 0
            if not name:
                continue
            card = get_card(name)
            if card is None:
                hit = parser._match_card_at(name.lower().split(), 0, allow_fuzzy=True)
                card = hit[0] if hit else None
            if card is None:
                print(f"    unknown card '{name}', skipped")
                continue
            reader.learn(c, card)
            print(f"    learned {card.name}")
    print("Known cards:", ", ".join(reader.known_cards) or "none")
    dev.close()
    return 0


# --------------------------------------------------------------- misc
def cmd_parse(args) -> int:
    from .arena import resolve
    from .parser import CommandParser

    p = CommandParser()
    for c in p.parse(" ".join(args.text)):
        line = c.describe()
        if c.kind == "play":
            t = resolve(c.location, c.card)
            line += f"   tile=({t.tx:.1f}, {t.ty:.1f})" + ("  [clamped]" if t.clamped else "")
        print(line)
    return 0


def cmd_wav(args) -> int:
    from .parser import CommandParser, grammar_phrases
    from .speech import Recognizer, transcribe_wav

    cfg = _cfg(args)
    rec = Recognizer(cfg.vosk_model, grammar_phrases(deck_cards(cfg), cfg.macros))
    p = CommandParser(deck=cfg.deck or None)
    t0 = time.perf_counter()
    for u in transcribe_wav(rec, args.file):
        print(f'heard "{u.text}" (conf {u.confidence:.2f})')
        for c in p.parse(u.text):
            print("   ", c.describe())
    print(f"decoded in {(time.perf_counter() - t0) * 1000:.0f} ms")
    return 0


def cmd_test_mic(args) -> int:
    from .parser import CommandParser, grammar_phrases
    from .speech import MicListener, Recognizer

    cfg = _cfg(args)
    rec = Recognizer(cfg.vosk_model, grammar_phrases(deck_cards(cfg), cfg.macros))
    if rec.missing:
        print(f"(words unknown to this model, ignored: {', '.join(rec.missing[:20])}{'...' if len(rec.missing) > 20 else ''})")
    p = CommandParser(deck=cfg.deck or None)

    def show(u):
        lag = f"{(u.heard_at - u.speech_end) * 1000:.0f} ms after you stopped" if u.speech_end else ""
        print(f'heard "{u.text}"  {lag}')
        for c in p.parse(u.text):
            print("   ", c.describe())

    mic = MicListener(rec, show, device=args.mic, voice_db=cfg.voice_db)
    mic.start()
    print("Speak (Ctrl+C to stop)...")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        mic.stop()
    return 0


def _save_deck(cfg: Config, names: list[str], path) -> None:
    from .cards import get_card

    unknown = [n for n in names if get_card(n) is None]
    if unknown:
        print(f"! Not in this app's card list, so they cannot be played by voice: {', '.join(unknown)}")
    cfg.deck = [get_card(n).name for n in names if get_card(n)]
    cfg.save(path)
    print("Voice deck: " + ", ".join(cfg.deck))


def cmd_deck(args) -> int:
    from .cards import build_alias_table, normalize_phrase

    cfg = _cfg(args)
    names = [n.strip() for n in " ".join(args.cards).split(",") if n.strip()]
    if names:
        table = build_alias_table()
        cards = [table.get(normalize_phrase(n)) for n in names]
        bad = [n for n, c in zip(names, cards) if c is None]
        if bad or len({c.key for c in cards if c}) != 8:
            raise SystemExit(f"need 8 different cards, separated by commas. Unknown: {bad or 'none'}")
        _save_deck(cfg, [c.name for c in cards], args.config)
    else:
        print("Voice deck: " + (", ".join(cfg.deck) or "not set"))
    return 0


def cmd_coach(args) -> int:
    from .coach import CoachError, load_history, suggest_deck, sync

    cfg = _cfg(args)
    try:
        history = sync(cfg)
        _save_deck(cfg, history["current_deck"], args.config)
    except CoachError as e:
        print(f"! {e}")
        history = load_history()
        if not history:
            return 1
        print("Using the match history saved earlier.")
    d = suggest_deck(history)
    if d is None:
        print("No usable battles found yet.")
        return 1
    print(f"\nSuggested deck (average elixir {d.old_avg} -> {d.avg}, from {d.battles} battles, "
          f"{d.win_rate:.0%} wins with the deck it is based on):")
    print("  " + ", ".join(d.deck))
    for r in d.reasons:
        print("  - " + r)
    print("\nTo use it, build it in the game, then run this command again so the voice deck matches.")
    return 0


def cmd_mic_setup(args) -> int:
    import numpy as np

    from .speech import record_levels

    cfg = _cfg(args)
    input("1/2  Stay SILENT for 4 seconds. Press ENTER to start... ")
    noise = float(np.percentile(record_levels(4, args.mic), 90))
    input('2/2  Say "hog rider left bridge, fireball right bridge" at match volume. Press ENTER, then speak... ')
    voice = float(np.percentile(record_levels(5, args.mic), 85))
    margin = voice - noise
    print(f"Hall noise {noise:.0f} dB, your voice {voice:.0f} dB: you are {margin:.0f} dB louder.")
    if margin < 10:
        print("TOO CLOSE to the noise. Use a headset mic 2-3 cm from your mouth, then run this again. Nothing saved.")
        return 1
    cfg.voice_db = round(voice, 1)
    cfg.save(args.config)
    print("Saved. Run this again whenever you change microphone, seat or volume.")
    return 0


def cmd_download(args) -> int:
    from .speech import download_model

    path = download_model(ROOT / "models")
    print(f"Model ready at {path}")
    return 0


def cmd_doctor(args) -> int:
    import importlib
    import shutil
    import subprocess

    cfg = _cfg(args)
    ok = True
    for mod in ("numpy", "cv2", "vosk", "sounddevice", "mss", "pyautogui"):
        try:
            importlib.import_module(mod)
            print(f"[ok]   python module {mod}")
        except Exception as e:
            ok = False
            print(f"[fail] python module {mod}: {e}")
    model = Path(cfg.vosk_model)
    print(f"[{'ok' if model.exists() else 'fail'}]   speech model {model}")
    ok &= model.exists()
    print(f"[info] backend = {cfg.backend}; calibrated = {cfg.layout is not None}")
    if shutil.which("adb"):
        try:
            out = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=10).stdout.strip()
        except subprocess.TimeoutExpired:
            out = "adb did not answer within 10 s"
        print("[info] adb devices:\n       " + out.replace("\n", "\n       "))
    else:
        print("[info] adb not installed (only needed for the adb backend)")
    tdir = templates_dir(cfg)
    known = sorted(p.name for p in tdir.iterdir() if p.is_dir()) if tdir.exists() else []
    print(f"[info] card templates for {cfg.backend}: {', '.join(known) or 'none'}")
    try:
        import sounddevice as sd

        dev = sd.query_devices(kind="input")
        print(f"[ok]   microphone: {dev['name']}")
    except Exception as e:
        print(f"[warn] microphone: {e}")
    return 0 if ok else 1

# ------------------------------------------------------- bench / demo
SCRIPT = [  # (spoken line, expected [(card, placement label)])
    ("Drop Valkyrie in the middle, then Fireball the right bridge.",
     [("Valkyrie", "middle"), ("Fireball", "right bridge")]),
    ("Hog rider left bridge, then ice spirit left bridge.",
     [("Hog Rider", "left bridge"), ("Ice Spirit", "left bridge")]),
    ("Log the right bridge.", [("The Log", "right bridge")]),
    ("Cannon in the middle.", [("Cannon", "middle")]),
    ("Spell their king.", [("Fireball", "enemy king")]),
    ("Musketeer behind the left tower.", [("Musketeer", "left back")]),
    ("Cheapest card right.", [("Skeletons", "right bridge")]),
    ("Slot one at the back.", [("Valkyrie", "back")]),
]


def _speak_to_wav(text: str, out: Path) -> Path:
    from . import tts

    if not tts.available():
        raise SystemExit("bench/demo need an offline speech synthesizer (macOS `say` or Windows); use `run` and speak.")
    return tts.speak_to_wav(text, out)


def run_script(ctrl, rec, script, realtime=True, play_audio=False, gap_s=0.0, out=print):
    """Speak each line through the live decoder into the simulator and grade it."""
    import statistics
    import tempfile

    from . import tts
    from .speech import stream_wav

    sim = ctrl.device.sim
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, (line, expected) in enumerate(script, 1):
            wav = _speak_to_wav(line, Path(tmp) / f"{i}.wav")
            sim.set_elixir(10)
            ctrl.wait_snapshot_after(time.perf_counter() + 0.05, 1.0)
            n0, p0 = len(ctrl.history), len(sim.played)
            heard = []
            player = tts.play(wav) if play_audio else None

            def final(u):
                heard.append(u.text)
                ctrl.submit_text(u.text, u.speech_end, u.heard_at, u.utt_id)

            stream_wav(rec, str(wav), final, ctrl.submit_partial, realtime=realtime)
            ctrl.wait_idle(10)
            if player:
                player.wait()
            jobs = ctrl.history[n0:]
            played = [d.card.name for d in sim.played[p0:]]
            placed = [(j["card"], j["target"]) for j in jobs if j["status"] == "done"]
            ok = played == [e[0] for e in expected] and placed == expected
            rows.append({"line": line, "heard": " ".join(heard), "played": played, "ok": ok, "jobs": jobs})
            reacts = [j["latency"]["reaction_ms"] for j in jobs if j.get("latency")]
            early = sum(1 for j in jobs if j.get("early") and j["status"] == "done")
            out(f"{'PASS' if ok else 'FAIL'}  \"{line}\"\n      heard: \"{' '.join(heard)}\"  played: {placed}"
                f"  reaction: {reacts} ms  early-fired: {early}")
            if gap_s:
                time.sleep(gap_s)
    jobs = [j for r in rows for j in r["jobs"] if j["status"] == "done" and j.get("latency")]
    reacts = sorted(j["latency"]["reaction_ms"] for j in jobs)
    passed = sum(r["ok"] for r in rows)
    out("")
    out(f"Commands fully correct : {passed}/{len(rows)}")
    out(f"Cards played           : {len(jobs)}  (fired early, mid-sentence: {sum(1 for j in jobs if j.get('early'))})")
    if reacts:
        out(f"Reaction (speech end -> tap): median {statistics.median(reacts):.0f} ms, "
            f"best {reacts[0]} ms, worst {reacts[-1]} ms")
    decide = [j["latency"]["decide_ms"] + j["latency"]["tap_ms"] for j in jobs]
    if decide:
        out(f"Decide + tap (vision already warm): median {statistics.median(decide):.1f} ms")
    return rows


def _sim_controller(cfg, verbose):
    from .speech import Recognizer
    from .parser import grammar_phrases

    cfg.backend = "sim"
    cfg.tap_delay_s = min(cfg.tap_delay_s, 0.02)
    ctrl = build(cfg, verbose=verbose)
    rec = Recognizer(cfg.vosk_model, grammar_phrases(deck_cards(cfg), cfg.macros))
    ctrl.start()
    ctrl.wait_snapshot_after(0, 2.0)
    return ctrl, rec


def cmd_bench(args) -> int:
    cfg = _cfg(args)
    if args.noise:
        from .benchmark import run
        from .sim import DEFAULT_DECK

        print("Noise benchmark: synthesized voices + synthetic crowd noise -> noise gate -> offline ASR -> parser\n")
        scores = run(cfg.vosk_model, cfg.deck if len(cfg.deck) == 8 else DEFAULT_DECK)
        return 0 if scores["cards"][0] >= 0.9 else 1
    cfg.deck = []  # the simulator's default deck
    ctrl, rec = _sim_controller(cfg, verbose=False)
    print("Benchmark: synthesized speech streamed in real time -> offline ASR -> controller -> simulated match\n")
    try:
        rows = run_script(ctrl, rec, SCRIPT, realtime=True)
    finally:
        ctrl.stop()
    return 0 if all(r["ok"] for r in rows) else 1


def cmd_demo(args) -> int:
    from .overlay import start_overlay

    cfg = _cfg(args)
    cfg.deck = []
    ctrl, rec = _sim_controller(cfg, verbose=True)
    server, _ = start_overlay(ctrl, args.port or cfg.overlay_port, not args.no_browser)
    time.sleep(args.delay)
    try:
        run_script(ctrl, rec, SCRIPT, realtime=True, play_audio=not args.silent, gap_s=1.2)
        print("Demo finished - overlay stays up, Ctrl+C to quit.")
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        ctrl.stop()
        server.shutdown()
    return 0



def cmd_zone_demo(args) -> int:
    from .overlay import start_overlay
    from .sim import ZONE_DEMO

    cfg = _cfg(args)
    cfg.backend, cfg.deck, cfg.tap_delay_s = "sim", [], min(cfg.tap_delay_s, 0.02)
    cfg.layout = None  # a phone calibration in config.json does not fit the simulator screen
    ctrl = build(cfg, verbose=True)
    ctrl.start()
    ctrl.wait_snapshot_after(0, 2.0)
    server, _ = start_overlay(ctrl, args.port or cfg.overlay_port, not args.no_browser)
    time.sleep(args.delay)
    try:
        for text in ZONE_DEMO:
            ctrl.device.sim.set_elixir(10)
            ctrl.wait_snapshot_after(time.perf_counter() + 0.05, 1.0)
            ctrl.submit_text(text)
            ctrl.wait_idle(10)
            time.sleep(1.5)
        if args.exit:
            return 0
        print("Zone demo finished - overlay stays up, Ctrl+C to quit.")
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        ctrl.stop()
        server.shutdown()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="crvc", description="Clash Royale voice-to-action controller")
    ap.add_argument("--config", default=None, help="path to config.json")
    sub = ap.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="start the controller")
    r.add_argument("--backend", choices=["sim", "adb", "window"])
    r.add_argument("--port", type=int)
    r.add_argument("--mic", default=None, help="input device name or index")
    r.add_argument("--no-voice", action="store_true", help="typed commands only")
    r.add_argument("--no-browser", action="store_true")
    r.add_argument("--slow-speech", action="store_true",
                   help=f"wait {SLOW_SPEECH_PAUSE_S:g} s for the next word before acting on a pause (slower or impaired speech)")
    r.add_argument("--pause", type=float, default=None, metavar="SECONDS",
                   help="exact pause that counts as the end of a command (default 0.3)")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("calibrate")
    c.add_argument("--backend", choices=["adb", "window"])
    c.set_defaults(func=cmd_calibrate)

    sb = sub.add_parser("set-battle", help="click the home-screen Battle button once")
    sb.set_defaults(func=cmd_set_battle)

    lp = sub.add_parser("learn")
    lp.add_argument("--backend", choices=["adb", "window"])
    lp.set_defaults(func=cmd_learn)

    pp = sub.add_parser("parse")
    pp.add_argument("text", nargs="+")
    pp.set_defaults(func=cmd_parse)

    w = sub.add_parser("wav")
    w.add_argument("file")
    w.set_defaults(func=cmd_wav)

    m = sub.add_parser("test-mic")
    m.add_argument("--mic", default=None)
    m.set_defaults(func=cmd_test_mic)

    dk = sub.add_parser("deck", help="show or set your 8-card deck")
    dk.add_argument("cards", nargs="*")
    dk.set_defaults(func=cmd_deck)
    sub.add_parser("coach", help="load your deck and history, suggest a cheaper deck").set_defaults(func=cmd_coach)
    ms = sub.add_parser("mic-setup", help="measure hall noise and your voice")
    ms.add_argument("--mic", default=None)
    ms.set_defaults(func=cmd_mic_setup)

    b = sub.add_parser("bench", help="measure accuracy + latency with synthesized speech")
    b.add_argument("--noise", action="store_true", help="voice accuracy at several crowd-noise levels instead")
    b.set_defaults(func=cmd_bench)
    d = sub.add_parser("demo", help="hands-free scripted match in the simulator, with overlay")
    d.add_argument("--port", type=int)
    d.add_argument("--no-browser", action="store_true")
    d.add_argument("--silent", action="store_true", help="do not play the voice through the speakers")
    d.add_argument("--delay", type=float, default=3.0, help="seconds before the script starts")
    d.set_defaults(func=cmd_demo)
    zd = sub.add_parser("zone-demo", help="play the four lane zones in the simulator, with overlay")
    zd.add_argument("--port", type=int)
    zd.add_argument("--no-browser", action="store_true")
    zd.add_argument("--delay", type=float, default=3.0, help="seconds before the demo starts")
    zd.add_argument("--exit", action="store_true", help="quit when done")
    zd.set_defaults(func=cmd_zone_demo)
    sub.add_parser("download-model").set_defaults(func=cmd_download)
    sub.add_parser("doctor").set_defaults(func=cmd_doctor)

    args = ap.parse_args(argv)
    if not args.cmd:
        args = ap.parse_args(["run"] + (argv if argv is not None else sys.argv[1:]))
    if getattr(args, "mic", None) and str(args.mic).isdigit():
        args.mic = int(args.mic)
    try:
        return args.func(args)
    except ConfigError as e:
        print(f"! config problem: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nstopped.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
