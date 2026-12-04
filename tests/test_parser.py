import pytest

from crvc.arena import resolve
from crvc.cards import CARDS, build_alias_table, get_card
from crvc.parser import CommandParser, grammar_vocabulary

P = CommandParser()


def plays(text):
    return [(c.card.name if c.card else c.slot, c.location.feature, c.location.lateral, c.location.owner)
            for c in P.parse(text) if c.kind == "play"]


def test_scenario_sentence():
    cmds = P.parse("Drop Valkyrie in the middle, then Fireball the right bridge.")
    assert [c.kind for c in cmds] == ["play", "play"]
    assert cmds[0].card.name == "Valkyrie" and cmds[0].location.feature == "middle"
    assert cmds[1].card.name == "Fireball"
    assert (cmds[1].location.feature, cmds[1].location.lateral) == ("bridge", "right")


@pytest.mark.parametrize("text,expected", [
    ("hog left", [("Hog Rider", "bridge", "left", None)]),
    ("hog rider left bridge log right", [("Hog Rider", "bridge", "left", None), ("The Log", "bridge", "right", None)]),
    ("lightning their king", [("Lightning", "king", None, "enemy")]),
    ("miner on their left tower", [("Miner", "tower", "left", "enemy")]),
    ("zap my right tower", [("Zap", "tower", "right", "own")]),
    ("golem behind the king", [("Golem", "back", None, None)]),
    ("pekka in the back left", [("P.E.K.K.A", "back", "left", None)]),
    ("mini pekka right", [("Mini P.E.K.K.A", "bridge", "right", None)]),
    ("rocket the left princess tower", [("Rocket", "tower", "left", None)]),
    ("princess left bridge", [("Princess", "bridge", "left", None)]),
    ("fireball their princess tower on the right", [("Fireball", "tower", "right", "enemy")]),
    ("inferno tower middle", [("Inferno Tower", "middle", None, None)]),
    ("skeleton king in front of the left tower", [("Skeleton King", "front", "left", None)]),
    ("royal giant right lane", [("Royal Giant", "bridge", "right", None)]),
    ("baby dragon center", [("Baby Dragon", "middle", None, None)]),
    ("the log left", [("The Log", "bridge", "left", None)]),
    ("e wiz middle and then zap right bridge", [("Electro Wizard", "middle", None, None), ("Zap", "bridge", "right", None)]),
])
def test_phrases(text, expected):
    assert plays(text) == expected


def test_slot_and_tile():
    c = P.parse("slot two at the back")[0]
    assert c.kind == "play" and c.slot == 1 and c.card is None and c.location.feature == "back"
    c = P.parse("musketeer tile nine twelve")[0]
    assert c.location.feature == "tile" and c.location.tile == (9, 12)
    c = P.parse("knight at 3 10")[0]
    assert c.location.tile == (3, 10)
    c = P.parse("card four tile eighteen twenty one")[0]
    assert c.slot == 3 and c.location.tile == (18, 21)


def test_control_commands():
    assert P.parse("cancel")[0].kind == "cancel"
    assert P.parse("stop")[0].kind == "cancel"
    assert P.parse("again")[0].kind == "repeat"
    learn = P.parse("slot three is hog rider")[0]
    assert learn.kind == "learn" and learn.slot == 2 and learn.card.name == "Hog Rider"
    learn = P.parse("learn slot one the log")[0]
    assert learn.kind == "learn" and learn.slot == 0 and learn.card.name == "The Log"


def test_errors():
    assert P.parse("")[0:1] == []
    assert P.parse("go go go")[0].kind == "error"
    c = P.parse("valkyrie")[0]
    assert c.kind == "error" and "location" in c.error


def test_fuzzy_typed_input():
    assert plays("valkyre middle") == [("Valkyrie", "middle", None, None)]
    assert plays("fireballl left bridge") == [("Fireball", "bridge", "left", None)]


def test_resolve_rules():
    valk, fb, miner = get_card("Valkyrie"), get_card("Fireball"), get_card("Miner")
    loc = P.parse("x right bridge".replace("x", "valkyrie"))[0].location
    t_troop, t_spell = resolve(loc, valk), resolve(loc, fb)
    assert t_troop.ty >= 17 and t_spell.ty == 16.0  # troop on my side, spell on the bridge
    loc = P.parse("hog left tower")[0].location
    assert resolve(loc, valk).ty > 17  # troops: my tower
    assert resolve(loc, fb).ty < 15  # spells: enemy tower
    assert resolve(loc, miner).ty < 15  # miner deploys anywhere
    # troops can never be sent to the enemy side
    loc = P.parse("valkyrie their left tower")[0].location
    t = resolve(loc, valk)
    assert t.clamped and t.ty >= 17
    # tile coordinates: column 1 row 1 = bottom-left corner tile
    loc = P.parse("knight tile 1 1")[0].location
    t = resolve(loc, valk)
    assert (t.tx, t.ty) == (0.5, 31.5)


def test_every_card_reachable_by_its_name():
    for card in CARDS:
        cmds = P.parse(f"{card.name} middle")
        assert cmds[0].kind == "play" and cmds[0].card.name == card.name, card.name


def test_alias_table_has_no_cross_card_conflict_on_canonical_names():
    table = build_alias_table()
    for card in CARDS:
        from crvc.cards import normalize_phrase
        assert table[normalize_phrase(card.name)] is card


def test_vocabulary():
    vocab = grammar_vocabulary()
    for w in ("valkyrie", "fireball", "middle", "right", "bridge", "then", "slot", "two"):
        assert w in vocab


def test_deck_mode():
    deck = ["Hog Rider", "Royal Giant", "Goblin Demolisher", "The Log", "Fireball", "Ice Spirit", "Cannon", "Musketeer"]
    p = CommandParser(deck=deck)
    assert p.parse("giant left")[0].card.name == "Royal Giant"
    assert p.parse("goblin right")[0].card.name == "Goblin Demolisher"
    assert p.parse("spirit middle")[0].card.name == "Ice Spirit"
    # cards outside the deck are not playable
    assert p.parse("valkyrie middle")[0].kind == "error"
    with pytest.raises(ValueError):
        CommandParser(deck=["Not A Card"])
    vocab = grammar_vocabulary([c for c in CARDS if c.name in deck])
    assert "valkyrie" not in vocab and "hog" in vocab


def test_roles_macros_pause():
    c = P.parse("spell their king")[0]
    assert c.kind == "play" and c.role == "spell" and c.location.feature == "king"
    assert P.parse("cheapest card left")[0].role == "cheapest"
    assert P.parse("tank in the back")[0].role == "tank"
    assert P.parse("pause")[0].kind == "pause"
    assert P.parse("resume")[0].kind == "resume"
    p = CommandParser(macros={"pig push": "hog rider left bridge then ice spirit left bridge"})
    cmds = p.parse("pig push")
    assert [c.card.name for c in cmds] == ["Hog Rider", "Ice Spirit"]
    cmds = p.parse("pig push then fireball their king")
    assert [c.card.name for c in cmds] == ["Hog Rider", "Ice Spirit", "Fireball"]
    assert "pig" in grammar_vocabulary(macros={"pig push": "x"})


@pytest.mark.parametrize("partial,n", [
    ("fireball", 0),
    ("fireball the right", 0),
    ("fireball the right bridge", 1),
    ("drop valkyrie in the middle", 1),
    ("drop valkyrie in the middle then", 1),
    ("drop valkyrie in the middle then fireball", 1),
    ("drop valkyrie in the middle then fireball the right bridge", 2),
    ("hog left log", 1),
    ("golem back", 0),
    ("musketeer tile nine", 0),
    ("lightning their king", 1),
])
def test_partial_commit(partial, n):
    assert P.parse_partial(partial)[1] == n


def test_partial_stable():
    assert P.parse_partial("golem back", stable=True)[1] == 1
    assert P.parse_partial("hog left", stable=True)[1] == 1
    assert P.parse_partial("musketeer tile nine", stable=True)[1] == 0
    assert P.parse_partial("fireball", stable=True)[1] == 0


def test_stable_partial_does_not_fire_on_dangling_word():
    assert P.parse_partial("musketeer behind", stable=True)[1] == 0
    assert P.parse_partial("fireball their", stable=True)[1] == 0
    assert P.parse_partial("valkyrie in the", stable=True)[1] == 0
    assert P.parse_partial("golem back", stable=True)[1] == 1
