import time

import pytest

from crvc.cards import get_card
from crvc.config import Config, Layout
from crvc.controller import Controller, EventBus
from crvc.devices import SimDevice
from crvc.sim import DEFAULT_DECK, Simulator
from crvc.vision import ElixirReader, HandReader


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def sim_reader(tmp_path):
    sim = Simulator()
    reader = HandReader(tmp_path / "tpl")
    for card in sim.deck:
        reader.learn(sim._faces[card.key], card)
    return sim, reader


@pytest.mark.parametrize("elixir", [0, 1, 2.5, 4, 7, 9.5, 10])
def test_elixir_reader(elixir):
    clock = FakeClock()
    sim = Simulator(clock=clock, start_elixir=elixir)
    got = ElixirReader().read(sim.render(), sim.layout)
    assert abs(got - elixir) < 0.25, (elixir, got)


def test_hand_reader_all_hands_including_dimmed(sim_reader):
    sim, reader = sim_reader
    for elixir in (10, 0):  # full colour, then greyed-out (unaffordable)
        sim.set_elixir(elixir)
        for k in range(8):  # every rotation of the deck through the hand
            order = sim.deck[k:] + sim.deck[:k]
            sim.hand, sim.queue = order[:4], order[4:]
            hand = reader.read(sim.render(), sim.layout)
            assert [s.card.name if s.card else None for s in hand] == [c.name for c in sim.hand]


def test_hand_reader_on_rescaled_screen(sim_reader):
    import cv2

    sim, reader = sim_reader
    frame = cv2.resize(sim.render(), (1080, 1920))
    layout = sim.layout.scaled_to(1080, 1920)
    hand = reader.read(frame, layout)
    assert [s.card.name for s in hand] == [c.name for c in sim.hand]


def test_unknown_cards_are_not_guessed(tmp_path):
    sim = Simulator()
    reader = HandReader(tmp_path / "tpl")
    reader.learn(sim._faces["valkyrie"], get_card("Valkyrie"))
    hand = reader.read(sim.render(), sim.layout)
    assert hand[0].card.name == "Valkyrie"
    assert all(s.card is None for s in hand[1:])


def test_layout_scaling_roundtrip():
    lay = Layout.default_for(720, 1280)
    big = lay.scaled_to(1440, 2560)
    assert big.arena_rect.to_pixel(9, 16) == tuple(2 * v for v in lay.arena_rect.to_pixel(9, 16))


def test_config_save_load(tmp_path):
    cfg = Config(backend="adb", layout=Layout.default_for(1080, 2400), deck=["Valkyrie"])
    p = cfg.save(tmp_path / "c.json")
    back = Config.load(p)
    assert back.backend == "adb" and back.layout == cfg.layout and back.deck == ["Valkyrie"]


def _controller(tmp_path, start_elixir=10.0, wait=3.0):
    sim = Simulator(start_elixir=start_elixir)
    reader = HandReader(tmp_path / "tpl")
    for card in sim.deck:
        reader.learn(sim._faces[card.key], card)
    cfg = Config(backend="sim", elixir_wait_s=wait, tap_delay_s=0.0, poll_interval_s=0.01)
    ctrl = Controller(cfg, SimDevice(sim), reader, EventBus(), verbose=False)
    ctrl.start()
    ctrl.wait_snapshot_after(0, 2.0)
    return ctrl, sim


def test_end_to_end_scenario(tmp_path):
    ctrl, sim = _controller(tmp_path)
    try:
        ctrl.submit_text("drop valkyrie in the middle then fireball the right bridge")
        assert ctrl.wait_idle(5)
        done = [h for h in ctrl.history if h["status"] == "done"]
        assert [h["card"] for h in done] == ["Valkyrie", "Fireball"], ctrl.history
        names = [d.card.name for d in sim.played]
        assert names == ["Valkyrie", "Fireball"]
        valk, fb = sim.played
        assert abs(valk.tx - 9.0) < 0.5 and abs(valk.ty - 22.0) < 0.5
        assert abs(fb.tx - 14.5) < 0.5 and abs(fb.ty - 16.0) < 0.5
        assert not sim.rejected
        for h in done:
            assert h["latency"]["decide_ms"] < 200  # hand already known when command arrives
    finally:
        ctrl.stop()


def test_waits_for_elixir_then_plays(tmp_path):
    ctrl, sim = _controller(tmp_path, start_elixir=2.0, wait=5.0)
    try:
        t0 = time.perf_counter()
        ctrl.submit_text("valkyrie left bridge")  # costs 4, we have 2 -> wait ~5.6s? no: 2 -> 4 needs 5.6 s
        # 2 elixir to 4 takes 5.6 s at the real regen rate, longer than the 5 s wait: must fail cleanly
        assert ctrl.wait_idle(8)
        assert ctrl.history[-1]["status"] == "failed" and "elixir" in ctrl.history[-1]["detail"]
        assert not sim.played
        sim.set_elixir(3.2)  # 3.2 -> 4 takes ~2.2 s
        ctrl.submit_text("valkyrie left bridge")
        assert ctrl.wait_idle(8)
        assert ctrl.history[-1]["status"] == "done", ctrl.history[-1]
        assert time.perf_counter() - t0 > 1.5
        assert sim.played[-1].card.name == "Valkyrie"
    finally:
        ctrl.stop()


def test_card_not_in_hand_and_slot_play(tmp_path):
    ctrl, sim = _controller(tmp_path, wait=0.5)
    try:
        ctrl.submit_text("cannon middle")  # Cannon is in the queue, not the hand
        assert ctrl.wait_idle(5)
        assert ctrl.history[-1]["status"] == "failed" and "not in hand" in ctrl.history[-1]["detail"]
        first = sim.hand[1].name
        ctrl.submit_text("slot two at the back")
        assert ctrl.wait_idle(5)
        assert sim.played[-1].card.name == first
        # troops sent to the enemy side get clamped to the bridge row instead of rejected
        ctrl.submit_text("hog rider their left tower")
        assert ctrl.wait_idle(5)
        assert sim.played[-1].card.name == "Hog Rider" and not sim.rejected
    finally:
        ctrl.stop()


def test_cancel_and_repeat_and_learn(tmp_path):
    ctrl, sim = _controller(tmp_path, start_elixir=0.0, wait=5.0)
    try:
        ctrl.submit_text("valkyrie middle then musketeer left")
        time.sleep(0.3)
        ctrl.submit_text("cancel")
        assert ctrl.wait_idle(3)
        assert {h["status"] for h in ctrl.history} == {"cancelled"}
        assert not sim.played
        sim.set_elixir(10)
        ctrl.submit_text("valkyrie middle")
        assert ctrl.wait_idle(3)
        ctrl.submit_text("again")  # valkyrie cycled out: waits for it, then fails cleanly
        assert ctrl.wait_idle(8)
        assert ctrl.history[-1]["status"] == "failed" and "not in hand" in ctrl.history[-1]["detail"]
        assert ctrl.history[-1]["desc"].startswith("Valkyrie")
        before = len(list((tmp_path / "tpl" / "hog_rider").glob("*.png")))
        ctrl.submit_text("slot three is hog rider")
        after = len(list((tmp_path / "tpl" / "hog_rider").glob("*.png")))
        assert after == before + 1
    finally:
        ctrl.stop()


def test_default_deck_valid():
    assert all(get_card(n) for n in DEFAULT_DECK)


def test_second_play_waits_for_elixir_after_first(tmp_path):
    """Regression: the 2nd play must not use a screenshot from before the 1st tap."""
    ctrl, sim = _controller(tmp_path, start_elixir=6.0, wait=8.0)
    try:
        ctrl.submit_text("valkyrie middle then fireball right bridge")
        assert ctrl.wait_idle(12)
        assert [h["status"] for h in ctrl.history] == ["done", "done"], ctrl.history
        assert [d.card.name for d in sim.played] == ["Valkyrie", "Fireball"]
        assert not sim.rejected
    finally:
        ctrl.stop()


@pytest.mark.parametrize("elixir", [3, 6.5, 10])
def test_elixir_reader_ignores_text_over_bar(elixir):
    """The real game draws "Max: 10" over the left of the bar."""
    import cv2

    sim = Simulator(clock=FakeClock(), start_elixir=elixir)
    frame = sim.render()
    x0, y, x1 = (int(v) for v in sim.layout.elixir_bar)
    w = x1 - x0
    cv2.rectangle(frame, (x0 + int(w * 0.04), y - 8), (x0 + int(w * 0.13), y + 8), (255, 255, 255), -1)
    got = ElixirReader().read(frame, sim.layout)
    assert abs(got - elixir) < 0.25, (elixir, got)


def test_raised_selected_card_still_recognized(sim_reader):
    sim, reader = sim_reader
    frame = sim.render()
    x0, y0, x1, y1 = sim.layout.slot_box(2)
    up = int((y1 - y0) * 0.18)
    card = frame[y0:y1, x0:x1].copy()
    frame[y0:y1, x0:x1] = (40, 30, 25)
    frame[y0 - up:y1 - up, x0:x1] = card  # card popped up, like when selected
    hand = reader.read(frame, sim.layout)
    assert [s.card.name if s.card else None for s in hand] == [c.name for c in sim.hand]
