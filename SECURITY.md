# Security and privacy

CRVC can tap your game for you, so anything that can talk to it can also play your cards. This page covers what is protected and how.

## What stays on your machine

- **Speech recognition is offline** (Vosk). Audio is never sent anywhere and never written to disk.
- **The microphone stream is closed when a match ends.** It isn't just muted: the audio device is released, so nothing is heard or recorded until you click *Next battle* or press Enter.
- **Screenshots are kept in memory only**, for the hand/elixir reader and the overlay preview.
- **The overlay page loads nothing from the internet.** There are no web fonts, CDNs or analytics.
- **Network use is limited to three cases**, and nothing else contacts the internet:
  - `download-model` fetches the speech model once, over HTTPS.
  - The optional Clash Royale API calls (`coach`, automatic match results) go to `https://api.clashroyale.com`. They only happen if you set `player_tag` and `cr_token`.
  - `bench`/`demo` use the operating system's own offline speech synthesizer.

## The local overlay server

| Threat | Protection |
|---|---|
| Someone on your Wi-Fi opens the overlay | Binds to `127.0.0.1` only. `serve()` refuses any other address. |
| A website you visit reads your screen through the overlay (DNS rebinding) | Every request must carry a loopback `Host` header (`127.0.0.1`, `localhost`, `[::1]`). Otherwise it gets `403`. |
| A website you visit sends a hidden form or `fetch` to play cards or press Battle (CSRF) | POSTs need **all** of the following, so a cross-site form gets `415` or `403`:<br>• `Content-Type: application/json`, which forces a CORS preflight the server never approves<br>• a loopback `Origin`<br>• the random per-run token embedded in the page (`X-CRVC-Token`, checked in constant time) |
| Script injection through card names or transcripts | All dynamic text is HTML-escaped. The Content-Security-Policy allows no remote scripts, styles, fonts or frames (`default-src 'none'`, `frame-ancestors 'none'`). |
| Clickjacking / embedding | `X-Frame-Options: DENY` and `frame-ancestors 'none'` |
| Oversized or malformed requests | Body limits (10 kB for commands, 1 kB for actions; commands cut to 300 characters). A bad `Content-Length` or bad JSON gets a `400`, not a crash. |

**Response headers.** Every response also carries `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`, `Cross-Origin-Opener-Policy: same-origin` and a `Permissions-Policy` that denies the camera, microphone and location.

**OBS.** A Browser Source pointed at `http://127.0.0.1:8765/?transparent` passes all of these checks.

## Secrets

- **Where the token lives.** `cr_token` can be stored in `config.json`, but the `CR_API_TOKEN` environment variable is preferred. Never commit either.
- **`config.json` is gitignored.** It is saved with owner-only permissions where the OS supports it (POSIX `chmod 600`).
- **The token only travels over HTTPS.** `config.json` is rejected if `cr_api_base` isn't an `https://` URL.
- **Typed text never reaches a shell.** Subprocesses use argument lists, never `shell=True`.
  - ADB tap coordinates are cast to integers before they reach the device shell.
  - The Windows speech synthesizer receives its text through an environment variable, not the command line.

## Input validation

`config.json` is checked when it loads. The checks cover:
- backend and tap mode
- numeric ranges for every timing
- deck and macro types
- Battle-button fractions and the window region
- the API URL scheme

A bad value stops the program with a message that names the setting (exit code 2). It never fails halfway through a match.

## Dependencies

- `requirements.txt` sets lower and upper bounds.
- `requirements-lock.txt` pins the exact versions the test suite passed with.
- No game assets are shipped. Card images are learned from your own screen.

## Reporting a problem

Open a GitHub issue. Don't include tokens, player tags or screenshots that show personal information.
