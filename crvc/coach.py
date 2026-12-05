"""Reads your Clash Royale profile and battle log (official API), loads your
deck before a match and suggests a cheaper deck that keeps your play style."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .cards import Card, get_card
from .config import ROOT, Config
from .roles import deck_job

HISTORY_PATH = ROOT / "history.json"
TARGET_AVG = 3.1
MAX_SWAPS = 3


class CoachError(RuntimeError):
    pass


def _get(cfg: Config, path: str):
    token = os.environ.get("CR_API_TOKEN") or cfg.cr_token
    if not token or not cfg.player_tag:
        raise CoachError('set "player_tag" and "cr_token" in config.json (free token: https://developer.clashroyale.com)')
    tag = urllib.parse.quote("#" + cfg.player_tag.strip().lstrip("#").upper())
    req = urllib.request.Request(f"{cfg.cr_api_base}/players/{tag}{path}",
                                 headers={"Authorization": f"Bearer {token.strip()}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        hint = {403: "token rejected: it only works from the IP address you registered it with",
                404: "player tag not found"}.get(e.code, e.reason)
        raise CoachError(f"Clash Royale API error {e.code}: {hint}") from None
    except OSError as e:
        raise CoachError(f"cannot reach the Clash Royale API: {e}") from None


def parse_battles(log: list[dict], tag: str) -> list[dict]:
    """Keep 1v1 battles played with the player's own 8-card deck."""
    tag = "#" + tag.strip().lstrip("#").upper()
    out = []
    for b in log:
        if len(b.get("team", [])) != 1 or not b.get("opponent"):
            continue
        if b.get("deckSelection", "collection") not in ("collection", "warDeckPick"):
            continue
        me, foe = b["team"][0], b["opponent"][0]
        if me.get("tag", tag) != tag or len(me.get("cards", [])) != 8:
            continue
        out.append({"time": b["battleTime"], "deck": [c["name"] for c in me["cards"]],
                    "result": (me["crowns"] > foe["crowns"]) - (me["crowns"] < foe["crowns"])})
    return out


def sync(cfg: Config) -> dict:
    """Download profile + battles; older battles already saved are kept."""
    profile, log = _get(cfg, ""), _get(cfg, "/battlelog")
    old = load_history()
    same_player = old.get("tag") == profile["tag"]
    battles = {b["time"]: b for b in (old["battles"] if same_player else []) + parse_battles(log, profile["tag"])}
    data = {
        "tag": profile["tag"],
        "current_deck": [c["name"] for c in profile.get("currentDeck", [])],
        "levels_below_max": {c["name"]: c["maxLevel"] - c["level"] for c in profile.get("cards", [])},
        "battles": sorted(battles.values(), key=lambda b: b["time"]),
    }
    HISTORY_PATH.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data


def load_history() -> dict:
    return json.loads(HISTORY_PATH.read_text(encoding="utf-8")) if HISTORY_PATH.exists() else {}


@dataclass
class DeckAdvice:
    deck: list[str]
    avg: float
    old_avg: float
    battles: int
    win_rate: float
    reasons: list[str] = field(default_factory=list)


def _avg(cards: list[Card]) -> float:
    return sum(c.cost for c in cards) / len(cards)


def suggest_deck(history: dict) -> DeckAdvice | None:
    """Start from your most successful deck, keep its win condition, and swap
    expensive cards for cheaper ones you own that do the same job."""
    battles = history.get("battles", [])
    played: Counter = Counter()
    won: Counter = Counter()
    by_deck: dict[tuple, list[int]] = defaultdict(list)
    for b in battles:
        by_deck[tuple(sorted(b["deck"]))].append(b["result"])
        for n in b["deck"]:
            played[n] += 1
            won[n] += b["result"] > 0
    if history.get("current_deck"):
        by_deck.setdefault(tuple(sorted(history["current_deck"])), [])
    usable = {d: r for d, r in by_deck.items() if len(d) == 8 and all(get_card(n) for n in d)}
    if not usable:
        return None
    overall = sum(b["result"] > 0 for b in battles) / len(battles) if battles else 0.5

    def rate(wins: int, n: int) -> float:
        return (wins + 4 * overall) / (n + 4)  # few games count for little

    base = max(usable, key=lambda d: (rate(sum(r > 0 for r in usable[d]), len(usable[d])), len(usable[d])))
    results = usable[base]
    deck = [get_card(n) for n in base]
    old_avg = _avg(deck)
    below_max = history.get("levels_below_max", {})
    owned = [c for c in map(get_card, set(below_max) | set(played)) if c]
    worst = max(below_max.values(), default=0)

    def value(c: Card) -> float:
        return (4 * rate(won[c.name], played[c.name]) + 0.1 * min(played[c.name], 10)
                - 0.35 * below_max.get(c.name, worst) - 0.5 * c.cost)

    reasons, replaced = [], set()
    while _avg(deck) > TARGET_AVG and len(reasons) < MAX_SWAPS:
        swaps = [(value(new) - value(old), old, new) for old in deck if deck_job(old) != "win" and old.key not in replaced
                 for new in owned if new not in deck and new.cost < old.cost and deck_job(new) == deck_job(old)]
        gain, old, new = max(swaps, key=lambda s: s[0], default=(0, None, None))
        if gain <= 0:
            break
        deck[deck.index(old)] = new
        replaced.add(new.key)
        reasons.append(f"{old.name} ({old.cost}) -> {new.name} ({new.cost})")
    if not reasons:
        reasons.append("already your best cheap deck, keep it")
    return DeckAdvice([c.name for c in deck], round(_avg(deck), 2), round(old_avg, 2), len(battles),
                      sum(r > 0 for r in results) / len(results) if results else overall, reasons)
