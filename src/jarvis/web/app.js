/* The Hive client. No framework, no build step, one long poll. */

const $ = (sel) => document.querySelector(sel);

const state = {
  sessionId: null,
  persona: "hive",
  mode: "code",
  personas: [],
  defaultPersona: "hive",
  settings: null,
  sessions: [],
  job: null,
  after: 0,
  tab: "facts",
  busy: false,
  via: "text",
  trail: [],
  trailOpen: false,
  workdir: "",
  todos: [],
  orbs: { mini: null, hero: null, presence: null },
  model: "",
  models: null,
  orbMood: "idle",
  queue: [], // messages typed while a turn runs; sent one by one after it
  escAt: 0, // first Esc of a double Esc
  stopping: false,
  idleMinutes: 5, // [ui] idle_minutes; 0 = never sleep
  lastActivity: Date.now(),
  asleep: false, // the presence screen was opened by the idle timer
};

// What a stopped turn leaves in the thread. Matches the server's marker, so a
// reloaded session shows the same line.
const STOPPED_TEXT = "(stopped by the user before answering)";
const ESC_WINDOW_MS = 1500;

const body = document.body;
const thread = $("#thread");
const statusEl = $("#status");
const input = $("#input");
const sendBtn = $("#send");

/* -- tiny DOM helpers -------------------------------------------------- */

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function toast(text) {
  let node = $(".toast");
  if (!node) {
    node = el("div", "toast");
    body.appendChild(node);
  }
  node.textContent = text;
  requestAnimationFrame(() => node.classList.add("show"));
  clearTimeout(node._timer);
  node._timer = setTimeout(() => node.classList.remove("show"), 2200);
}

function clock(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function dayLabel(iso) {
  const d = new Date(iso);
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const that = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((today - that) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return d.toLocaleDateString([], { day: "numeric", month: "short" });
}

function rel(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const mins = Math.round((Date.now() - d.getTime()) / 60000);
  if (mins < 1) return "now";
  if (mins < 60) return `${mins}m`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours}h`;
  return `${Math.round(hours / 24)}d`;
}

/* -- api --------------------------------------------------------------- */

async function api(path, options = {}) {
  const opts = { ...options };
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
  }
  opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  const res = await fetch(path, opts);
  let data = {};
  try {
    data = await res.json();
  } catch {
    /* empty body is fine on some routes */
  }
  if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
  return data;
}

/* -- render: sessions -------------------------------------------------- */

function renderSessions() {
  const list = $("#session-list");
  clear(list);
  if (!state.sessions.length) {
    list.appendChild(el("div", "rail-group", "nothing yet"));
    return;
  }
  let lastGroup = "";
  for (const s of state.sessions) {
    const group = dayLabel(s.updated_at);
    if (group !== lastGroup) {
      list.appendChild(el("div", "rail-group", group));
      lastGroup = group;
    }
    const row = el("button", "session" + (s.id === state.sessionId ? " on" : ""));
    row.dataset.id = s.id;

    const name = el("span", "name", s.title);
    if (!s.turn_count) name.style.fontStyle = "italic";
    row.appendChild(name);

    const meta = el("span", "meta");
    const dot = el("span", "dot " + (s.persona || "hive"));
    dot.style.background = accentFor(s.persona || "hive");
    meta.appendChild(dot);
    meta.appendChild(el("span", null, s.persona || "hive"));
    if (s.turn_count) meta.appendChild(el("span", null, `${s.turn_count}t`));
    meta.appendChild(el("span", null, rel(s.updated_at)));
    row.appendChild(meta);

    const kill = el("span", "kill", "\u00d7");
    kill.title = "Delete this session";
    kill.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!confirm(`Delete "${s.title}"? The messages go, the memory summary stays.`)) return;
      await api(`/api/sessions/${s.id}`, { method: "DELETE" });
      if (state.sessionId === s.id) state.sessionId = null;
      await loadSessions();
      if (!state.sessionId) await openLatest();
    });
    row.appendChild(kill);

    row.addEventListener("click", () => openSession(s.id));
    row.addEventListener("dblclick", (ev) => {
      ev.preventDefault();
      renameSession(s, row);
    });
    list.appendChild(row);
  }
}

function renameSession(session, row) {
  const inputEl = el("input", "rename");
  inputEl.value = session.title;
  const name = row.querySelector(".name");
  name.replaceWith(inputEl);
  inputEl.focus();
  inputEl.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const value = inputEl.value.trim();
    if (save && value && value !== session.title) {
      try {
        await api(`/api/sessions/${session.id}`, {
          method: "PATCH",
          body: { title: value },
        });
        session.title = value;
        if (session.id === state.sessionId) $("#session-title").textContent = value;
      } catch (err) {
        toast(err.message);
      }
    }
    await loadSessions();
  };
  inputEl.addEventListener("blur", () => finish(true));
  inputEl.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") finish(true);
    if (ev.key === "Escape") finish(false);
  });
}

/* -- persona palettes and the orb ---------------------------------------- */

const FALLBACK_PALETTE = { accent: "#f0b172", core: "#ffe2b0", ring: "#e8913f", spark: "#fff4dc" };

function paletteFor(key) {
  const found = state.personas.find((p) => p.key === key);
  return (found && found.palette) || FALLBACK_PALETTE;
}

function accentFor(key) {
  return paletteFor(key).accent;
}

function applyPalette(key) {
  const palette = paletteFor(key);
  const root = document.documentElement.style;
  // --amber is the app-wide accent; the persona repaints the whole window.
  root.setProperty("--amber", palette.accent);
  root.setProperty("--amber-soft", `color-mix(in srgb, ${palette.accent} 72%, #000)`);
  root.setProperty("--orb-core", palette.core);
  root.setProperty("--orb-ring", palette.ring);
  for (const orb of Object.values(state.orbs)) if (orb) orb.setPalette(palette);
}

function makeOrb(canvas, detail) {
  if (!canvas || !window.HiveOrb) return null;
  const orb = new window.HiveOrb(canvas, { detail, palette: paletteFor(state.persona) });
  orb.setState(state.orbMood);
  return orb;
}

function setMood(mood) {
  state.orbMood = mood;
  for (const orb of Object.values(state.orbs)) if (orb) orb.setState(mood);
  const status = $("#presence-status");
  if (status) {
    status.textContent =
      { idle: "standing by", thinking: "working", listening: "listening", speaking: "answering", error: "something went wrong" }[mood] || mood;
  }
}

let moodTimer = 0;
function flashMood(mood, ms = 1600) {
  clearTimeout(moodTimer);
  setMood(mood);
  moodTimer = setTimeout(() => setMood(state.busy ? "thinking" : mic.on ? "listening" : "idle"), ms);
}

/* -- sleep screen ------------------------------------------------------ */

// Untouched for [ui] idle_minutes, the window shows the presence screen, like a
// screen saver. Never while a reply runs or the mic is on: watching a long
// answer is not being away.
function noteActivity() {
  state.lastActivity = Date.now();
}

function checkIdle() {
  if (!state.idleMinutes || state.asleep || state.busy || mic.on) return;
  if (!$("#presence").hidden) return;
  if (Date.now() - state.lastActivity < state.idleMinutes * 60000) return;
  state.asleep = true;
  openPresence();
}

function wake(focusInput = true) {
  if (!state.asleep) return;
  state.asleep = false;
  noteActivity();
  closePresence();
  if (focusInput) input.focus();
}

function startIdleWatch() {
  for (const kind of ["mousemove", "mousedown", "keydown", "wheel", "touchstart"]) {
    window.addEventListener(kind, noteActivity, { passive: true, capture: true });
  }
  setInterval(checkIdle, 10000);
}

function openPresence() {
  const panel = $("#presence");
  panel.hidden = false;
  if (!state.orbs.presence) state.orbs.presence = makeOrb(panel.querySelector("canvas"), "high");
  const found = state.personas.find((p) => p.key === state.persona);
  $("#presence-name").textContent = (found && found.name) || "H.I.V.E.";
}

function closePresence() {
  $("#presence").hidden = true;
  state.asleep = false;
}

/* -- render: thread ---------------------------------------------------- */

function renderPersonas() {
  const bar = $("#persona-bar");
  clear(bar);
  for (const p of state.personas) {
    const button = el("button", "persona" + (p.key === state.persona ? " on" : ""), p.key);
    button.dataset.key = p.key;
    button.style.setProperty("--persona", accentFor(p.key));
    button.title = p.name;
    button.setAttribute("role", "radio");
    button.setAttribute("aria-checked", p.key === state.persona ? "true" : "false");
    button.addEventListener("click", () => switchPersona(p.key));
    bar.appendChild(button);
  }
}

function setPersona(key, name) {
  state.persona = key;
  for (const button of document.querySelectorAll(".persona")) {
    const on = button.dataset.key === key;
    button.classList.toggle("on", on);
    button.setAttribute("aria-checked", on ? "true" : "false");
  }
  const found = state.personas.find((p) => p.key === key);
  $("#hint-persona").textContent = `${(found && found.name) || name || key} is listening`;
  applyPalette(key);
  const presenceName = $("#presence-name");
  if (presenceName) presenceName.textContent = (found && found.name) || name || key;
}

async function switchPersona(key) {
  if (!state.sessionId || key === state.persona) return;
  try {
    await api(`/api/sessions/${state.sessionId}`, {
      method: "PATCH",
      body: { persona: key },
    });
    setPersona(key);
    toast(`now speaking as ${key}`);
    await loadSessions();
  } catch (err) {
    toast(err.message);
  }
}

function thoughtBlock(text) {
  const box = el("details", "thought");
  box.appendChild(el("summary", null, "thinking"));
  box.appendChild(el("div", "thought-body", text));
  return box;
}

function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).catch(() => {});
    return;
  }
  const scratch = el("textarea");
  scratch.value = text;
  scratch.style.position = "fixed";
  scratch.style.opacity = "0";
  document.body.appendChild(scratch);
  scratch.select();
  document.execCommand("copy");
  scratch.remove();
}

const WORK_VERBS = {
  "file.write": "wrote",
  "file.replace": "edited",
  "file.multi_edit": "edited",
  "file.read": "read",
  "file.list": "listed",
  "file.glob": "found",
  "file.search": "searched",
  "shell.run": "ran",
  "web.search": "searched web",
  "web.fetch": "fetched",
  "agent.task": "subagent",
  "todo.write": "planned",
  "todo.read": "checked plan",
  "memory.remember": "remembered",
  "memory.recall": "recalled",
  "persona.switch": "handed off",
  "clock.now": "checked time",
};

function workBlock(work, summary) {
  const items = (work || []).filter((item) => item && item.name);
  if (!items.length) return null;
  const box = el("details", "work");
  const head = el("summary");
  head.appendChild(el("span", "work-title", summary || "what it did"));
  const failed = items.filter((i) => i.ok === false).length;
  head.appendChild(el("span", "work-count", `${items.length} step${items.length === 1 ? "" : "s"}${failed ? `, ${failed} failed` : ""}`));
  box.appendChild(head);
  const list = el("ul", "work-list");
  for (const item of items) {
    const row = el("li", item.ok === false ? "bad" : null);
    const verb = WORK_VERBS[item.name] || (item.name.startsWith("mcp.") ? item.name.split(".").slice(1).join(" ") : item.name);
    const label = el("span", "work-name", verb);
    label.title = item.name;
    row.appendChild(label);
    if (item.detail) {
      const detail = el("code", null, item.detail);
      detail.title = item.detail;
      row.appendChild(detail);
    }
    list.appendChild(row);
  }
  box.appendChild(list);
  return box;
}

function workSummary(work) {
  const items = work || [];
  const ok = (names) => items.filter((i) => i.ok !== false && names.includes(i.name));
  const writes = ok(["file.write", "file.replace", "file.multi_edit"]);
  const runs = ok(["shell.run"]);
  const reads = ok(["file.read", "file.list", "file.search", "file.glob"]);
  const sources = ok(["web.search", "web.fetch"]);
  const agents = ok(["agent.task"]);
  const failed = items.filter((i) => i.ok === false);
  const n = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;
  const parts = [];
  if (writes.length) parts.push(`changed ${n(writes.length, "file")}`);
  if (runs.length) parts.push(`ran ${n(runs.length, "command")}`);
  if (!writes.length && !runs.length) {
    if (reads.length) parts.push(`looked at ${n(reads.length, "file")}`);
    if (sources.length) parts.push(`checked ${n(sources.length, "source")}`);
  }
  if (agents.length) parts.push(`ran ${n(agents.length, "subagent")}`);
  if (failed.length) parts.push(`${failed.length} failed`);
  return parts.join(", ");
}

function makeTurn(options) {
  const { role, text, persona, iso, thinking, meta, last, work, messageId } = options;
  const turn = el("div", "turn " + role);
  const who = el("div", "who " + (role === "user" ? "" : persona || "hive"));
  who.textContent = role === "user" ? "you" : persona || "hive";
  if (role !== "user") who.style.color = accentFor(persona || "hive");

  const bodyEl = el("div", "body");
  // Assistant turns read like OpenCode's: what it thought, what it did, then
  // the answer, rendered as markdown.
  if (role === "assistant" && thinking) bodyEl.appendChild(thoughtBlock(thinking));
  const done = role === "assistant" ? workBlock(work, workSummary(work)) : null;
  if (done) bodyEl.appendChild(done);
  if (role === "assistant" && window.renderMarkdown) {
    const answer = window.renderMarkdown(text);
    answer.classList.add("msgtext", "answer");
    bodyEl.appendChild(answer);
  } else {
    bodyEl.appendChild(el("div", "msgtext", text));
  }

  if (meta) {
    if (meta.fixed) bodyEl.appendChild(el("span", "note", meta.fixed));
    const bits = [];
    if (meta.tools && meta.tools.length && !done) bits.push(`tools ${meta.tools.join(", ")}`);
    if (meta.model) bits.push(meta.model);
    if (meta.total_ms) bits.push(`${(meta.total_ms / 1000).toFixed(1)} s`);
    if (meta.truncated) bits.push("reply cut off by the token limit");
    if (bits.length) bodyEl.appendChild(el("span", "note", bits.join(" · ")));
  }
  if (iso) bodyEl.appendChild(el("span", "stamp", clock(iso)));

  const acts = el("div", "msgacts");
  const copy = el("button", "act-mini", "copy");
  copy.type = "button";
  copy.title = "Copy this message";
  copy.addEventListener("click", (ev) => {
    ev.stopPropagation();
    copyText(text);
    toast("copied");
  });
  acts.appendChild(copy);

  if (role === "user") {
    const edit = el("button", "act-mini", "edit");
    edit.type = "button";
    edit.title = messageId
      ? "Change this message and send it again (what came after it is removed)"
      : "Put this back in the composer";
    edit.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (messageId) {
        revertTurn(messageId, text);
        return;
      }
      input.value = text;
      autoGrow();
      input.focus();
    });
    acts.appendChild(edit);
  } else if (last) {
    const retry = el("button", "act-mini retry", "retry");
    retry.type = "button";
    retry.title = "Ask again, replacing this reply";
    retry.addEventListener("click", (ev) => {
      ev.stopPropagation();
      retryTurn(turn);
    });
    acts.appendChild(retry);
  }
  if (messageId) {
    const revert = el("button", "act-mini revert", "revert");
    revert.type = "button";
    revert.title = "Remove this message and everything after it";
    revert.addEventListener("click", (ev) => {
      ev.stopPropagation();
      revertTurn(messageId);
    });
    acts.appendChild(revert);
  }
  bodyEl.appendChild(acts);

  turn.append(who, bodyEl);
  turn.addEventListener("click", (ev) => {
    if (ev.target.closest("button") || ev.target.closest("summary")) return;
    turn.classList.toggle("open");
  });
  return turn;
}

function renderThread(messages) {
  clear(thread);
  const inner = el("div", "thread-inner");
  thread.appendChild(inner);
  if (!messages.length) {
    const empty = el("div", "empty");
    const hero = el("canvas", "hero-orb");
    hero.setAttribute("aria-hidden", "true");
    empty.appendChild(hero);
    state.orbs.hero = null;
    requestAnimationFrame(() => {
      if (hero.isConnected) state.orbs.hero = makeOrb(hero, "high");
    });
    empty.appendChild(el("div", "glyph", "HIVE"));
    empty.appendChild(el("div", "tagline", "Hybrid. Intelligent. Virtual. Entities."));
    empty.appendChild(el("p", null, "Nothing said yet. The first line starts the day."));
    inner.appendChild(empty);
    return;
  }
  const usable = messages.filter(
    (message) => message.role === "user" || message.role === "assistant"
  );
  const last = usable[usable.length - 1] || null;
  for (const message of usable) {
    inner.appendChild(
      makeTurn({
        role: message.role,
        text: message.content,
        persona: message.persona,
        iso: message.created_at,
        thinking: message.thinking,
        work: message.work,
        messageId: message.id,
        last: message === last && message.role === "assistant",
      })
    );
  }
  scrollDown();
}

async function retryTurn(turn) {
  if (state.busy || !state.sessionId) return;
  turn.classList.add("retrying");
  state.trail = [];
  state.trailOpen = false;
  renderTrail();
  setBusy(true);
  setStatus("retrying", "working");
  try {
    const data = await api(`/api/sessions/${state.sessionId}/retry`, { method: "POST" });
    await poll(data.job, null);
  } catch (err) {
    turn.classList.remove("retrying");
    setBusy(false);
    setStatus(err.message, "error");
  }
}

async function revertTurn(messageId, editText = null) {
  if (state.busy || !state.sessionId) return;
  let changed = [];
  try {
    const data = await api(`/api/sessions/${state.sessionId}/changes?since=${messageId}`);
    changed = data.changes || [];
  } catch (err) {
    changed = [];
  }
  const files = changed.length
    ? `\n\n${changed.length} file${changed.length === 1 ? "" : "s"} Hive changed from here on will be put back:\n` +
      changed.slice(0, 8).map((c) => `  ${c.kind} ${c.path}`).join("\n") +
      (changed.length > 8 ? `\n  and ${changed.length - 8} more` : "")
    : "";
  const ok = window.confirm(
    editText === null
      ? `Revert to before this message? This removes it and everything after it from the session.${files}`
      : `Edit this message? It and everything after it leave the session, and your text goes back in the box to change and send.${files}`
  );
  if (!ok) return;
  try {
    const result = await api(`/api/sessions/${state.sessionId}/revert`, {
      method: "POST",
      body: { message_id: messageId, files: true },
    });
    await openSession(state.sessionId);
    await loadSessions();
    if (editText !== null) {
      input.value = editText;
      autoGrow();
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
    toast(revertNote(result));
  } catch (err) {
    toast(err.message);
  }
}

function revertNote(result) {
  const f = result.files || {};
  const count = (f.restored || []).length + (f.removed || []).length;
  let note = count ? `reverted, ${count} file${count === 1 ? "" : "s"} restored` : "reverted";
  if ((f.failed || []).length) note += `, ${f.failed.length} could not be restored`;
  if (result.shell_ran) note += ". Commands it ran are not undone";
  return note;
}

async function undoLast() {
  if (state.busy || !state.sessionId) return;
  try {
    const result = await api(`/api/sessions/${state.sessionId}/undo`, { method: "POST" });
    await openSession(state.sessionId);
    await loadSessions();
    toast(revertNote(result));
  } catch (err) {
    toast(err.message);
  }
}

async function compactNow() {
  if (state.busy || !state.sessionId) return;
  setBusy(true);
  setStatus("compacting", "working");
  try {
    const data = await api(`/api/sessions/${state.sessionId}/compact`, { method: "POST" });
    await poll(data.job, null);
    toast("history folded into the session digest");
  } catch (err) {
    setBusy(false);
    setStatus(err.message, "error");
  }
}

async function changeWorkdir(next) {
  if (!state.sessionId) return;
  const target = next || window.prompt("Working directory for this session", state.workdir);
  if (!target || target === state.workdir) return;
  try {
    const data = await api(`/api/sessions/${state.sessionId}`, {
      method: "PATCH",
      body: { workdir: target },
    });
    state.workdir = data.session.workdir || target;
    renderSub(data.session);
    toast(`working in ${state.workdir}`);
    if (state.tab === "work") await loadPanel();
  } catch (err) {
    toast(err.message);
  }
}

function shortPath(path) {
  return (path || "").replace(/^\/home\/[^/]+/, "~");
}

function renderSub(session) {
  const sub = $("#session-sub");
  clear(sub);
  const turns = session.turn_count || 0;
  sub.appendChild(
    document.createTextNode(
      `${session.persona || state.persona} · ${turns} turn${turns === 1 ? "" : "s"} · ${rel(session.updated_at)} · `
    )
  );
  const dir = el("button", "workdir", shortPath(session.workdir || state.workdir) || "~");
  dir.type = "button";
  dir.title = "Working directory: click to change";
  dir.addEventListener("click", () => changeWorkdir());
  sub.appendChild(dir);
}

function scrollDown() {
  thread.scrollTop = thread.scrollHeight;
}

/* -- sessions ---------------------------------------------------------- */

async function loadSessions() {
  const data = await api("/api/sessions");
  state.sessions = data.sessions || [];
  renderSessions();
  $("#disk-stats").textContent = `${state.sessions.length} session${
    state.sessions.length === 1 ? "" : "s"
  }`;
}

async function openLatest() {
  if (!state.sessions.length) return createSession();
  const latest = state.sessions[0];
  await openSession(latest.id);
}

async function createSession() {
  const data = await api("/api/sessions", {
    method: "POST",
    body: { persona: state.persona, mode: state.mode, workdir: state.workdir || "" },
  });
  await openSession(data.session.id);
  await loadSessions();
  input.focus();
}

async function openSession(id) {
  stopPolling();
  resetMic();
  const data = await api(`/api/sessions/${id}`);
  state.sessionId = id;
  state.persona = (data.persona && data.persona.key) || "hive";
  setPersona(state.persona, data.persona && data.persona.name);
  setMode(data.session.mode || "code", false);
  $("#session-title").textContent = data.session.title || "New session";
  state.workdir = data.session.workdir || state.workdir;
  state.model = data.session.model || "";
  renderModelLabel();
  state.todos = data.session.todos || [];
  renderSub(data.session);
  renderThread(data.messages || []);
  renderTodoStrip();
  renderSessions();
  setBusy(false);
  setStatus("");
  await loadPanel();
}

/* -- model picker ------------------------------------------------------- */

function shortModel(name) {
  if (!name) return "auto";
  const tail = name.split("/").pop();
  return tail.length > 28 ? tail.slice(0, 26) + "…" : tail;
}

function renderModelLabel() {
  const label = $("#model-label");
  if (!label) return;
  label.textContent = shortModel(state.model);
  $("#model-btn").classList.toggle("pinned", !!state.model);
  $("#model-btn").title = state.model
    ? `This session uses ${state.model}. Click to change.`
    : "auto: the router picks per turn. Click to pin a model for this session.";
}

async function chooseModel(name) {
  closeModelMenu();
  if (!state.sessionId || name === state.model) return;
  try {
    const data = await api(`/api/sessions/${state.sessionId}`, {
      method: "PATCH",
      body: { model: name },
    });
    state.model = data.session.model || "";
    renderModelLabel();
    toast(state.model ? `this session now uses ${state.model}` : "back to auto, the router picks");
  } catch (err) {
    toast(err.message);
  }
}

function modelOption(name, note, current) {
  const option = el("button", "model-opt" + (name === current ? " on" : ""));
  option.type = "button";
  option.setAttribute("role", "option");
  option.setAttribute("aria-selected", String(name === current));
  option.dataset.name = name;
  option.appendChild(el("span", "model-name", name || "auto"));
  if (note) option.appendChild(el("span", "model-note", note));
  option.addEventListener("click", () => chooseModel(name));
  return option;
}

function renderModelList() {
  const list = $("#model-list");
  clear(list);
  const filter = $("#model-filter").value.trim().toLowerCase();
  const keep = (name) => !filter || name.toLowerCase().includes(filter);
  const data = state.models;
  if (!filter) list.appendChild(modelOption("", "the router picks per turn", state.model));
  if (!data) {
    list.appendChild(el("div", "model-group", "loading models..."));
    return;
  }
  const roles = Object.entries(data.roles || {}).filter(([, name]) => keep(name));
  if (roles.length) {
    list.appendChild(el("div", "model-group", "configured"));
    const seen = new Set();
    for (const [role, name] of roles) {
      if (seen.has(name)) continue;
      seen.add(name);
      const sameRoles = roles.filter(([, other]) => other === name).map(([r]) => r).join(", ");
      list.appendChild(modelOption(name, sameRoles, state.model));
    }
  }
  for (const provider of data.providers || []) {
    const names = provider.models.filter(keep);
    if (!names.length && !provider.error) continue;
    list.appendChild(el("div", "model-group", `${provider.label}${provider.default ? " (default)" : ""}`));
    if (provider.error && !names.length) {
      list.appendChild(el("div", "model-empty", provider.error));
      continue;
    }
    for (const name of names.slice(0, 200)) list.appendChild(modelOption(name, "", state.model));
  }
  if (filter && !list.querySelector(".model-opt")) {
    // Let any name through: a provider may serve models it does not list.
    list.appendChild(modelOption(filter, "use this exact name", state.model));
  }
}

async function openModelMenu() {
  const menu = $("#model-menu");
  menu.hidden = false;
  $("#model-btn").setAttribute("aria-expanded", "true");
  $("#model-filter").value = "";
  renderModelList();
  $("#model-filter").focus();
  if (!state.models) {
    try {
      state.models = await api("/api/models");
    } catch (err) {
      state.models = { roles: {}, providers: [] };
      toast(`could not list models: ${err.message}`);
    }
    if (!menu.hidden) renderModelList();
  }
}

function closeModelMenu() {
  const menu = $("#model-menu");
  if (!menu || menu.hidden) return;
  menu.hidden = true;
  $("#model-btn").setAttribute("aria-expanded", "false");
}

/* -- modes ------------------------------------------------------------- */

const modeBar = $("#modes");

function renderModes() {
  for (const button of modeBar.querySelectorAll("button")) {
    button.setAttribute("aria-checked", String(button.dataset.mode === state.mode));
  }
}

function setMode(mode, persist = true) {
  state.mode = ["chat", "write", "code"].includes(mode) ? mode : "code";
  renderModes();
  if (!persist || !state.sessionId) return;
  api(`/api/sessions/${state.sessionId}`, {
    method: "PATCH",
    body: { mode: state.mode },
  }).catch((err) => toast(`mode not saved: ${err.message}`));
}

/* -- sending ----------------------------------------------------------- */

function setBusy(busy) {
  state.busy = busy;
  if (!busy) state.stopping = false;
  noteActivity(); // the idle clock starts when the reply ends, not when it was asked
  updateSendButton();
  $("#new-session").disabled = busy;
  $("#mic").disabled = busy;
  const presenceMic = $("#presence-mic");
  if (presenceMic) presenceMic.disabled = busy;
  if (busy) setMood("thinking");
  else if (state.orbMood === "thinking") setMood("idle");
}

function setStatus(text, kind = "") {
  clear(statusEl);
  statusEl.className = "status " + kind;
  if (kind === "working") {
    statusEl.appendChild(el("span", "pulse"));
    const more = el("button", "status-text", text);
    more.type = "button";
    more.title = "show what it is doing";
    more.addEventListener("click", toggleTrail);
    statusEl.appendChild(more);
    return;
  }
  statusEl.appendChild(document.createTextNode(text));
  if (kind === "error") {
    const copy = el("button", "status-report", "copy error report");
    copy.type = "button";
    copy.title = "Copy a report (no keys or names) to paste to whoever helps you";
    copy.addEventListener("click", copyReport);
    statusEl.appendChild(copy);
  }
}

function pushTrail(text) {
  if (!text) return;
  if (state.trail[state.trail.length - 1] === text) return;
  state.trail.push(text);
  renderTrail();
}

function renderTrail() {
  const live = $("#live");
  clear(live);
  for (const [index, text] of state.trail.entries()) {
    const row = el("div", "live-line");
    row.appendChild(el("span", "live-index", String(index + 1)));
    row.appendChild(document.createTextNode(text));
    live.appendChild(row);
  }
  live.hidden = !state.trailOpen || !state.trail.length;
}

function toggleTrail() {
  state.trailOpen = !state.trailOpen;
  renderTrail();
}

function hideTrail() {
  state.trailOpen = false;
  $("#live").hidden = true;
}

function autoGrow() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 190) + "px";
}

// One button, three jobs: Send when idle; while a turn runs, Queue when there
// is text and Stop when there is none.
function updateSendButton() {
  const typed = input.value.trim().length > 0;
  sendBtn.disabled = state.busy && !typed && state.stopping;
  sendBtn.classList.toggle("stop", state.busy && !typed);
  if (!state.busy) {
    sendBtn.textContent = "Send";
    sendBtn.title = "Send (Enter)";
  } else if (typed) {
    sendBtn.textContent = "Queue";
    sendBtn.title = "Send this after the current reply (Enter)";
  } else {
    sendBtn.textContent = state.stopping ? "Stopping" : "Stop";
    sendBtn.title = "Stop the reply (Esc twice)";
  }
  const keys = $("#hint-keys");
  if (keys) {
    keys.textContent = state.busy
      ? "Enter queues, Esc twice stops."
      : state.queue.length
        ? "Enter sends, or sends the next queued message when the box is empty."
        : "Enter sends, Shift+Enter breaks the line.";
  }
}

function renderQueue() {
  const box = $("#queue");
  if (!box) return;
  clear(box);
  box.hidden = !state.queue.length;
  for (const [index, text] of state.queue.entries()) {
    const row = el("div", "queued");
    row.appendChild(el("span", "queued-label", index === 0 ? "next" : `${index + 1}`));
    const body = el("button", "queued-text", text);
    body.type = "button";
    body.title = "Edit: move it back into the box";
    body.addEventListener("click", () => {
      state.queue.splice(index, 1);
      if (input.value.trim()) state.queue.unshift(input.value.trim());
      input.value = text;
      autoGrow();
      input.focus();
      renderQueue();
    });
    const drop = el("button", "queued-drop", "×");
    drop.type = "button";
    drop.title = "Remove from the queue";
    drop.addEventListener("click", () => {
      state.queue.splice(index, 1);
      renderQueue();
    });
    row.append(body, drop);
    box.appendChild(row);
  }
  updateSendButton();
}

function enqueue(text) {
  state.queue.push(text);
  input.value = "";
  autoGrow();
  input.focus();
  renderQueue();
}

// After a turn ends: send the next queued message, unless the turn was
// stopped or failed. Then the queue waits, so a stop really stops.
function drainQueue(status) {
  if (!state.queue.length || state.busy) return;
  if (status !== "done") {
    toast(`${state.queue.length} queued message${state.queue.length === 1 ? "" : "s"} waiting. Enter on an empty box sends the next.`);
    return;
  }
  const next = state.queue.shift();
  renderQueue();
  send(next);
}

async function stopTurn() {
  if (!state.busy || !state.sessionId || state.stopping) return;
  state.stopping = true;
  updateSendButton();
  setStatus("stopping", "working");
  try {
    const data = await api(`/api/sessions/${state.sessionId}/cancel`, { method: "POST", body: {} });
    if (!data.stopped) {
      // Finished (or saving its reply) before the stop landed.
      state.stopping = false;
      updateSendButton();
    }
  } catch (err) {
    state.stopping = false;
    updateSendButton();
    toast(`could not stop: ${err.message}`);
  }
}

function onEscape() {
  if (!state.busy) return false;
  const now = Date.now();
  if (now - state.escAt < ESC_WINDOW_MS) {
    state.escAt = 0;
    stopTurn();
  } else {
    state.escAt = now;
    toast("press Esc again to stop");
  }
  return true;
}

async function send(queued) {
  const fromQueue = typeof queued === "string";
  let text = fromQueue ? queued : input.value.trim();
  if (!state.sessionId) return;
  if (!fromQueue) askNotifyPermission(); // needs a click or key press to be allowed to ask
  if (state.busy) {
    if (fromQueue) {
      state.queue.unshift(text);
      renderQueue();
    } else if (text) enqueue(text);
    else stopTurn();
    return;
  }
  if (!text && state.queue.length) {
    text = state.queue.shift();
    renderQueue();
    return send(text);
  }
  if (!text) return;
  // Session commands run here; every other /name goes to the server, which
  // expands custom commands (/init, /review, .hive/commands/*.md).
  const local = text.match(/^\/(undo|compact|cd|changes|todo)\b\s*(.*)$/s);
  if (local) {
    if (!fromQueue) {
      input.value = "";
      autoGrow();
    }
    const [, name, arg] = local;
    if (name === "undo") return undoLast();
    if (name === "compact") return compactNow();
    if (name === "cd") return arg.trim() ? changeWorkdir(arg.trim()) : toast(state.workdir);
    return selectTab("work");
  }
  if (!fromQueue) {
    input.value = "";
    autoGrow();
  }
  input.focus();
  state.trail = [];
  state.trailOpen = false;
  renderTrail();

  if (!thread.querySelector(".thread-inner")) renderThread([]);
  const inner = thread.querySelector(".thread-inner");
  const empty = inner.querySelector(".empty");
  if (empty) empty.remove();
  const optimistic = makeTurn({ role: "user", text });
  optimistic.dataset.pending = "1";
  inner.appendChild(optimistic);
  scrollDown();

  setBusy(true);
  setStatus("sending", "working");

  let jobId = null;
  try {
    const data = await api(`/api/sessions/${state.sessionId}/messages`, {
      method: "POST",
      body: { text, via: state.via },
    });
    state.via = "text";    jobId = data.job;
  } catch (err) {
    state.via = "text";
    setBusy(false);
    setStatus(err.message, "error");
    return;
  }
  await poll(jobId, optimistic);
}

function stopPolling() {
  state.job = null;
  state.after = 0;
}

async function poll(jobId, optimistic) {
  state.job = jobId;
  state.after = 0;
  let failures = 0;
  let last = null;
  while (state.job === jobId) {
    let data;
    try {
      data = await api(`/api/jobs/${jobId}?after=${state.after}&wait=20`);
      failures = 0;
    } catch (err) {
      failures += 1;
      if (failures > 3) {
        setBusy(false);
        setStatus(`lost the job: ${err.message}`, "error");
        state.job = null;
        return;
      }
      await new Promise((r) => setTimeout(r, 600 * failures));
      continue;
    }
    for (const event of data.events) {
      state.after = Math.max(state.after, event.seq);
      handleEvent(event, jobId, optimistic);
    }
    last = data;
    if (data.status !== "running") break;
  }
  if (state.job === jobId) state.job = null;
  setBusy(false);
  if (last && last.status === "cancelled") {
    showStopped(optimistic);
    await loadSessions();
    drainQueue("cancelled");
    return;
  }
  if (optimistic && optimistic.dataset.pending) {
    // A persona-only line ("@name") switches voice and stores nothing.
    optimistic.remove();
  }
  if (last && last.status === "error") {
    flashMood("error", 2400);
    setStatus(last.error || "the turn failed", "error");
    if (optimistic && optimistic.parentNode) {
      optimistic.appendChild(el("span", "note", "did not go through"));
    }
  } else if (statusEl.classList.contains("working")) {
    setStatus("");
  }
  await loadSessions();
  drainQueue(last ? last.status : "error");
}

function showStopped(optimistic) {
  // The question was asked, so it stays, even if the server had not echoed it.
  if (optimistic) delete optimistic.dataset.pending;
  markApproval();
  hideTrail();
  const inner = thread.querySelector(".thread-inner");
  if (inner) {
    const old = inner.querySelector(".turn.assistant.retrying");
    if (old) old.remove();
    const turn = makeTurn({ role: "assistant", text: STOPPED_TEXT, persona: state.persona });
    turn.classList.add("stopped");
    inner.appendChild(turn);
    scrollDown();
  }
  setStatus("stopped");
}

function handleEvent(event, jobId, optimistic) {
  switch (event.type) {
    case "status":
      pushTrail(event.text);
      setStatus(event.text, "working");
      break;
    case "tool":
      pushTrail(event.detail ? `${event.name} ${event.detail}` : event.name);
      setStatus(`running ${event.name}`, "working");
      break;
    case "user": {
      if (optimistic) delete optimistic.dataset.pending;
      const bodyEl = optimistic.querySelector(".body");
      if (bodyEl) bodyEl.textContent = event.message.content;
      if (event.message.persona) setPersona(event.message.persona);
      break;
    }
    case "persona":
      setPersona(event.key, event.name);
      toast(`now speaking as ${event.name}`);
      break;
    case "approval":
      wake(false); // a question for the user should not wait behind the sleep screen
      renderApproval(event, jobId);
      notifyAway("Hive needs your OK", `${event.name || "a tool"} is waiting for approval`, true);
      break;
    case "approval_done":
      markApproval(event.decision);
      break;
    case "reply": {
      const inner = thread.querySelector(".thread-inner");
      if (event.via === "retry") {
        const old = inner.querySelector(".turn.assistant.retrying");
        if (old) old.remove();
      } else {
        // Only the newest reply can be retried, so older buttons go away.
        for (const button of inner.querySelectorAll(".act-mini.retry")) button.remove();
      }
      const turn = makeTurn({
        role: "assistant",
        text: event.text,
        persona: event.persona,
        thinking: event.thinking,
        work: event.work,
        meta: event.meta,
        last: true,
      });
      inner.appendChild(turn);
      setPersona(event.persona, event.name);
      scrollDown();
      setStatus("");
      hideTrail();
      notifyAway(`${event.name || "Hive"} answered`, (event.text || "").slice(0, 120), false);
      flashMood("speaking", 1800);
      break;
    }
    case "summary":
      toast("session summary saved to memory and to the diary");
      break;
    case "todos":
      state.todos = event.todos || [];
      renderTodoStrip();
      if (state.tab === "work") loadPanel();
      break;
    case "mode":
      setMode(event.mode, false);
      break;
    case "compacted":
      break;
    case "error":
      flashMood("error", 2400);
      notifyAway("Hive hit an error", event.error || "the turn failed", false);
      setStatus(event.error || "the turn failed", "error");
      if (optimistic && optimistic.parentNode) {
        optimistic.appendChild(el("span", "note", "did not go through"));
      }
      break;
    case "done":
      break;
    default:
      break;
  }
}

function renderApproval(event, jobId) {
  const inner = thread.querySelector(".thread-inner");
  const card = el("div", "approval");
  card.appendChild(el("h3", null, "permission"));
  card.appendChild(el("div", "what", `${event.name} wants to ${event.risk}`));

  const detail = Object.entries(event.args || {})
    .map(([key, value]) => `${key}=${JSON.stringify(value)}`)
    .join(", ");
  card.appendChild(el("div", "why", detail || "no arguments"));

  const row = el("div", "row");
  const decide = (decision) => async () => {
    for (const button of row.querySelectorAll("button")) button.disabled = true;
    try {
      await api(`/api/jobs/${jobId}/approval`, {
        method: "POST",
        body: { decision },
      });
      card.classList.add("answered");
      // The job poll may have marked it already with the same answer.
      if (!card.querySelector(".verdict")) {
        card.appendChild(el("span", "verdict", APPROVAL_VERDICT[decision] || `you said ${decision}`));
      }
    } catch (err) {
      if (/not waiting/.test(err.message)) {
        // Already answered, timed out, or the turn ended: retire the card.
        card.classList.add("answered");
        card.appendChild(el("span", "verdict", "this request is no longer waiting"));
      } else {
        for (const button of row.querySelectorAll("button")) button.disabled = false;
        setStatus(err.message, "error");
      }
    }
  };
  for (const [label, decision, cls] of [
    ["allow once", "yes", "allow"],
    ["always", "always", "allow"],
    ["deny", "no", "deny"],
  ]) {
    const button = el("button", cls, label);
    button.addEventListener("click", decide(decision));
    row.appendChild(button);
  }
  card.appendChild(row);
  inner.appendChild(card);
  card.scrollIntoView({ block: "nearest" });
}

const APPROVAL_VERDICT = {
  yes: "allowed once",
  always: "allowed for this session",
  no: "denied",
  expired: "nobody answered in time, so it was denied",
};

function markApproval(decision) {
  const cards = thread.querySelectorAll(".approval:not(.answered)");
  const card = cards[cards.length - 1];
  if (!card) return;
  card.classList.add("answered");
  // Answered elsewhere (the phone) or timed out: say what happened.
  for (const button of card.querySelectorAll("button")) button.disabled = true;
  if (decision && !card.querySelector(".verdict")) {
    card.appendChild(el("span", "verdict", APPROVAL_VERDICT[decision] || `you said ${decision}`));
  }
}

/* -- panel ------------------------------------------------------------- */

async function loadPanel() {
  const target = $("#panel-body");
  clear(target);
  try {
    if (state.tab === "facts") await renderFacts(target);
    else if (state.tab === "diary") await renderDiary(target);
    else if (state.tab === "work") await renderWork(target);
    else await renderInfo(target);
  } catch (err) {
    target.appendChild(el("p", "muted", err.message));
  }
}

const TODO_MARK = { pending: "○", in_progress: "◐", done: "●", cancelled: "×" };

function todoList(todos) {
  const list = el("ul", "todos");
  for (const todo of todos) {
    const item = el("li", `todo ${todo.status}`);
    item.appendChild(el("span", "mark", TODO_MARK[todo.status] || "○"));
    item.appendChild(el("span", "text", todo.content));
    list.appendChild(item);
  }
  return list;
}

function renderTodoStrip() {
  const strip = $("#todo-strip");
  if (!strip) return;
  clear(strip);
  const open = state.todos.filter((t) => t.status === "pending" || t.status === "in_progress");
  if (!open.length) {
    strip.hidden = true;
    return;
  }
  strip.hidden = false;
  const done = state.todos.filter((t) => t.status === "done").length;
  const current = state.todos.find((t) => t.status === "in_progress") || open[0];
  strip.appendChild(el("span", "count", `${done}/${state.todos.length}`));
  strip.appendChild(el("span", "now", current.content));
}

function smallButton(label, title, onClick) {
  const button = el("button", "act-mini", label);
  button.type = "button";
  button.title = title;
  button.addEventListener("click", onClick);
  return button;
}

async function renderWork(target) {
  if (!state.sessionId) return;
  target.appendChild(el("h2", null, "Working directory"));
  const where = el("div", "fact");
  where.appendChild(el("span", null, shortPath(state.workdir)));
  where.appendChild(smallButton("change", "Point this session at another directory", () => changeWorkdir()));
  target.appendChild(where);

  target.appendChild(el("h2", null, "Todo"));
  if (state.todos.length) target.appendChild(todoList(state.todos));
  else target.appendChild(el("p", "muted", "No plan yet. In Code mode Hive writes one for multi-step work."));

  const [changes, commands, mcp] = await Promise.all([
    api(`/api/sessions/${state.sessionId}/changes`).catch(() => ({ changes: [] })),
    api(`/api/sessions/${state.sessionId}/commands`).catch(() => ({ commands: [] })),
    api("/api/mcp").catch(() => ({ servers: [] })),
  ]);

  target.appendChild(el("h2", null, "Changed files"));
  if (!changes.changes.length) {
    target.appendChild(el("p", "muted", "Nothing changed on disk this session."));
  }
  for (const change of changes.changes) {
    const box = el("details", "change");
    const summary = el("summary");
    summary.appendChild(el("span", `kind ${change.kind}`, change.kind[0].toUpperCase()));
    summary.appendChild(el("span", "path", shortPath(change.path)));
    summary.appendChild(el("span", "stat", `+${change.added} -${change.removed}`));
    box.appendChild(summary);
    const pre = el("pre", "diff");
    for (const line of (change.diff || "").split("\n")) {
      let cls = "";
      if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
      else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
      else if (line.startsWith("@@")) cls = "hunk";
      pre.appendChild(el("span", cls, line + "\n"));
    }
    box.appendChild(pre);
    target.appendChild(box);
  }
  const row = el("div", "work-acts");
  row.appendChild(smallButton("undo last turn", "Revert the newest turn and its file edits", undoLast));
  row.appendChild(smallButton("compact history", "Fold the conversation into a summary now", compactNow));
  target.appendChild(row);

  target.appendChild(el("h2", null, "Commands"));
  for (const command of commands.commands) {
    const item = el("div", "fact");
    const name = el("button", "cmd", `/${command.name}`);
    name.type = "button";
    name.title = "Put this command in the composer";
    name.addEventListener("click", () => {
      input.value = `/${command.name} `;
      autoGrow();
      input.focus();
    });
    item.appendChild(name);
    if (command.description) item.appendChild(el("span", "q", command.description));
    target.appendChild(item);
  }
  target.appendChild(
    el("p", "muted", "Add your own as markdown in .hive/commands/ or ~/.config/hive/commands/. /undo, /compact and /cd <dir> work here too.")
  );

  target.appendChild(el("h2", null, "MCP servers"));
  if (!mcp.servers.length) {
    target.appendChild(el("p", "muted", "None configured. Add [mcp.<name>] tables to config.toml."));
  }
  for (const server of mcp.servers) {
    const item = el("div", "fact");
    item.appendChild(el("span", "id", server.starting ? "starting" : server.running ? "up" : "down"));
    item.appendChild(document.createTextNode(server.name));
    item.appendChild(
      el("span", "q", server.error || `${server.tools.length} tools: ${server.tools.slice(0, 8).join(", ")}`)
    );
    target.appendChild(item);
  }
}

async function selectTab(name) {
  state.tab = name;
  for (const other of document.querySelectorAll(".tab")) {
    other.classList.toggle("on", other.dataset.tab === name);
  }
  await loadPanel();
}

async function renderFacts(target) {
  const data = await api("/api/memory");
  const stats = data.stats;
  target.appendChild(el("h2", null, "Known"));
  target.appendChild(
    el(
      "p",
      "muted",
      `${stats.open_facts} facts, ${stats.proposed_facts} proposed, ${stats.episodes} session summaries.`
    )
  );
  for (const fact of data.facts.slice(0, 30)) {
    const row = el("div", "fact");
    row.appendChild(el("span", "id", String(fact.id)));
    row.appendChild(
      document.createTextNode(`${fact.subject} ${fact.predicate} ${fact.object}`)
    );
    if (fact.quote) row.appendChild(el("span", "q", `"${fact.quote}"`));
    target.appendChild(row);
  }
  if (data.proposed.length) {
    target.appendChild(el("h2", null, "Waiting for a yes"));
    for (const fact of data.proposed) {
      const row = el("div", "fact");
      row.appendChild(el("span", "id", String(fact.id)));
      row.appendChild(
        document.createTextNode(`${fact.subject} ${fact.predicate} ${fact.object}`)
      );
      target.appendChild(row);
    }
    target.appendChild(el("p", "muted", "Confirm or drop these in the terminal with /memory."));
  }
  if (stats.journal_entries) {
    target.appendChild(el("h2", null, "Diary"));
    target.appendChild(
      el("p", "muted", `${stats.journal_entries} lines over ${stats.journal_days} days, indexed for search.`)
    );
  }
}

async function renderDiary(target) {
  const data = await api("/api/journal");
  const stats = data.stats;
  target.appendChild(el("h2", null, "Today"));
  if (!data.today.trim()) {
    target.appendChild(el("p", "muted", "Nothing written today yet. A folded turn or an exit summary lands here."));
  } else {
    for (const line of data.today.trim().split("\n")) {
      const parts = line.split(" | ");
      if (parts.length === 3) {
        const row = el("div", "diary-line");
        row.appendChild(el("span", "muted", `${parts[1]} · ${clock(parts[0])} `));
        row.appendChild(document.createTextNode(parts[2]));
        target.appendChild(row);
      } else {
        target.appendChild(el("div", "diary-line", line));
      }
    }
  }
  target.appendChild(el("h2", null, "Weeks"));
  if (!data.weeks.length) target.appendChild(el("p", "muted", "No weekly page yet."));
  for (const week of data.weeks) target.appendChild(el("div", "diary-line", week));
  target.appendChild(
    el("p", "muted", `${stats.days} days, ${stats.entries} entries, ${stats.weeks} weeks, ${stats.bytes} bytes.`)
  );
}

async function renderInfo(target) {
  const data = await api("/api/state");
  state.lastState = data;
  target.appendChild(el("h2", null, "Service"));
  const kv = el("dl", "kv");
  const pairs = [
    ["model", data.model],
    ["user", data.identity.user],
    ["personas", data.personas.map((p) => p.key).join(", ")],
    ["memory", data.memory.path],
    ["journal", data.journal.path],
    ["sessions", `${data.sessions.sessions} on disk`],
    ["log", "hashed unless store_text is on"],
  ];
  for (const [key, value] of pairs) {
    kv.appendChild(el("dt", null, key));
    kv.appendChild(el("dd", null, String(value)));
  }
  target.appendChild(kv);

  target.appendChild(el("h2", null, "Personas"));
  for (const persona of data.personas) {
    const row = el("div", "fact");
    row.appendChild(el("span", "id", persona.key));
    row.appendChild(document.createTextNode(persona.name));
    if (persona.description) row.appendChild(el("span", "q", persona.description));
    target.appendChild(row);
  }

  target.appendChild(el("h2", null, "End this session"));
  const button = el("button", "ghost", "save memory");
  button.style.width = "auto";
  button.style.height = "auto";
  button.style.padding = "6px 12px";
  button.style.fontSize = "12px";
  button.addEventListener("click", async () => {
    if (!state.sessionId) return;
    button.disabled = true;
    try {
      const data = await api(`/api/sessions/${state.sessionId}/finish`, {
        method: "POST",
      });
      toast("summarising, the result lands in memory and the diary");
      const watch = async (after = 0) => {
        const update = await api(`/api/jobs/${data.job}?after=${after}&wait=20`);
        for (const event of update.events) {
          if (event.type === "summary") toast("summary saved");
        }
        if (update.status === "running") await watch(after + update.events.length);
        else await loadPanel();
      };
      await watch();
    } catch (err) {
      toast(err.message);
    } finally {
      button.disabled = false;
    }
  });
  button.title = "Write one session summary into memory and the diary";
  target.appendChild(button);
}

/* -- microphone -------------------------------------------------------- */

const micBtn = $("#mic");
const mic = { on: false, timer: 0 };

async function toggleMic() {
  if (state.busy) return;
  if (mic.on) {
    try {
      await api("/api/mic/stop", { method: "POST" });
    } catch {
      /* the poll below reports what happened */
    }
    setStatus("finishing the recording", "working");
    return;
  }
  try {
    const data = await api("/api/mic/start", { method: "POST" });
    if (data.state === "error") {
      setStatus(data.error || "the microphone did not start", "error");
      return;
    }
    mic.on = true;
    setMood("listening");
    micBtn.classList.add("on");
    micBtn.setAttribute("aria-pressed", "true");
    micBtn.style.setProperty("--level", "0");
    setStatus("listening", "working");
    watchMic();
  } catch (err) {
    setStatus(err.message, "error");
  }
}

async function watchMic() {
  clearTimeout(mic.timer);
  if (!mic.on) return;
  let data;
  try {
    data = await api("/api/mic");
  } catch (err) {
    stopMic();
    setStatus(err.message, "error");
    return;
  }
  if (data.state === "listening") {
    const level = Math.max(0, Math.min(1, (data.level || 0) / 3000));
    micBtn.style.setProperty("--level", level.toFixed(2));
    const how = data.auto_stop ? "stops when you do" : "click the mic to stop";
    setStatus(`listening ${data.seconds.toFixed(1)}s, ${how}`, "working");
    mic.timer = setTimeout(watchMic, 250);
    return;
  }
  if (data.state === "hearing") {
    micBtn.style.setProperty("--level", "0");
    setStatus("transcribing", "working");
    mic.timer = setTimeout(watchMic, 300);
    return;
  }
  stopMic();
  if (data.state === "error") {
    setStatus(data.error || "the microphone failed", "error");
    return;
  }
  if (!data.text) {
    setStatus(data.reason === "manual" ? "that was too short" : "heard nothing, try again", "error");
    return;
  }
  insertTranscript(data.text);
}

function insertTranscript(text) {
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? start;
  const before = input.value.slice(0, start);
  const after = input.value.slice(end);
  const glue = before && !/\s$/.test(before) ? " " : "";
  input.value = `${before}${glue}${text}${after}`;
  const caret = (before + glue + text).length;
  input.selectionStart = caret;
  input.selectionEnd = caret;
  autoGrow();
  input.focus();
  state.via = "voice";
  setStatus("transcript ready, fix anything and send", "");
}

function stopMic() {
  clearTimeout(mic.timer);
  mic.on = false;
  if (state.orbMood === "listening") setMood(state.busy ? "thinking" : "idle");
  micBtn.classList.remove("on");
  micBtn.setAttribute("aria-pressed", "false");
  micBtn.style.setProperty("--level", "0");
}

function resetMic() {
  const was = mic.on;
  stopMic();
  if (was) api("/api/mic/stop", { method: "POST" }).catch(() => {});
  state.via = "text";
}

/* -- settings ---------------------------------------------------------- */

const sheet = {
  pane: "personas",
  personas: [],
  personaKey: null,
  provider: "",
  profile: null,
};

async function openSettings(pane) {
  if (pane) sheet.pane = pane;
  for (const tab of document.querySelectorAll(".sheet-tab")) {
    tab.classList.toggle("on", tab.dataset.pane === sheet.pane);
  }
  $("#scrim").hidden = false;
  $("#sheet").hidden = false;
  await refreshSettings();
}

function closeSettings() {
  $("#scrim").hidden = true;
  $("#sheet").hidden = true;
}

async function refreshSettings() {
  const body = $("#sheet-body");
  try {
    const [settings, personas, profile] = await Promise.all([
      api("/api/settings"),
      api("/api/personas"),
      api("/api/profile"),
    ]);
    state.settings = settings;
    sheet.profile = profile.profile;
    if (!sheet.provider) sheet.provider = settings.default_provider;
    sheet.personas = personas.personas || [];
    if (sheet.personaKey && !sheet.personas.some((p) => p.key === sheet.personaKey)) {
      sheet.personaKey = null;
    }
    renderSheet();
  } catch (err) {
    clear(body);
    body.appendChild(el("p", "note-line", err.message));
  }
}

function renderSheet() {
  const body = $("#sheet-body");
  clear(body);
  if (sheet.pane === "personas") renderPersonaPane(body);
  else if (sheet.pane === "models") renderModelsPane(body);
  else if (sheet.pane === "profile") renderProfilePane(body);
  else if (sheet.pane === "safety") renderSafetyPane(body);
  else if (sheet.pane === "import") renderImportPane(body);
  else if (sheet.pane === "phone") renderPhonePane(body);
  else if (sheet.pane === "feedback") renderFeedbackPane(body);
  else if (sheet.pane === "window") renderWindowPane(body);
  else renderVoicePane(body);
}

function field(label, value, opts = {}) {
  const wrap = el("div", "field");
  const id = `f-${Math.random().toString(36).slice(2, 9)}`;
  const lab = el("label", null, label);
  lab.htmlFor = id;
  const node = el(opts.tag === "textarea" ? "textarea" : "input", "entry");
  node.id = id;
  node.value = value == null ? "" : String(value);
  if (opts.type) node.type = opts.type;
  if (opts.placeholder) node.placeholder = opts.placeholder;
  if (opts.disabled) node.disabled = true;
  if (opts.rows) node.rows = opts.rows;
  wrap.append(lab, node);
  if (opts.hint) wrap.appendChild(el("span", "hintline", opts.hint));
  return { wrap, input: node };
}

async function reloadAfterWrite() {
  const data = await api("/api/state");
  state.lastState = data;
  state.personas = data.personas;
  state.defaultPersona = data.default_persona;
  renderPersonas();
  setPersona(state.persona);
  if (state.sessionId) await openSession(state.sessionId);
}

function renderPersonaPane(body) {
  body.appendChild(
    el(
      "p",
      "lede",
      "Each persona is one toml file and one markdown prompt. Switching keeps the conversation and the shared memory."
    )
  );

  const list = el("div", "rows");
  for (const persona of sheet.personas) {
    const row = el("button", "srow" + (persona.key === sheet.personaKey ? " on" : ""));
    row.type = "button";
    row.append(el("span", "row-name", persona.name));
    row.append(
      el("span", "row-sub", `${persona.key} · ${persona.description || persona.short}`)
    );
    row.addEventListener("click", () => {
      sheet.personaKey = persona.key;
      renderSheet();
    });
    list.appendChild(row);
  }
  body.appendChild(list);

  const add = el("button", "act", "new persona");
  add.type = "button";
  add.style.marginTop = "10px";
  add.addEventListener("click", () => {
    sheet.personaKey = null;
    renderSheet();
  });
  body.appendChild(add);

  const editing = sheet.personas.find((p) => p.key === sheet.personaKey) || null;
  body.appendChild(el("h2", null, editing ? `Edit ${editing.name}` : "New persona"));

  const parts = {
    key: field("key", editing ? editing.key : "", {
      disabled: !!editing,
      hint: "the file name. 2-32 of a-z, 0-9, - and _. cannot change later",
    }),
    name: field("name", editing ? editing.name : ""),
    short: field("short", editing ? editing.short : "", {
      hint: "one word, at most 12 characters",
    }),
    description: field("description", editing ? editing.description : "", {
      hint: "a few words, shown in the persona list",
    }),
    aliases: field("aliases", editing ? editing.aliases.join(", ") : "", {
      hint: "comma separated. @key and the key itself always work",
    }),
    prompt: field("prompt", editing ? editing.prompt : "", {
      tag: "textarea",
      rows: 10,
      hint: "the system prompt. {{NAME}}, {{APP}} and {{USER}} are filled in",
    }),
  };
  body.appendChild(parts.key.wrap);
  const pair = el("div", "field-row");
  pair.append(parts.name.wrap, parts.short.wrap);
  body.appendChild(pair);
  body.appendChild(parts.description.wrap);
  body.appendChild(parts.aliases.wrap);
  body.appendChild(parts.prompt.wrap);

  const palette = { ...(editing && editing.palette ? editing.palette : FALLBACK_PALETTE) };
  const colours = el("div", "field");
  colours.appendChild(el("label", null, "palette"));
  const swatches = el("div", "swatches");
  for (const [name, hint] of [
    ["accent", "names, buttons and highlights"],
    ["core", "the heart of the orb"],
    ["ring", "rings and the shell"],
    ["spark", "particles and glints"],
  ]) {
    const swatch = el("label", "swatch");
    swatch.title = hint;
    const pick = el("input");
    pick.type = "color";
    pick.value = palette[name];
    pick.addEventListener("input", () => {
      palette[name] = pick.value;
      if (previewOrb) previewOrb.setPalette(palette);
    });
    swatch.append(pick, el("span", null, name));
    swatches.appendChild(swatch);
  }
  const preview = el("canvas", "palette-orb");
  preview.setAttribute("aria-hidden", "true");
  swatches.appendChild(preview);
  colours.appendChild(swatches);
  colours.appendChild(el("span", "hintline", "the window and the orb repaint in these when this persona speaks"));
  body.appendChild(colours);
  let previewOrb = null;
  requestAnimationFrame(() => {
    if (!preview.isConnected || !window.HiveOrb) return;
    previewOrb = new window.HiveOrb(preview, { detail: "low", palette });
  });

  const acts = el("div", "acts");
  const save = el("button", "act primary", editing ? "save persona" : "add persona");
  save.type = "submit";
  acts.appendChild(save);

  if (editing) {
    const del = el("button", "act quiet", "delete");
    del.type = "button";
    del.disabled = editing.key === state.defaultPersona;
    del.title = del.disabled ? "the default persona stays" : "remove both files";
    del.addEventListener("click", () => deletePersona(editing));
    acts.appendChild(del);
  }

  const form = el("form", "editor");
  form.appendChild(acts);
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (state.busy) {
      toast("finish the current turn first");
      return;
    }
    const key = editing ? editing.key : parts.key.input.value.trim().toLowerCase();
    if (!key) {
      toast("a key is required");
      return;
    }
    const payload = {
      name: parts.name.input.value.trim(),
      short: parts.short.input.value.trim(),
      description: parts.description.input.value.trim(),
      aliases: parts.aliases.input.value
        .split(",")
        .map((part) => part.trim())
        .filter(Boolean),
      prompt: parts.prompt.input.value,
      palette,
    };
    save.disabled = true;
    try {
      if (editing) {
        await api(`/api/personas/${editing.key}`, { method: "PUT", body: payload });
      } else {
        await api("/api/personas", { method: "POST", body: { ...payload, key } });
      }
      sheet.personaKey = key;
      toast(editing ? `${payload.name} saved` : `${payload.name} added`);
      await refreshSettings();
      await reloadAfterWrite();
    } catch (err) {
      toast(err.message);
    } finally {
      save.disabled = false;
    }
  });
  body.appendChild(form);
}

async function deletePersona(persona) {
  if (!confirm(`Delete ${persona.name}? The toml and the markdown prompt are removed.`)) return;
  try {
    await api(`/api/personas/${persona.key}`, { method: "DELETE" });
    sheet.personaKey = null;
    toast(`${persona.name} removed`);
    await refreshSettings();
    await reloadAfterWrite();
  } catch (err) {
    toast(err.message);
  }
}

function renderModelsPane(body) {
  const settings = state.settings;
  body.appendChild(
    el(
      "p",
      "lede",
      "Any OpenAI compatible endpoint. Keys go to .env with mode 600; config.toml only stores the variable name."
    )
  );

  body.appendChild(el("h2", null, "Sources"));
  const rows = el("div", "rows");
  for (const provider of settings.providers) {
    const row = el("button", "srow" + (provider.name === sheet.provider ? " on" : ""));
    row.type = "button";
    row.append(el("span", "row-name", provider.label || provider.name));
    row.append(
      el(
        "span",
        "row-sub",
        `${provider.base_url} · ${provider.signed_in ? (provider.kind === "claude-code" ? "uses your Claude Code login" : "signed in with ant") : provider.has_key ? "key set" : "no key"}`
      )
    );
    const badge = provider.default
      ? "default"
      : provider.signed_in
      ? "signed in"
      : provider.has_key
      ? provider.key_hint
      : "no key";
    row.append(el("span", "badge" + (provider.default || provider.has_key ? "" : " bad"), badge));
    row.addEventListener("click", () => {
      sheet.provider = provider.name;
      renderSheet();
    });
    rows.appendChild(row);
  }
  body.appendChild(rows);

  const add = el("button", "act", "new source");
  add.type = "button";
  add.style.marginTop = "10px";
  add.addEventListener("click", () => {
    sheet.provider = "";
    renderSheet();
  });
  body.appendChild(add);

  const known = settings.providers.find((p) => p.name === sheet.provider) || null;
  body.appendChild(el("h2", null, known ? `Edit ${known.label || known.name}` : "New source"));

  const name = field("name", known ? known.name : "", {
    disabled: !!known,
    hint: "2-32 of a-z, 0-9, - and _. cannot change later",
  });
  const label = field("label", known ? known.label : "", {
    hint: "what the list shows",
  });
  const pair = el("div", "field-row");
  pair.append(name.wrap, label.wrap);
  body.appendChild(pair);

  const base = field("base url", known ? known.base_url : "", {
    placeholder: "https://api.example.com/v1",
  });
  body.appendChild(base.wrap);

  const keyEnv = field("key variable", known ? known.key_env : "", {
    hint: "the name in .env. generated from the source name when blank",
  });
  body.appendChild(keyEnv.wrap);

  const apiKey = field("api key", "", {
    type: "password",
    placeholder: known && known.has_key ? "leave blank to keep the current key" : "paste the key",
    hint:
      known && known.has_key
        ? `set (${known.key_hint}), typing a new one replaces it`
        : "written to .env, never to config.toml",
  });
  body.appendChild(apiKey.wrap);

  const outcome = el("div", "chips");
  body.appendChild(outcome);

  const acts = el("div", "acts");
  const save = el("button", "act primary", known ? "save source" : "add source");
  save.type = "button";
  save.addEventListener("click", async () => {
    if (state.busy) {
      toast("finish the current turn first");
      return;
    }
    const chosen = known ? known.name : name.input.value.trim().toLowerCase();
    if (!chosen) {
      toast("a name is required");
      return;
    }
    const bodyIn = {
      name: chosen,
      label: label.input.value.trim(),
      base_url: base.input.value.trim(),
      key_env: keyEnv.input.value.trim(),
      api_key: apiKey.input.value.trim(),
    };
    if (!/^https?:\/\//.test(bodyIn.base_url)) {
      toast("base url needs http:// or https://");
      return;
    }
    save.disabled = true;
    try {
      await api("/api/settings/providers", { method: "POST", body: bodyIn });
      sheet.provider = chosen;
      toast(`${chosen} saved`);
      await refreshSettings();
      await reloadAfterWrite();
    } catch (err) {
      toast(err.message);
    } finally {
      save.disabled = false;
    }
  });
  acts.appendChild(save);

  const test = el("button", "act", "test key");
  test.type = "button";
  test.disabled = !known;
  test.title = known ? "ask the endpoint what it serves" : "save the source first";
  test.addEventListener("click", async () => {
    if (!known) return;
    test.disabled = true;
    clear(outcome);
    outcome.appendChild(el("span", "note-line", "asking..."));
    try {
      const result = await api(`/api/settings/providers/${known.name}/models`);
      clear(outcome);
      if (!result.ok) {
        outcome.appendChild(el("p", "note-line", result.error));
        return;
      }
      if (!result.models.length) {
        outcome.appendChild(el("p", "note-line", "the endpoint listed nothing"));
        return;
      }
      for (const model of result.models.slice(0, 40)) {
        outcome.appendChild(el("span", "chip", model));
      }
    } catch (err) {
      clear(outcome);
      outcome.appendChild(el("p", "note-line", err.message));
    } finally {
      test.disabled = false;
    }
  });
  acts.appendChild(test);

  if (known && !known.default) {
    const make = el("button", "act", "make default");
    make.type = "button";
    make.addEventListener("click", async () => {
      if (state.busy) {
        toast("finish the current turn first");
        return;
      }
      try {
        await api(`/api/settings/providers/${known.name}/default`, { method: "POST" });
        toast(`${known.name} is the default`);
        await reloadAfterWrite();
        await refreshSettings();
      } catch (err) {
        toast(err.message);
      }
    });
    acts.appendChild(make);

    const del = el("button", "act quiet", "remove");
    del.type = "button";
    del.addEventListener("click", async () => {
      if (!confirm(`Remove the ${known.name} source? The key stays in .env.`)) return;
      try {
        await api(`/api/settings/providers/${known.name}`, { method: "DELETE" });
        sheet.provider = "";
        toast(`${known.name} removed`);
        await reloadAfterWrite();
        await refreshSettings();
      } catch (err) {
        toast(err.message);
      }
    });
    acts.appendChild(del);
  }
  body.appendChild(acts);

  body.appendChild(el("h2", null, "Which model answers"));
  const models = el("form", "editor");
  const reasoner = field("reasoner", settings.models.reasoner, {
    hint: "the voice that answers",
  });
  const router = field("router", settings.models.router, {
    hint: "the classifier. heuristic routing barely uses it",
  });
  const coder = field("coder", settings.models.coder, {
    hint: "optional. empty falls back to the reasoner",
  });
  models.append(reasoner.wrap, router.wrap, coder.wrap);
  const modelActs = el("div", "acts");
  const saveModels = el("button", "act primary", "save models");
  saveModels.type = "submit";
  modelActs.appendChild(saveModels);
  models.appendChild(modelActs);
  models.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    if (state.busy) {
      toast("finish the current turn first");
      return;
    }
    saveModels.disabled = true;
    try {
      await api("/api/settings/models", {
        method: "POST",
        body: {
          reasoner: reasoner.input.value.trim(),
          router: router.input.value.trim(),
          coder: coder.input.value.trim(),
        },
      });
      toast("models saved");
      await refreshSettings();
      await reloadAfterWrite();
    } catch (err) {
      toast(err.message);
    } finally {
      saveModels.disabled = false;
    }
  });
  body.appendChild(models);
}

const PROFILE_LONG = new Set(["likes", "dislikes", "hyperfixations", "projects", "how", "notes"]);
const PROFILE_HINTS = {
  name: "the name to use",
  nickname: "what you actually want to be called",
  pronouns: "she/they, he/him, they/them",
  likes: "one per line",
  dislikes: "one per line",
  hyperfixations: "current obsessions, one per line",
  projects: "what you are building, one per line",
  how: "tone, length, pet peeves",
  notes: "anything else worth knowing",
};
const PROFILE_PLACEHOLDERS = {
  nickname: "what friends call you",
  pronouns: "she/her, he/him, they/them",
  likes: "cats, cassette tapes, jazz",
  dislikes: "being rushed",
  hyperfixations: "whatever you are obsessed with this month",
  projects: "the thing you are building",
  how: "short answers, no em dashes, ask before deleting",
  notes: "anything that does not fit above",
};

function renderProfilePane(body) {
  const profile = sheet.profile || {
    fields: {},
    labels: [],
    path: "User.md",
    chars: 0,
    max_chars: 6000,
  };
  const values = profile.fields || {};
  const labels = profile.labels && profile.labels.length
    ? profile.labels
    : Object.keys(PROFILE_HINTS).map((key) => [key, key, PROFILE_HINTS[key]]);
  const inputs = {};

  body.appendChild(
    el(
      "p",
      "lede",
      "Who the assistant is talking to. This card is appended to every persona prompt, so facts here follow you across voices."
    )
  );

  const head = el("div", "pf-head");
  const face = el("div", "pf-face", String(values.nickname || values.name || "you").slice(0, 1).toUpperCase());
  const idbox = el("div", "pf-id");
  idbox.appendChild(el("strong", null, values.nickname || values.name || "your profile"));
  idbox.appendChild(
    el("span", null, [values.pronouns, profile.path].filter(Boolean).join(" · "))
  );
  const chips = el("div", "pf-chips");
  head.append(face, idbox, chips);
  body.appendChild(head);

  const grid = el("div", "pf-grid");
  for (const [key, label, hint] of labels) {
    const long = PROFILE_LONG.has(key);
    const f = field(label, values[key] || "", {
      tag: long ? "textarea" : "input",
      rows: key === "notes" ? 5 : long ? 3 : 0,
      hint: hint || PROFILE_HINTS[key] || "",
      placeholder: PROFILE_PLACEHOLDERS[key] || "",
    });
    if (long) f.input.classList.add("soft");
    inputs[key] = f.input;
    const card = el("div", "pf-card" + (long || key === "pronouns" ? " wide" : ""));
    card.appendChild(f.wrap);
    grid.appendChild(card);
  }
  body.appendChild(grid);

  const paintChips = () => {
    clear(chips);
    const likes = inputs.likes ? inputs.likes.value : "";
    const items = likes
      .split(/\n/)
      .map((part) => part.trim())
      .filter(Boolean);
    for (const item of items.slice(0, 4)) {
      chips.appendChild(el("span", "chip", item));
    }
    if (items.length > 4) {
      const more = el("span", "chip more", `+${items.length - 4}`);
      more.title = items.slice(4).join(", ");
      chips.appendChild(more);
    }
  };
  if (inputs.likes) inputs.likes.addEventListener("input", paintChips);
  if (inputs.nickname) {
    inputs.nickname.addEventListener("input", () => {
      idbox.querySelector("strong").textContent = inputs.nickname.value.trim() || "your profile";
      face.textContent = (inputs.nickname.value.trim() || "you").slice(0, 1).toUpperCase();
    });
  }
  paintChips();

  const counter = el(
    "p",
    "hintline",
    `${profile.path} · ${profile.chars || 0} of ${profile.max_chars || 6000} characters`
  );
  body.appendChild(counter);

  const acts = el("div", "acts");
  const save = el("button", "act primary", "save profile");
  save.type = "button";
  acts.appendChild(save);
  const clearBtn = el("button", "act", "clear boxes");
  clearBtn.type = "button";
  acts.appendChild(clearBtn);
  body.appendChild(acts);

  save.addEventListener("click", async () => {
    save.disabled = true;
    const fields = {};
    for (const [key] of labels) fields[key] = inputs[key] ? inputs[key].value : "";
    try {
      const data = await api("/api/profile", {
        method: "PUT",
        body: { fields },
      });
      sheet.profile = data.profile;
      toast("profile saved");
      renderSheet();
    } catch (err) {
      toast(err.message);
    } finally {
      save.disabled = false;
    }
  });

  clearBtn.addEventListener("click", () => {
    for (const node of Object.values(inputs)) node.value = "";
    paintChips();
    if (inputs.nickname) {
      idbox.querySelector("strong").textContent = "your profile";
      face.textContent = "Y";
    }
    if (inputs.nickname) inputs.nickname.focus();
    else inputs[Object.keys(inputs)[0]]?.focus();
  });
}

// No webhook, or it failed: hand the note to GitHub instead. The server opens
// the browser (an app window cannot always open one itself), and the link stays
// on screen in case it could not.
function offerIssue(status, url) {
  const line = el("p", "hintline", "");
  const open = el("button", "act primary", "post it as a GitHub issue");
  open.type = "button";
  const link = el("a", "", "or open the link yourself");
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener";
  open.addEventListener("click", async () => {
    open.disabled = true;
    try {
      const data = await api("/api/feedback/issue", { method: "POST", body: { url } });
      line.textContent = data.opened
        ? "opened in your browser. press Submit new issue there to send it."
        : "could not open a browser here. use the link below.";
    } catch (err) {
      line.textContent = err.message;
    } finally {
      open.disabled = false;
    }
  });
  status.after(open, line, link);
}

function renderWindowPane(body) {
  const current = (state.settings && state.settings.ui && state.settings.ui.idle_minutes) ?? state.idleMinutes;
  body.appendChild(
    el(
      "p",
      "lede",
      "Leave the window alone for a while and it goes to the sleep screen: the orb and the persona, standing by. Any key or back to chat wakes it. It never sleeps while a reply is running or the mic is on."
    )
  );
  body.appendChild(el("h2", null, "Sleep screen"));
  const on = el("label", "check");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = current > 0;
  on.append(box, document.createTextNode(" go to sleep when idle"));
  body.appendChild(on);
  const minutes = field("Minutes untouched", current > 0 ? current : 5, {
    type: "number",
    hint: "1 to 240. Saved to [ui] idle_minutes in config.toml.",
  });
  minutes.input.min = "1";
  minutes.input.max = "240";
  minutes.input.step = "1";
  minutes.input.disabled = !box.checked;
  box.addEventListener("change", () => {
    minutes.input.disabled = !box.checked;
  });
  body.appendChild(minutes.wrap);

  const status = el("p", "hintline", "");
  const acts = el("div", "acts");
  const save = el("button", "act primary", "save");
  save.type = "button";
  const preview = el("button", "act", "try it now");
  preview.type = "button";
  preview.addEventListener("click", () => {
    closeSettings();
    state.asleep = true;
    openPresence();
  });
  acts.append(save, preview);
  body.append(acts, status);

  save.addEventListener("click", async () => {
    const value = box.checked ? Math.round(Number(minutes.input.value)) : 0;
    if (box.checked && !(value >= 1 && value <= 240)) {
      status.textContent = "pick 1 to 240 minutes.";
      minutes.input.focus();
      return;
    }
    save.disabled = true;
    try {
      state.settings = await api("/api/settings/ui", { method: "POST", body: { idle_minutes: value } });
      state.idleMinutes = value;
      noteActivity();
      status.textContent = value ? `sleeps after ${value} minute${value === 1 ? "" : "s"} untouched.` : "sleep screen off.";
    } catch (err) {
      status.textContent = err.message;
    } finally {
      save.disabled = false;
    }
  });
}

function renderFeedbackPane(body) {
  body.appendChild(
    el(
      "p",
      "lede",
      "Something broken, confusing, or missing? Write it here. The note is saved on this machine first, then sent to the maintainer if this build has a delivery address."
    )
  );

  const note = field("Your note", "", {
    tag: "textarea",
    rows: 8,
    hint: "What you were doing, what you expected, what happened. Screenshots help but are not required.",
    placeholder: "I clicked Safety and ...",
  });
  note.input.classList.add("big");
  body.appendChild(note.wrap);

  const contact = field("Contact (optional)", "", {
    placeholder: "email, Discord handle, anything",
    hint: "Only if you want an answer.",
  });
  body.appendChild(contact.wrap);

  const status = el("p", "hintline", "");
  const acts = el("div", "acts");
  const send = el("button", "act primary", "send feedback");
  send.type = "button";
  acts.appendChild(send);
  body.appendChild(acts);
  body.appendChild(status);

  const path = (state.settings && state.settings.paths && state.settings.paths.feedback) || "data/feedback";
  const cos = (state.settings && state.settings.feedback) || { webhook: false, pending: 0 };
  const where = el(
    "p",
    "hintline",
    cos.webhook
      ? `Notes are saved in ${path} and sent to the maintainer over ${cos.format}.`
      : cos.issues
        ? `Notes are saved in ${path}. This build has no direct delivery, so sending opens a pre-filled GitHub issue for you to submit.`
        : `Notes land in ${path} on this machine only. Set [feedback] webhook in config.toml to send them to the maintainer.`
  );
  body.appendChild(where);

  const reportRow = el("div", "acts");
  const reportBtn = el("button", "act", "copy error report");
  reportBtn.type = "button";
  reportBtn.title = "Version, system, setup and the last errors, with keys and names blanked out";
  reportBtn.addEventListener("click", copyReport);
  reportRow.appendChild(reportBtn);
  body.appendChild(reportRow);
  body.appendChild(
    el("p", "hintline", "Something broke? Copy the error report and paste it to whoever helps you. It has no keys, names or e-mail addresses in it.")
  );

  if (cos.pending > 0) {
    const queued = el("p", "hintline", `${cos.pending} earlier note${cos.pending === 1 ? " was" : "s were"} never sent.`);
    body.appendChild(queued);
    const retry = el("button", "act", "resend unsent notes");
    retry.type = "button";
    retry.addEventListener("click", async () => {
      retry.disabled = true;
      try {
        const data = await api("/api/feedback/flush", { method: "POST", body: {} });
        queued.textContent = data.total
          ? `${data.sent} of ${data.total} sent${data.error ? ` (${data.error})` : ""}.`
          : "nothing left to send.";
        if (data.sent === data.total) retry.remove();
      } catch (err) {
        queued.textContent = err.message;
      } finally {
        retry.disabled = false;
      }
    });
    body.appendChild(retry);
  }

  send.addEventListener("click", async () => {
    const text = note.input.value.trim();
    if (!text) {
      status.textContent = "write something first.";
      note.input.focus();
      return;
    }
    send.disabled = true;
    status.textContent = "saving...";
    try {
      const data = await api("/api/feedback", {
        method: "POST",
        body: {
          text,
          contact: contact.input.value,
          context: {
            session: state.sessionId || "",
            persona: state.persona || "",
            mode: state.mode || "",
            page: location.hash || "#",
          },
        },
      });
      note.input.value = "";
      contact.input.value = "";
      status.textContent = data.sent
        ? "saved and sent to the maintainer. thank you."
        : data.webhook
          ? `saved here, but it did not send: ${data.error || "unknown error"}.`
          : "saved here only. no webhook is set, so nothing left this machine.";
      if (!data.sent && data.issue_url) offerIssue(status, data.issue_url);
      toast("feedback saved");
    } catch (err) {
      status.textContent = err.message;
    } finally {
      send.disabled = false;
    }
  });
}

const SAFETY_DEFAULTS = {
  file_writes: "ask",
  shell: "ask",
  memory_writes: "ask",
  mcp: "ask",
  web: "allow",
  subagents: "allow",
  persona_switch: "allow",
  outside_workdir: "ask",
  dangerous_commands: "ask",
  shell_allow: [],
  shell_deny: [],
  protected_paths: [],
};

const SAFETY_PRESETS = {
  careful: {
    file_writes: "ask", shell: "ask", memory_writes: "ask", mcp: "ask", web: "allow",
    subagents: "ask", persona_switch: "allow", outside_workdir: "block", dangerous_commands: "block",
  },
  balanced: {
    file_writes: "allow", shell: "ask", memory_writes: "allow", mcp: "ask", web: "allow",
    subagents: "allow", persona_switch: "allow", outside_workdir: "ask", dangerous_commands: "ask",
  },
  trusting: {
    file_writes: "allow", shell: "allow", memory_writes: "allow", mcp: "allow", web: "allow",
    subagents: "allow", persona_switch: "allow", outside_workdir: "allow", dangerous_commands: "ask",
  },
};

function renderSafetyPane(body) {
  const safety = { ...SAFETY_DEFAULTS, ...((state.settings && state.settings.safety) || {}) };
  const draft = { ...safety };
  body.appendChild(
    el(
      "p",
      "lede",
      "What the gate stops for. ask waits for you, allow just does it, block refuses and tells the model why. Rules further down can only make a call stricter, except the shell allow list."
    )
  );

  const segs = [];
  function segRow(key, label, hint) {
    const row = el("div", "safety-row");
    const text = el("div", "safety-text");
    text.appendChild(el("div", "safety-label", label));
    text.appendChild(el("div", "hintline", hint));
    const seg = el("div", "seg");
    seg.setAttribute("role", "radiogroup");
    seg.setAttribute("aria-label", label);
    const paint = () => {
      for (const node of seg.querySelectorAll("button")) {
        const on = node.dataset.value === draft[key];
        node.classList.toggle("on", on);
        node.setAttribute("aria-checked", String(on));
      }
    };
    for (const value of ["ask", "allow", "block"]) {
      const button = el("button", "seg-btn", value);
      button.type = "button";
      button.dataset.value = value;
      button.setAttribute("role", "radio");
      button.addEventListener("click", () => {
        draft[key] = value;
        paint();
      });
      seg.appendChild(button);
    }
    paint();
    segs.push(paint);
    row.append(text, seg);
    return row;
  }

  body.appendChild(el("h2", null, "Presets"));
  const presets = el("div", "acts presets");
  for (const [name, values] of Object.entries(SAFETY_PRESETS)) {
    const button = el("button", "act", name);
    button.type = "button";
    button.addEventListener("click", () => {
      Object.assign(draft, values);
      for (const paint of segs) paint();
      toast(`${name} preset loaded, press save to keep it`);
    });
    presets.appendChild(button);
  }
  body.appendChild(presets);

  body.appendChild(el("h2", null, "Changes"));
  body.appendChild(segRow("file_writes", "File writes", "file.write, file.replace, file.multi_edit. Revert and /undo put these back"));
  body.appendChild(segRow("shell", "Shell commands", "shell.run in the session's working directory. Not undoable"));
  body.appendChild(segRow("memory_writes", "Memory changes", "memory.remember, memory.confirm, memory.forget"));
  body.appendChild(segRow("mcp", "MCP tools", "tools from [mcp.*] servers that are not marked read-only"));

  body.appendChild(el("h2", null, "Reaching out"));
  body.appendChild(segRow("web", "Web access", "web.search and web.fetch. Block keeps every turn offline"));
  body.appendChild(segRow("subagents", "Subagents", "agent.task, a helper with its own context (its tools are still gated)"));
  body.appendChild(segRow("persona_switch", "Persona hand-offs", "the model passing the turn to another persona"));

  body.appendChild(el("h2", null, "Extra checks"));
  body.appendChild(segRow("dangerous_commands", "Risky commands", "rm -rf, sudo, git push --force, git reset --hard, curl | sh, mkfs, dd, reboot... always asked one by one"));
  body.appendChild(segRow("outside_workdir", "Writes outside the project", "file writes outside the session's working directory"));

  function listField(key, label, hint, placeholder) {
    const f = field(label, (draft[key] || []).join("\n"), { tag: "textarea", rows: 4, hint, placeholder });
    f.input.classList.add("mono");
    f.input.addEventListener("input", () => {
      draft[key] = f.input.value.split("\n").map((line) => line.trim()).filter(Boolean);
    });
    return f.wrap;
  }
  body.appendChild(el("h2", null, "Shell rules"));
  body.appendChild(
    listField("shell_allow", "never ask for", "one pattern per line, * matches anything. Every part of a && ; | chain must match", "git status*\ngit diff*\npytest*\nmake test")
  );
  body.appendChild(
    listField("shell_deny", "always refuse", "one pattern per line. Any part of a chain that matches is enough", "npm publish*\ngit push*\ndocker system prune*")
  );
  body.appendChild(el("h2", null, "Protected paths"));
  body.appendChild(
    listField("protected_paths", "never write to", "folders or files, one per line. Hive's own config.toml is always protected", "~/Documents/taxes\n~/.config/hypr")
  );

  const acts = el("div", "acts");
  const save = el("button", "act primary", "save safety");
  save.type = "button";
  acts.appendChild(save);
  body.appendChild(acts);

  save.addEventListener("click", async () => {
    save.disabled = true;
    try {
      state.settings = await api("/api/settings/safety", { method: "POST", body: draft });
      toast("safety saved");
      renderSheet();
    } catch (err) {
      toast(err.message);
    } finally {
      save.disabled = false;
    }
  });
}

async function renderPhonePane(body) {
  body.appendChild(
    el(
      "p",
      "lede",
      "Check on Hive from your phone: what it is doing, approvals waiting for a yes, and the chat itself. The phone talks to a separate door on your network, and only phones you pair here can use it."
    )
  );
  const holder = el("div");
  body.appendChild(holder);
  let status;
  try {
    status = await api("/api/remote");
  } catch (err) {
    holder.appendChild(el("p", "hintline", err.message));
    return;
  }

  const row = el("div", "safety-row");
  const text = el("div", "safety-text");
  text.appendChild(el("div", "safety-label", "Phone app"));
  text.appendChild(
    el(
      "div",
      "hintline",
      status.listening
        ? `on, port ${status.port}`
        : status.error || (status.enabled ? "on, starts with the server" : "off")
    )
  );
  const toggle = el("button", "act" + (status.enabled ? "" : " primary"), status.enabled ? "turn off" : "turn on");
  toggle.type = "button";
  toggle.addEventListener("click", async () => {
    toggle.disabled = true;
    try {
      await api("/api/remote/enable", { method: "POST", body: { enabled: !status.enabled } });
      renderSheet();
    } catch (err) {
      toast(err.message);
      toggle.disabled = false;
    }
  });
  row.append(text, toggle);
  holder.appendChild(row);
  if (!status.enabled) {
    holder.appendChild(
      el("p", "hintline", "Get the Android app from the project's releases (hive-remote.apk), or open the address below in any phone browser once this is on.")
    );
    return;
  }

  holder.appendChild(el("h2", null, "Address"));
  if (!status.addresses.length) {
    holder.appendChild(el("p", "hintline", "No network address found. Is this computer online?"));
  }
  for (const address of status.addresses) {
    const line = el("div", "phone-addr");
    line.appendChild(el("span", "mono", address.url));
    line.appendChild(el("span", "chip", address.kind === "tailscale" ? "Tailscale, works anywhere" : "same Wi-Fi"));
    holder.appendChild(line);
  }

  holder.appendChild(el("h2", null, "Pair a phone"));
  const codeBox = el("div", "phone-code", "------");
  const make = el("button", "act primary", "show a pairing code");
  make.type = "button";
  let countdown = null;
  make.addEventListener("click", async () => {
    try {
      const data = await api("/api/remote/code", { method: "POST", body: {} });
      codeBox.textContent = data.code.replace(/(\d{3})(\d{3})/, "$1 $2");
      let left = data.expires_in;
      clearInterval(countdown);
      countdown = setInterval(() => {
        left -= 1;
        if (left <= 0 || !document.body.contains(codeBox)) {
          clearInterval(countdown);
          codeBox.textContent = "------";
          hint.textContent = "code expired";
        } else {
          hint.textContent = `type it in the app within ${Math.ceil(left / 60)} min. One use.`;
        }
      }, 1000);
    } catch (err) {
      toast(err.message);
    }
  });
  const hint = el("p", "hintline", "Open the app (or the address above), then type the code.");
  holder.append(codeBox, hint, make);

  holder.appendChild(el("h2", null, "Paired phones"));
  if (!status.devices.length) holder.appendChild(el("p", "hintline", "None yet."));
  for (const device of status.devices) {
    const line = el("div", "safety-row");
    const info = el("div", "safety-text");
    info.appendChild(el("div", "safety-label", device.name));
    info.appendChild(el("div", "hintline", `last seen ${new Date(device.last_seen * 1000).toLocaleString()}`));
    const revoke = el("button", "act", "unpair");
    revoke.type = "button";
    revoke.addEventListener("click", async () => {
      await api("/api/remote/revoke", { method: "POST", body: { device: device.id } });
      renderSheet();
    });
    line.append(info, revoke);
    holder.appendChild(line);
  }
}

const IMPORT_KINDS = {
  mcp: "MCP servers",
  provider: "Providers",
  command: "Slash commands",
  instructions: "Instructions",
  permissions: "Permissions",
};

async function renderImportPane(body) {
  body.appendChild(
    el(
      "p",
      "lede",
      "Bring over what you already set up in OpenCode or Claude Code. Nothing changes until you pick items and press import. Keys stay on this machine, in Hive's .env."
    )
  );
  const holder = el("div");
  holder.appendChild(el("p", "hintline", "looking in ~/.config/opencode, ~/.claude and ~/.claude.json..."));
  body.appendChild(holder);
  let items;
  try {
    items = (await api("/api/import")).items;
  } catch (err) {
    clear(holder);
    holder.appendChild(el("p", "hintline", `could not scan: ${err.message}`));
    return;
  }
  clear(holder);
  if (!items.length) {
    holder.appendChild(el("p", "hintline", "Found no OpenCode or Claude Code setup on this machine."));
    return;
  }
  const picked = new Set(items.filter((item) => item.status === "new").map((item) => item.id));
  for (const [kind, title] of Object.entries(IMPORT_KINDS)) {
    const group = items.filter((item) => item.kind === kind);
    if (!group.length) continue;
    holder.appendChild(el("h2", null, title));
    for (const item of group) {
      const row = el("label", "import-row" + (item.status === "new" ? "" : " off"));
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = picked.has(item.id);
      box.disabled = item.status !== "new";
      box.addEventListener("change", () => {
        if (box.checked) picked.add(item.id);
        else picked.delete(item.id);
      });
      const text = el("div", "import-text");
      const head = el("div", "import-head");
      head.appendChild(el("span", "import-name", item.name));
      head.appendChild(el("span", `chip import-src ${item.source}`, item.source === "claude" ? "Claude Code" : "OpenCode"));
      if (item.status !== "new") head.appendChild(el("span", "chip", item.status === "exists" ? "already in Hive" : "can't import"));
      text.appendChild(head);
      text.appendChild(el("div", "hintline mono", item.detail));
      if (item.note) text.appendChild(el("div", "hintline", item.note));
      row.append(box, text);
      holder.appendChild(row);
    }
  }
  const acts = el("div", "acts");
  const go = el("button", "act primary", "import selected");
  go.type = "button";
  acts.appendChild(go);
  holder.appendChild(acts);
  go.addEventListener("click", async () => {
    if (!picked.size) {
      toast("nothing selected");
      return;
    }
    go.disabled = true;
    try {
      const data = await api("/api/import", { method: "POST", body: { ids: [...picked] } });
      state.settings = data.settings;
      state.models = null; // providers may have changed
      const ok = data.results.filter((r) => r.ok).length;
      const failed = data.results.filter((r) => !r.ok);
      toast(failed.length ? `imported ${ok}, ${failed.length} failed: ${failed[0].message}` : `imported ${ok}`);
      renderSheet();
    } catch (err) {
      toast(err.message);
    } finally {
      go.disabled = false;
    }
  });
}

async function renderVoicePane(body) {
  const settings = state.settings;
  const pane = sheet.pane;
  body.appendChild(
    el(
      "p",
      "lede",
      "The mic button records from the default PipeWire source, then transcribes locally with whisper. Audio stays on this machine."
    )
  );

  let mic = null;
  try {
    mic = await api("/api/mic");
  } catch {
    /* the rest of the pane is still useful */
  }
  if (sheet.pane !== pane) return;  // the pane changed while we waited

  body.appendChild(el("h2", null, "Input"));
  const kv = el("dl", "kv");
  const pairs = [
    ["microphone", mic ? (mic.available ? "arecord ready" : "arecord missing") : "unknown"],
    ["model", settings.voice.stt_model],
    ["max length", `${settings.voice.max_seconds}s`],
    ["auto stop", settings.voice.auto_stop ? "on, stops when you stop talking" : "off, click to stop"],
    ["silence floor", String(settings.voice.silence_floor)],
    ["learn", "on, corrections and vocabulary land in the profile"],
  ];
  for (const [key, value] of pairs) {
    kv.appendChild(el("dt", null, key));
    kv.appendChild(el("dd", null, String(value)));
  }
  body.appendChild(kv);

  body.appendChild(el("h2", null, "Files"));
  const paths = el("dl", "kv");
  for (const [key, value] of [
    ["config", settings.paths.config],
    ["env", settings.paths.env],
    ["sessions", settings.paths.sessions],
  ]) {
    paths.appendChild(el("dt", null, key));
    paths.appendChild(el("dd", null, String(value)));
  }
  body.appendChild(paths);

  body.appendChild(
    el(
      "p",
      "note-line",
      "Recording details live in config.toml under [voice]. Personas and model keys are editable here."
    )
  );
}

/* -- wiring ------------------------------------------------------------ */

function bind() {
  sendBtn.addEventListener("click", send);
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      // Enter never stops a reply; only the Stop button or Esc twice do.
      if (state.busy && !input.value.trim()) return;
      send();
    }
  });
  input.addEventListener("input", () => {
    state.via = "text";
    autoGrow();
    updateSendButton();
  });

  micBtn.addEventListener("click", toggleMic);
  for (const button of modeBar.querySelectorAll("button")) {
    button.addEventListener("click", () => setMode(button.dataset.mode));
  }
  renderModes();
  $("#new-session").addEventListener("click", createSession);
  $("#toggle-rail").addEventListener("click", () => {
    $("#app").classList.toggle("rail-open");
  });

  $("#open-settings").addEventListener("click", () => openSettings());
  const openFeedback = $("#open-feedback");
  if (openFeedback) openFeedback.addEventListener("click", () => openSettings("feedback"));
  $("#close-settings").addEventListener("click", closeSettings);
  $("#scrim").addEventListener("click", closeSettings);
  for (const tab of document.querySelectorAll(".sheet-tab")) {
    tab.addEventListener("click", () => {
      sheet.pane = tab.dataset.pane;
      for (const other of document.querySelectorAll(".sheet-tab")) {
        other.classList.toggle("on", other === tab);
      }
      renderSheet();
    });
  }

  for (const tab of document.querySelectorAll(".tab")) {
    tab.addEventListener("click", () => selectTab(tab.dataset.tab));
  }
  $("#model-btn").addEventListener("click", (ev) => {
    ev.stopPropagation();
    if ($("#model-menu").hidden) openModelMenu();
    else closeModelMenu();
  });
  $("#model-filter").addEventListener("input", renderModelList);
  $("#model-filter").addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      ev.stopPropagation();
      closeModelMenu();
      $("#model-btn").focus();
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      const first = $("#model-list").querySelector(".model-opt");
      if (first) first.click();
    }
  });
  document.addEventListener("click", (ev) => {
    if (!ev.target.closest("#model-pick")) closeModelMenu();
  });
  const mini = $("#orb-mini");
  if (mini) {
    state.orbs.mini = makeOrb(mini.querySelector("canvas"), "low");
    mini.addEventListener("click", openPresence);
  }
  $("#presence-close").addEventListener("click", closePresence);
  $("#presence-mic").addEventListener("click", toggleMic);
  const strip = $("#todo-strip");
  if (strip) strip.addEventListener("click", () => selectTab("work"));

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !$("#sheet").hidden) {
      closeSettings();
      return;
    }
    if (ev.key === "Escape" && !$("#presence").hidden) {
      closePresence();
      return;
    }
    if (state.asleep && !ev.metaKey && !ev.ctrlKey && !ev.altKey) {
      // The key that wakes the window lands in the input box, not on the orb.
      wake();
      return;
    }
    // Esc twice stops a running reply. Other text fields (a rename box, the
    // model filter) keep their own Esc.
    if (ev.key === "Escape" && !ev.defaultPrevented) {
      const field = ev.target;
      const own = field && field !== input && (field.tagName === "INPUT" || field.tagName === "TEXTAREA");
      if (!own && onEscape()) {
        ev.preventDefault();
        return;
      }
    }
    if ((ev.metaKey || ev.ctrlKey) && ev.key === ".") {
      ev.preventDefault();
      if ($("#presence").hidden) openPresence();
      else closePresence();
      return;
    }
    if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
      ev.preventDefault();
      input.focus();
    }
  });

  document.addEventListener("click", (ev) => {
    const app = $("#app");
    if (!app.classList.contains("rail-open")) return;
    if (ev.target.closest(".rail") || ev.target.closest("#toggle-rail")) return;
    app.classList.remove("rail-open");
  });
}

// -- notices: update available, what's new, setup problems -------------

function dismissed(id) {
  try {
    return localStorage.getItem(`hive.notice.${id}`) === "1";
  } catch (err) {
    return false;
  }
}

function showNotice(id, text, actions = [], kind = "") {
  if (id && dismissed(id)) return null;
  const head = $(".stage-head");
  if (!head) return null;
  let bar = $(".notices");
  if (!bar) {
    bar = el("div", "notices");
    head.after(bar);
  }
  if (id) {
    for (const old of bar.querySelectorAll(".notice")) {
      if (old.dataset.notice === id) old.remove();
    }
  }
  const node = el("div", `notice ${kind}`.trim());
  if (id) node.dataset.notice = id;
  node.appendChild(el("span", "notice-text", text));
  const close = () => {
    node.remove();
    if (!bar.children.length) bar.remove();
  };
  for (const action of actions) {
    const button = el("button", "act-mini", action.label);
    button.type = "button";
    button.addEventListener("click", () => {
      if (action.run) action.run();
      if (action.close !== false) close();
    });
    node.appendChild(button);
  }
  const x = el("button", "notice-x", "×");
  x.type = "button";
  x.title = "Hide";
  x.setAttribute("aria-label", "Hide this note");
  x.addEventListener("click", () => {
    if (id) {
      try {
        localStorage.setItem(`hive.notice.${id}`, "1");
      } catch (err) {
        /* private mode: it just comes back next time */
      }
    }
    close();
  });
  node.appendChild(x);
  bar.appendChild(node);
  return node;
}

function showNotes(title, markdown, link) {
  const dialog = el("dialog", "notes-dialog");
  dialog.appendChild(el("h3", null, title));
  const notes = markdown || "No notes.";
  const body = window.renderMarkdown ? window.renderMarkdown(notes) : el("pre", null, notes);
  body.classList.add("notes-body");
  dialog.appendChild(body);
  const acts = el("div", "acts");
  if (link && /^https:\/\/github\.com\//.test(link)) {
    const open = el("a", "act", "open on GitHub");
    open.href = link;
    open.target = "_blank";
    open.rel = "noopener";
    acts.appendChild(open);
  }
  const ok = el("button", "act primary", "close");
  ok.type = "button";
  ok.addEventListener("click", () => dialog.close());
  acts.appendChild(ok);
  dialog.appendChild(acts);
  dialog.addEventListener("close", () => dialog.remove());
  document.body.appendChild(dialog);
  dialog.showModal();
}

async function checkForUpdate() {
  let data;
  try {
    data = await api("/api/update");
  } catch (err) {
    return;
  }
  if (!data || !data.available) return;
  showNotice(
    `update-${data.latest}`,
    `${data.name || data.latest} is out (you have ${data.current}).`,
    [
      { label: "update now", close: false, run: () => applyUpdate(data) },
      { label: "what's in it", close: false, run: () => showNotes(data.name || data.latest, data.notes, data.url) },
    ],
    "update"
  );
}

async function applyUpdate(data) {
  const ok = window.confirm(
    `Update to ${data.name || data.latest}?\n\nHive closes, updates and opens again by itself (about a minute). ` +
      "Your keys, settings, memory and personas are kept."
  );
  if (!ok) return;
  try {
    await api("/api/update/apply", { method: "POST" });
  } catch (err) {
    toast(err.message);
    return;
  }
  const cover = el("div", "update-cover");
  cover.appendChild(el("div", "update-title", `Updating to ${data.name || data.latest}`));
  const line = el("div", "update-line", "Hive is closing to update. It opens again by itself.");
  cover.appendChild(line);
  document.body.appendChild(cover);
  const started = Date.now();
  let wentDown = false;
  const poll = async () => {
    try {
      const response = await fetch("/api/state", { cache: "no-store" });
      if (response.ok && wentDown) {
        line.textContent = "Done. Reloading ...";
        setTimeout(() => location.reload(), 600);
        return;
      }
    } catch (err) {
      wentDown = true;
      line.textContent = "Updating ... (this window reloads when Hive is back)";
    }
    if (Date.now() - started > 5 * 60 * 1000) {
      line.textContent = `Hive has not come back yet. Start it the usual way; if the update failed, ${data.command} shows why.`;
      return;
    }
    setTimeout(poll, 1500);
  };
  setTimeout(poll, 1500);
}

async function checkWhatsNew(version) {
  let seen = null;
  try {
    seen = localStorage.getItem("hive.seenVersion");
    localStorage.setItem("hive.seenVersion", version);
  } catch (err) {
    return;
  }
  if (!seen || seen === version) return;
  let data;
  try {
    data = await api("/api/whatsnew");
  } catch (err) {
    return;
  }
  if (!data.notes) return;
  showNotice(null, `Updated to ${version}.`, [
    { label: "what's new", run: () => showNotes(`What's new in ${version}`, data.notes) },
  ]);
}

async function checkSetup() {
  let data;
  try {
    data = await api("/api/setup-check");
  } catch (err) {
    return;
  }
  for (const problem of (data.problems || []).slice(0, 3)) {
    const actions = problem.pane
      ? [{ label: "open settings", run: () => openSettings(problem.pane) }]
      : [];
    showNotice(null, `${problem.text} ${problem.fix}`, actions, "problem");
  }
}

async function copyReport() {
  try {
    const data = await api("/api/report");
    copyText(data.text);
    toast("report copied: paste it where you ask for help");
  } catch (err) {
    toast(`could not make the report: ${err.message}`);
  }
}

// -- notifications when the window is in the background ----------------

const baseTitle = document.title;
let titleTimer = null;

function windowAway() {
  return document.hidden || !document.hasFocus();
}

function askNotifyPermission() {
  if (!("Notification" in window) || Notification.permission !== "default") return;
  try {
    const asked = Notification.requestPermission();
    if (asked && asked.catch) asked.catch(() => {});
  } catch (err) {
    /* some webviews throw instead of asking */
  }
}

function chime() {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const now = ctx.currentTime;
    [660, 880].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      const start = now + i * 0.14;
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.12, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.25);
      osc.connect(gain).connect(ctx.destination);
      osc.start(start);
      osc.stop(start + 0.3);
    });
    setTimeout(() => ctx.close().catch(() => {}), 800);
  } catch (err) {
    /* no sound is fine */
  }
}

function notifyAway(title, body, urgent) {
  if (!windowAway()) return;
  if (urgent) chime();
  if ("Notification" in window && Notification.permission === "granted") {
    try {
      const note = new Notification(title, { body, tag: "hive", silent: !urgent });
      note.onclick = () => {
        window.focus();
        note.close();
      };
    } catch (err) {
      /* some webviews expose the API but refuse to show */
    }
  }
  clearInterval(titleTimer);
  let on = false;
  titleTimer = setInterval(() => {
    on = !on;
    document.title = on ? `● ${title}` : baseTitle;
  }, 1000);
}

function stopTitleFlash() {
  if (!titleTimer) return;
  clearInterval(titleTimer);
  titleTimer = null;
  document.title = baseTitle;
}

window.addEventListener("focus", stopTitleFlash);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) stopTitleFlash();
});

async function boot() {
  bind();
  startIdleWatch();
  api("/api/settings")
    .then((settings) => {
      if (!state.settings) state.settings = settings;
      if (settings.ui) state.idleMinutes = Number(settings.ui.idle_minutes) || 0;
    })
    .catch(() => {});
  try {
    const data = await api("/api/state");
    state.lastState = data;
    state.personas = data.personas;
    state.defaultPersona = data.default_persona || "hive";
    state.persona = data.default_persona;
    state.mode = data.mode || "code";
    state.workdir = data.workdir || "";
    renderModes();
    $("#model-name").textContent = data.model;
    $("#disk-stats").textContent = `${data.sessions.sessions} sessions`;
    renderPersonas();
    applyPalette(state.persona);
    await loadSessions();
    if (state.sessions.length) await openLatest();
    else await createSession();
    await loadPanel();
    if (location.hash === "#presence") openPresence();
    if (location.hash.startsWith("#settings")) {
      const pane = location.hash.split("/")[1];
      await openSettings(
        ["personas", "models", "profile", "safety", "voice", "window", "import", "phone", "feedback"].includes(pane)
          ? pane
          : "personas"
      );
    }
    input.focus();
    checkSetup();
    checkWhatsNew(data.version);
    checkForUpdate();
  } catch (err) {
    setStatus(`cannot reach the service: ${err.message}`, "error");
  }
}

boot();
