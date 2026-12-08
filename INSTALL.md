# Installing Scrit Cribbler

Read the [README](README.md) first for what the app does. This guide covers installing it on **Linux or Windows**.

> Status: the Linux recorder + Windows backend combination is what the author runs and has tested. The other combinations (Windows recorder, Linux backend, everything on one machine) use the same code and should work, but are not tested. Where a step is untested it says so.

## 1. What you need

| Piece | Runs on | Needs |
|-------|---------|-------|
| Foundry VTT | Your Foundry host | V13+ (verified on V14), **a host you control** (home server, VPS, always-on PC). Hosted services such as The Forge do not work: you cannot run the recorder there. |
| `scrit-recorder` | **Same machine as Foundry** (or one that can reach Foundry on port 30000 and write to its Data folder) | Node.js 20+, ffmpeg, PM2 (or any process manager) |
| Reverse proxy | Foundry host | Must forward `/scrit/` to the recorder and **block `/scrit-cribbler/`** (see 4) |
| Backend (Whisper + Ollama) | Any PC the Foundry host can reach over the network. The Foundry host itself works if it is strong enough. | Python 3.10+, [Ollama](https://ollama.com), 16 GB+ RAM (see 2), ~10 GB disk |
| LiveKit Cloud | Internet | Free project at livekit.io. The community module **LiveKit AVClient** (`avclient-livekit`) provides A/V; the recorder joins the same LiveKit room |

Everyone in the game must already be able to use voice chat through LiveKit AVClient. The recorder only listens to that room.

## 2. Hardware and model choices

Transcription and summarizing run locally. There is no cloud AI.

| Setting (`backend/.env`) | Author's setup | Lighter alternative |
|--------------------------|----------------|---------------------|
| `WHISPER_MODEL` | `large-v3-turbo` | `small` (fast, less accurate; the backend default) or `medium` |
| `OLLAMA_MODEL` | `mistral-small3.2` (24B, ~15 GB RAM, uses all CPU cores) | `mistral` (7B, ~5 GB RAM, more mistakes in recaps) |
| `NOTES_DURING_SESSION` | `0` | keep `0` |

Rough timing on the author's CPU-only workstation: `mistral-small3.2` takes about as long to write the recap as the session lasted (a 2 h session took ~2 h). A GPU makes this much faster. `mistral` 7B takes roughly 4 minutes for the final recap. Pick the model your hardware can run while you are not also gaming on it.

**Set `NOTES_DURING_SESSION=0`** (the value in `.env.example`). Transcription still runs during play, but the language model waits until you press Stop, so it does not compete with the game, and each part of the session is noted with the previous part as context. The trade-offs: the recap takes longer to appear, and the GM transcript page shows no per-chunk notes.

## 3. Create the LiveKit project

1. Create a free project at <https://cloud.livekit.io>. Note the **WebSocket URL** (`wss://<project>.livekit.cloud`), an **API key** and the **API secret**.
2. Install `avclient-livekit` in Foundry and enable it in your world.
3. Keep the key and secret **only** in the recorder's `.env` (step 5). Do not use *Custom* server type in AVClient: it stores the secret in world settings, where players can read it. See [`avautojoin/`](avautojoin/README.md) for the safe server type.

## 4. Private certificate authority (recorder ↔ backend)

The recorder talks to the backend over HTTPS with a bearer token. Because that is usually a private IP, you make a small private CA and a server certificate once. Run this on any machine with OpenSSL (Linux, macOS, Git Bash on Windows) in a **private folder** (not under Foundry's `Data/`). Replace the `subjectAltName` with the name or IP the recorder will use to reach the backend (the same host as `BACKEND_URL`).

```bash
mkdir scrit-pki && cd scrit-pki

# CA (keep ca.key private; it never leaves this folder)
openssl genrsa -out ca.key 4096
openssl req -x509 -new -key ca.key -sha256 -days 3650 -subj "/CN=Scrit Cribbler CA" \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -out ca.crt

# Backend server certificate
openssl genrsa -out backend.key 2048
openssl req -new -key backend.key -subj "/CN=scrit-backend" -out backend.csr
cat > ext.cnf <<'EOF'
subjectAltName=IP:192.168.0.50,DNS:my-backend-host
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
EOF
openssl x509 -req -in backend.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
  -days 825 -sha256 -extfile ext.cnf -out backend.crt
```

Edit the `IP:` / `DNS:` line first. If the backend and recorder run on the same machine, use `IP:127.0.0.1,DNS:localhost` and `BACKEND_URL=https://localhost:5443`.

Where the files go:

| File | Goes to |
|------|---------|
| `backend.crt`, `backend.key` | the **backend** machine, `backend/certs/` (the keys are secret) |
| `ca.crt` | the **recorder** machine; set `BACKEND_CA` to its path |

Do not copy `ca.key` anywhere. The certificate must include the `keyUsage` extension shown above, or Python 3.13+ rejects it. When the certificate expires (825 days), reissue it with the last `openssl x509` command and replace `backend.crt` on the backend.

Tip: generate two random secrets now, one for the recorder API and one for the backend:

```bash
openssl rand -hex 32     # run twice: SCRIT_API_TOKEN and BACKEND_TOKEN
```

## 5. Install the backend (Whisper + Ollama)

Windows commands are in PowerShell; Linux/macOS in the second block.

**Windows**

```powershell
# 1. Install Python 3.10+ and Ollama from their websites, then:
mkdir C:\scrit-backend
# copy the repo's backend\ folder contents into C:\scrit-backend  (app.py, kbclient.py, kbbuild.py, requirements.txt, .env.example, start-services.ps1)
cd C:\scrit-backend
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
mkdir certs        # put backend.crt and backend.key here, then:
Rename-Item certs\backend.crt desktop.crt; Rename-Item certs\backend.key desktop.key   # or set TLS_CERT / TLS_KEY in .env
Copy-Item .env.example .env
ollama pull mistral-small3.2     # or: ollama pull mistral
```

**Linux / macOS**

```bash
# Install Python 3.10+ and Ollama (https://ollama.com/download)
mkdir -p ~/scrit-backend && cp -r backend/* backend/.env.example ~/scrit-backend/ && cd ~/scrit-backend
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
mkdir certs && cp /path/to/backend.crt certs/desktop.crt && cp /path/to/backend.key certs/desktop.key
cp .env.example .env
ollama pull mistral-small3.2     # or: ollama pull mistral
```

Edit `.env`:

```ini
BACKEND_TOKEN=<one of the random secrets from step 4>
WHISPER_MODEL=large-v3-turbo      # or small / medium
OLLAMA_MODEL=mistral-small3.2     # must match what you pulled
NOTES_DURING_SESSION=0            # no language model during play (see step 2)
# TLS_CERT / TLS_KEY default to certs/desktop.crt and certs/desktop.key
```

Allow TCP **5443** inbound from the Foundry host only (Windows Firewall / `ufw`), never from the internet.

Run it (from the backend folder):

```bash
./venv/bin/python app.py            # Linux/macOS
.\venv\Scripts\python.exe app.py    # Windows
```

The first start downloads the Whisper model (a few hundred MB to ~1.5 GB). Wait for the log line `Scrit Cribbler backend on https://...`. To start it at boot, use a systemd unit (Linux) or a Scheduled Task at logon (Windows). On Windows, `start-services.ps1` starts Ollama and the backend; keep it in the backend folder and point the Scheduled Task at it. It reads `OLLAMA_MODEL` and `PORT` from `.env`. Ollama must be running (`ollama serve`; the Ollama installer normally sets this up).

Quick check from the recorder machine, once step 6 is done (`-k` skips cert checking, for this test only):

```bash
curl -k -H "Authorization: Bearer <BACKEND_TOKEN>" https://<backend-host>:5443/models
```

A JSON reply with `"status": "success"` and the model names means the network, token and backend are working. Without the header you should get `401`. (`/health` answers without a token, so it only shows that the backend is up.)

## 6. Install the recorder (on the Foundry host)

Needs Node.js 20+ and ffmpeg on the PATH (`ffmpeg -version`). On Windows install ffmpeg from <https://ffmpeg.org> and either add it to PATH or set `FFMPEG_PATH`.

```bash
# get the repo somewhere that is NOT under Foundry's Data/ folder
git clone https://github.com/mbackwater42-haven/scritcribbler.git
cd scritcribbler/recorder
npm install
cp .env.example .env        # Windows: Copy-Item .env.example .env
chmod 600 .env              # Linux
```

Edit `recorder/.env`:

```ini
SCRIT_API_TOKEN=<random secret; you paste this into the module setting in step 8>
LIVEKIT_URL=wss://<project>.livekit.cloud
LIVEKIT_API_KEY=<from LiveKit>
LIVEKIT_API_SECRET=<from LiveKit>
BACKEND_URL=https://<backend-host>:5443
BACKEND_TOKEN=<same as backend/.env>
BACKEND_CA=/path/to/ca.crt

# Where recordings and recaps are stored. Pick a folder with space (~150 MB per 4 h session).
# Unset = recorder/data/ (private, recommended).
# RECORDINGS_DIR=/path/to/recordings
# RECAPS_DIR=/path/to/recaps

# Only if Foundry is not at http://127.0.0.1:30000, or players do not reach it at https://<their Host header>:
# FOUNDRY_URL=http://127.0.0.1:30000
# FOUNDRY_ORIGIN=https://foundry.example.com
```

By default recordings stay in `recorder/data/`, which is not web-served. You may put them under Foundry's `Data/` folder (handy if you share it over the network), but Foundry serves everything there publicly, so step 7 must then block it.

Run it with PM2:

```bash
npm install -g pm2          # or: npx pm2 ...
pm2 start ecosystem.config.cjs
pm2 save
pm2 startup                 # Linux: prints a command to run so PM2 starts at boot. Windows: see pm2-windows-startup or use Task Scheduler.
pm2 logs scrit-recorder
```

The recorder listens on `127.0.0.1:30010` only. It refuses to start if a required setting is missing and says which one.

## 7. Reverse proxy

Foundry must be served over HTTPS (microphones only work on HTTPS). If you already have a proxy, add two things to the HTTPS site:

1. `/scrit/` forwards to `http://127.0.0.1:30010/`
2. `/scrit-cribbler/` returns **404**. This path is under Foundry's `Data/` folder; if you store recordings there, anyone on the internet could download audio and transcripts without it.

**nginx** (the same snippet the author uses, inside your `server { listen 443 ssl; ... }` block):

```nginx
location /scrit/ {
    proxy_pass http://127.0.0.1:30010/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 1M;
}
location ^~ /scrit-cribbler/ {
    return 404;
}
```

Then `sudo nginx -t && sudo systemctl reload nginx`.

**Caddy** (works on Windows and Linux; untested by the author):

```caddyfile
foundry.example.com {
    handle /scrit-cribbler/* {
        respond 404
    }
    handle_path /scrit/* {
        reverse_proxy 127.0.0.1:30010
    }
    reverse_proxy 127.0.0.1:30000
}
```

In Foundry's own config (`options.json`): set `proxySSL` and `proxyPort` to match your proxy, as Foundry's reverse-proxy docs describe.

Test from outside your network: `https://<your-foundry-host>/scrit-cribbler/` must give 404, and `https://<your-foundry-host>/scrit/` must give a response from the recorder (an auth error is fine).

## 8. Install the Foundry module

Foundry: **Add-on Modules → Install Module → Manifest URL**:

```
https://raw.githubusercontent.com/mbackwater42-haven/scritcribbler/main/module.json
```

The manifest install downloads the whole repository, so `Data/modules/scrit-cribbler/` will also contain `recorder/`, `backend/` and `tests/`. That is only public source code, but Foundry serves it without a login: **never run the recorder or backend from there, and never create a `.env` or certificate there.** Use your separate copies from steps 5 and 6. You may delete those three folders (a module update brings them back).

(Or copy only the module files into `Data/modules/scrit-cribbler/` yourself: `module.json`, `scripts/`, `templates/`, `styles/`, `lang/`.)

Then in your world:

1. Enable **Scrit Cribbler** (and LiveKit AVClient).
2. **Configure Settings → Scrit Cribbler → Recorder token**: paste `SCRIT_API_TOKEN` from the recorder `.env`. It is stored only in that GM's browser.
3. Optional but recommended: create a GM-only journal named **Story So Far** (see README).

`module.json` lists `dnd5e` as a supported system. If you run another system and Foundry warns about it, the module still works; only the character-name vocabulary is tuned for dnd5e.

## 9. Optional: A/V Auto-Join

For non-technical players, see [`avautojoin/README.md`](avautojoin/README.md). It needs the recorder and proxy from steps 6–7, and you must set `LIVEKIT_HOST` in `avautojoin.js` before copying it to `Data/modules/avautojoin/`.

## 10. First test

1. Everyone joins A/V. 
2. GM: microphone icon in the Token controls → name it `test` → **Start recording**. Talk for 2–3 minutes with at least one other person, then **Stop recording**.
3. Watch `pm2 logs scrit-recorder` and the backend console. The recap appears in a **Session Recaps** journal when finished.
4. Check the session folder under `RECORDINGS_DIR` has per-person `.ogg` files.

If it does not work, see below.

## Optional: Campaign KB ("Ask the campaign KB")

The GM can ask questions about the campaign ("who did we promise a favor to?") and get an answer with numbered excerpts from your own notes. It runs on the backend PC. Skip this section if you do not want it; without it the book button in the scene controls only shows an error.

**Needs:** about 5 GB more disk, and enough RAM for the answer model (`llama3.1:8b`, about 6 GB) next to the rest. While a recap is being written, questions get a "busy" reply.

1. On the backend PC:

   ```bash
   ollama pull nomic-embed-text
   ollama pull llama3.1:8b
   ```

2. Pick a **private** folder for the knowledge base (not inside the repo, not under Foundry's `Data/`, not a public share) and a campaign name made of lower-case letters and digits, for example `mycampaign`. Create:

   ```
   <kb folder>/mycampaign/notes/gm/         GM view only
   <kb folder>/mycampaign/notes/players/    also used by the Players view
   <kb folder>/mycampaign/glossary.tsv      optional
   ```

   Put `.md`, `.txt` or `.docx` files in the two notes folders. PDFs are not read.

   - **Anything in `players/` can be shown in the Players view.** When in doubt, put it in `gm/`. Nothing checks your files for spoilers.
   - Name a file starting with `facts` (for example `facts.md`) for things you know are true; they win over other notes.
   - To add past sessions, copy recap files from the recorder's `RECAPS_DIR` into a notes folder. Only the published recap is read from them, never the transcript. Edits you made in the Foundry journal are not in these files.
   - `glossary.tsv` helps with nicknames and misspelled names. It is tab-separated, with the header `canonical<TAB>aliases`; separate several aliases with `|`.

3. Add to `backend/.env`:

   ```ini
   CAMPAIGNKB_DIR=C:\path\to\kb      # or /home/you/campaignkb
   ```

4. In the backend folder (with `kbbuild.py` copied there), check what each file's visibility will be, then build:

   ```bash
   ./venv/bin/python kbbuild.py mycampaign --dry-run     # Windows: .\venv\Scripts\python.exe
   ./venv/bin/python kbbuild.py mycampaign
   ```

   Restart the backend once so it reads `CAMPAIGNKB_DIR`. Later rebuilds need no restart.

5. Add to `recorder/.env`, then restart the recorder:

   ```ini
   KB_GM_USER_IDS=<your GM user id>
   KB_WORLDS=<world id>:mycampaign
   ```

   To find both values, open the browser console (F12) in your world as GM and enter `game.user.id` and `game.world.id`. Separate several GMs or `world:campaign` pairs with commas.

6. In Foundry, click the book button in the scene controls and ask something your notes answer. Check the excerpts, then try the Players view with a question about a secret: no GM-only text should appear.

Answers come from a small local model and can be wrong. Read the excerpts.

## Troubleshooting

| Symptom | Likely cause |
|---------|--------------|
| Recorder exits at start: `Missing required setting X` | Fill `X` in `recorder/.env` |
| `unable to verify the first certificate` / `self signed certificate` in the recorder log | `BACKEND_CA` wrong or missing; or the certificate lacks `keyUsage` |
| `Hostname/IP does not match certificate's altnames` | `BACKEND_URL` host is not in the certificate's `subjectAltName` |
| `401` from the backend | `BACKEND_TOKEN` differs between the two `.env` files |
| Module panel says unauthorized | Wrong **Recorder token** in module settings, or the recorder was not restarted after changing `.env` |
| Start does nothing / 404 on `/scrit/` | Proxy route missing; check step 7 |
| Recording works, no recap | Backend not running, firewall blocking 5443, or Ollama model not pulled. Use **Reprocess** in the panel after fixing |
| Recap takes very long | Normal on CPU with the large model; use a smaller `OLLAMA_MODEL` |

## Security checklist

- [ ] Backend port 5443 reachable only from the recorder host
- [ ] `/scrit-cribbler/` returns 404 from the internet
- [ ] `.env` files and `*.key` are not in any web-served folder and not committed
- [ ] LiveKit secret only in `recorder/.env`; AVClient server type is **not** *Custom*
- [ ] The knowledge-base folder is private (not under `Data/`, not committed)
- [ ] Players know they are recorded (the module posts a chat notice at start and stop)
