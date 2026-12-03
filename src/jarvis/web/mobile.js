/* Hive Remote: check on Hive from a phone.
 *
 * Served by the phone listener ([remote] in config.toml). Pairing trades the
 * 6-digit code from Hive's Settings for a device token, kept in localStorage.
 * Every API call carries it. Views: home (what is running, what is waiting for
 * a yes, recent sessions) and one session (messages, live progress, composer).
 *
 * Inside the Android app, `window.HiveApp` is a small native bridge: it gets
 * the token so its background watcher can post notifications, and it owns the
 * "alerts" switch. In a plain browser the page works without it.
 */

(function () {
  "use strict";

  const app = window.HiveApp || null;
  const S = {
    token: localStorage.getItem("hive.token") || "",
    personas: {},
    identity: null,
    activity: null,
    session: null,
    following: null, // job id being long-polled in the open session
    timer: null,
    orb: null,
    sending: false,
  };

  const $ = (sel) => document.querySelector(sel);
  const view = $("#view");

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function toast(text) {
    const box = $("#toast");
    box.textContent = text;
    box.hidden = false;
    clearTimeout(toast.t);
    toast.t = setTimeout(() => (box.hidden = true), 2600);
  }

  function ago(when) {
    let ms = typeof when === "number" ? (when < 1e12 ? when * 1000 : when) : Date.parse(when);
    if (!ms) return "";
    const s = Math.max(0, (Date.now() - ms) / 1000);
    if (s < 60) return "now";
    if (s < 3600) return `${Math.floor(s / 60)}m`;
    if (s < 86400) return `${Math.floor(s / 3600)}h`;
    return `${Math.floor(s / 86400)}d`;
  }

  function accent(key) {
    const persona = S.personas[key];
    return (persona && persona.palette && persona.palette.accent) || "#f0b172";
  }

  class AuthError extends Error {}

  async function api(path, opts = {}) {
    const headers = { Accept: "application/json" };
    if (S.token) headers.Authorization = `Bearer ${S.token}`;
    let body;
    if (opts.body !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.body);
    }
    const response = await fetch(path, { method: opts.method || "GET", headers, body, cache: "no-store" });
    let data = {};
    try {
      data = await response.json();
    } catch (_) {
      /* empty body */
    }
    if (response.status === 401) throw new AuthError(data.error || "pair this phone again");
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    return data;
  }

  function setSub(text, kind) {
    const sub = $("#bar-sub");
    sub.textContent = text;
    sub.className = "bar-sub" + (kind ? ` ${kind}` : "");
  }

  function setOrb(mood, persona) {
    if (!S.orb && window.HiveOrb) {
      S.orb = new window.HiveOrb($("#mini-orb"), { detail: "low" });
    }
    if (!S.orb) return;
    const p = S.personas[persona] || S.personas.hive;
    if (p && p.palette) S.orb.setPalette(p.palette);
    S.orb.setState(mood);
  }

  function unpair(message) {
    S.token = "";
    localStorage.removeItem("hive.token");
    if (app && app.setAuth) app.setAuth(location.origin, "");
    stopTimer();
    renderPair(message);
  }

  function stopTimer() {
    clearTimeout(S.timer);
    S.timer = null;
  }

  function handle(err) {
    if (err instanceof AuthError) unpair(err.message);
    else setSub(err.message || "Hive is not answering", "bad");
  }

  // -- pairing ----------------------------------------------------------

  function renderPair(message) {
    document.body.classList.remove("in-session");
    $("#composer").hidden = true;
    $("#back").hidden = true;
    $("#new-session").hidden = true;
    $("#bar-title").textContent = "HIVE";
    setSub("not paired");
    view.replaceChildren();
    const box = el("div", "pair");
    const canvas = el("canvas");
    canvas.width = 160;
    canvas.height = 160;
    box.appendChild(canvas);
    if (window.HiveOrb) new window.HiveOrb(canvas, { detail: "low" }).setState("idle");
    box.appendChild(el("h1", null, "HIVE"));
    box.appendChild(
      el("p", null, message || "On your computer, open Hive, then Settings, Phone, and turn the phone app on. Type the code it shows.")
    );
    const code = el("input", "code");
    code.inputMode = "numeric";
    code.autocomplete = "one-time-code";
    code.maxLength = 6;
    code.placeholder = "000000";
    const name = el("input");
    name.placeholder = "name for this phone";
    name.value = localStorage.getItem("hive.device") || "my phone";
    const go = el("button", "primary", "Pair");
    go.type = "button";
    box.append(code, name, go);
    view.appendChild(box);
    code.focus();
    const submit = async () => {
      go.disabled = true;
      try {
        const data = await api("/api/pair", { method: "POST", body: { code: code.value, name: name.value } });
        S.token = data.token;
        localStorage.setItem("hive.token", data.token);
        localStorage.setItem("hive.device", name.value);
        if (app && app.setAuth) app.setAuth(location.origin, data.token);
        toast("paired");
        await boot();
      } catch (err) {
        toast(err.message);
      } finally {
        go.disabled = false;
      }
    };
    go.addEventListener("click", submit);
    code.addEventListener("input", () => {
      code.value = code.value.replace(/\D/g, "").slice(0, 6);
      if (code.value.length === 6) submit();
    });
  }

  // -- approvals --------------------------------------------------------

  function approvalCard(job, approval, after) {
    const box = el("div", "approval");
    const head = el("div", "approval-head");
    head.append("Wants to run ", el("b", null, approval.name), ` (${approval.risk})`);
    box.appendChild(head);
    const args = Object.entries(approval.args || {})
      .map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`)
      .join("\n");
    if (args) box.appendChild(el("pre", "approval-args", args));
    const acts = el("div", "approval-acts");
    for (const [decision, label, cls] of [
      ["yes", "Allow once", "yes"],
      ["always", "Always", ""],
      ["no", "Deny", "no"],
    ]) {
      const button = el("button", cls, label);
      button.type = "button";
      button.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        for (const b of acts.querySelectorAll("button")) b.disabled = true;
        try {
          await api(`/api/jobs/${job}/approval`, { method: "POST", body: { decision } });
          box.replaceChildren(el("div", "approval-head", decision === "no" ? "Denied." : "Allowed."));
          if (after) after();
        } catch (err) {
          toast(err.message);
          for (const b of acts.querySelectorAll("button")) b.disabled = false;
        }
      });
      acts.appendChild(button);
    }
    box.appendChild(acts);
    return box;
  }

  // -- home -------------------------------------------------------------

  async function loadHome() {
    stopTimer();
    try {
      S.activity = await api("/api/remote/activity");
      if (location.hash === "" || location.hash === "#") renderHome();
      const busy = S.activity.running.length;
      const waiting = S.activity.running.filter((r) => r.approval).length;
      setSub(waiting ? `${waiting} waiting for you` : busy ? `${busy} working` : "connected", busy ? "live" : "");
      setOrb(waiting ? "listening" : busy ? "thinking" : "idle", busy ? S.activity.running[0].persona : "hive");
    } catch (err) {
      handle(err);
      if (err instanceof AuthError) return;
    }
    S.timer = setTimeout(loadHome, document.hidden ? 15000 : 4000);
  }

  function renderHome() {
    document.body.classList.remove("in-session");
    $("#composer").hidden = true;
    $("#back").hidden = true;
    $("#new-session").hidden = false;
    $("#bar-title").textContent = (S.identity && S.identity.name) || "HIVE";
    const data = S.activity || { running: [], finished: [], sessions: [] };
    const scroll = window.scrollY;
    view.replaceChildren();

    view.appendChild(el("div", "label", "Working now"));
    if (!data.running.length) view.appendChild(el("div", "empty", "Nothing running. Hive is idle."));
    for (const run of data.running) {
      const card = el("div", "card live");
      const top = el("div", "card-top");
      const dot = el("span", "dot pulse");
      dot.style.background = accent(run.persona);
      top.append(dot, el("span", "card-title", run.title), el("span", "card-when", ago(run.started)));
      card.append(top, el("div", "card-doing", run.doing));
      if (run.approval) card.appendChild(approvalCard(run.job, run.approval, () => setTimeout(loadHome, 300)));
      card.addEventListener("click", () => (location.hash = `#s/${run.session}`));
      view.appendChild(card);
    }

    if (data.finished.length) {
      view.appendChild(el("div", "label", "Just finished"));
      for (const done of data.finished.slice(0, 4)) {
        const card = el("button", "card");
        card.type = "button";
        const top = el("div", "card-top");
        const dot = el("span", "dot");
        dot.style.background = done.status === "done" ? "var(--ok)" : "var(--danger)";
        top.append(dot, el("span", "card-title", done.title), el("span", "card-when", ago(done.started)));
        card.appendChild(top);
        const text = done.status === "done" ? done.reply : done.error || done.status;
        if (text) card.appendChild(el("div", "card-preview" + (done.status === "done" ? "" : " bad"), text));
        card.addEventListener("click", () => (location.hash = `#s/${done.session}`));
        view.appendChild(card);
      }
    }

    view.appendChild(el("div", "label", "Sessions"));
    if (!data.sessions.length) view.appendChild(el("div", "empty", "No sessions yet. Tap ＋ to start one."));
    for (const row of data.sessions) {
      const card = el("button", "card");
      card.type = "button";
      const top = el("div", "card-top");
      const dot = el("span", "dot");
      dot.style.background = accent(row.persona);
      top.append(dot, el("span", "card-title", row.title), el("span", "card-when", ago(row.updated_at)));
      card.appendChild(top);
      if (row.preview) card.appendChild(el("div", "card-preview", row.preview));
      card.addEventListener("click", () => (location.hash = `#s/${row.id}`));
      view.appendChild(card);
    }

    view.appendChild(el("div", "label", "This phone"));
    if (app && app.setWatch) {
      const row = el("label", "row");
      const text = el("div");
      text.append("Alerts in the background");
      text.appendChild(el("small", null, "A notification when Hive needs a yes or finishes a turn."));
      const sw = el("span", "switch");
      const input = el("input");
      input.type = "checkbox";
      input.checked = !!(app.isWatching && app.isWatching());
      input.addEventListener("change", () => app.setWatch(input.checked));
      sw.append(input, el("span"));
      row.append(text, sw);
      view.appendChild(row);
    }
    const out = el("button", "link-btn", "Unpair this phone");
    out.type = "button";
    out.addEventListener("click", () => {
      if (confirm("Unpair this phone? You will need a new code from Hive.")) unpair("Unpaired. Pair again with a new code.");
    });
    view.appendChild(out);
    if (app && app.changeServer) {
      const change = el("button", "link-btn", "Connect to a different computer");
      change.type = "button";
      change.addEventListener("click", () => app.changeServer());
      view.appendChild(change);
    }
    window.scrollTo(0, scroll);
  }

  // -- a session --------------------------------------------------------

  function messageNode(msg) {
    if (msg.role === "user") {
      const wrap = el("div", "msg user");
      wrap.appendChild(el("div", "bubble", msg.content));
      return wrap;
    }
    const wrap = el("div", "msg assistant");
    const persona = S.personas[msg.persona];
    const who = el("div", "who", persona ? persona.name : msg.persona || "hive");
    who.style.color = accent(msg.persona);
    wrap.appendChild(who);
    const work = Array.isArray(msg.work) ? msg.work : [];
    if (work.length) {
      const tools = work.map((w) => w.name || w.tool).filter(Boolean);
      wrap.appendChild(el("div", "work", `${work.length} step${work.length === 1 ? "" : "s"}: ${[...new Set(tools)].slice(0, 5).join(", ")}`));
    }
    wrap.appendChild(window.renderMarkdown ? window.renderMarkdown(msg.content || "") : el("div", null, msg.content));
    return wrap;
  }

  async function openSession(id) {
    stopTimer();
    S.following = null;
    document.body.classList.add("in-session");
    $("#composer").hidden = false;
    $("#back").hidden = false;
    $("#new-session").hidden = true;
    view.replaceChildren(el("div", "empty", "loading…"));
    try {
      const data = await api(`/api/sessions/${id}`);
      S.session = data.session;
      $("#bar-title").textContent = data.session.title || "New session";
      view.replaceChildren();
      for (const msg of data.messages) view.appendChild(messageNode(msg));
      if (!data.messages.length) view.appendChild(el("div", "empty", "Say something to start."));
      setOrb("idle", data.session.persona);
      setSub(data.session.persona || "hive");
      window.scrollTo(0, document.body.scrollHeight);
      watchSession(id);
    } catch (err) {
      handle(err);
    }
  }

  async function watchSession(id) {
    // Pick up a turn started on the computer, too.
    if (location.hash !== `#s/${id}`) return;
    try {
      const act = await api("/api/remote/activity");
      const run = act.running.find((r) => r.session === id);
      if (run && S.following !== run.job) follow(run.job, id);
    } catch (err) {
      handle(err);
    }
    S.timer = setTimeout(() => watchSession(id), document.hidden ? 15000 : 5000);
  }

  async function follow(job, id) {
    S.following = job;
    let after = 0;
    let line = el("div", "live-line", "thinking");
    view.appendChild(line);
    setSub("working", "live");
    setOrb("thinking", S.session && S.session.persona);
    window.scrollTo(0, document.body.scrollHeight);
    while (S.following === job && location.hash === `#s/${id}`) {
      let data;
      try {
        data = await api(`/api/jobs/${job}?after=${after}&wait=20`);
      } catch (err) {
        handle(err);
        await new Promise((r) => setTimeout(r, 3000));
        continue;
      }
      for (const event of data.events) {
        after = event.seq;
        if (event.type === "status") line.textContent = event.text;
        else if (event.type === "tool") line.textContent = `${event.name} ${event.detail || ""}`.trim();
        else if (event.type === "user" && event.message && !view.querySelector(`[data-mid="${event.message.id}"]`)) {
          const node = messageNode(event.message);
          node.dataset.mid = event.message.id;
          if (!view.querySelector(".msg.user.pending")) view.insertBefore(node, line);
        } else if (event.type === "approval") {
          view.insertBefore(approvalCard(job, event), line);
          setSub("waiting for you", "live");
          setOrb("listening", S.session && S.session.persona);
        } else if (event.type === "reply") {
          view.insertBefore(messageNode({ role: "assistant", content: event.text, persona: event.persona, work: event.work }), line);
          setOrb("speaking", event.persona);
        } else if (event.type === "error") {
          toast(event.error || "the turn failed");
        }
      }
      window.scrollTo(0, document.body.scrollHeight);
      if (data.status !== "running") {
        if (data.status === "error") toast(data.error || "the turn failed");
        break;
      }
    }
    line.remove();
    if (S.following === job) S.following = null;
    for (const pending of view.querySelectorAll(".msg.user.pending")) pending.classList.remove("pending");
    setSub(S.session ? S.session.persona || "hive" : "connected");
    setOrb("idle", S.session && S.session.persona);
  }

  async function send(text) {
    if (!S.session || S.sending) return;
    S.sending = true;
    $("#send").disabled = true;
    const mine = messageNode({ role: "user", content: text });
    mine.classList.add("pending");
    const empty = view.querySelector(".empty");
    if (empty) empty.remove();
    view.appendChild(mine);
    window.scrollTo(0, document.body.scrollHeight);
    try {
      const data = await api(`/api/sessions/${S.session.id}/messages`, { method: "POST", body: { text } });
      follow(data.job, S.session.id);
    } catch (err) {
      mine.remove();
      $("#input").value = text;
      handle(err);
    } finally {
      S.sending = false;
      $("#send").disabled = false;
    }
  }

  // -- wiring -----------------------------------------------------------

  function route() {
    if (!S.token) return renderPair();
    const match = /^#s\/([\w-]+)$/.exec(location.hash);
    if (match) openSession(match[1]);
    else {
      S.following = null;
      renderHome();
      loadHome();
    }
  }

  async function boot() {
    if (!S.token) return renderPair();
    if (app && app.setAuth) app.setAuth(location.origin, S.token);
    try {
      const state = await api("/api/state");
      S.identity = state.identity;
      for (const p of state.personas || []) S.personas[p.key] = p;
    } catch (err) {
      handle(err);
      if (err instanceof AuthError) return;
    }
    route();
  }

  $("#back").addEventListener("click", () => {
    if (history.length > 1) history.back();
    else location.hash = "";
  });
  $("#new-session").addEventListener("click", async () => {
    try {
      const data = await api("/api/sessions", { method: "POST", body: {} });
      location.hash = `#s/${data.session.id}`;
    } catch (err) {
      handle(err);
    }
  });
  const input = $("#input");
  input.addEventListener("input", () => {
    input.style.height = "auto";
    input.style.height = `${Math.min(input.scrollHeight, 140)}px`;
  });
  $("#composer").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    input.style.height = "auto";
    send(text);
  });
  window.addEventListener("hashchange", () => S.token && route());
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && S.token && !location.hash) loadHome();
  });
  // The Android app calls this when it comes back to the front.
  window.hiveResume = () => S.token && route();

  boot();
})();
