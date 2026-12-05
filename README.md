# CRVC: Voice-to-Action Clash Royale Controller

**Play real Clash Royale matches hands-free.** You say *"Drop Valkyrie in the middle, then Fireball the right bridge"*. CRVC hears it offline, finds both cards in your live hand, checks your elixir and taps the exact arena tiles. It usually lands the first card **before you finish the sentence**.

Built for players with motor impairments, streamers doing challenge runs, and anyone who wants their hands free.

```
mic ──► noise gate ──► Vosk (offline, grammar locked to your deck) ──► partial transcript ──► parser ──► executor ──► tap card ► tap tile
                                                                              ▲                              ▲
game screen ──► vision loop (hand + elixir, ~18 fps) ───────────────────────────┴──── always-fresh snapshot ──┘
                                 └──► live overlay (web / OBS, screen-reader friendly) ◄── events
```

## Problem statement fit (PS-AI-01)

| Requirement | How CRVC meets it | Where | Proof |
|---|---|---|---|
| Recognise spoken commands accurately | Offline Vosk, grammar locked to your 8 cards plus Clash vocabulary; slang and fuzzy matching | `crvc/speech.py`, `crvc/parser.py` | `tests/test_parser.py`, `tests/test_speech_e2e.py`, `bench --noise` |
| Work in a noisy hall | Noise gate calibrated to your voice (`mic-setup`) that drops quieter voices; deck-locked grammar rejects out-of-vocabulary words | `NoiseGate` in `crvc/speech.py` | `tests/test_config_and_speech.py`, table below |
| Turn speech into game actions | Card + location → 18×32 tile → pixels → tap; chains, roles, slots, tiles, lane zones, macros | `crvc/parser.py`, `crvc/arena.py`, `crvc/controller.py` | `tests/test_zones.py`, `tests/test_vision_and_sim.py` |
| Real time | Fires commands from the *partial* transcript and keeps the hand pre-read | `Controller.submit_partial` | 20.5 ms decide+tap, median reaction −110 ms (`bench`) |
| Know the game state | Template-matched hand reader and HSV elixir reader; waits for elixir or card cycle; confirms each play on screen | `crvc/vision.py`, `Controller._run_job` | `tests/test_vision_and_sim.py` |
| Clear feedback | Overlay: heard text, plays and status, reaction time, hand, elixir, match report; announced to screen readers | `crvc/overlay.py` | `tests/test_overlay.py` |
| Respect privacy | No audio leaves the machine; mic stream closed after each match; no third-party requests | see [SECURITY.md](SECURITY.md) | `tests/test_overlay.py` |

## Measured results

All numbers come from commands in this repo and can be re-run. They were measured on a Windows 11 laptop with the Windows built-in voices (David, Zira).

**Voice accuracy in crowd noise:** `python -m crvc bench --noise`, deck *Knight, Archers, Minions, Arrows, Fireball, Giant, Musketeer, Mini P.E.K.K.A*.

| Signal-to-noise | clean | 15 dB | 10 dB | 5 dB | 0 dB |
|---|---|---|---|---|---|
| Card commands (32 clips: card + lane + placement must all be right) | **100%** | **100%** | **100%** | **96.9%** | 34.4% |
| Control words (14 clips: cancel, again, pause, resume, suggest, confirm, battle) | **100%** | **100%** | **100%** | 71.4% | 7.1% |

0 dB means the crowd is as loud as you. Use a headset mic close to your mouth so you stay at 10 dB or better. These voices are synthetic and the crowd noise is artificial (pink noise plus overlapping speech), so the numbers compare versions and settings. They don't stand in for a test with real people in a real hall.

**End-to-end reaction:** `python -m crvc bench` speaks 8 scripted callouts in real time into the simulator.

```
Commands fully correct : 8/8
Cards played           : 10  (fired early, mid-sentence: 10)
Reaction (speech end -> tap): median -110 ms, best -1975 ms, worst 682 ms
Decide + tap (vision already warm): median 20.5 ms
```

A *negative* reaction time means the card was on the board before the sentence ended.

**Test suite:** 176 tests, `python -m pytest`. The suite includes real audio → speech recognition → controller → simulated match, and it runs on Windows and macOS.

## Quick start (Windows, about 5 minutes)

```powershell
cd clash-voice-controller
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m crvc download-model      # offline speech model, about 40 MB, once
python -m crvc doctor              # checks everything
```

macOS / Linux: `python3 -m venv .venv && source .venv/bin/activate`, then the same commands.
For the exact tested versions use `pip install -r requirements-lock.txt`.

**Try it with no phone** (built-in simulated match):

```powershell
python -m crvc run --backend sim
```

The overlay opens at http://127.0.0.1:8765. Talk, or type into the box.

**Demos:**
- `python -m crvc demo` speaks a scripted match aloud and plays it.
- `python -m crvc zone-demo` plays the four lane zones with typed commands.

## Before every battle in a noisy hall

```powershell
python -m crvc deck "hog, valk, fireball, log, musketeer, ice spirit, cannon, skeletons"
python -m crvc mic-setup    # measures the noise and your voice; quieter voices are ignored
```

**Coach (optional).** Put `player_tag` and `cr_token` in `config.json`, or set the token in the `CR_API_TOKEN` environment variable (preferred). The token is free from developer.clashroyale.com and tied to your IP address. Then `python -m crvc coach` loads your current deck, reads your recent battles and suggests a cheaper deck.

**Advice during a match.** The overlay shows a suggested move. Say:
- `suggest` to refresh it
- `confirm` to play it
- `enemy tank left` / `enemy swarm right` / `enemy air left` to describe a push
- `show deck` for the deck suggestion

## Match flow: home → battle → report

- **Home screen:** say `battle` (or press **B**, or click **Battle**) and CRVC taps the game's Battle button. Run `python -m crvc set-battle` once and click the button so the tap lands in the right place.
- **Battle:** detected from the screen when your hand cards are visible. Say `match over` (or press **E**) to end it by hand.
- **Match over:** detected when the hand stays off screen for 5 s. Then:
  - The microphone stream is **closed**, so nothing is heard or recorded.
  - Queued plays are cancelled.
  - **Next battle** (or **N**, or Enter in the terminal) turns the mic back on.
- **Battle report:** everything is measured from the match itself.
  - Stats: length, cards and elixir spent, time at full elixir, callouts understood, reaction time.
  - **Timeline:** k-means groups each 10 s of the match into pushing, defending or sitting on elixir.
  - **Win model:** a logistic regression trains on your own labelled matches (`matches.json`) and starts predicting after 6 labelled matches. Label them with **I won** / **I lost**, or the result is fetched from the Clash Royale API when a token is set.

## Accessibility

CRVC exists so you can play without touching the screen. The overlay follows the same idea.

- **Screen readers** (NVDA, Narrator, VoiceOver):
  - Heard text, each play (and why it failed), phase changes, pause/resume and microphone errors are announced through `aria-live` regions.
  - The hand is a labelled list and elixir is a `meter` ("7 of 10 elixir").
  - The match report is a proper modal dialog.
- **Keyboard only:**

  | Key | Does |
  |---|---|
  | `B` | Battle |
  | `E` | End match |
  | `N` | Next battle |
  | `/` | command box |
  | `Esc` | close the report |
  | `Tab` | moves through every control, with a visible focus ring; a skip link jumps to the command box |

- **Typing instead of speaking:** everything you can say, you can type, in the overlay or in the terminal.
- **Vision:**
  - Text is 14 px or larger, with high contrast.
  - Status is shown in words, not only colour.
  - Windows high-contrast mode (`forced-colors`) and `prefers-reduced-motion` are supported.
- **Slower or impaired speech:**
  - `python -m crvc run --slow-speech` waits 0.8 s for the next word before acting on a pause.
  - `--pause 1.2` sets any value from 0.05 to 3 s.
- **Single-word commands:** turn any phrase into a one-word combo with `macros` in `config.json`, e.g. `"push": "hog rider left bridge then ice spirit left bridge"`.
- **Streaming:** the OBS Browser Source `http://127.0.0.1:8765/?transparent` shows captions of every callout.

## Playing a real match

### 1. Connect the game

- **Android phone:** enable *Developer options → USB debugging*, plug in and check `adb devices`. Use `--backend adb`. On Windows, install adb with `winget install Google.PlatformTools`.
- **Phone mirrored on Windows** (Phone Link, or [scrcpy](https://github.com/Genymobile/scrcpy) for the lowest latency): use `--backend window`. Screen capture runs at desktop speed, and clicks go to the phone.
- **PC emulator** (BlueStacks, LDPlayer, MuMu): use `--backend window`, or turn on ADB in the emulator and `adb connect 127.0.0.1:5555`.

Copy `config.example.json` to `config.json` and set `backend` and your 8-card `deck`. Setting the deck makes recognition much more accurate. It also enables short names: with Royal Giant as your only giant, "giant" means Royal Giant.

### 2. Calibrate once (about 30 seconds)

```powershell
python -m crvc calibrate
python -m crvc set-battle
```

Open any match (Training Camp is ideal), then click 7 points:
1. the enemy left tower
2. your right tower
3. the corners of hand card 1
4. the centre of card 4
5. both ends of the elixir bar

`calibration_preview.png` shows the resulting tile grid so you can check it.

### 3. Teach it your deck (about 1 minute)

```powershell
python -m crvc learn
```

Type the 4 card names shown in your hand. Repeat after a couple of plays until all 8 are known. You can also do this by voice mid-match: *"slot three is hog rider"*.

### 4. Play

```powershell
python -m crvc run
```

## What you can say

| Say | Does |
|---|---|
| `valkyrie middle` / `hog left` / `log right bridge` | card → location |
| `drop valkyrie in the middle, then fireball the right bridge` | chained plays (`then`, `and`, or just keep talking) |
| `lightning their king`, `rocket their left tower` | spells default to **enemy** towers |
| `zap my right tower`, `valkyrie front left tower` | your own side |
| `golem behind the king`, `pekka back left` | back placements |
| `valkyrie left attack`, `fireball right attack` | **lane zone, attack**: troops go just behind the bridge; spells and Miner hit the enemy princess tower |
| `musketeer right defence`, `arrows defend left` | **lane zone, defence**: troops go in front of your princess tower; spells land over your half of that lane |
| `attack left`, `left offence`, `left push`, `left defense`, `defend right` | same zones, other wordings (`left back` keeps its old meaning: behind the left tower) |
| `musketeer tile 9 12` | exact tile: column 1–18 from the left, row 1–32 from your side |
| `slot two at the back` | by hand position |
| `spell their king`, `cheapest card left`, `tank back`, `building middle` | **role**: picks the right card from your current hand |
| `pig push` (your macro) | voice combo from `config.json` → `macros` |
| `again` | repeat the last command |
| `cancel` / `stop` | drop queued plays |
| `pause` / `resume` | stop listening (stream chat, teammates) |
| `slot three is hog rider` | teach a card template |
| `battle` / `match over` | start a match from the home screen / end one |

Safety rules:
- Troops are never sent onto the enemy side; a placement there is clamped to the bridge row.
- Spells and Miner, Goblin Barrel or Graveyard may target anywhere.
- If you don't have the elixir, it waits (up to `elixir_wait_s`) and then plays.
- If the card isn't in hand yet, it waits for it to cycle in.

## Limitations

- **Very loud halls:** accuracy drops sharply when the crowd is as loud as you (0 dB in the table). A close headset mic and `mic-setup` are essential.
- **English only:** the speech model is the small English Vosk model. Other languages need another model and vocabulary.
- **Cards must be learned:** card images are learned from your own screen (`learn`, or "slot N is …"), because no game art ships with the project.
- **Calibration per device:** the default layout is a 9:16 guess, and the Battle-button position is a guess until you run `set-battle`.
- **Synthetic accuracy figures:** the accuracy numbers come from synthetic voices. Real voices with strong accents may score lower; deck-locking and `mic-setup` help most.

## Troubleshooting

| Problem | Fix |
|---|---|
| `Voice disabled: Vosk model not found` | `python -m crvc download-model` |
| Overlay shows **mic error** | Check that the mic is plugged in and not used by another app, then press Enter or **Next battle**. `python -m crvc doctor` lists the input device. |
| Other people's voices play cards | `python -m crvc mic-setup` with a headset mic |
| Taps land in the wrong place | `python -m crvc calibrate` and check `calibration_preview.png` |
| `battle` taps the wrong spot | `python -m crvc set-battle` |
| Card shows `?` in the hand | `python -m crvc learn`, or say "slot N is <card>" |
| `config problem: …` on start | The message names the bad setting in `config.json` and its allowed range |
| Mouse in a screen corner stops clicking | That's the safety stop (`window` backend). Move the mouse away. |

## Architecture

| File | Role |
|---|---|
| `crvc/speech.py` | Vosk streaming decoder, grammar build, noise gate, microphone with error reporting, WAV streaming |
| `crvc/parser.py` | callouts → commands: slang, fuzzy typing, roles, macros, tiles, lane zones, partial-commit rules |
| `crvc/cards.py` | 119 cards: cost, type, deploy rules, spoken aliases |
| `crvc/roles.py` | card roles (tank, spell, building…) for role commands and advice |
| `crvc/arena.py` | 18×32 tile model, named locations and lane zones, troop/spell side rules |
| `crvc/vision.py` | hand reader (normalised cross-correlation, robust to greyed-out cards) and elixir bar reader |
| `crvc/controller.py` | vision loop, executor, elixir waiting, tap confirmation, early and stable-partial firing |
| `crvc/match.py` | home / battle / over detection, k-means phases, logistic-regression win model, `matches.json` |
| `crvc/advisor.py` | enemy detection on screen and the suggested counter-move |
| `crvc/coach.py` | Clash Royale API: current deck, battle history, cheaper-deck suggestion |
| `crvc/devices.py` | ADB (raw screencap and a persistent shell that reconnects), window (mss + pyautogui), simulator |
| `crvc/sim.py` | simulated match with real elixir regen and card cycling, for demos and tests |
| `crvc/overlay.py` | stdlib web overlay (SSE): accessible UI, locked-down local server, shared frame cache |
| `crvc/tts.py` | offline speech synthesis (macOS `say` / Windows speech) for benchmarks and tests |
| `crvc/benchmark.py` | reproducible accuracy-in-noise benchmark (`bench --noise`) |
| `crvc/config.py` | settings, validation with clear errors, calibration layout |

**Development:**

```powershell
pip install -r requirements-dev.txt
python -m pytest          # 176 tests
python -m ruff check crvc tests
```

GitHub Actions runs lint and tests on Windows and Ubuntu (`.github/workflows/ci.yml`).

## Pitch / demo script (3 minutes)

1. **Problem (20 s):** Clash needs split-second taps. Cloud assistants are too slow and can't see your hand.
2. **Live (60 s):** run `python -m crvc demo`, or play a real match. Say *"Drop Valkyrie in the middle, then Fireball the right bridge."* Point at the **early** badge: Valkyrie landed while you were still talking.
3. **Under the hood (40 s):** offline speech recognition with a grammar locked to your deck, a noise gate tuned to your voice, the always-on vision loop, and early execution on partial transcripts with on-screen confirmation of every play.
4. **Numbers (30 s):** `python -m crvc bench --noise`: 100% of card commands at 10 dB SNR. `python -m crvc bench`: 8/8 correct, median reaction −110 ms, so cards land before you finish talking.
5. **Impact (30 s):**
   - accessibility: screen-reader and keyboard friendly, `--slow-speech`
   - streamer challenge runs
   - privacy: no audio leaves the device, and the mic closes after every match
   - no game assets shipped

## Notes

- Everything runs locally; see [SECURITY.md](SECURITY.md).
- Supercell's terms restrict third-party automation tools. Use this in Training Camp, friendly battles or as an accessibility aid, and at your own risk on ranked ladders.
- This project is not affiliated with or endorsed by Supercell.
