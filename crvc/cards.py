"""Card database: canonical names, elixir costs, deploy rules and spoken aliases.

Costs are only used as a fallback when the elixir bar cannot be read, and can
be overridden in config.json ("card_costs": {"Hog Rider": 4}).

Card kinds:
  troop     - must be deployed on your own side of the river
  building  - must be deployed on your own side of the river
  spell     - can be cast anywhere in the arena
Cards with ``anywhere=True`` (Miner, Goblin Barrel, Graveyard, ...) may also be
placed on the enemy side.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Card:
    name: str
    cost: int
    kind: str  # "troop" | "building" | "spell"
    aliases: tuple[str, ...] = field(default_factory=tuple)
    anywhere: bool = False

    @property
    def is_spell(self) -> bool:
        return self.kind == "spell"

    @property
    def can_deploy_anywhere(self) -> bool:
        return self.is_spell or self.anywhere

    @property
    def key(self) -> str:
        return card_key(self.name)


def card_key(name: str) -> str:
    """Stable identifier used for file names and dictionary keys."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _c(name, cost, kind, *aliases, anywhere=False):
    return Card(name, cost, kind, tuple(aliases), anywhere)


T, B, S = "troop", "building", "spell"

CARDS: list[Card] = [
    # ---- troops -----------------------------------------------------------
    _c("Knight", 3, T, "night"),
    _c("Archers", 3, T, "archer"),
    _c("Goblins", 2, T, "goblin", "stab goblins"),
    _c("Giant", 5, T),
    _c("P.E.K.K.A", 7, T, "pekka", "peka", "pecka", "pekah"),
    _c("Minions", 3, T, "minion"),
    _c("Balloon", 5, T, "loon", "balloon"),
    _c("Witch", 5, T),
    _c("Barbarians", 5, T, "barbs", "barbarian"),
    _c("Golem", 8, T),
    _c("Skeletons", 1, T, "skellies", "skeleton", "skelly"),
    _c("Valkyrie", 4, T, "valk", "valkyrie", "valkerie"),
    _c("Skeleton Army", 3, T, "skarmy", "skeleton army", "skelly army"),
    _c("Bomber", 2, T),
    _c("Musketeer", 4, T, "musket", "musketeer"),
    _c("Baby Dragon", 4, T, "baby dragon", "baby d", "b dragon"),
    _c("Prince", 5, T),
    _c("Wizard", 5, T, "wiz"),
    _c("Mini P.E.K.K.A", 4, T, "mini pekka", "mini peka", "mini pecka", "mini p"),
    _c("Spear Goblins", 2, T, "spear goblins", "spear gobs", "spear goblin"),
    _c("Giant Skeleton", 6, T, "giant skeleton", "giant skelly"),
    _c("Hog Rider", 4, T, "hog", "hog rider", "hogs"),
    _c("Minion Horde", 5, T, "horde", "minion horde"),
    _c("Ice Wizard", 3, T, "ice wiz", "ice wizard"),
    _c("Royal Giant", 6, T, "royal giant", "r g", "rg"),
    _c("Guards", 3, T, "guard"),
    _c("Princess", 3, T),
    _c("Dark Prince", 4, T, "dark prince"),
    _c("Three Musketeers", 9, T, "three musketeers", "three musket", "three m"),
    _c("Lava Hound", 7, T, "lava", "lava hound", "hound"),
    _c("Ice Spirit", 1, T, "ice spirit"),
    _c("Fire Spirit", 1, T, "fire spirit", "fire spirits"),
    _c("Miner", 3, T, anywhere=True),
    _c("Sparky", 6, T),
    _c("Bowler", 5, T),
    _c("Lumberjack", 4, T, "lumber jack", "lumberjack", "lj"),
    _c("Battle Ram", 4, T, "ram", "battle ram"),
    _c("Inferno Dragon", 4, T, "inferno dragon", "infernal dragon", "inferno d"),
    _c("Ice Golem", 2, T, "ice golem", "ice gollum"),
    _c("Mega Minion", 3, T, "mega minion"),
    _c("Dart Goblin", 3, T, "dart goblin", "dart gob"),
    _c("Goblin Gang", 3, T, "gang", "goblin gang", "gob gang"),
    _c("Electro Wizard", 4, T, "e wiz", "electro wizard", "electro wiz", "e wizard"),
    _c("Elite Barbarians", 6, T, "e barbs", "elite barbs", "elite barbarians"),
    _c("Hunter", 4, T),
    _c("Executioner", 5, T, "exe", "executioner"),
    _c("Bandit", 3, T),
    _c("Royal Recruits", 7, T, "recruits", "royal recruits"),
    _c("Night Witch", 4, T, "night witch"),
    _c("Bats", 2, T, "bat"),
    _c("Royal Ghost", 3, T, "ghost", "royal ghost"),
    _c("Ram Rider", 5, T, "ram rider"),
    _c("Zappies", 4, T, "zappy", "zappies", "zap ease", "zap ees"),
    _c("Rascals", 5, T, "rascal"),
    _c("Cannon Cart", 5, T, "cannon cart", "cannon card"),
    _c("Mega Knight", 7, T, "mega knight", "m k", "mk"),
    _c("Skeleton Barrel", 3, T, "skeleton barrel", "skelly barrel"),
    _c("Flying Machine", 4, T, "flying machine"),
    _c("Wall Breakers", 2, T, "wall breakers", "wall breaker", "breakers"),
    _c("Royal Hogs", 5, T, "royal hogs"),
    _c("Goblin Giant", 6, T, "goblin giant"),
    _c("Fisherman", 3, T, "fisher man", "fisherman"),
    _c("Magic Archer", 4, T, "magic archer"),
    _c("Electro Dragon", 5, T, "electro dragon", "e dragon"),
    _c("Firecracker", 3, T, "fire cracker", "firecracker"),
    _c("Mighty Miner", 4, T, "mighty miner"),
    _c("Elixir Golem", 3, T, "elixir golem"),
    _c("Battle Healer", 4, T, "healer", "battle healer"),
    _c("Skeleton King", 4, T, "skeleton king", "skelly king"),
    _c("Archer Queen", 5, T, "archer queen", "queen"),
    _c("Golden Knight", 4, T, "golden knight", "gold knight"),
    _c("Monk", 5, T),
    _c("Skeleton Dragons", 4, T, "skeleton dragons", "skelly dragons"),
    _c("Mother Witch", 4, T, "mother witch"),
    _c("Electro Spirit", 1, T, "electro spirit"),
    _c("Electro Giant", 7, T, "electro giant", "e giant"),
    _c("Heal Spirit", 1, T, "heal spirit"),
    _c("Phoenix", 4, T),
    _c("Little Prince", 3, T, "little prince"),
    _c("Goblin Demolisher", 4, T, "goblin demolisher", "demolisher", "goblin demo", "demo"),
    _c("Goblin Machine", 5, T, "goblin machine"),
    _c("Goblinstein", 5, T, "goblin stein", "goblinstein", "goblin stine", "goblin frankenstein"),
    _c("Rune Giant", 4, T, "rune giant"),
    _c("Berserker", 2, T, "berserk", "berserker"),
    _c("Boss Bandit", 6, T, "boss bandit"),
    _c("Suspicious Bush", 2, T, "bush", "suspicious bush", anywhere=False),
    # ---- buildings --------------------------------------------------------
    _c("Cannon", 3, B),
    _c("Goblin Hut", 5, B, "goblin hut"),
    _c("Mortar", 4, B),
    _c("Inferno Tower", 5, B, "inferno", "inferno tower"),
    _c("Bomb Tower", 4, B, "bomb tower"),
    _c("Barbarian Hut", 6, B, "barbarian hut", "barb hut"),
    _c("Tesla", 4, B),
    _c("Elixir Collector", 6, B, "collector", "pump", "elixir collector", "elixir pump"),
    _c("X-Bow", 6, B, "x bow", "crossbow", "cross bow", "xbow", "ex bow"),
    _c("Tombstone", 3, B, "tomb stone", "tombstone"),
    _c("Furnace", 4, B),
    _c("Goblin Cage", 4, B, "goblin cage", "cage"),
    _c("Goblin Drill", 4, B, "drill", "goblin drill", anywhere=True),
    # ---- spells -----------------------------------------------------------
    _c("Arrows", 3, S, "arrow"),
    _c("Zap", 2, S),
    _c("Fireball", 4, S, "fire ball", "fireball", "fire bowl"),
    _c("Rocket", 6, S),
    _c("Lightning", 6, S),
    _c("Goblin Barrel", 3, S, "barrel", "goblin barrel", "gob barrel"),
    _c("Freeze", 4, S),
    _c("Rage", 2, S),
    _c("Poison", 4, S),
    _c("Graveyard", 5, S, "grave yard", "graveyard"),
    _c("The Log", 2, S, "log", "the log"),
    _c("Tornado", 3, S, "nado", "tornado"),
    _c("Clone", 3, S),
    _c("Earthquake", 3, S, "earth quake", "quake", "earthquake"),
    _c("Barbarian Barrel", 2, S, "barb barrel", "barbarian barrel"),
    _c("Giant Snowball", 2, S, "snowball", "snow ball", "giant snowball"),
    _c("Royal Delivery", 3, S, "delivery", "royal delivery"),
    _c("Void", 3, S),
    _c("Goblin Curse", 2, S, "curse", "goblin curse"),
    _c("Vines", 3, S, "vine"),
]

_BY_KEY: dict[str, Card] = {c.key: c for c in CARDS}


def get_card(name_or_key: str) -> Card | None:
    """Look up a card by canonical name or key (case-insensitive)."""
    return _BY_KEY.get(card_key(name_or_key))


def normalize_phrase(text: str) -> str:
    """Lowercase, strip punctuation, collapse spaces ("P.E.K.K.A" -> "pekka")."""
    text = text.lower().replace("-", " ")
    text = re.sub(r"[.']", "", text)
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def spoken_forms(card: Card) -> set[str]:
    """Every normalized phrase that should resolve to ``card``."""
    forms = {normalize_phrase(card.name)}
    forms.update(normalize_phrase(a) for a in card.aliases)
    # "the log" -> also accept "log"; plural/singular handled by aliases.
    return {f for f in forms if f}


def build_alias_table(cards: list[Card] | None = None) -> dict[str, Card]:
    """Map every spoken phrase -> card.  When a phrase is ambiguous, the card
    whose *canonical* name matches wins; otherwise the first card listed."""
    table: dict[str, Card] = {}
    canonical: set[str] = set()
    for card in cards or CARDS:
        canon = normalize_phrase(card.name)
        for form in spoken_forms(card):
            if form in table and form in canonical:
                continue
            if form not in table or form == canon:
                table[form] = card
                if form == canon:
                    canonical.add(form)
    return table
