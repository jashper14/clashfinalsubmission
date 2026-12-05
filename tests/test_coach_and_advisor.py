import numpy as np

from crvc.advisor import Threat, advise, find_threats
from crvc.arena import resolve
from crvc.cards import get_card
from crvc.coach import parse_battles, suggest_deck
from crvc.config import Config
from crvc.controller import Controller, EventBus, _unfired
from crvc.devices import SimDevice
from crvc.parser import CommandParser
from crvc.sim import Enemy, Simulator
from crvc.speech import NoiseGate
from crvc.vision import HandReader

HEAVY = ["Hog Rider", "Wizard", "Rocket", "The Log", "Musketeer", "Ice Spirit", "Inferno Tower", "Valkyrie"]


def _battle(i, deck, mine, theirs, **extra):
    return {"battleTime": f"2026{i:04}", "team": [{"tag": "#ME", "crowns": mine, "cards": [{"name": n} for n in deck]}],
            "opponent": [{"crowns": theirs}], **extra}


def test_battles_and_cheaper_deck():
    log = [_battle(i, HEAVY, 2, i % 2) for i in range(8)] + [_battle(99, HEAVY, 1, 0, deckSelection="draft")]
    battles = parse_battles(log, "me")
    assert len(battles) == 8
    levels = {n: 2 for n in HEAVY + ["Cannon", "Fireball", "Archers", "Skeletons"]}
    d = suggest_deck({"battles": battles, "levels_below_max": levels, "current_deck": HEAVY})
    assert len(set(d.deck)) == 8 and "Hog Rider" in d.deck
    assert d.avg < d.old_avg
    assert suggest_deck({}) is None


def test_advice_matches_threat():
    hand = [get_card(n) for n in ("Valkyrie", "Cannon", "Musketeer", "Hog Rider")]
    assert advise(hand, 10, [Threat("swarm", "left", 3.5, 18)]).card.name == "Valkyrie"
    assert advise(hand, 10, [Threat("air", "left", 3.5, 18)]).card.name == "Musketeer"
    assert advise(hand, 10, [Threat("tank", "right", 14.5, 18)]).card.name == "Cannon"
    attack = advise(hand, 9, [])
    assert attack.card.name == "Hog Rider"
    assert advise(hand, 3, []) is None
    for kind in ("swarm", "air", "tank", "unit"):
        a = advise(hand, 10, [Threat(kind, "left", 3.5, 18)])
        t = resolve(a.location, a.card)
        assert 17 <= t.ty < 32 and not t.clamped


def test_finds_enemies_on_screen():
    sim = Simulator(clock=lambda: 100.0)
    assert find_threats(sim.render(), sim.layout) == []
    sim.enemies = [Enemy("unit", 3.5, 92.0), Enemy("swarm", 14.5, 94.0)]
    found = {(t.kind, t.lane) for t in find_threats(sim.render(), sim.layout)}
    assert found == {("unit", "left"), ("swarm", "right")}


def test_suggest_then_confirm_plays_it(tmp_path):
    sim = Simulator(start_elixir=10)
    reader = HandReader(tmp_path)
    for card in sim.deck:
        reader.learn(sim._faces[card.key], card)
    ctrl = Controller(Config(tap_delay_s=0.0), SimDevice(sim), reader, EventBus(), verbose=False)
    ctrl.start()
    try:
        ctrl.wait_snapshot_after(0, 2.0)
        ctrl.submit_text("enemy swarm left")
        assert ctrl.advice.card.name == "Valkyrie"
        ctrl.submit_text("confirm")
        assert ctrl.wait_idle(5)
        assert [d.card.name for d in sim.played] == ["Valkyrie"]
        assert sim.played[0].tx < 9
    finally:
        ctrl.stop()


def test_early_fired_cards_never_play_twice():
    p = CommandParser(deck=HEAVY)
    fired = p.parse("valkyrie middle then rocket right bridge")
    final = p.parse("valkyrie middle hog then rocket right bridge")
    assert [c.card.name for c in _unfired(final, fired)] == ["Hog Rider"]


def test_gate_passes_player_and_blocks_quieter_voices():
    rng = np.random.default_rng(0)

    def block(db):
        return (rng.normal(0, 32768 * 10 ** (db / 20), 800)).astype(np.int16).tobytes()

    gate = NoiseGate(voice_db=-20, below_voice_db=6.0)
    for _ in range(40):
        out = gate.process(block(-32))  # neighbour, 12 dB quieter
        assert not any(out)
    loud = block(-20)
    out = gate.process(loud)
    assert out.endswith(loud) and len(out) == len(loud) * (NoiseGate.PREROLL + 1)


def test_advisor_commands_survive_a_stray_the():
    p = CommandParser(deck=HEAVY)
    for text, kind in (("the confirm", "confirm"), ("the show deck", "deck"), ("the enemy tank left", "threat"),
                       ("the suggest", "suggest")):
        assert [c.kind for c in p.parse(text)] == [kind]
        assert p.parse_partial(text, stable=True)[1] == 0
