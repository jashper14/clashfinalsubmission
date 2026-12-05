# CRVC: Voice-to-Action Clash Royale Controller

**Play real Clash Royale matches hands-free.** Say *"Drop Valkyrie in the middle, then Fireball the right bridge"*. CRVC hears it offline, finds both cards in your live hand, checks your elixir, and taps the exact arena tiles. It usually lands the first card **before you've finished the sentence**.

Built for accessibility users, streamers running challenge runs, and multitaskers.

```
mic ──► Vosk (offline, grammar-locked) ──► partial transcript ──► parser ──► executor ──► tap card ► tap tile
                                                     ▲                                    ▲
game screen ──► vision loop (hand + elixir, ~18 fps) ─┴────────── always-fresh snapshot ──┘
                                     └──► live overlay (web / OBS) ◄── events
```

## What makes it different

| | Typical voice bot | CRVC |
|---|---|---|
| Speech | cloud API, 1–3 s round trip | **fully offline** Vosk, grammar-locked to Clash vocabulary, ~15 ms decode |
| When it acts | after you stop talking | **speculative execution**: fires each command the moment it's complete in the *live* transcript |
| Knows your hand? | no | **vision loop** reads all 4 slots continuously, so lookup takes 0 ms when you speak |
| Elixir | ignores it | reads the bar, **waits** for enough elixir, then **confirms** on screen that the play landed |
| Card references | exact names | names, slang (*hog, valk, e-wiz, skarmy*), **slots**, **roles** (*"spell their king"*, *"cheapest card left"*, *"tank back"*), **tile coordinates** |
| Custom | none | **voice combos** (*"pig push"* → Hog + Ice Spirit at the bridge) |
| Proof | "trust me" | **overlay** with tap markers, per-play reaction time, success rate; `crvc bench` gives measured numbers |
| Game art | ships copyrighted images | **learns your cards from your own screen**; ships zero game assets |

### Measured results (`python -m crvc bench`, MacBook, real-time speech)

```
Commands fully correct : 8/8
Cards played           : 10  (fired early, mid-sentence: 10)
Reaction (speech end -> tap): median 52 ms, best -1704 ms, worst 506 ms
Decide + tap (vision already warm): median 25 ms
```

A *negative* reaction time means the card was on the board before the sentence ended. Voice recognition of **all 119 card names** with a deck configured: **119/119** (synthesized-voice test). The test suite has 65 tests, including real audio → ASR → controller → game simulation.

## Quick start (5 minutes)

```bash
cd clash-voice-controller
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m crvc download-model      # offline speech model, ~40 MB, once
python -m crvc doctor              # checks everything
```

**Try it with no phone at all** (built-in simulated match):

```bash
python -m crvc run --backend sim
```

The overlay opens at http://127.0.0.1:8765. Talk, or type into the box.

**Hands-free scripted demo** (it speaks the commands aloud and plays them; macOS):

```bash
python -m crvc demo
```

**Lane zones demo** (typed commands, works on any OS): `python -m crvc zone-demo`

## Before every battle in a noisy hall

```bash
python -m crvc deck "hog, valk, fireball, log, musketeer, ice spirit, cannon, skeletons"
python -m crvc mic-setup    # measures the noise and your voice; quieter voices are ignored
```

With `player_tag` and `cr_token` in `config.json` (free token from developer.clashroyale.com, tied to your IP address),
`python -m crvc coach` loads your current deck, reads your recent battles and suggests a cheaper deck.

During a match the overlay shows a suggested move. Say `suggest` to refresh it, `confirm` to play it,
`enemy tank left` / `enemy swarm right` / `enemy air left` to describe a push, and `show deck` for the deck suggestion.

## Match flow: home → battle → report

- **Home screen:** say `battle` (or click **Battle** on the overlay) and it taps the game's Battle button.
  Run `python -m crvc set-battle` once and click the button so the tap lands in the right place.
- **Battle:** detected from the screen (your hand cards are visible). Commands work as usual.
  Say `match over` or click **End match** if you need to end it by hand.
- **Match over:** detected when the hand stays off screen for 5 s. The microphone stream is closed,
  so nothing is heard or recorded, and queued plays are cancelled. Click **Next battle** (or press Enter in the terminal)
  to turn the mic back on for the next `battle`.
- **Battle report:** measured from the match itself: length, cards and elixir spent, time at full elixir,
  callouts understood, reaction time. k-means groups each 10 s of the match into pushing / defending / sitting on elixir.
  A logistic regression win model trains on your own labelled matches (`matches.json`). Label them with **I won** / **I lost**,
  or set `player_tag` + `cr_token` and the result is fetched from the Clash Royale API. It starts predicting after 6 labelled matches.

## Playing a real match

### 1. Connect the game

- **Android phone**: enable *Developer options → USB debugging*, plug in, check `adb devices`. Use `--backend adb`.
- **PC emulator** (BlueStacks, LDPlayer, MuMu): either enable ADB in the emulator settings and use `adb connect 127.0.0.1:5555` with `--backend adb`, or use `--backend window`.
- **Lowest latency**: mirror the phone with [scrcpy](https://github.com/Genymobile/scrcpy) and use `--backend window`. Screen capture runs at desktop speed, and clicks are forwarded to the phone.

Copy `config.example.json` to `config.json` and set `backend` and your 8-card `deck`. Setting the deck makes recognition much more accurate. It also lets you use short names: with Royal Giant as your only giant, "giant" means Royal Giant.

### 2. Calibrate once (about 30 seconds)

```bash
python -m crvc calibrate
```

Open any match (Training Camp is ideal), then click 7 points: the enemy left tower, your right tower, the corners of hand card 1, the centre of card 4, and both ends of the elixir bar. `calibration_preview.png` shows the resulting tile grid so you can check it.

### 3. Teach it your deck (about 1 minute)

```bash
python -m crvc learn
```

Type the 4 card names shown in your hand. Repeat after a couple of plays until all 8 are known. You can also do this mid-match by voice: *"slot three is hog rider"*.

### 4. Play

```bash
python -m crvc run
```

For OBS, add a Browser Source with `http://127.0.0.1:8765/?transparent`.

## What you can say

| Say | Does |
|---|---|
| `valkyrie middle` / `hog left` / `log right bridge` | card → location |
| `drop valkyrie in the middle, then fireball the right bridge` | chained plays (`then`, `and`, or just keep talking) |
| `lightning their king`, `rocket their left tower` | spells default to **enemy** towers |
| `zap my right tower`, `valkyrie front left tower` | your own side |
| `golem behind the king`, `pekka back left` | back placements |
| `valkyrie left attack`, `fireball right attack` | **lane zone, attack**: troops go just behind the bridge, spells and Miner hit the enemy princess tower |
| `musketeer right defence`, `arrows defend left` | **lane zone, defence**: troops go in front of your princess tower, spells land over your half of that lane |
| `attack left`, `left offence`, `left push`, `left defense`, `defend right` | same zones, other wordings (`left back` keeps its old meaning: behind the left tower) |
| `musketeer tile 9 12` | exact tile: column 1–18 from the left, row 1–32 from your side |
| `slot two at the back` | by hand position |
| `spell their king`, `cheapest card left`, `tank back`, `building middle` | **role**: picks the right card from your current hand |
| `pig push` (your macro) | voice combo from `config.json` → `macros` |
| `again` | repeat the last command |
| `cancel` / `stop` | drop queued plays |
| `pause` / `resume` | stop listening (stream chat, teammates) |
| `slot three is hog rider` | teach a card template |

Rules that make it safe:
- Troops are never sent onto the enemy side. A placement there is clamped to the bridge row.
- Spells and Miner, Goblin Barrel or Graveyard may target anywhere.
- If you don't have the elixir, it waits (up to `elixir_wait_s`) and then plays.
- If the card isn't in hand yet, it waits for it to cycle in.

## Pitch / demo script (3 minutes)

1. **Problem (20 s):** Clash needs split-second taps. Cloud assistants are too slow and blind to your hand.
2. **Live (60 s):** run `python -m crvc demo`, or play a real match. Say *"Drop Valkyrie in the middle, then Fireball the right bridge."* Point at the ⚡ **early** badge: Valkyrie landed while you were still talking.
3. **Under the hood (40 s):** offline ASR with a grammar locked to Clash vocabulary, the always-on vision loop, speculative execution on partial transcripts, and on-screen confirmation of every play.
4. **Numbers (30 s):** run `python -m crvc bench` live: 8/8 correct, median 52 ms reaction, 25 ms decide-and-tap.
5. **Impact (30 s):** accessibility (motor impairments), streamer challenge runs, privacy (no audio leaves the device), and no game assets shipped.

## Architecture

| File | Role |
|---|---|
| `crvc/speech.py` | Vosk streaming decoder, grammar build + missing-word probe, mic/WAV streaming |
| `crvc/parser.py` | callouts → commands; slang, fuzzy typing, roles, macros, tiles, partial-commit rules |
| `crvc/cards.py` | 119 cards: cost, type, deploy rules, spoken aliases |
| `crvc/arena.py` | 18×32 tile model, named locations, troop/spell side rules |
| `crvc/vision.py` | hand reader (normalized cross-correlation, robust to greyed-out cards) + elixir bar reader |
| `crvc/controller.py` | vision loop, executor, elixir waiting, tap confirmation, speculative + stable-partial firing |
| `crvc/devices.py` | ADB (raw screencap + persistent shell taps), window (mss + pyautogui, Retina-aware), sim |
| `crvc/sim.py` | simulated match with real elixir regen and card cycling, for demos and tests |
| `crvc/overlay.py` | stdlib web overlay (SSE), tap markers, stats, typed commands |

Run tests: `python -m pytest -q`

## Notes

- Everything runs locally. No audio or screenshots leave your machine.
- Supercell's terms restrict third-party automation tools. Use this in Training Camp, friendly battles or as an accessibility aid, and at your own risk on ranked ladders.
- This project is not affiliated with or endorsed by Supercell.
