#!/usr/bin/env python3
"""
Checks the after-Stop notes mode and the /summarize background job with a fake LLM:
deferred /chunk-notes, previous-chunk notes passed forward, 503 then re-attach to the same
job, disk cache resume after a "restart", code fences stripped from the recap.

Run with the backend venv (needs faster-whisper/flask installed; no models are loaded):
  C:\\1\\scrit-cribbler-backend\\venv\\Scripts\\python tests/test_summarize_job.py
"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

backend = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(backend))
cache = tempfile.mkdtemp(prefix="scrit-notes-cache-")
os.environ.update({"BACKEND_TOKEN": "test-token", "NOTES_DURING_SESSION": "0", "SUMMARIZE_WAIT_S": "1",
                   "NOTES_CACHE_DIR": cache, "CAMPAIGNKB_DIR": ""})
import app  # noqa: E402

calls = []
release = threading.Event()


def fake_ollama(prompt, num_predict):
    calls.append(prompt)
    if prompt.startswith("You are taking notes"):
        release.wait(10)
        n = prompt.split("segment starting at ")[1][:8]
        return f"- notes for {n}"
    if prompt.startswith("You are writing a recap"):
        return "```markdown\n## Summary\nThey sold elven wine.\n```"
    return "- condensed"


app.ollama = fake_ollama
client = app.app.test_client()
H = {"Authorization": "Bearer test-token"}
fails = 0


def check(name, ok):
    global fails
    print(("ok   " if ok else "FAIL ") + name)
    fails += not ok


# 1. /chunk-notes is deferred
r = client.post("/chunk-notes", json={"chunk": {"index": 0, "start": "00:00:00", "transcript": "[00:00:01] GM: hi"}}, headers=H)
check("chunk-notes deferred", r.json["notes"] == "" and r.json.get("deferred") is True and not calls)

meta = {"session_name": "T", "duration_seconds": 1200, "speakers": ["GM (G)"], "chunks": [
    {"index": 0, "start": "00:00:00", "transcript": "[00:00:01] GM (G): We have elven wine to sell."},
    {"index": 1, "start": "00:10:00", "transcript": "[00:10:01] GM (G): Pass this off as rare."},
]}

# 2. First request times out with 503 while the job runs; a retry attaches to it
r = client.post("/summarize", json=meta, headers=H)
check("first request 503 while running", r.status_code == 503 and "still running" in r.json["error"])
r = client.post("/summarize", json=meta, headers=H)
check("retry attaches (still 503, one job)", r.status_code == 503 and len(app._jobs) == 1)
release.set()
time.sleep(0.5)
r = client.post("/summarize", json=meta, headers=H)
check("retry gets result", r.status_code == 200 and r.json["status"] == "success")
check("code fence stripped", "```" not in r.json["summary"] and r.json["summary"].startswith("## Summary"))
note_prompts = [p for p in calls if p.startswith("You are taking notes")]
check("one notes call per chunk", len(note_prompts) == 2)
check("chunk 1 sees chunk 0 notes", "EARLIER IN THIS SESSION" in note_prompts[1] and "- notes for 00:00:00" in note_prompts[1])
check("chunk 0 has no earlier block", "EARLIER IN THIS SESSION" not in note_prompts[0])
check("notes rules in prompt", "Never fill it in from the background" in note_prompts[0])

# 3. "Restart": jobs forgotten, cache on disk -> no new notes calls
app._jobs.clear()
before = len([p for p in calls if p.startswith("You are taking notes")])
app.SUMMARIZE_WAIT_S = 10
r = client.post("/summarize", json=meta, headers=H)
after = len([p for p in calls if p.startswith("You are taking notes")])
check("cache resume: no new notes calls", r.status_code == 200 and after == before)

# 4. Notes the recorder already has are reused, not remade
app._jobs.clear()
meta2 = dict(meta, chunks=[dict(meta["chunks"][0], notes="- given"), meta["chunks"][1]])
r = client.post("/summarize", json=meta2, headers=H)
last = [p for p in calls if p.startswith("You are taking notes")][-1]
check("given notes feed the next chunk", r.status_code == 200 and "- given" in last)

print("all ok" if not fails else f"{fails} failed")
sys.exit(1 if fails else 0)
