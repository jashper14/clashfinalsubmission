"""What each card is good for.  Used by the deck coach and the live advisor."""

from __future__ import annotations

from .cards import Card, card_key

_ROLES = {
    "win": "Hog Rider, Royal Giant, Giant, Golem, Balloon, X-Bow, Mortar, Miner, Goblin Barrel, Graveyard, Ram Rider, "
           "Battle Ram, Royal Hogs, Wall Breakers, Lava Hound, Electro Giant, Goblin Giant, Elixir Golem, Goblin Drill, "
           "Skeleton Barrel, Three Musketeers, Rune Giant",
    "big_spell": "Fireball, Rocket, Lightning, Poison, Earthquake, Freeze, Void",
    "small_spell": "The Log, Zap, Arrows, Giant Snowball, Barbarian Barrel, Tornado, Royal Delivery, Goblin Curse, Vines, Rage",
    "building": "Cannon, Tesla, Inferno Tower, Bomb Tower, Tombstone, Goblin Cage, Goblin Hut, Furnace, Barbarian Hut",
    "splash": "Valkyrie, Wizard, Baby Dragon, Bomber, Ice Wizard, Executioner, Bowler, Witch, Mega Knight, Dark Prince, "
              "Electro Dragon, Firecracker, Princess, Magic Archer, Skeleton Dragons, Mother Witch, Fire Spirit, "
              "Electro Spirit, Ice Spirit, Night Witch, Sparky, Phoenix",
    "tank_killer": "Mini P.E.K.K.A, P.E.K.K.A, Inferno Dragon, Hunter, Prince, Lumberjack, Elite Barbarians, Barbarians, "
                   "Inferno Tower, Minion Horde, Skeleton Army, Berserker, Boss Bandit, Goblin Machine, Cannon, Tesla, "
                   "Goblin Cage, Tombstone, Guards, Skeletons, Goblins, Goblin Gang, Minions",
    "anti_air": "Musketeer, Archers, Wizard, Baby Dragon, Ice Wizard, Electro Wizard, Mega Minion, Minions, Minion Horde, "
                "Bats, Spear Goblins, Dart Goblin, Hunter, Executioner, Electro Dragon, Firecracker, Princess, "
                "Magic Archer, Inferno Dragon, Inferno Tower, Tesla, Archer Queen, Flying Machine, Phoenix, "
                "Skeleton Dragons, Witch, Little Prince, Goblin Gang, Zappies, Mother Witch, Ice Spirit, Fire Spirit, "
                "Electro Spirit, Three Musketeers, Goblinstein",
    "cycle": "Skeletons, Ice Spirit, Fire Spirit, Electro Spirit, Heal Spirit, Ice Golem, Bats, Goblins, Spear Goblins",
    "body": "Knight, Valkyrie, Dark Prince, Royal Ghost, Bandit, Mini P.E.K.K.A, Ice Golem, Guards, Fisherman, Prince, "
            "Lumberjack, Golden Knight, Skeleton King, Monk, Mighty Miner, Battle Healer, Barbarians, Mega Knight",
}
ROLES: dict[str, set[str]] = {r: {card_key(n) for n in names.split(", ")} for r, names in _ROLES.items()}


def has_role(card: Card, role: str) -> bool:
    return card.key in ROLES[role]


def deck_job(card: Card) -> str:
    """The one job a card fills in a deck; swaps only happen within a job."""
    for job in ("win", "big_spell", "small_spell", "building", "cycle"):
        if has_role(card, job):
            return job
    if has_role(card, "anti_air"):
        return "anti_air"
    return "body"
