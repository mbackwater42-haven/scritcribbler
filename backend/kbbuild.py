#!/usr/bin/env python3
"""Build a campaign knowledge base for "Ask the campaign KB" from your own notes.

    python kbbuild.py <campaign> [--dry-run]

Put .md, .txt or .docx files in

    CAMPAIGNKB_DIR/<campaign>/notes/gm/        only the GM view may use these
    CAMPAIGNKB_DIR/<campaign>/notes/players/   the Players view may also use these

and, optionally, CAMPAIGNKB_DIR/<campaign>/glossary.tsv (tab-separated, header line
"canonical<TAB>aliases", aliases separated by |). The result is
CAMPAIGNKB_DIR/<campaign>/index/<campaign>.json, which kbclient.py reads; the backend picks up a
new index without a restart.

- A file whose name starts with "facts" is treated as authoritative: it wins over other notes.
- Scrit Cribbler recap files (RECAPS_DIR/*.md) can be copied in. Only the published recap is
  indexed; transcript, notes, unverified text and the processing report are left out.
- Anything outside notes/players/ is GM-only.

Settings come from the environment or the .env file next to this script: CAMPAIGNKB_DIR,
KB_EMBED_MODEL (default nomic-embed-text), OLLAMA_API_URL. Standard library only.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from kbclient import CAMPAIGN_RE

MAX_CHARS = 1000
EXTENSIONS = {".md", ".txt", ".docx"}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def load_env(path):
    """KEY=VALUE lines into os.environ; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = re.match(r"^\s*([A-Z0-9_]+)\s*=(.*)$", line)
        if not m:
            continue
        value = re.split(r"\s+#", m.group(2))[0].strip().strip("\"'")
        if value:
            os.environ.setdefault(m.group(1), value)


# ---------------------------------------------------------------- reading
def docx_text(path):
    """Paragraphs of a Word file; Word heading styles become markdown headings."""
    root = ElementTree.fromstring(zipfile.ZipFile(path).read("word/document.xml"))
    out = []
    for p in root.iter(f"{W}p"):
        text = "".join((el.text or "") if el.tag == f"{W}t" else "\t" if el.tag == f"{W}tab" else ""
                       for el in p.iter()).strip()
        if not text:
            continue
        style = p.find(f"{W}pPr/{W}pStyle")
        heading = style is not None and style.get(f"{W}val", "").lower().startswith(("heading", "title"))
        out.append(f"## {text}" if heading else text)
    return "\n\n".join(out)


def read_text(path):
    if path.suffix.lower() == ".docx":
        return docx_text(path)
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:  # older Windows editors
        text = raw.decode("cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def front_matter(text):
    m = re.match(r"^---\n(.*?)\n---\n+", text, re.S)
    if not m:
        return {}, text
    fields = dict((k.strip(), v.strip()) for k, v in (l.split(":", 1) for l in m.group(1).splitlines() if ":" in l))
    return fields, text[m.end():]


def is_recap_file(text):
    # Header bullet plus either later section: older recap files have no processing report.
    return bool(re.search(r"^- \*\*(?:Recap status|Recording):\*\*", text, re.M)
                and re.search(r"^## (?:Transcript|Processing report)", text, re.M))


def published_recap(text):
    """The player-visible part of a Scrit Cribbler recap file, or None if nothing was published."""
    status = re.search(r"^- \*\*Recap status:\*\*\s*(\S+)", text, re.M)
    if not status or status.group(1) != "ok":
        return None
    head = re.split(r"^## (?:Unverified AI recap|Chunk notes|Processing report|Transcript)", text, maxsplit=1, flags=re.M)[0]
    title = re.search(r"^# (.+)$", head, re.M)
    date = re.search(r"^- \*\*Date:\*\*\s*(.+)$", head, re.M)
    # Drop the header bullets (they include a server folder path).
    body = re.sub(r"^- \*\*(?:World|Date|Duration|Speakers|Recap status|Recording):\*\*.*$", "", head, flags=re.M)
    body = re.sub(r"^# .+$", "", body, count=1, flags=re.M).strip()
    played = f"Played on {date.group(1)}.\n\n" if date else ""
    return f"# {title.group(1) if title else 'Session recap'}\n\n{played}{body}"


# ---------------------------------------------------------------- chunking
def split_sections(body, title):
    heading, blocks = title, []
    for block in re.split(r"\n\s*\n", body.strip()):
        lines = block.strip().splitlines()
        # a heading may sit anywhere in a block when the file has no blank lines around it
        pending = []
        for line in lines:
            m = re.match(r"^#{1,6}\s+(.*)$", line)
            if not m:
                pending.append(line)
                continue
            if pending:
                blocks.append("\n".join(pending))
                pending = []
            if blocks:
                yield heading, blocks
            heading, blocks = m.group(1).strip(), []
        if pending:
            blocks.append("\n".join(pending))
    if blocks:
        yield heading, blocks


def pack(blocks):
    """Join paragraphs into pieces of at most about MAX_CHARS."""
    units = []
    for b in blocks:
        if len(b) <= MAX_CHARS:
            units.append(b)
            continue
        for line in b.splitlines():
            for u in ([line] if len(line) <= MAX_CHARS else re.split(r"(?<=[.!?])\s+", line)):
                units.extend(u[i:i + MAX_CHARS] for i in range(0, len(u), MAX_CHARS))
    out, buf = [], ""
    for u in units:
        if buf and len(buf) + len(u) + 1 > MAX_CHARS:
            out.append(buf)
            buf = ""
        buf = f"{buf}\n{u}".strip()
    if buf:
        out.append(buf)
    if len(out) > 1 and len(out[-1]) < 200 and len(out[-2]) + len(out[-1]) < 1250:
        last = out.pop()
        out[-1] += "\n" + last
    return out


def chunk_source(path, rel, folder):
    """Chunks for one source file, or None when it has nothing to index."""
    text = read_text(path)
    fields, body = front_matter(text)
    # Players only if the file is in notes/players/ and does not say otherwise.
    audience = "players" if folder == "players" and fields.get("audience", "players") == "players" else "gm"
    slug = re.sub(r"[^a-z0-9]+", "", path.stem.lower())[:40] or hashlib.sha1(rel.encode()).hexdigest()[:8]
    # The file name prefix is what kbclient.reliability() labels excerpts by.
    if is_recap_file(body):
        body = published_recap(body)
        if body is None:
            return None
        prefix, provenance = "scrit", "scrit-recap (machine-written from session audio)"
    elif path.stem.lower().startswith("facts"):
        prefix, provenance = "gm_told", "gm-told (authoritative)"
    elif audience == "gm":
        prefix, provenance = "gm", "gm-notes"
    else:
        prefix, provenance = "notes", "notes"
    first = re.search(r"^# (.+)$", body, re.M)
    title = fields.get("title") or (first.group(1).strip() if first else path.stem)
    name = f"{prefix}_{slug}.md"
    return [{"file": name, "title": title, "heading": heading, "text": piece,
             "provenance": provenance, "audience": audience}
            for heading, blocks in split_sections(body, title) for piece in pack(blocks)] or None


def collect(notes_dir, log=print):
    chunks, counts = [], {"gm": 0, "players": 0}
    for path in sorted(p for p in notes_dir.rglob("*") if p.is_file()):
        rel = path.relative_to(notes_dir).as_posix()
        if path.name.startswith((".", "~$")):
            continue
        if path.suffix.lower() not in EXTENSIONS:
            log(f"skipped {rel}: only .md, .txt and .docx are read")
            continue
        folder = path.relative_to(notes_dir).parts[0].lower()
        if folder not in ("gm", "players"):
            log(f"note: {rel} is not in gm/ or players/, so it is GM-only")
        found = chunk_source(path, rel, folder)
        if not found:
            log(f"skipped {rel}: nothing to index (empty, or a session with no published recap)")
            continue
        audience = found[0]["audience"]
        counts[audience] += 1
        log(f"{rel}: {len(found)} chunks [{audience}]")
        chunks += found
    log(f"{counts['gm']} GM-only file(s), {counts['players']} player-visible file(s), {len(chunks)} chunks")
    return chunks


# ---------------------------------------------------------------- embedding
def ollama_embed(base, model):
    def embed(text):
        body = {"model": model, "prompt": f"search_document: {text}", "keep_alive": "30m", "options": {"num_gpu": 0}}
        req = urllib.request.Request(f"{base}/api/embeddings", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.load(r)["embedding"]
    return embed


def build(kb_dir, campaign, model, embed, log=print):
    """Write <kb_dir>/<campaign>/index/<campaign>.json. Unchanged chunks keep their vectors."""
    base = Path(kb_dir) / campaign
    chunks = collect(base / "notes", log)
    if not chunks:
        raise SystemExit(f"Nothing to index in {base / 'notes'}; the existing index was left alone.")
    out = base / "index" / f"{campaign}.json"
    cache = {}
    if out.exists():
        old = json.loads(out.read_text(encoding="utf-8"))
        if old.get("model") == model:
            cache = {c["key"]: c["vec"] for c in old["chunks"] if "key" in c}
    started, reused = time.time(), 0
    for i, c in enumerate(chunks, 1):
        doc = f"{c['title']} | {c['heading']}\n{c['text']}"
        c["key"] = hashlib.sha1(f"{model}\n{doc}".encode("utf-8")).hexdigest()
        if c["key"] in cache:
            c["vec"] = cache[c["key"]]
            reused += 1
        else:
            c["vec"] = [round(x, 5) for x in embed(doc)]
        if i == 1 or i % 10 == 0 or i == len(chunks):
            log(f"  {i}/{len(chunks)} embedded or reused ({time.time() - started:.0f}s)")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps({"campaign": campaign, "model": model, "built": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "chunks": chunks}), encoding="utf-8")
    os.replace(tmp, out)
    log(f"wrote {out} ({len(chunks)} chunks, {reused} reused)")
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    ap = argparse.ArgumentParser(description="Build a campaign knowledge base from your notes.")
    ap.add_argument("campaign", help="lower-case letters and digits, e.g. mycampaign")
    ap.add_argument("--dry-run", action="store_true", help="list what would be indexed and who can see it")
    args = ap.parse_args()
    load_env(Path(__file__).resolve().parent / ".env")
    kb_dir = os.environ.get("CAMPAIGNKB_DIR")
    if not kb_dir:
        raise SystemExit("Set CAMPAIGNKB_DIR in .env (a private folder for the knowledge base).")
    if not CAMPAIGN_RE.match(args.campaign):
        raise SystemExit("Campaign name: 1-32 lower-case letters or digits, no spaces.")
    notes = Path(kb_dir) / args.campaign / "notes"
    if not notes.is_dir():
        raise SystemExit(f"No notes folder: create {notes / 'gm'} and {notes / 'players'}")
    if args.dry_run:
        collect(notes)
        return
    model = os.environ.get("KB_EMBED_MODEL", "nomic-embed-text")
    base = re.sub(r"/api/[a-z]+/?$", "", os.environ.get("OLLAMA_API_URL", "http://localhost:11434").rstrip("/"))
    try:
        build(kb_dir, args.campaign, model, ollama_embed(base, model))
    except OSError as e:
        raise SystemExit(f"Could not reach Ollama at {base} ({e}). Is it running, and did you 'ollama pull {model}'?")


if __name__ == "__main__":
    main()
