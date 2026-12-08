#!/usr/bin/env python3
"""Offline checks for backend/kbbuild.py (no Ollama, invented data only).
Run: python3 tests/test_kbbuild.py

Builds a knowledge base from made-up notes with a fake embedder served over HTTP the way Ollama
serves it, then asks it questions through the real kbclient. Covers audience separation, recap-file
stripping, .docx, vector reuse and the command line."""
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))
import kbclient  # noqa: E402

failed = []
calls = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        failed.append(name)


def fake_vec(text):
    v = [0.0] * 64
    for w in re.findall(r"[a-z0-9']+", text.lower()):
        v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class Stub(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        calls.append(body["prompt"])
        data = json.dumps({"embedding": fake_vec(body["prompt"])}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def recap(status, secret):
    return f"""# The Harbour Job

- **World:** Demo
- **Date:** 1/2/2026, 7:00:00 PM
- **Duration:** 90 min
- **Speakers:** Ada, Tobin
- **Recap status:** {status}
- **Recording:** `/srv/{secret}path`

## Recap

The party bought a clockwork owl at the harbour.

## Chunk notes

{secret}notes

## Processing report

```json
{{"x": "{secret}report"}}
```

---

## Transcript

**[0:01] Ada:** {secret}transcript
"""


def docx(path, heading, text):
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xml = (f'<w:document xmlns:w="{ns}"><w:body>'
           f'<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>{heading}</w:t></w:r></w:p>'
           f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", xml)


server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{server.server_port}"

with tempfile.TemporaryDirectory() as tmp:
    notes = Path(tmp) / "demo" / "notes"
    (notes / "gm").mkdir(parents=True)
    (notes / "players").mkdir()
    (notes / "gm" / "villain.md").write_text("# Villain\n\nBaron Quillfeather secretly rules the docks.\n", encoding="utf-8")
    (notes / "gm" / "facts.txt").write_bytes("The red stone is cursed – truly.\r\n".encode("cp1252"))
    docx(notes / "players" / "primer.docx", "The Market", "Orla the baker sells rye bread at the market.")
    (notes / "players" / "recap.md").write_text(recap("ok", "ZZ"), encoding="utf-8")
    (notes / "players" / "bad.md").write_text(recap("unverified", "QQ"), encoding="utf-8")
    old_format = re.sub(r"## Processing report.*?(?=---\n\n## Transcript)", "", recap("no-story", "VV"), flags=re.S)
    (notes / "players" / "old.md").write_text(old_format, encoding="utf-8")
    (notes / "players" / "hidden.md").write_text("---\naudience: gm\n---\n\nThe vault lies under the villa.\n", encoding="utf-8")
    (notes / "loose.md").write_text("A loose note about a lantern.\n", encoding="utf-8")
    (notes / "players" / "map.png").write_bytes(b"png")

    env = dict(os.environ, CAMPAIGNKB_DIR=tmp, OLLAMA_API_URL=f"{url}/api/generate", KB_EMBED_MODEL="stub")
    run = lambda *a: subprocess.run([sys.executable, str(BACKEND / "kbbuild.py"), *a], env=env, capture_output=True, text=True)
    index = Path(tmp) / "demo" / "index" / "demo.json"

    r = run("demo", "--dry-run")
    check("dry run lists files and writes nothing", r.returncode == 0 and "[players]" in r.stdout and not index.exists() and not calls)
    r = run("demo")
    check("build succeeds", r.returncode == 0 and index.exists())
    if r.returncode:
        print(r.stdout, r.stderr)
        sys.exit(1)
    idx = json.loads(index.read_text(encoding="utf-8"))
    by_audience = {a: " ".join(c["text"] for c in idx["chunks"] if c["audience"] == a) for a in ("gm", "players")}
    everything = json.dumps(idx)
    check("documents are embedded with the document prefix", calls and all(c.startswith("search_document: ") for c in calls))
    check("gm folder is GM-only", "Quillfeather" in by_audience["gm"] and "Quillfeather" not in by_audience["players"])
    check("front matter can restrict a player file", "vault" in by_audience["gm"] and "vault" not in by_audience["players"])
    check("loose file is GM-only", "lantern" in by_audience["gm"])
    check("docx read, heading kept", any(c["heading"] == "The Market" and "Orla" in c["text"] for c in idx["chunks"]))
    check("windows-1252 text read", "cursed – truly" in by_audience["gm"])
    check("published recap indexed", "clockwork owl" in by_audience["players"])
    check("recap transcript, notes, report and path left out", "ZZ" not in everything)
    check("unpublished recap skipped entirely", "QQ" not in everything)
    check("older recap format also recognised", "VV" not in everything)
    labels = {kbclient.reliability(c) for c in idx["chunks"]}
    check("reliability labels", {"AUTHORITATIVE (stated by the GM)", "GM notes", "notes"} <= labels and any(l.startswith("Session recap") for l in labels))

    cfg = kbclient.config_from_env(env, env["OLLAMA_API_URL"])
    cfg.generate_fn = lambda prompt: "The baron [1]."
    lock = threading.Lock()
    ask = lambda audience: kbclient.handle_ask({"campaign": "demo", "question": "Who is Baron Quillfeather?", "audience": audience}, cfg, lock)
    gm, code = ask("gm")
    check("GM question finds the secret", code == 200 and "Quillfeather" in gm["sources"][0]["text"])
    players, code = ask("players")
    check("Players question never sees it", code == 200 and players["sources"] and "Quillfeather" not in json.dumps(players["sources"]))

    before = len(calls)
    r = run("demo")
    check("rebuild reuses unchanged vectors", r.returncode == 0 and len(calls) == before)
    (notes / "gm" / "villain.md").unlink()
    run("demo")
    check("deleted notes leave the index", "Quillfeather" not in index.read_text(encoding="utf-8"))
    check("bad campaign name refused", run("../demo").returncode != 0)
    server.shutdown()
    server.server_close()
    saved = index.read_text(encoding="utf-8")
    (notes / "gm" / "new.md").write_text("Something new.\n", encoding="utf-8")
    r = run("demo")
    check("Ollama down: clear message, old index kept", r.returncode != 0 and "Could not reach Ollama" in r.stderr and index.read_text(encoding="utf-8") == saved)

print("\nALL OK" if not failed else f"\n{len(failed)} FAILED")
sys.exit(1 if failed else 0)
