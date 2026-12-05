# Changelog

## 1.1.0: hardening for submission

**Accessibility**
- **Screen readers:**
  - The overlay announces what was heard, every play (done, failed, with the reason), phase changes, pause/resume and microphone errors, through `aria-live` regions and a `role="alert"`.
  - The match report is a real dialog: `role="dialog"`, `aria-modal`, focus moves into it and is trapped, Esc closes it, and focus goes back where it was.
  - The elixir bar is a `meter`, hand slots are a labelled list, the command box has a label, and the timeline and win chance have text alternatives.
- **Keyboard:** shortcuts (B Battle, E End match, N Next battle, / command box, Esc close the report), a skip link, and visible `:focus-visible` outlines.
- **Visual:** no text smaller than 14 px, `prefers-reduced-motion` and Windows high-contrast (`forced-colors`) support, and status badges carry text, not colour alone.
- **Speech settings:** new `run --slow-speech` and `run --pause SECONDS` for slower or impaired speech.

**Security**
- **Overlay server:**
  - It only listens on loopback.
  - It checks the `Host` header, which blocks DNS rebinding.
  - POSTs need JSON, a loopback `Origin` and a per-run token (CSRF).
  - It sends a strict CSP and anti-framing / no-sniff / no-referrer headers.
  - Bad `Content-Length`, bad JSON and oversized bodies get clean 4xx responses.
- **Privacy:** Google Fonts removed, so the page makes no third-party requests.
- **Config:** `config.json` is validated on load with clear error messages; the API base must be HTTPS; the file is saved owner-only.
- **Dependencies:** `requirements.txt` now has upper bounds, with an exact `requirements-lock.txt`; pytest moved to `requirements-dev.txt`.
- **Policy:** new `SECURITY.md` with the threat model.

**Reliability**
- **Microphone:** a missing or busy microphone is reported in the terminal and overlay instead of silently killing the mic thread; press Enter or *Next battle* to retry. The audio queue is bounded, so a stalled decoder can't use unbounded memory.
- **ADB:** the shell reopens once by itself if the connection drops mid-match.
- **Error handling:** broad `except Exception` blocks are narrowed where the failure is known.

**Efficiency**
- **Overlay frames:** each new screenshot is JPEG-encoded once and shared by all overlay tabs (it used to be encoded once per tab every 150 ms).
- **Enemy detection:** runs every 3rd frame (about 6 per second) instead of every frame.
- **Memory:** play history is capped. The stable-pause loop sleeps on the stop event instead of `time.sleep`.

**Testing and evidence**
- **Real-audio tests on Windows:** they now run there using the built-in Windows speech synthesizer. Before, they needed macOS `say` and were skipped.
- **Benchmarks:** `python -m crvc bench` works on Windows, and the new `python -m crvc bench --noise` gives reproducible voice accuracy at 5 noise levels.
- **New tests:** overlay routes and every protection, accessibility markup, config validation, noise gate, microphone failure, TTS argument safety, benchmark scoring.
- **CI:** GitHub Actions runs ruff and the tests on Windows and Ubuntu.

**Code quality**
- **Constants:** magic numbers became named constants (slot cooldown, confirmation timeout and tolerance, threat cadence, history cap, noise-gate margin, Vosk endpointing).
- **De-duplication:** overlay startup code that was copied three times is now one helper.
- **Docs and types:** docstrings on the public classes and functions.
- **Tooling:** new `pyproject.toml` with ruff/pytest/mypy settings and a `crvc` console script.
