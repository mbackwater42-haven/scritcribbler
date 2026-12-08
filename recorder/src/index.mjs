import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import crypto from "node:crypto";
import { config } from "./config.mjs";
import { LiveRecording, recoverChunkDir } from "./recorder.mjs";
import { Session, SessionStore, cleanVocab } from "./sessions.mjs";
import { Pipeline, processingReport } from "./pipeline.mjs";
import { deleteAudio, deleteSession, freeBytes, removeSpeaker, scheduleSweep } from "./retention.mjs";
import { foundryUserId, tokenRoute } from "./livekittoken.mjs";
import { MAX_BODY as KB_MAX_BODY, createKbRoute } from "./kbproxy.mjs";
import { Agent, fetch as undiciFetch } from "undici";

// A fresh install has no recordings folder yet; the free-space check needs it to exist.
fs.mkdirSync(config.recordingsDir, { recursive: true });
const store = new SessionStore();
const pipeline = new Pipeline({
  // The GM's story-so-far journal if they keep one, else the most recent earlier recap in
  // the same world that passed the grounding check.
  previousRecap: (session) => {
    if (session.data.storySoFar) return { from: "Story-so-far journal", text: session.data.storySoFar };
    if (session.data.usePreviousRecap === false) return null;
    const prev = store
      .list(session.data.world)
      .find((s) => s.data.startedAt < session.data.startedAt && s.data.state === "done" && s.data.recapStatus === "ok" && s.data.summary);
    return prev ? { from: `${prev.data.sessionName} (${prev.data.startedAt.slice(0, 10)})`, text: prev.data.summary.slice(0, 3000) } : null;
  }
});
let active = null; // { session, recording }

const storyText = (t) => (typeof t === "string" && t.trim() ? t.trim().slice(0, 4000) : null);

function startProcessing(session) {
  for (const c of session.data.chunks) if (c.status === "recorded") pipeline.chunk(session, c.index);
  pipeline.finish(session);
}

/** Sessions interrupted by a recorder restart: salvage raw audio and process what exists. */
async function recover() {
  store.loadAll();
  for (const s of store.list()) {
    const d = s.data;
    if (d.state === "recording") {
      // Last audio written ~= when recording died. Read before salvage writes new files.
      const audioMtimes = fs.readdirSync(s.dir, { recursive: true })
        .filter((f) => /\.(pcm|ogg)$/.test(f))
        .map((f) => fs.statSync(path.join(s.dir, f)).mtimeMs);
      d.stoppedAt = new Date(audioMtimes.length ? Math.max(...audioMtimes) : Date.now()).toISOString();
      s.addLog("recorder restarted during recording; salvaging captured audio");
      for (const c of d.chunks) {
        if (c.status !== "recording") continue;
        const dir = path.join(s.dir, `chunk-${String(c.index).padStart(3, "0")}`);
        try {
          c.speakers = fs.existsSync(dir) ? await recoverChunkDir(dir) : [];
          c.status = "recorded";
        } catch (e) {
          c.status = "error";
          c.error = e.message;
        }
      }
      d.state = "processing";
      s.save();
      startProcessing(s);
    } else if (d.state === "processing") {
      s.addLog("recorder restarted during processing; resuming");
      startProcessing(s);
    }
  }
}

// ---------------------------------------------------------------- HTTP

const tokenBuf = Buffer.from(config.apiToken);
function authorized(req) {
  const m = (req.headers.authorization || "").match(/^Bearer (.+)$/);
  if (!m) return false;
  const given = Buffer.from(m[1]);
  return given.length === tokenBuf.length && crypto.timingSafeEqual(given, tokenBuf);
}

function send(res, code, body) {
  res.writeHead(code, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  res.end(JSON.stringify(body));
}

async function readJson(req, maxBytes = 256 * 1024) {
  let raw = "";
  let bytes = 0;
  for await (const part of req) {
    bytes += part.length;
    raw += part;
    if (bytes > maxBytes) throw Object.assign(new Error("body too large"), { code: 413 });
  }
  if (!raw) return {};
  try { return JSON.parse(raw); } catch { throw Object.assign(new Error("invalid JSON"), { code: 400 }); }
}

// GM lore Q&A: the browser asks here, the workstation backend holds the knowledge base (see kbproxy.mjs).
const kbDispatcher = new Agent({
  headersTimeout: 210 * 1000, // nginx gives /scrit/kb/ask 240 s; a first answer after a model swap can take ~75 s
  bodyTimeout: 210 * 1000,
  connect: config.backendCa ? { ca: fs.readFileSync(config.backendCa) } : {}
});
const kb = createKbRoute({
  apiToken: config.apiToken,
  gmUserIds: config.kbGmUserIds,
  worlds: config.kbWorlds,
  foundryOrigin: config.foundryOrigin,
  foundryUserId,
  callBackend: async (body) => {
    const res = await undiciFetch(`${config.backendUrl}/kb/ask`, {
      method: "POST",
      dispatcher: kbDispatcher,
      headers: { Authorization: `Bearer ${config.backendToken}`, "Content-Type": "application/json" },
      body: JSON.stringify(body)
    });
    return { status: res.status, body: await res.json().catch(() => ({})) };
  }
});

const routes = [
  ["GET", /^\/health$/, false, () => [200, { ok: true, recording: active?.session.summary() ?? null }]],

  // LiveKit token for a logged-in Foundry user (auth = Foundry session cookie, not the API token).
  ["POST", /^\/livekit\/token$/, false, async (req) => tokenRoute(req, await readJson(req))],

  // GM lore Q&A. Auth is done inside (Origin, rate limit, API token, GM-only Foundry login), in that order.
  ["POST", /^\/kb\/ask$/, false, (req) => kb(req, () => readJson(req, KB_MAX_BODY))],

  // Retention policy and disk space, for the panel and the "recording started" notice.
  ["GET", /^\/storage$/, true, () => [200, {
    retentionDays: config.audioRetentionDays,
    sweep: config.audioSweep,
    freeGb: Math.round(freeBytes() / 1e8) / 10,
    minFreeGb: config.minFreeGb
  }]],

  ["GET", /^\/sessions$/, true, (_req, _m, url) =>
    [200, { active: active?.session.id ?? null, sessions: store.list(url.searchParams.get("world")).map((s) => s.summary()) }]],

  ["GET", /^\/sessions\/([\w-]+)$/, true, (_req, m) => {
    const s = store.get(m[1]);
    return s ? [200, { ...s.summary(), log: s.data.log.slice(-30) }] : [404, { error: "no such session" }];
  }],

  ["POST", /^\/sessions\/start$/, true, async (req) => {
    if (active) return [409, { error: `Already recording "${active.session.data.sessionName}"`, active: active.session.summary() }];
    const b = await readJson(req);
    if (!b.world || !b.room) return [400, { error: "world and room are required" }];
    const free = freeBytes() / 1e9;
    if (free < config.minFreeGb) return [507, { error: `Only ${free.toFixed(1)} GB free on the server (minimum ${config.minFreeGb} GB). Free up space before recording.` }];
    const session = Session.create({
      world: String(b.world),
      worldTitle: String(b.worldTitle || b.world),
      room: String(b.room),
      sessionName: String(b.sessionName || "Session").slice(0, 120),
      roster: typeof b.roster === "object" && b.roster ? b.roster : {},
      vocab: b.vocab
    });
    session.data.usePreviousRecap = b.usePreviousRecap !== false;
    session.data.storySoFar = storyText(b.storySoFar);
    store.add(session);
    const recording = new LiveRecording(session, {
      onChunkReady: (s, index) => pipeline.chunk(s, index),
      onLog: (msg) => session.addLog(msg)
    });
    try {
      await recording.start();
    } catch (e) {
      // Nothing was captured: drop the half-made session instead of queueing an empty chunk.
      recording.stopping = true;
      clearInterval(recording.rotateTimer);
      await recording.room?.disconnect().catch(() => null);
      await Promise.all([...(recording.chunk?.writers.values() ?? [])].map((w) => w.close()));
      store.sessions.delete(session.id);
      fs.rmSync(session.dir, { recursive: true, force: true });
      return [502, { error: `Could not join LiveKit room: ${e.message}` }];
    }
    active = { session, recording };
    return [200, session.summary()];
  }],

  ["POST", /^\/sessions\/([\w-]+)\/stop$/, true, async (_req, m) => {
    if (!active || active.session.id !== m[1]) return [409, { error: "that session is not recording" }];
    const { session, recording } = active;
    active = null;
    session.data.stoppedAt = new Date().toISOString();
    session.data.processingStartedAt = session.data.stoppedAt;
    session.data.state = "processing";
    session.save();
    await recording.stop();
    session.addLog("recording stopped; processing");
    pipeline.finish(session);
    return [200, session.summary()];
  }],

  ["POST", /^\/sessions\/([\w-]+)\/reprocess$/, true, async (req, m) => {
    const s = store.get(m[1]);
    const b = await readJson(req);
    if (!s) return [404, { error: "no such session" }];
    if (!["done", "error"].includes(s.data.state)) return [409, { error: `session is ${s.data.state}` }];
    if (s.data.audioDeletedAt) return [410, { error: "This session's audio was deleted, so it cannot be reprocessed. The transcript and recap are kept." }];
    for (const c of s.data.chunks) {
      if (c.speakers?.length) c.status = "recorded";
      else {
        const dir = path.join(s.dir, `chunk-${String(c.index).padStart(3, "0")}`);
        if (fs.existsSync(dir) && fs.readdirSync(dir).some((f) => f.endsWith(".pcm"))) {
          c.speakers = await recoverChunkDir(dir);
          c.status = "recorded";
        }
      }
    }
    // Fresh campaign names from the GM client replace the stored ones: sessions recorded
    // before 1.2 have none, and before 1.4 the list was long enough to make Whisper "hear" it.
    if (Array.isArray(b.vocab)) s.data.vocab = cleanVocab(b.vocab);
    if (typeof b.usePreviousRecap === "boolean") s.data.usePreviousRecap = b.usePreviousRecap;
    if ("storySoFar" in b) s.data.storySoFar = storyText(b.storySoFar);
    for (const c of s.data.chunks) delete c.report;
    Object.assign(s.data, { state: "processing", error: null, posted: false, dismissed: false, processingStartedAt: new Date().toISOString() });
    s.addLog("reprocess requested");
    startProcessing(s);
    return [200, s.summary()];
  }],

  ["GET", /^\/sessions\/([\w-]+)\/result$/, true, (_req, m) => {
    const s = store.get(m[1]);
    if (!s) return [404, { error: "no such session" }];
    if (s.data.state !== "done") return [409, { error: `session is ${s.data.state}` }];
    const d = s.data;
    return [200, {
      ...s.summary(),
      summary: d.summary,
      recapStatus: d.recapStatus ?? "ok",
      recapNote: d.recapNote ?? null,
      unverifiedTerms: d.unverifiedTerms ?? [],
      notes: d.notes ?? null,
      spokenSpeakers: d.spokenSpeakers ?? [],
      report: processingReport(s),
      model: d.model,
      transcript: pipeline.transcript(s)
    }];
  }],

  // Names from a scene the GM switched to mid-session; used for the chunks still to come.
  ["POST", /^\/sessions\/([\w-]+)\/vocab$/, true, async (req, m) => {
    const s = store.get(m[1]);
    if (!s) return [404, { error: "no such session" }];
    if (s.data.state !== "recording") return [409, { error: `session is ${s.data.state}` }];
    const before = (s.data.vocab ?? []).length;
    s.data.vocab = cleanVocab((await readJson(req)).vocab, s.data.vocab ?? []);
    s.save();
    return [200, { added: s.data.vocab.length - before, total: s.data.vocab.length }];
  }],

  // Hide finished sessions from the GM panel. Files, recaps and journal pages are untouched.
  ["POST", /^\/sessions\/([\w-]+)\/dismiss$/, true, (_req, m) => {
    const s = store.get(m[1]);
    if (!s) return [404, { error: "no such session" }];
    if (!["done", "error"].includes(s.data.state)) return [409, { error: `session is ${s.data.state}` }];
    s.data.dismissed = true;
    s.save();
    return [200, s.summary()];
  }],

  ["POST", /^\/sessions\/dismiss-all$/, true, async (req) => {
    const { world } = await readJson(req);
    if (!world) return [400, { error: "world is required" }];
    let count = 0;
    for (const s of store.list(String(world))) {
      if (!["done", "error"].includes(s.data.state) || s.data.dismissed) continue;
      s.data.dismissed = true;
      s.save();
      count++;
    }
    return [200, { dismissed: count }];
  }],

  ["POST", /^\/sessions\/([\w-]+)\/posted$/, true, (_req, m) => {
    const s = store.get(m[1]);
    if (!s) return [404, { error: "no such session" }];
    s.data.posted = true;
    s.data.postedAt ??= new Date().toISOString(); // retention counts from the first posting
    s.save();
    return [200, s.summary()];
  }],

  // Never delete this session's audio in the sweep (test cases, keepsakes).
  ["POST", /^\/sessions\/([\w-]+)\/keep$/, true, async (req, m) => {
    const s = store.get(m[1]);
    if (!s) return [404, { error: "no such session" }];
    s.data.keepAudio = (await readJson(req)).keep !== false;
    s.addLog(s.data.keepAudio ? "audio marked keep" : "audio keep removed");
    return [200, s.summary()];
  }],

  // Delete: {scope: "session"} everything; {scope: "audio"} audio only;
  // {scope: "speaker", identity} one person (then reprocess without them).
  ["POST", /^\/sessions\/([\w-]+)\/delete$/, true, async (req, m) => {
    const s = store.get(m[1]);
    if (!s) return [404, { error: "no such session" }];
    if (!["done", "error"].includes(s.data.state)) return [409, { error: `session is ${s.data.state}; wait until it finishes` }];
    const b = await readJson(req);
    if (b.scope === "session") {
      deleteSession(store, s);
      return [200, { deleted: "session" }];
    }
    if (b.scope === "audio") {
      const r = deleteAudio(s, "deleted by GM");
      return [200, { deleted: "audio", ...r, session: s.summary() }];
    }
    if (b.scope === "speaker") {
      if (!b.identity || !(b.identity in s.data.participants)) return [400, { error: "unknown speaker" }];
      const r = await removeSpeaker(s, String(b.identity));
      return [200, { deleted: "speaker", ...r, session: s.summary() }];
    }
    return [400, { error: "scope must be session, audio or speaker" }];
  }]
];

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  for (const [method, re, needsAuth, handler] of routes) {
    const m = url.pathname.match(re);
    if (!m || req.method !== method) continue;
    if (needsAuth && !authorized(req)) return send(res, 401, { error: "unauthorized" });
    try {
      const [code, body] = await handler(req, m, url);
      return send(res, code, body);
    } catch (e) {
      console.error(`${req.method} ${url.pathname}:`, e);
      return send(res, e.code >= 400 && e.code < 600 ? e.code : 500, { error: e.message });
    }
  }
  send(res, 404, { error: "not found" });
});

async function shutdown(signal) {
  console.log(`${signal}: shutting down`);
  if (active) {
    // Leave state "recording" so the next start salvages and processes it.
    const rec = active.recording;
    rec.stopping = true;
    await rec.room?.disconnect().catch(() => null);
    await Promise.all([...(rec.chunk?.writers.values() ?? [])].map((w) => w.close()));
  }
  process.exit(0);
}
process.on("SIGINT", shutdown);
process.on("SIGTERM", shutdown);

await recover();
scheduleSweep(store);
server.listen(config.port, config.host, () => console.log(`scrit-recorder listening on ${config.host}:${config.port}`));
