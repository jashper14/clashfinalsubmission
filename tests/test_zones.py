import time
from pathlib import Path

import pytest

from crvc.arena import (OWN_HALF_MIN_TY, ZONE_SPELL_ATTACK_TY, ZONE_SPELL_DEFENCE_TY, ZONE_TROOP_ATTACK_TY,
                        ZONE_TROOP_DEFENCE_TY, LEFT_X, RIGHT_X, resolve)
from crvc.cards import CARDS, get_card
from crvc.config import DEFAULT_MODEL_DIR, Config
from crvc.controller import ZONE_WAIT_S, Controller, EventBus, _unfired
from crvc.devices import SimDevice
from crvc.parser import CommandParser, awaits_zone_word, grammar_phrases
from crvc.sim import ZONE_DEMO, Simulator
from crvc.vision import HandReader

P = CommandParser()


def where(text):
    c = P.parse(text)[0]
    t = resolve(c.location, c.card)
    return c.location.feature, c.location.lateral, t.tx, t.ty


@pytest.mark.parametrize("text,expected", [
    ("valkyrie left attack", ("attack", "left", LEFT_X, ZONE_TROOP_ATTACK_TY)),
    ("valkyrie right attack", ("attack", "right", RIGHT_X, ZONE_TROOP_ATTACK_TY)),
    ("valkyrie left defence", ("defence", "left", LEFT_X, ZONE_TROOP_DEFENCE_TY)),
    ("valkyrie right defence", ("defence", "right", RIGHT_X, ZONE_TROOP_DEFENCE_TY)),
    ("fireball left attack", ("attack", "left", LEFT_X, ZONE_SPELL_ATTACK_TY)),
    ("fireball right attack", ("attack", "right", RIGHT_X, ZONE_SPELL_ATTACK_TY)),
    ("arrows left defence", ("defence", "left", LEFT_X, ZONE_SPELL_DEFENCE_TY)),
    ("zap right defence", ("defence", "right", RIGHT_X, ZONE_SPELL_DEFENCE_TY)),
    ("miner left attack", ("attack", "left", LEFT_X, ZONE_SPELL_ATTACK_TY)),  # deploys anywhere, like a spell
    ("cannon right defence", ("defence", "right", RIGHT_X, ZONE_TROOP_DEFENCE_TY)),
])
def test_zone_tiles(text, expected):
    assert where(text) == expected


def test_zone_values_are_sensible():
    assert OWN_HALF_MIN_TY <= ZONE_TROOP_ATTACK_TY < ZONE_TROOP_DEFENCE_TY
    assert ZONE_SPELL_ATTACK_TY < OWN_HALF_MIN_TY <= ZONE_SPELL_DEFENCE_TY


@pytest.mark.parametrize("phrase", ["left attack", "right attack", "left defence", "right defence",
                                    "their left attack", "my right defence", "enemy left attack"])
def test_no_troop_ever_lands_on_the_enemy_side(phrase):
    loc = P.parse(f"knight {phrase}")[0].location
    for card in CARDS + [None]:
        t = resolve(loc, card)
        if card is None or not card.can_deploy_anywhere:
            assert t.ty >= OWN_HALF_MIN_TY and not t.clamped, (card, phrase)


@pytest.mark.parametrize("text,zone", [
    ("valkyrie left attack", ("attack", "left")), ("valkyrie attack left", ("attack", "left")),
    ("valkyrie left offence", ("attack", "left")), ("valkyrie left offense", ("attack", "left")),
    ("valkyrie left push", ("attack", "left")), ("valkyrie left defence", ("defence", "left")),
    ("valkyrie left defense", ("defence", "left")), ("valkyrie defend left", ("defence", "left")),
    ("valkyrie right attack", ("attack", "right")), ("valkyrie attack right", ("attack", "right")),
    ("valkyrie right offence", ("attack", "right")), ("valkyrie right push", ("attack", "right")),
    ("valkyrie right defense", ("defence", "right")), ("valkyrie defend right", ("defence", "right")),
    ("drop valkyrie in the left attack", ("attack", "left")),
])
def test_zone_wordings(text, zone):
    c = P.parse(text)[0]
    assert c.kind == "play" and c.card.name == "Valkyrie"
    assert (c.location.feature, c.location.lateral) == zone


def test_zones_with_every_command_shape():
    c = P.parse("slot two left defence")[0]
    assert c.slot == 1 and (c.location.feature, c.location.lateral) == ("defence", "left")
    c = P.parse("cheapest card right attack")[0]
    assert c.role == "cheapest" and c.location.feature == "attack"
    cmds = P.parse("valkyrie left attack then fireball right defence")
    assert [(c.card.name, c.location.feature, c.location.lateral) for c in cmds] == [
        ("Valkyrie", "attack", "left"), ("Fireball", "defence", "right")]
    cmds = P.parse("hog left bridge and musketeer defend right then zap their king")
    assert [c.location.feature for c in cmds] == ["bridge", "defence", "king"]
    p = CommandParser(macros={"split push": "valkyrie left attack then musketeer right attack"})
    assert [(c.card.name, c.location.feature) for c in p.parse("split push then arrows left defence")] == [
        ("Valkyrie", "attack"), ("Musketeer", "attack"), ("Arrows", "defence")]
    deck = ["Knight", "Archers", "Minions", "Arrows", "Fireball", "Giant", "Musketeer", "Mini P.E.K.K.A"]
    c = CommandParser(deck=deck).parse("mini left defence")[0]
    assert c.card.name == "Mini P.E.K.K.A" and c.location.feature == "defence"


def test_existing_meanings_win():
    assert where("valkyrie left back")[:2] == ("back", "left")  # dropped as a zone wording
    p = CommandParser(macros={"defend left": "valkyrie front left tower"})
    c = p.parse("defend left")[0]
    assert c.card.name == "Valkyrie" and c.location.feature == "front"
    assert where("valkyrie left")[:2] == ("bridge", "left")
    assert P.parse("valkyrie attack")[0].kind == "error"  # a zone needs a side
    assert P.parse("valkyrie left attack defence")[0].kind == "play"  # unclear zone falls back to the old rules
    assert where("valkyrie left attack defence")[:2] == ("bridge", "left")


def test_early_fire_waits_for_the_zone_word():
    assert P.parse_partial("valkyrie left")[1] == 0  # mid-sentence: not fired yet
    assert P.parse_partial("valkyrie left attack")[1] == 1  # zone word completes it at once
    assert P.parse_partial("valkyrie attack")[1] == 0
    assert P.parse_partial("valkyrie defend")[1] == 0
    cmds, n = P.parse_partial("valkyrie left defence then fireball")
    assert n == 1 and cmds[0].location.feature == "defence"
    fired = P.parse("valkyrie left attack")
    assert _unfired(P.parse("valkyrie left attack then zap right defence"), fired)[0].card.name == "Zap"


def test_late_zone_word_plays_once_in_the_simulator(tmp_path):
    sim = Simulator(start_elixir=10)
    reader = HandReader(tmp_path)
    for card in sim.deck:
        reader.learn(sim._faces[card.key], card)
    bus = EventBus()
    zones = bus.subscribe()
    ctrl = Controller(Config(tap_delay_s=0.0), SimDevice(sim), reader, bus, verbose=False)
    ctrl.start()
    try:
        ctrl.wait_snapshot_after(0, 2.0)
        ctrl.submit_partial("valkyrie", 7)
        ctrl.submit_partial("valkyrie left", 7)
        ctrl.submit_partial("valkyrie left attack", 7)
        ctrl.submit_text("valkyrie left attack", utt_id=7)
        assert ctrl.wait_idle(5)
        assert [d.card.name for d in sim.played] == ["Valkyrie"]
        assert (sim.played[0].tx, sim.played[0].ty) == pytest.approx((LEFT_X, ZONE_TROOP_ATTACK_TY), abs=0.1)
        msgs = []
        while not zones.empty():
            msgs.append(zones.get_nowait())
        zone = [m for m in msgs if m["type"] == "zone"]
        assert zone and zone[0]["zone"] == "left attack" and zone[0]["tile"] == [4, 14]
    finally:
        ctrl.stop()


def test_sim_demo_covers_all_four_zones():
    zones = {(c.location.feature, c.location.lateral) for c in (P.parse(t)[0] for t in ZONE_DEMO)}
    assert zones == {("attack", "left"), ("attack", "right"), ("defence", "left"), ("defence", "right")}
    deck = {c.key for c in Simulator().deck}
    assert all(P.parse(t)[0].card.key in deck for t in ZONE_DEMO)


def test_grammar_has_zone_callouts_and_stays_deck_locked():
    deck = [get_card(n) for n in ("Valkyrie", "Fireball", "Hog Rider", "Musketeer")]
    phrases = grammar_phrases(deck)
    for p in ("valkyrie left attack", "fireball attack right", "hog right push", "musketeer defend left",
              "slot two left defence", "valkyrie right offence"):
        assert p in phrases
    words = {w for p in phrases for w in p.split()}
    assert "golem" not in words and "defense" not in words


@pytest.mark.skipif(not Path(DEFAULT_MODEL_DIR).exists(), reason="needs the Vosk model")
def test_zone_words_are_in_the_speech_model():
    import vosk

    vosk.SetLogLevel(-1)
    model = vosk.Model(str(DEFAULT_MODEL_DIR))
    for w in ("attack", "offence", "push", "defence", "defend", "left", "right"):
        assert model.vosk_model_find_word(w) >= 0, w


def _sim_controller(tmp_path):
    sim = Simulator(start_elixir=10)
    reader = HandReader(tmp_path)
    for card in sim.deck:
        reader.learn(sim._faces[card.key], card)
    ctrl = Controller(Config(tap_delay_s=0.0), SimDevice(sim), reader, EventBus(), verbose=False)
    ctrl.start()
    ctrl.wait_snapshot_after(0, 2.0)
    return sim, ctrl


def test_awaits_zone_word():
    assert awaits_zone_word("valkyrie left") and awaits_zone_word("slot two right")
    assert not awaits_zone_word("valkyrie left bridge") and not awaits_zone_word("valkyrie left attack")
    assert not awaits_zone_word("")


def test_pause_before_zone_word_still_lands_in_the_zone(tmp_path):
    sim, ctrl = _sim_controller(tmp_path)
    try:
        ctrl.submit_partial("valkyrie left", 9)
        time.sleep(ctrl.cfg.stable_partial_s + 0.15)  # a normal pause: longer than before, shorter than the zone wait
        assert sim.played == []
        ctrl.submit_partial("valkyrie left attack", 9)
        ctrl.submit_text("valkyrie left attack", utt_id=9)
        assert ctrl.wait_idle(5)
        assert [d.card.name for d in sim.played] == ["Valkyrie"]
        assert (sim.played[0].tx, sim.played[0].ty) == pytest.approx((LEFT_X, ZONE_TROOP_ATTACK_TY), abs=0.1)
    finally:
        ctrl.stop()


def test_card_and_side_alone_still_fires_early_after_the_zone_wait(tmp_path):
    sim, ctrl = _sim_controller(tmp_path)
    try:
        ctrl.submit_partial("valkyrie left", 11)
        time.sleep(ctrl.cfg.stable_partial_s + ZONE_WAIT_S + 0.3)
        assert ctrl.wait_idle(5)
        assert [d.card.name for d in sim.played] == ["Valkyrie"]
        assert sim.played[0].ty < ZONE_TROOP_ATTACK_TY  # the bridge, as before
    finally:
        ctrl.stop()
