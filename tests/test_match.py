import numpy as np
import pytest

from crvc import match as M
from crvc.parser import CommandParser, grammar_phrases


@pytest.fixture(autouse=True)
def tmp_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "MATCHES_PATH", tmp_path / "matches.json")


def run_match(tracker, secs=90, leak_from=None):
    t = 0.0
    tracker.update(0, 0, now=t)
    while t < secs:
        t += 0.25
        e = 10.0 if leak_from is not None and t > leak_from else 5.0
        tracker.update(4, e, now=t)
        if int(t * 4) % 20 == 0:
            tracker.play(M.Play(t, "Knight", 3, 3.5 if int(t) % 2 else 14.5, 18.5 if int(t) % 3 else 23.5, False, 100))
            tracker.heard(True, "knight left attack")
    for _ in range(30):  # 7.5 s with no hand on screen
        t += 0.25
        tracker.update(0, 0, now=t)
    return t


def test_phases_and_report():
    seen, reports = [], []
    tr = M.MatchTracker(on_phase=seen.append, on_report=reports.append)
    run_match(tr, leak_from=60)
    assert seen == ["battle", "over"]
    r = reports[0]
    assert 85 <= r["duration_s"] <= 95 and r["plays"] > 10
    assert r["leak_s"] >= 25 and any("10 elixir" in t for t in r["insights"])
    assert {p["phase"] for p in r["phases"]} <= {"pushing", "defending", "sitting on elixir"}
    assert r["model"]["ready"] is False
    assert len(M.load_matches()) == 1


def test_short_glitch_is_not_a_match():
    reports = []
    tr = M.MatchTracker(on_report=reports.append)
    run_match(tr, secs=5)
    assert tr.phase == "over" and reports == []


def test_events_outside_battle_are_ignored():
    tr = M.MatchTracker()
    tr.play(M.Play(0, "Knight", 3, 3.5, 18.5, False, 1))
    tr.heard(False, "noise")
    assert tr.log is None


def test_kmeans_separates_clear_groups():
    x = np.array([[0, 0], [0.1, 0], [5, 5], [5.1, 5], [10, 0], [10, 0.1]])
    labels, _ = M.kmeans(x, 3)
    assert labels[0] == labels[1] and labels[2] == labels[3] and labels[4] == labels[5]
    assert len(set(labels)) == 3


def test_win_model_trains_on_labelled_matches():
    rng = np.random.default_rng(1)
    data = []
    for i in range(20):
        won = i % 2
        f = {k: float(rng.normal()) for k in M.FEATURES}
        f["leak_share"] = 0.05 if won else 0.4
        data.append({"features": f, "result": won})
    M.MATCHES_PATH.write_text(__import__("json").dumps(data))
    good = dict(data[1]["features"])
    m = M.win_model(good)
    assert m["ready"] and m["win_prob"] > 0.7 and m["train_accuracy"] >= 0.9
    bad = dict(good, leak_share=0.4)
    assert M.win_model(bad)["win_prob"] < 0.3


def test_label_last():
    M.save_match({"features": {}, "result": None})
    assert M.label_last(1)["result"] == 1


def test_battle_and_match_over_commands():
    p = CommandParser(deck=["Knight", "Battle Ram", "Arrows", "Fireball", "Giant", "Musketeer", "Minions", "Archers"])
    assert p.parse("battle")[0].kind == "battle"
    assert p.parse("start battle")[0].kind == "battle"
    assert p.parse("game over")[0].kind == "over" and p.parse("match over")[0].kind == "over"
    c = p.parse("battle ram left")[0]
    assert c.kind == "play" and c.card.name == "Battle Ram"
    assert {"battle", "match over"} <= set(grammar_phrases())


def test_controller_taps_battle_and_tracks_match(tmp_path):
    from crvc.config import Config
    from crvc.controller import Controller, EventBus
    from crvc.devices import SimDevice
    from crvc.sim import Simulator
    from crvc.vision import HandReader

    sim = Simulator(start_elixir=10)
    taps = []
    dev = SimDevice(sim)
    real_tap = dev.tap
    dev.tap = lambda x, y: (taps.append((x, y)), real_tap(x, y))
    reader = HandReader(tmp_path)
    ctrl = Controller(Config(tap_delay_s=0.0), dev, reader, EventBus(), verbose=False)
    phases = []
    ctrl.phase_listeners.append(phases.append)
    ctrl.start()
    try:
        ctrl.wait_snapshot_after(0, 2.0)
        ctrl.submit_text("battle", t_speech_end=0.0)
        h, w = ctrl.snap.frame.shape[:2]
        assert taps and taps[0] == (int(0.5 * w), int(0.8 * h))
        ctrl.match.set_phase("battle")  # wrongly "in battle" with no hand on screen: still taps
        ctrl.submit_text("battle")
        assert len(taps) == 2
        __import__("time").sleep(0.4)  # let the tracker see the empty hand first
        for card in sim.deck:
            reader.learn(sim._faces[card.key], card)
        import time
        end = time.perf_counter() + 3
        while ctrl.match.phase != "battle" and time.perf_counter() < end:
            time.sleep(0.05)
        assert ctrl.match.phase == "battle"  # detected from the screen
        ctrl.submit_text("battle")
        assert len(taps) == 2  # real battle, hand visible: no Battle tap
    finally:
        ctrl.stop()


def test_no_new_battle_until_the_hand_leaves_the_screen():
    tr = M.MatchTracker()
    for i in range(10):
        tr.update(4, 5, now=i * 0.25)
    assert tr.phase == "battle"
    tr.end_now()
    for i in range(10, 30):
        tr.update(4, 5, now=i * 0.25)
    assert tr.phase == "over"
    tr.update(0, 0, now=8.0)
    for i in range(33, 45):
        tr.update(4, 5, now=i * 0.25)
    assert tr.phase == "battle"


def test_one_stray_card_on_the_home_screen_is_not_a_battle():
    tr = M.MatchTracker()
    for i in range(40):
        tr.update(1, 0, now=i * 0.25)
    assert tr.phase == "home"
    for i in range(40, 50):
        tr.update(4, 5, now=i * 0.25)
    assert tr.phase == "battle"
    for i in range(50, 60):  # one card greyed out / mid-cycle: still the same battle
        tr.update(2, 5, now=i * 0.25)
    assert tr.phase == "battle"
