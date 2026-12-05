"""Natural-language Clash Royale callouts -> structured commands.

Examples that parse:
  "drop valkyrie in the middle then fireball the right bridge"
  "hog left, log right"
  "slot two at the back"
  "lightning their king"            "miner on their left tower"
  "zap my right tower"              "golem behind the king"
  "musketeer tile 9 12"             "cancel"
  "slot three is hog rider"         (teach the vision system a card)
  "again"                           (repeat the last command)
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

from .arena import LocationSpec
from .cards import CARDS, Card, build_alias_table, normalize_phrase

NUMBER_WORDS = {
    "zero": 0, "one": 1, "won": 1, "two": 2, "to": 2, "too": 2, "three": 3,
    "four": 4, "for": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ate": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "first": 1, "second": 2, "third": 3, "fourth": 4,
}
# homophones only accepted right after a slot/tile keyword
_WEAK_NUMBERS = {"to", "too", "for", "won", "ate"}

OWN_WORDS = {"my", "our", "mine", "own"}
ENEMY_WORDS = {"their", "there", "theyre", "thier", "enemy", "enemies", "opponent", "opponents", "his", "her", "theirs", "opposing"}
LEFT_WORDS = {"left"}
RIGHT_WORDS = {"right"}
MIDDLE_WORDS = {"middle", "center", "centre", "mid"}
BRIDGE_WORDS = {"bridge", "bridges", "lane"}
TOWER_WORDS = {"tower", "towers", "princess"}
KING_WORDS = {"king", "kings"}
BACK_WORDS = {"back", "behind", "rear"}
FRONT_WORDS = {"front"}
SLOT_WORDS = {"slot", "card", "number"}
TILE_WORDS = {"tile", "tiles", "at", "x", "column"}
SEPARATORS = {"then", "and", "also", "next", "after", "plus"}
CANCEL_WORDS = {"cancel", "stop", "abort", "clear", "nevermind"}
REPEAT_WORDS = {"again", "repeat", "same"}
SUGGEST_WORDS = {"suggest", "suggestion"}
CONFIRM_WORDS = {"confirm"}
THREAT_WORDS = {"tank": "tank", "swarm": "swarm", "air": "air"}
PAUSE_WORDS = {"pause", "mute", "sleep"}
RESUME_WORDS = {"resume", "unmute", "unpause", "wake"}
# pick a card from your current hand by what it does
ROLE_WORDS = {
    "spell": "spell", "spells": "spell", "building": "building", "buildings": "building",
    "cheapest": "cheapest", "cheap": "cheapest", "cycle": "cheapest",
    "tank": "tank", "biggest": "tank", "heaviest": "tank",
}
# a partial transcript ending in one of these holds a finished location
TERMINAL_WORDS = {"bridge", "tower", "towers", "king", "middle", "center", "centre"}

# lane zones; "left back" is not one: it already means behind the left tower
ATTACK_WORDS = {"attack", "offence", "offense", "push"}
DEFENCE_WORDS = {"defence", "defense", "defend"}
ZONE_WORDS = ATTACK_WORDS | DEFENCE_WORDS
TERMINAL_WORDS = TERMINAL_WORDS | ZONE_WORDS

# words a player may say that carry no meaning for us (used for the ASR grammar)
FILLER_WORDS = {
    "drop", "play", "put", "place", "cast", "deploy", "send", "use", "throw",
    "the", "a", "in", "on", "at", "to", "of", "it", "is", "into", "onto",
    "side", "please", "now", "quick", "quickly", "go", "with", "spawn",
    "learn", "here", "self",
    "row", "y", "near", "by", "up", "over", "down",
}


@dataclass
class Command:
    """One thing the controller should do."""

    kind: str  # play | cancel | learn | repeat | pause | resume | suggest | confirm | threat | deck | battle | over | error
    card: Card | None = None
    slot: int | None = None  # 0-based hand slot
    role: str | None = None  # spell | building | cheapest | tank
    location: LocationSpec | None = None
    text: str = ""
    error: str | None = None

    def describe(self) -> str:
        if self.kind == "play":
            who = self.card.name if self.card else (f"[{self.role}]" if self.role else f"slot {self.slot + 1}")
            where = self.location.describe() if self.location else "?"
            return f"{who} -> {where}"
        if self.kind == "learn":
            return f"learn slot {self.slot + 1} = {self.card.name if self.card else '?'}"
        if self.kind == "threat":
            return f"enemy {self.role} on the {self.location.lateral}"
        if self.kind == "error":
            return f"error: {self.error}"
        return self.kind


@dataclass
class _Mention:
    start: int
    end: int  # exclusive
    card: Card | None = None
    slot: int | None = None
    role: str | None = None


@dataclass
class CommandParser:
    deck: list[str] | None = None  # optional: restrict fuzzy matching to deck cards
    cards: list[Card] = field(default_factory=lambda: list(CARDS))
    macros: dict[str, str] = field(default_factory=dict)  # "pig push" -> "hog left then ice spirit left"

    def __post_init__(self):
        if self.deck:
            from .cards import get_card

            deck_cards = [get_card(d) for d in self.deck]
            unknown = [d for d, c in zip(self.deck, deck_cards) if c is None]
            if unknown:
                raise ValueError(f"unknown card(s) in deck: {unknown}")
            self.cards = deck_cards
        self.alias = build_alias_table(self.cards)
        if self.deck:
            # with a known 8-card deck, any word unique to one card names it
            # ("royal giant" -> "giant", "goblin demolisher" -> "goblin")
            owners: dict[str, set] = {}
            for phrase, card in self.alias.items():
                for w in phrase.split():
                    owners.setdefault(w, set()).add(card.key)
            for phrase, card in list(self.alias.items()):
                for w in phrase.split():
                    if len(owners[w]) == 1 and w not in self.alias and w not in _NON_CARD_WORDS and len(w) >= 3:
                        self.alias[w] = card
        self.max_ngram = max(len(k.split()) for k in self.alias)
        self._fuzzy_pool = dict(self.alias)
        self._macros = sorted(
            ((normalize_phrase(k).split(), normalize_phrase(v).split()) for k, v in self.macros.items() if k.strip()),
            key=lambda kv: -len(kv[0]),
        )

    def expand_macros(self, tokens: list[str]) -> list[str]:
        out, i = [], 0
        while i < len(tokens):
            for name, body in self._macros:
                if tokens[i:i + len(name)] == name:
                    out += body + ["then"]
                    i += len(name)
                    break
            else:
                out.append(tokens[i])
                i += 1
        return out

    # ------------------------------------------------------------------ public
    def parse(self, text: str) -> list[Command]:
        return self._parse_tokens(self.expand_macros(normalize_phrase(text).split()), text)

    def parse_partial(self, text: str, stable: bool = False) -> tuple[list[Command], int]:
        """For an unfinished utterance: (commands, how many leading commands
        are already complete and safe to execute before the speaker stops).
        ``stable`` = the transcript has stopped changing, so a trailing
        command with any valid location counts as complete."""
        tokens = self.expand_macros(normalize_phrase(text).split())
        cmds = self._parse_tokens(tokens, text)
        n = 0
        for i, c in enumerate(cmds):
            if c.kind != "play":
                break
            last = i == len(cmds) - 1
            if last:
                ended = tokens[-1] in SEPARATORS  # "... middle then" - speaker moved on
                terminal = tokens[-1] in TERMINAL_WORDS and c.location.feature != "tile"
                # a pause after "behind" / "in the" / "their" means more is coming
                dangling = tokens[-1] in _DANGLING_WORDS
                if not (ended or terminal or (stable and not dangling and c.location.feature != "tile")):
                    break
            n += 1
        return cmds, n

    def _parse_tokens(self, tokens: list[str], text: str) -> list[Command]:
        if not tokens:
            return []
        core = [t for t in tokens if t not in {"the", "a"}]  # noise is often heard as "the"
        if len(core) == 3 and core[0] == "enemy" and core[1] in THREAT_WORDS and core[2] in LEFT_WORDS | RIGHT_WORDS:
            return [Command("threat", role=THREAT_WORDS[core[1]], location=LocationSpec("bridge", core[2]), text=text)]
        if core == ["show", "deck"]:
            return [Command("deck", text=text)]
        if core in (["battle"], ["start", "battle"]):  # "battle ram ..." still means the card
            return [Command("battle", text=text)]
        if core in (["match", "over"], ["game", "over"]):
            return [Command("over", text=text)]
        no_cards = not self._find_mentions(tokens)
        if no_cards and any(t in SUGGEST_WORDS for t in tokens):
            return [Command("suggest", text=text)]
        if len(core) == 1 and core[0] in CONFIRM_WORDS:
            return [Command("confirm", text=text)]
        if no_cards and any(t in RESUME_WORDS for t in tokens):
            return [Command("resume", text=text)]
        if no_cards and any(t in PAUSE_WORDS for t in tokens):
            return [Command("pause", text=text)]
        if any(t in CANCEL_WORDS for t in tokens) and no_cards:
            return [Command("cancel", text=text)]
        if len(tokens) <= 2 and any(t in REPEAT_WORDS for t in tokens):
            return [Command("repeat", text=text)]

        learn = self._parse_learn(tokens, text)
        if learn:
            return [learn]

        mentions = self._find_mentions(tokens)
        if not mentions:
            return [Command("error", text=text, error=f"no card heard in '{text}'")]

        commands: list[Command] = []
        for i, m in enumerate(mentions):
            seg_start = 0 if i == 0 else m.start
            seg_end = mentions[i + 1].start if i + 1 < len(mentions) else len(tokens)
            rest = tokens[seg_start:m.start] + tokens[m.end:seg_end]
            loc = self._parse_location(rest)
            seg_text = " ".join(tokens[seg_start:seg_end])
            who = m.card.name if m.card else (m.role if m.role else f"slot {m.slot + 1}")
            if loc is None:
                commands.append(Command("error", card=m.card, slot=m.slot, role=m.role, text=seg_text,
                                        error=f"no location for {who}"))
            else:
                commands.append(Command("play", card=m.card, slot=m.slot, role=m.role, location=loc, text=seg_text))
        return commands

    # ---------------------------------------------------------------- helpers
    def _parse_learn(self, tokens: list[str], text: str) -> Command | None:
        """'slot three is hog rider' / 'learn slot 3 hog rider'."""
        if not {"learn", "is", "his", "thats", "as", "equals"} & set(tokens):
            return None
        for i, tok in enumerate(tokens[:-1]):
            if tok in SLOT_WORDS:
                n = _number(tokens[i + 1], weak_ok=True)
                if n and 1 <= n <= 4:
                    rest = tokens[i + 2:]
                    while rest and rest[0] in {"is", "his", "thats", "as", "equals", "the", "a"}:
                        rest = rest[1:]
                    card = self._match_card_at(rest, 0, allow_fuzzy=True)
                    if card:
                        return Command("learn", card=card[0], slot=n - 1, text=text)
                    return Command("error", text=text, error="which card is in that slot?")
        return None

    def _find_mentions(self, tokens: list[str]) -> list[_Mention]:
        mentions: list[_Mention] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            # "slot 2" / "card two"
            if tok in SLOT_WORDS and i + 1 < len(tokens):
                n = _number(tokens[i + 1], weak_ok=True)
                if n and 1 <= n <= 4:
                    mentions.append(_Mention(i, i + 2, slot=n - 1))
                    i += 2
                    continue
            if tok in ROLE_WORDS:
                mentions.append(_Mention(i, i + 1, role=ROLE_WORDS[tok]))
                i += 1
                continue
            hit = self._match_card_at(tokens, i, allow_fuzzy=False)
            if hit is None and tok not in _NON_CARD_WORDS and len(tok) >= 4:
                hit = self._match_card_at(tokens, i, allow_fuzzy=True)
            if hit:
                card, n = hit
                if mentions and mentions[-1].card is card and mentions[-1].end == i:
                    mentions[-1].end = i + n  # "fire fireball" is one card
                    i += n
                    continue
                if not self._is_location_use(tokens, i, n, card):
                    mentions.append(_Mention(i, i + n, card=card))
                    i += n
                    continue
            i += 1
        return mentions

    def _is_location_use(self, tokens, i, n, card: Card) -> bool:
        """'princess' in 'their princess tower' / 'left princess' is a place."""
        if normalize_phrase(card.name) != "princess":
            return False
        prev = tokens[i - 1] if i > 0 else ""
        nxt = tokens[i + n] if i + n < len(tokens) else ""
        return nxt in {"tower", "towers"} or prev in (OWN_WORDS | ENEMY_WORDS | LEFT_WORDS | RIGHT_WORDS)

    def _match_card_at(self, tokens: list[str], i: int, allow_fuzzy: bool):
        for n in range(min(self.max_ngram, len(tokens) - i), 0, -1):
            phrase = " ".join(tokens[i:i + n])
            card = self.alias.get(phrase)
            if card:
                return card, n
        if not allow_fuzzy or i >= len(tokens):
            return None
        best = None
        for n in range(min(3, len(tokens) - i), 0, -1):
            phrase = " ".join(tokens[i:i + n])
            if any(t in _NON_CARD_WORDS for t in tokens[i:i + n]):
                continue
            close = difflib.get_close_matches(phrase, self._fuzzy_pool.keys(), n=1, cutoff=0.82)
            if close:
                score = difflib.SequenceMatcher(None, phrase, close[0]).ratio()
                if best is None or score > best[2]:
                    best = (self._fuzzy_pool[close[0]], n, score)
        return (best[0], best[1]) if best else None

    def _parse_location(self, toks: list[str]) -> LocationSpec | None:
        zone = _zone_location(toks)
        if zone:
            return zone
        s = set(toks)
        owner = "own" if s & OWN_WORDS else ("enemy" if s & ENEMY_WORDS else None)
        lateral = None
        if s & LEFT_WORDS and not s & RIGHT_WORDS:
            lateral = "left"
        elif s & RIGHT_WORDS and not s & LEFT_WORDS:
            lateral = "right"
        elif s & MIDDLE_WORDS:
            lateral = "middle"

        tile = _find_tile(toks)
        if tile:
            return LocationSpec("tile", tile=tile)
        if s & KING_WORDS:
            if s & BACK_WORDS and owner != "enemy":
                return LocationSpec("back", None, owner)
            return LocationSpec("king", None, owner)
        if s & TOWER_WORDS and lateral in ("left", "right"):
            if s & BACK_WORDS:
                return LocationSpec("back", lateral, owner)
            if s & FRONT_WORDS:
                return LocationSpec("front", lateral, owner)
            return LocationSpec("tower", lateral, owner)
        if s & BRIDGE_WORDS and lateral in ("left", "right"):
            return LocationSpec("bridge", lateral, owner)
        if s & BACK_WORDS:
            return LocationSpec("back", lateral if lateral != "middle" else None, owner)
        if s & FRONT_WORDS:
            if lateral in ("left", "right"):
                return LocationSpec("front", lateral, owner)
            return LocationSpec("middle", None, owner)
        if lateral in ("left", "right"):
            return LocationSpec("bridge", lateral, owner)
        if lateral == "middle":
            return LocationSpec("middle", None, owner)
        return None


_NON_CARD_WORDS = (
    FILLER_WORDS | OWN_WORDS | ENEMY_WORDS | LEFT_WORDS | RIGHT_WORDS | MIDDLE_WORDS
    | BRIDGE_WORDS | {"tower", "towers"} | KING_WORDS | BACK_WORDS | FRONT_WORDS | SLOT_WORDS
    | TILE_WORDS | SEPARATORS | CANCEL_WORDS | REPEAT_WORDS | set(NUMBER_WORDS)
    | PAUSE_WORDS | RESUME_WORDS | set(ROLE_WORDS) | SUGGEST_WORDS | CONFIRM_WORDS | set(THREAT_WORDS) | {"show", "deck"}
)


_NON_CARD_WORDS = _NON_CARD_WORDS | ZONE_WORDS


def _zone_location(toks: list[str]) -> LocationSpec | None:
    """'left attack' / 'defend right'; needs exactly one zone kind and one side."""
    s = set(toks)
    attack, defence = bool(s & ATTACK_WORDS), bool(s & DEFENCE_WORDS)
    left, right = bool(s & LEFT_WORDS), bool(s & RIGHT_WORDS)
    if attack == defence or left == right:
        return None
    owner = "own" if s & OWN_WORDS else ("enemy" if s & ENEMY_WORDS else None)
    return LocationSpec("attack" if attack else "defence", "left" if left else "right", owner)


def awaits_zone_word(text: str) -> bool:
    """'valkyrie left' may still become 'valkyrie left attack'."""
    toks = normalize_phrase(text).split()
    return bool(toks) and toks[-1] in LEFT_WORDS | RIGHT_WORDS


_DANGLING_WORDS = (FILLER_WORDS | OWN_WORDS | ENEMY_WORDS | TILE_WORDS | SLOT_WORDS
                   | {"behind", "front", "rear"}) - {"back"}


def _number(tok: str, weak_ok: bool = False) -> int | None:
    if tok.isdigit():
        return int(tok)
    if tok in _WEAK_NUMBERS and not weak_ok:
        return None
    return NUMBER_WORDS.get(tok)


def _read_number(toks: list[str], i: int) -> tuple[int, int] | None:
    """Read a (possibly compound) number such as 'twenty one' at toks[i].
    Returns (value, tokens_consumed)."""
    if i >= len(toks):
        return None
    first = _number(toks[i], weak_ok=True)
    if first is None:
        return None
    if first in (20, 30) and i + 1 < len(toks):
        unit = _number(toks[i + 1], weak_ok=True)
        if unit is not None and 1 <= unit <= 9:
            return first + unit, 2
    return first, 1


def _find_tile(toks: list[str]) -> tuple[int, int] | None:
    for i, tok in enumerate(toks):
        if tok in TILE_WORDS:
            a = _read_number(toks, i + 1)
            if not a:
                continue
            j = i + 1 + a[1]
            while j < len(toks) and toks[j] in {"by", "y", "row", "and", "comma"}:
                j += 1
            b = _read_number(toks, j)
            if b and 1 <= a[0] <= 18 and 1 <= b[0] <= 32:
                return a[0], b[0]
    return None


def grammar_vocabulary(cards: list[Card] | None = None, macros: dict[str, str] | None = None) -> list[str]:
    """All words the speech recognizer needs to know about."""
    words: set[str] = set()
    for name in (macros or {}):
        words.update(normalize_phrase(name).split())
    for phrase in build_alias_table(cards or CARDS):
        words.update(phrase.split())
    words |= _NON_CARD_WORDS
    words |= {"tile", "princess", "is", "learn"}
    return sorted(w for w in words if w and not w.isdigit())


_SPOKEN_LOCATIONS = [
    "left", "right", "middle", "center", "left bridge", "right bridge", "the left bridge", "the right bridge",
    "in the middle", "the middle", "in the center", "at the left bridge", "at the right bridge",
    "back", "at the back", "in the back", "back left", "back right", "behind the king", "behind my king",
    "behind the left tower", "behind the right tower", "left tower", "right tower",
    "their king", "their left tower", "their right tower", "enemy left tower", "enemy right tower", "enemy king",
    "my left tower", "my right tower", "my king", "front left tower", "front right tower",
    "in front of the left tower", "in front of the right tower", "in front of the king",
]
# "defense"/"offense" sound the same as these, and the parser accepts both spellings
_SPOKEN_LOCATIONS += [f"{a} {b}" for side in ("left", "right") for a, b in (
    (side, "attack"), ("attack", side), (side, "offence"), (side, "push"), (side, "defence"), ("defend", side))]
_VERBS = ["drop", "play", "put", "place", "cast", "deploy", "send", "use", "throw"]
_CONTROL_PHRASES = ["cancel", "stop", "again", "repeat", "pause", "resume", "suggest", "confirm", "show deck",
                    "battle", "start battle", "match over", "game over"] + [
    f"enemy {t} {side}" for t in THREAT_WORDS for side in ("left", "right")]


def grammar_phrases(cards: list[Card] | None = None, macros: dict[str, str] | None = None) -> list[str]:
    """Example commands for the recognizer.  Vosk learns word order from them,
    which separates similar-sounding words far better than a bare word list."""
    forms = sorted(build_alias_table(cards or CARDS))
    roles = ["spell", "building", "cheapest card", "tank"]
    slots = [f"slot {n}" for n in ("one", "two", "three", "four")]
    out = [normalize_phrase(m) for m in (macros or {})] + _CONTROL_PHRASES
    for who in forms + roles + slots:
        for loc in _SPOKEN_LOCATIONS:
            out += [f"{who} {loc}", f"{who} {loc} then"]
        out += [f"{verb} {who}" for verb in _VERBS] + [f"then {who}", f"and {who}", f"slot one is {who}"]
    units = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
    nums = units + ["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
                    "eighteen", "nineteen", "twenty", "thirty"] + [f"twenty {u}" for u in units]
    out += [f"tile {a} {b}" for a, b in zip(nums, reversed(nums))]  # few, or noise turns into numbers
    return [p for p in out if p]
