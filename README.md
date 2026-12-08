# Scrit Cribbler

Record Foundry VTT game sessions and get AI-written recaps, self-hosted, with no cloud AI and no subscription.

The Foundry **server** records every voice in the LiveKit A/V room (GM and players, one track per person). Each 10-minute chunk is transcribed by Whisper while the session is still running. After you press Stop, a local LLM (Ollama + Mistral) writes the recap. The recap is posted to a journal, and a Markdown copy is saved on the server.

## How it fits together

| Piece | Where | What it does |
|-------|-------|--------------|
| This module | Foundry (GM browser) | Start/Stop panel, progress, posts finished recaps to the journal |
| `scrit-recorder` | Foundry server (Node, PM2) | Joins the LiveKit room as a hidden listener, writes per-speaker audio in 10-min chunks, runs the processing queue, writes the `.md` recap |
| Backend | LAN workstation (Python, Whisper + Ollama) | `/transcribe-chunk`, `/chunk-notes`, `/summarize` over HTTPS with a bearer token |
| `avautojoin` (optional) | Foundry (players' browsers) + `scrit-recorder` | Players join A/V in a separate tab with the mic on and the camera off, using LiveKit tokens issued by the recorder so the API secret never reaches browsers. See [`avautojoin/`](avautojoin/README.md) |

## Requirements

- Foundry VTT V13+ (verified on V14)
- [LiveKit AVClient](https://github.com/bekriebel/fvtt-module-avclient-livekit) for A/V; the recorder joins the same LiveKit room
- `scrit-recorder` service on the Foundry server, reachable at `/scrit` through the reverse proxy
- The backend running on a machine the server can reach

## Setup

**Installing from scratch? Follow [INSTALL.md](INSTALL.md)** (recorder, backend, certificates, reverse proxy, and the optional campaign knowledge base). The steps below are the settings inside Foundry.

1. Enable the module in your world.
2. As GM: **Configure Settings → Scrit Cribbler → Recorder token**, and paste `SCRIT_API_TOKEN` from the recorder's `.env`. The token is stored only in that browser.
3. Optional: change **Recap journal** (default `Session Recaps`).
4. Recommended: keep a GM-only journal entry named **Story So Far** or **The Story So Far** (name set in settings). Write who the characters are, what they already carry, and the open threads. The summarizer reads it as background, so the recap does not report as new something a character already had. Names from it are accepted in the recap. Without it, the previous recap from this world is used instead.

## Optional: A/V Auto-Join and player tokens

[`avautojoin/`](avautojoin/README.md) is a small second Foundry module for non-technical players. It opens A/V in a separate tab with the mic on and the camera off, with no dialog. It also adds a LiveKit server type, **Foundry server (secure)**, whose tokens come from the recorder's `POST /livekit/token` (public at `/scrit/livekit/token`). The recorder checks the caller's Foundry session cookie with Foundry itself, so the LiveKit API secret stays in the recorder's `.env` and is not in world settings. The route is rate-limited and checks `Origin`.

## Usage

1. Everyone joins A/V as usual.
2. GM: microphone icon in the Token controls → name the session → **Start recording**. You can close the panel or reload the page; the recording keeps running on the server.
3. **Stop recording** at the end of the session.
4. When processing finishes, the active GM's client posts two pages to the recap journal:
   - **Session name — date**: the recap (Summary, Key Events, People & Places, Loot & Rewards, Open Threads). Players can read it.
   - **Session name — date (Transcript)**: the full transcript, labeled "Character (Player)". GM only.

   If no GM is online when processing finishes, the recap is posted the next time a GM logs in.
5. **Reprocess** re-runs transcription and summary for a saved session, for example after a backend fix.
6. Starting and stopping a recording posts a public chat line, so players always know when they are recorded.

## Recordings and retention

- Audio is deleted **60 days after the recap is posted** (`AUDIO_RETENTION_DAYS` in the recorder's `.env`; `0` keeps it forever). Transcripts, notes and recaps are kept. Until then any session can be reprocessed; after that, Reprocess is disabled.
- The recorder looks for expired audio once a day (`AUDIO_SWEEP=daily`) or on the first day of each quarter (`AUDIO_SWEEP=quarterly`). Either way, only audio older than the retention age is deleted.
- **Keep audio** on a session exempts it from automatic deletion.
- **Delete…** on a session removes the whole session, the audio only, or one person. Removing one person deletes their audio and their lines, rebuilds the mixed track without them, and rewrites the recap. Journal pages that were already posted are not changed; delete or edit those yourself.
- Recording will not start with less than 2 GB free on the server (`MIN_FREE_GB`).
- Typical size: about 150 MB for a 4-hour session with 6 people (Opus, silence compresses to almost nothing).

## Files on the server

- `Data/scrit-cribbler/recordings/<world>/<date_time>-<session>/chunk-NNN/`: per-speaker `.ogg`, `mixed.ogg`, `transcript.json`, `transcript.raw.json` (before crosstalk removal), `notes.md`
- `Data/scrit-cribbler/recaps/<world>-<date>-<session>.md`: recap plus transcript

Foundry serves the whole `Data/` folder publicly, so the reverse proxy must block `/scrit-cribbler/`.

## Known limitations

- Whisper still mis-hears some words, mostly when a mic is quiet ("room pinned" for "rune painted"). The transcript keeps them, and the recap may repeat them.
- The local 7B summary model sometimes gets an event backwards in the recap even when its notes are right. Reprocess gives a new wording; bigger local models need a stronger GPU.
- Speech recognition is given at most 40 campaign names: player characters, the tokens on the scene in view, and rare or unusually named items. A longer list made Whisper output the list instead of speech.
- Speakers are labeled from their Foundry user and assigned character. Two people on one microphone share a label.
- When one voice reaches two microphones (a player on speakers, or two mics in one room), the extra copy is removed. A copy that Whisper heard differently on each mic can survive.

## License

[MIT](LICENSE). `avautojoin/vendor/` contains livekit-client, under its own license in that folder.
