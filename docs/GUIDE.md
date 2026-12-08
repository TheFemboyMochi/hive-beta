# H.I.V.E.

**H**ybrid **I**ntelligent **V**irtual **E**ntities. A personal voice-first
assistant: text and voice input, tool use, memory, and a local window.
No text to speech.

The name is a config field, not a hard-coded string. `[identity] name` in
`config.toml` says "H.I.V.E."; change it and the whole app follows. The Python
package is still called `jarvis`, because renaming a module mid-build breaks more
than it wins.

## Run

```
make setup          # once: creates .venv
cp .env.example .env   # then paste your key
make text           # text REPL
make voice          # voice first: Enter records, Enter again stops
make serve          # the window, on http://127.0.0.1:8777
make test           # unittest suite, no network
```

`/exit`, `/quit`, or Ctrl-D leaves the REPL.

## Config

- `config.toml`: identity, brain endpoint, model roles, router mode, personas, memory,
  diary, server bind/port, voice, logging.
- `.env`: `RUNCOMPUTER_API_KEY`, `100MILIONSEEK_API_KEY`. Never committed (`API_KEY` is in `.gitignore`).

Model roles in `[models]`. A name written `provider/model` picks that provider; a plain
name uses `default_provider`:

| Role | What it does | Default |
|---|---|---|
| `reasoner` | answers normal turns | `100milionseek/deepseek-v4.1-flash-free` |
| `router` | classifies unusual turns in `auto`/`model` mode | `100milionseek/deepseek-v4.1-flash-free` |
| `coder` | code, debugging, refactoring, scripts | empty, falls back to the reasoner |
| `subagent` | complex non-code turns | empty, set to Claude when you get it |

`[router] mode`:

- `auto` (default): heuristics first, ask the router model only when the turn is ambiguous.
- `model`: always ask the router model.
- `heuristic`: never call the router model.
- `off`: single reasoner, no routing.

## Commands

- `/talk` record one utterance. It stops when you stop talking (1.2 s of quiet) or on
  Ctrl+C; `[voice] auto_stop = false` brings back the second Enter.
- `/ear <file.wav>` transcribe a file and run the turn. Debug path for when the mic is quiet.
  Voice transcripts pause on an editable line before being sent: Enter sends them as-is,
  backspace fixes them, `/cancel` discards them.
- `/level` 2-second mic check: prints the peak level and whether it counts as audible.
- `/persona [name]` list the loaded personas, or switch the active one immediately.
- `/memory` show what is stored: open facts, closed facts, session count, and the facts themselves.
  Subcommands: `proposed`, `confirm <id>`, `drop <id>`, `export [path]`, `wipe`.
- `/journal` the diary: day count, entry count, week count, today's file.
  Subcommands: `today` (today's lines), `stats`, `roll` (condense finished weeks now).
- `/fix <heard> => <meant>` teach the ear a correction, e.g. `/fix kwo ra => Quorra`.
- `/words` show what the ear has learned about your voice, and where it is stored.
- `/img <path> [question]` ask about an image on disk (png, jpg, webp, gif).
- `/terms <word>` add a name to `terms.txt`: autocorrect leaves it alone and the ear is biased toward it.
- `/cd <dir>`, `/mode <chat|write|code>`, `/undo`, `/changes`, `/todo`,
  `/compact`, `/commands`, `/mcp`: the coding commands, see "Coding like OpenCode".
- `/init`, `/review` and any custom command: expanded into a prompt and sent.
- `/help` list commands. `/exit` leave.

## Personas

H.I.V.E. is the hub, not one personality. Models, memory, tools, permissions and
logs are shared; a persona only changes the voice on top. A fresh install has
one persona, `hive`, the neutral default. Add your own in Settings, Personas, or
as two files and no code:

```toml
# personas/sage.toml
name = "Sage"
short = "sage"
description = "calm, careful explanations"
prompt = "sage.md"
aliases = ["sage"]
# model = "anthropic/claude-opus-5-5"   # optional: always answer on this model

[palette]   # optional: the window and the orb take these colours
accent = "#9fd3a8"
core = "#e3ffe8"
ring = "#4fb36a"
spark = "#f2fff5"
```

`personas/sage.md` holds the prompt. `{{NAME}}`, `{{APP}}` and `{{USER}}` are
filled in. `[personas] default` picks the starting voice.

With more than one persona, switching keeps the same conversation and memory:

1. `/persona sage`
2. `@sage do this`, `hey Sage, plan my day`, `switch to sage`
3. A persona hands the turn over itself with the `persona.switch` tool, and the
   new voice answers that same turn.

With `[personas] auto = true` (the default) an unaddressed message can also pick
a voice by itself. Any failure leaves the current voice alone, and an explicit
`@name`, `/persona`, or greeting always wins. `auto = false` turns it off.

## Feedback

The window has a `send feedback` button in the rail and a Feedback tab in the
gear sheet. A note is written to `data/feedback/<timestamp>-<hex>.json` first,
then POSTed to `[feedback] webhook` if one is set. A failed webhook never loses
the note: the file keeps `"sent": false`, the pane says what happened, and a
`resend unsent notes` button retries the queue, so a webhook added or fixed
later still delivers the notes written before it worked. The JSON holds the
text, an optional contact, the version, a timestamp and a small context object
(session, persona, mode, page).

That is the whole answer to "someone else runs this, how do I get their notes":
the delivery address lives in the copy of `config.toml` you hand out, so their
Hive posts to your channel and also keeps a local copy. `format` is picked from
the URL and can be forced:

| webhook | body |
| --- | --- |
| `https://discord.com/api/webhooks/...` | `{"content": ...}`, no mentions parsed |
| `https://ntfy.sh/<topic>` | plain text plus a `Title` header, pushes to a phone |
| anything else | the raw JSON note, for your own endpoint |

A Discord webhook is the cheapest thing that works: free, instant, readable on a
phone. It is also a write-capable secret, so anyone who reads the tester's
`config.toml` can post to that channel; rotating the webhook after the beta ends
is the fix. A tiny Cloudflare Worker in front of it hides the secret and gives
you fields and dedupe. SMTP works but means a mailbox password on every tester
machine, so it is the last choice.

## Profile

`User.md` in the repo root is who the assistant is talking to, kept apart from who
it is. Every persona prompt gets it appended under `About the user`, capped at
6000 characters, so facts about you follow the voice instead of being copied
into three prompt files. Empty or missing means nothing is injected.

Edit it in the gear sheet under Profile. It is a set of boxes, not one blob:
name, nickname, pronouns, likes, dislikes, hyperfixations, projects, how to
answer, and notes. One `## Heading` per box on disk, so the file stays readable
and hand-editable. A file with no known headings is read as notes, which keeps
an older freeform profile working. Every save copies the previous file to
`User.md.bak` before writing, so clearing the boxes and saving is recoverable.
The terminal and the window read the same file, and a save takes effect on the
next turn without a restart. The settings `Paths` list shows where it lives.

## Modes

Three modes, one switch above the composer, stored on the session:

| mode | files | shell | for |
| --- | --- | --- | --- |
| Chat | read, list, search | no | conversation, questions, "look at this" |
| Write | read and edit | no | docs, notes, READMEs, fiction, UI copy |
| Code | read, edit, run | yes, gated | repos, tests, builds, refactors |

`[tools] mode` in `config.toml` picks what a new session starts in. The mode does
two things: it appends a short paragraph to the system prompt, and it filters the
tool list the model is offered. Chat never sees `file.write` or `shell.run`, so it
cannot be talked into them, and `Registry.dispatch` refuses a hidden tool even if
the model hallucinates the name. Writes and commands still stop at the permission
gate; the mode narrows what is possible, it does not grant consent.

File skills are `file.read` (numbered lines, paged), `file.list` (dirs and globs),
`file.glob` (find files by pattern, newest first, honours `.gitignore`),
`file.search` (ripgrep, with context lines, case folding and files-only),
`file.write`, `file.replace` (exact text, one match unless `replace_all`),
`file.multi_edit` (several replacements in one file, all or nothing) and
`shell.run`. Every path resolves inside `[tools] roots` (`["~"]` by default);
anything outside is refused, and obvious secrets such as `.env`, `~/.ssh` and
`*.pem` are never opened. Reads cap at 512 KB, outputs at 12000 characters,
commands at 600 seconds (60 by default).

## Coding like OpenCode

Code mode is built to work on a project the way OpenCode does, plus the things
only Hive has (voice, memory, personas).

- **Working directory.** Every session has one, shown in the header (click to
  change) and set with `/cd <dir>`. Relative paths, `shell.run` and `file.glob`
  start there. `./hive` passes the directory you launched it from, so
  `cd ~/code/thing && ~/Hive/hive` opens new sessions in `thing`. `--dir` does
  the same for `python -m jarvis`, and `[tools] workdir` sets a fixed default.
- **Project instructions.** `AGENTS.md` (or `CLAUDE.md`, or `HIVE.md`) in the
  working directory and every parent up to home is added to the system
  prompt, outermost first, along with `~/.config/hive/AGENTS.md`. `/init` writes
  one for the current project.
- **Undo that touches the disk.** Every file tool snapshots a file before its
  first change in a turn (`data/snapshots.db`). Revert on a message, or `/undo`
  for the newest turn, removes the messages *and* puts every file back; files
  the turn created are deleted. The Work tab shows each changed file with its
  diff. Changes made by `shell.run` are not tracked, and revert says so when a
  reverted turn ran commands. Revert with `{"files": false}` keeps the disk.
- **Diagnostics after every write.** The written file is checked with what is
  installed: Python's compiler plus `ruff` if present, `node --check`,
  `bash -n`, the JSON and TOML parsers, `gofmt`, `php -l`, `ruby -c`. Problems
  come back in the same tool result so the model fixes them before it answers.
  Add or override per extension under `[diagnostics.commands]`.
- **Todos.** `todo.write` keeps a plan for multi-step work. Open items stay in
  the system prompt across compaction, show as a strip above the composer, and
  are stored with the session. `/todo` shows them.
- **Subagents.** `agent.task` runs a job in a fresh context and returns only the
  report: `explore` is read-only, `general` gets the parent's tools (still gated,
  still snapshotted). Parallel calls run concurrently. The model is
  `[models] subagent`, else `coder`, else `reasoner`.
- **Bigger budgets in Code mode.** `code_tool_rounds` / `code_tool_calls`
  (24/40) replace the chat budget of 4/3, which was cutting real work short.
- **Context management.** Inside a turn, old tool outputs are pruned once the
  window passes 70% of `[brain] context_tokens`. Between turns, finished tool
  traffic is dropped (only the answers stay, as in a reopened session), and
  history is folded into the digest early when it passes 75%. `/compact` folds
  it now.
- **Custom slash commands.** A markdown file is a command: `/name args`. Hive
  reads `commands/`, `~/.config/hive/commands/`, and in the project
  `.hive/commands/`, `.opencode/command/` and `.claude/commands/`, so existing
  OpenCode and Claude Code commands just work. Front matter sets `description`
  and `mode`; the body can use `$ARGUMENTS`, `$1`..`$9` and `@file` (inlined).
  Built in: `/init`, `/review`.
- **MCP servers.** Each `[mcp.<name>]` table starts a local server over stdio;
  its tools become `mcp.<name>.<tool>`. Read-only tools work in any mode, the
  rest need Code mode and pass the gate under `[safety] mcp`. `/mcp` and the
  Work tab show status. Remote (HTTP) servers need a stdio bridge for now.

In the window, `/undo`, `/compact`, `/cd <dir>`, `/todo` and `/changes` run
locally; any other `/name` is sent to the service and expanded there.

Every coding turn ends with a report, not a bare tool count. The mode prompt
asks for one, Code mode gives the model 8192 output tokens (`[brain]
code_output_tokens`) so reasoning does not eat the answer, and if the model
still stops without writing anything, one extra tool-free call asks for the
outcome, files changed, how to run it, checks and what is left.

## Importing from OpenCode or Claude Code

Settings, Import scans `~/.config/opencode`, `~/.claude` and `~/.claude.json`
(and `opencode.json` / `.mcp.json` in the working directory) and lists what it
can bring over. Nothing changes until you tick items and press import:

- local (stdio) MCP servers, with their environment. `{env:NAME}` and
  `${NAME}` keep reading your environment. Remote MCP servers are listed but not
  supported yet.
- OpenCode providers with a `baseURL`. Keys go to `.env`, never config.toml.
- Claude Code's `ANTHROPIC_BASE_URL` as an Anthropic provider.
- custom slash commands, copied to `~/.config/hive/commands`.
- `~/.claude/CLAUDE.md` or `~/.config/opencode/AGENTS.md`, as `~/.config/hive/AGENTS.md`.
  Hive never reads another tool's global file on its own: OpenCode's is often a
  whole persona, and it would sit on top of Hive's.
- Claude Code `Bash(...)` allow and deny rules, as Safety shell patterns.

Items already in Hive are marked and skipped, so importing twice is harmless.

## Claude

Hive can talk to Claude through Anthropic's own API, next to the
OpenAI-compatible providers.

1. `.venv/bin/pip install anthropic`
2. Sign in with `ant auth login`, or put `ANTHROPIC_API_KEY=...` in `.env`.
3. Choose any `claude-*` model in the model menu next to Chat / Write / Code,
   or give a persona `model = "anthropic/claude-opus-5-5"` so it always answers
   on Claude.

Claude keeps its reasoning between tool calls inside a turn, gets room to think
(at least 16k output tokens), and refusals fall back server-side.

### Claude on a claude.ai subscription (Claude Code)

No API credits? If Claude Code is installed and signed in on this computer
(`claude` works in a terminal), the built-in **Claude Code (subscription)**
source runs it in print mode (`claude -p`), so replies come out of your
claude.ai plan's usage. Hive never reads or copies Claude Code's login.

- Pick `claude-code/default` (or `/sonnet`, `/opus`, `/haiku`) in the model
  menu, or give a persona `model = "claude-code/default"`.
- Only a Claude subscription and no other key? Settings, Models, Claude Code
  (subscription), *make default*. Everything then runs on it, including
  summaries; model names Claude Code does not know fall back to your plan's
  default model.

Claude Code does the work with its own tools, in the session's folder:

- Chat and Write mode: read-only. Edits and commands are switched off.
- Code mode: edits follow Settings, Safety, *file writes*, and commands follow
  *shell*. Only *allow* lets it act. Nothing can stop to ask mid-run, so
  anything that would have asked is denied and listed under the reply.
- `bypassPermissions` is never used, and every `ANTHROPIC_*` and `CLAUDE_*`
  variable (except `CLAUDE_CONFIG_DIR`) is removed from its environment, so a
  key in `.env` cannot quietly move the bill to an API account.

Each reply starts a fresh Claude Code run with the recent conversation passed
in, so it is slower than a chat model, and Hive's own memory tools are not
available inside it. It works the same on Linux and Windows.

## Phone app

Hive Remote checks on Hive from a phone, the way OpenCode's app does: what is
running right now, approvals waiting for a yes (Allow once, Always, Deny), the
sessions themselves, and a composer to send a message or start a new session.

**Turning it on.** Settings, Phone, *turn on*. That writes `[remote] enabled =
true` to `config.toml` and opens a second listener, `0.0.0.0:8778` by default:

```toml
[remote]
enabled = false        # the Phone tab flips this
host = "0.0.0.0"
port = 8778
state = "data/remote.json"
```

The pane shows the addresses a phone can reach (the LAN address, plus the
Tailscale one if `tailscale` is installed) and a pairing code.

**Pairing.** A code is 6 digits, lasts 10 minutes and allows 5 wrong tries.
Pairing trades it for a device token. `data/remote.json` (mode 600) keeps only
the SHA-256 of each token, so a copy of the file cannot pair anything. The
Phone pane lists paired devices with when they were last seen; *remove* revokes
one at once.

**What a phone may touch.** The phone listener is its own HTTP server with an
allowlist. It can read state, sessions, jobs and `/api/remote/activity`, create
sessions, send messages and answer approvals. Everything else (settings, safety,
providers, memory, import, files) answers 403, with or without a token. The
window's own listener on 127.0.0.1 is unchanged.

**The app.** `android/` is a small Java app with no libraries: a connect
screen, a WebView that loads the phone page Hive serves (`mobile.html`), and a
background watcher. With *Alerts in the background* on, a foreground service
polls `/api/remote/activity` every 15 seconds and posts a notification when a
turn needs approval (with Allow once and Deny buttons that answer without
opening the app) or finishes. Tapping a notification opens that session. A 401
means the phone was removed: the watcher stops and says so.

```
python3 tools/build_apk.py     # -> dist/hive-remote.apk
```

It runs `aapt2`, `javac`, `d8`, `zipalign` and `apksigner` from the newest
build-tools and platform in `$ANDROID_HOME` (or `~/Android/Sdk`). No Gradle.
The signing key is made once in `~/.config/hive/hive-remote.keystore`, outside
the repo. Android only installs an update signed with the same key, so keep it.

Without the app, any phone browser can open `http://<address>:8778/`. It is the
same page, minus background alerts.

Plain HTTP: the token crosses the network unencrypted. On home Wi-Fi or
Tailscale (which encrypts) that is fine. On shared Wi-Fi it is not.

### Claude on a claude.ai subscription (Claude Code)

No API credits? The built-in **Claude Code (subscription)** source runs the
`claude` command you already use, in print mode (`claude -p`), so replies come
out of your claude.ai plan's usage. Hive never reads or copies Claude Code's
login. The `claude` persona uses it by default (`model = "claude-code/default"`;
`/sonnet`, `/opus` and `/haiku` pick a model).

Claude Code does the work with its own tools, in the session's folder:

- Chat and Write mode: read-only. Edits and commands are switched off.
- Code mode: edits follow Settings, Safety, *file writes*, and commands follow
  *shell*. Only *allow* lets it act. Nothing can stop to ask mid-run, so
  anything that would have asked is denied and listed under the reply.
- `bypassPermissions` is never used, and every `ANTHROPIC_*` and `CLAUDE_*`
  variable (except `CLAUDE_CONFIG_DIR`) is removed from its environment, so a
  key in `.env` cannot quietly move the bill to an API account.

Each reply starts a fresh Claude Code run with the recent conversation passed
in, so it is slower than a chat model (seconds for a question, minutes for real
work, stopped after 15). Hive's memory and tool calls are not available inside
it; Claude Code's own CLAUDE.md, settings and MCP servers are.

Hive finds `claude` on PATH, in `~/.local/bin`, or on Windows as
`%USERPROFILE%\.local\bin\claude.exe` or npm's `claude.cmd`. The briefing goes
in a temporary file (`--append-system-prompt-file`), because Windows caps a
command line at 32k characters. Model names Claude Code does not know (the
router's, say, after *make default*) fall back to the plan's default model.

## Windows

`setup.cmd` makes `.venv` and installs Hive; `hive.cmd` starts it (`text` and
`serve` as arguments switch mode). What differs from Linux:

- **UTF-8 mode.** Windows Pythons before 3.15 read files as cp1252. The
  launchers set `PYTHONUTF8=1`, and `python -m jarvis` reruns itself with
  `-X utf8` when it is off, so personas, memory and emoji survive.
- **The window.** No GTK: `hive window` starts the server and opens it with
  Edge or Chrome in `--app` mode (their own window, no tabs), or the default
  browser. The console stays open; closing it stops Hive.
- **The shell tool** runs PowerShell (`pwsh` if installed), with output forced
  to UTF-8. The tool description tells the model so. Windows spellings of
  risky commands (`Remove-Item -Recurse`, `rd /s`, `format`, `iwr | iex`,
  `taskkill /f`, registry and service changes) always ask, like their Linux
  counterparts.
- **Line endings.** File tools write exactly what they mean (`newline=""`),
  keep a file's `\r\n` style when editing it, and match edits written with
  `\n` against `\r\n` files.
- **MCP servers** named like `npx` resolve to their `.cmd` shim.
- **Not on Windows yet:** voice input (it needs `arecord`), and POSIX file
  modes (`data/remote.json` and `.env` rely on the user profile's own ACLs).

The suite runs under the official Windows Python (checked under Wine:
everything passes; the Linux-only voice tests and, under Wine's stub
PowerShell, the two shell tests skip themselves).

## The orb and persona colours

The Hive core is the orb in the header, on an empty session, and full screen in
the presence view (click the orb or press Ctrl+.). It is drawn on a canvas by
`web/orb.js`: a globe of sparks, orbiting ribbons, HUD rings and a band of hex
cells, all in the current persona's colours. It breathes when idle, spins up
while a turn runs, ripples while the mic is open, flares when a reply lands and
flickers on an error. Reduced-motion settings slow it right down.

Each persona file can carry a palette; the window's accent and the orb follow
whoever is speaking:

```toml
[palette]
accent = "#93bccb"   # names, buttons, links, highlights
core = "#d8f6ff"     # the heart of the orb
ring = "#3fa9d6"     # rings and the shell
spark = "#effcff"    # particles and glints
```

A persona without one gets a stable palette derived from its key. The persona
editor (Settings, Personas) has colour pickers with a live preview.

## The window

The terminal and the browser drive the same pipeline. `python -m jarvis serve`
(or `make serve`) starts a small HTTP service on `127.0.0.1:8777` and serves the
client out of `src/jarvis/web/`. `./hive` (or `make app`) opens the same thing in
a native GTK window; `~/.local/share/applications/hive.desktop` puts it in the
application menu with the honeycomb icon. Open that address in any browser on this machine
and you get the thing a terminal cannot give you: a list of past sessions you can
reopen, rename and delete.

```
python -m jarvis serve --port 8899 --host 127.0.0.1
```

What the window owns:

- **Sessions** live in `data/sessions.db`, not in memory. One row per message,
  plain text only: what they said and what was answered. The first user line
  becomes the title, double-click a session to rename it, the `x` deletes it (the
  messages go, the memory summaries written by that session stay). Reopening one
  restores its messages, its digest and its persona.
- **Personas** are chips in the header and are stored per session. Clicking one is
  the same switch as `/persona`, including a handoff mid-turn from the model
  itself, and the reply card is labelled with who answered (`hive>` in the
  terminal, `HIVE` in the window). The gear opens the personas pane, where
  a persona is a key, a name, aliases and the markdown prompt: add, edit, delete.
  Writes land in `personas/<key>.toml` and `.md`, the same files the terminal
  reads, and the default persona cannot be deleted.
- **Turns are jobs.** `POST /api/sessions/{id}/messages` returns a job id at once.
  The browser long-polls `GET /api/jobs/{id}` for ordered events: status, the user
  message, persona switches, tool calls, the reply, and done. Long polling rather
  than websockets, because the provider buffers whole replies and a token stream
  would be a lie; the only things worth pushing are status and the finished answer.
- **A turn says what it is doing.** While a job runs, the status line is a button:
  click `thinking` or `running file.read` and a small log opens above the composer
  with each step in order (`reading`, `thinking`, then every tool the model called
  with its first argument). It is built from job events, not a second model call.
- **Replies keep their reasoning.** When the provider returns `reasoning_content`,
  it is saved on the assistant message and shown as a closed `thinking` expander
  under the answer, so reopening a session shows the same thing live did. Empty
  when the model exposes nothing.
- **Messages have actions.** Click a turn to reveal its buttons, or hover it:
  every turn gets `copy`; a user turn gets `edit` to put the line back in the
  composer; the newest assistant reply gets `retry`; and any turn gets `revert`,
  which deletes that message and everything after it from the session. Revert is
  conversation-only, no file snapshots, and it asks first. Retry deletes that
  reply from the session and the conversation, then re-runs the same user line
  with the same normalisation and prefetch, so no duplicate turn is stacked.
- **Coding turns show what they did.** When a turn calls a file or shell tool the
  reply gets a closed `worked` block built from the tool records: files changed,
  commands run, sources checked, failures. It is a deterministic summary of the
  actual dispatches, not a second model call, and it is stored with the message
  so reopening the session shows the same block.
- **Approvals are cards in the thread.** The permission gate prompts through the
  same `Guard`, but the question lands in the UI with the exact arguments and
  allow once / always / deny. A job with no answer after ten minutes denies.
- **Memory and diary are panes**, read from the same SQLite files the terminal
  uses. The Info tab has a "save memory" button that runs the exit summary on
  demand.
- **Settings** also own model sources: `[providers.<name>]` with a base url and
  the name of the key variable. A pasted key goes to `.env` with mode 600, never
  to `config.toml`, and the pane only ever shows the last four characters. "test
  key" asks `/models` on that endpoint. The same pane edits the reasoner, router
  and coder model ids; an empty coder falls back to the reasoner. Saving reloads
  config, the brain pool, the router and the live conversations. The Safety pane
  writes `[safety]` and reloads the same way, so a change to `allow` or `block`
  reaches the next turn without a restart.
- **Voice input works in the window.** The mic button in the composer asks the
  server to record, the server runs `arecord` and `faster-whisper`, and the
  transcript is inserted at the caret for editing before it is sent. The button
  is a level meter while listening; it stops on silence or on a second click.
  Audio never leaves the machine and the browser does not need `MediaRecorder`.
  Turns sent from a transcript are tagged `via: voice`, so the journal and turn
  log can tell typed from spoken.
- **One turn at a time per session.** A per-session lock serialises the job, so
  two tabs cannot interleave a turn. Closing the server still writes one episode
  per touched session, the same as `/exit`.

Safety defaults: loopback only, no auth because there is no network door, and
every write is refused when `Origin` does not match `Host`, so another site cannot
POST into it from a stray tab. Static paths are flat and dotfiles are refused.

The icon is a cluster of three pointy-top honeycomb cells sharing edges
(`src/jarvis/web/icon.svg`), used for the favicon, the rail mark and the GTK
window icon. No faces, no wings, no creature parts.

## Memory

One SQLite file, `data/memory.db` (gitignored), three tiers:

| Tier | Lives in | Lifetime |
|---|---|---|
| The conversation | the messages list | this session, trimmed |
| Facts | `facts` table | forever, versioned |
| Episodes | `episodes` table | 90 days, one per session |
| Diary | `data/journal/` | every day forever, one page per week |

A fact is `subject / predicate / object` with a controlled predicate list, the
exact quote that stated it, and `valid_from` / `valid_to` dates. Corrections are
never destructive: the old row is closed with `valid_to` and `superseded_by`, so
"where did I live before" stays answerable. Single-valued predicates (name,
timezone) close the old value; multi-valued ones (likes, owns) stack.

A fact can also be `proposed`. Inferences, guesses about other people, and anything
health, money or relationship shaped land as proposals: stored, listed, and kept
out of retrieval until you say yes. A proposal never supersedes a live fact; it
waits beside it. `/memory proposed` lists them, `/memory confirm <id>` promotes
one, `/memory drop <id>` closes it. Nothing is promoted on the model's own
initiative, because that is the difference between a memory that evolves and one
that argues with you about your own life.

Retention: episodes last 90 days and are purged on startup with their FTS rows.
Facts last until deleted. `/memory export [path]` writes facts and episodes to
JSON, `/memory wipe` asks you to type `wipe` first.

Retrieval is a hard budget, not a dump. `[memory] budget_tokens = 2500` caps the
block that goes into the prompt: pinned profile facts first, then FTS5 hits, then
matching session summaries. A section header never survives without at least one
item, and the episode section is dropped before the facts. A query made only of
stopwords ("what do I like") falls back to the newest facts instead of matching
nothing.

Working memory is separate. The last `[brain] history_messages` turns stay
verbatim. When `history_batch` more turns would have to go, they are folded into
one paragraph first, with a single extra model call, and that paragraph rides in
the prompt as "Earlier in this session". Nothing is deleted if the summary call
fails: the turns stay until the next attempt. The episode written on exit includes
the digest, so the long-session thread survives the restart as well.

Four skills ride on it: `memory.remember` (a write, so the permission gate shows
the exact fact before it lands), `memory.recall` (free, local, no approval),
`memory.confirm` (promotes a proposal after you agree) and `memory.forget`
(destructive, gated, closes rows instead of deleting them).

On exit, one extra model call writes a three-sentence summary of the session into
`episodes`. That is the only memory cost at the end of a run, and it is skipped
when the session had zero turns or `[memory] summaries = false`.

There are no embeddings yet. The GPU is busy and a local embedding server is a
separate process; FTS5 plus pinned facts is the right size for one person. Every
call goes through `MemoryStore`, so swapping in vectors later does not touch the
loop.

## Permission gate

Every skill declares `risk`: `read`, `write` or `destructive`. Reads pass. Anything
else stops at `Guard` and prints exactly what it wants to do:

```
  [approval] memory.remember wants to write: subject='user', predicate='likes', ...
  allow? [y]es once / [a]lways this session / [N]o:
```

`always` remembers that skill for the rest of the session. Non-interactive runs
(pipes, cron, tests) cannot answer, so they deny and say why. A registry with no
guard attached refuses side effects outright: silence never means consent. The
decision lands in the turn log as `approvals` and in the reply trace as
`approvals 1/2`.

`[safety]` in `config.toml` decides which groups ask at all, and the Safety pane
in the gear sheet edits it:

```toml
[safety]
file_writes = "ask"    # file.write and file.replace
shell = "ask"          # shell.run
memory_writes = "ask"  # memory.remember, memory.confirm, memory.forget
```

`ask` stops and waits, `allow` runs without asking for the rest of the process,
`block` refuses in the tool and tells the model why. Reads are never gated, and a
skill with no entry in the table always asks, so a new side effect cannot arrive
pre-approved. Anything not `ask` is a deliberate choice, not a default.

## Diary

Retrieval is what memory is *for*; the diary is what actually happened. One plain
text file per day in `data/journal/days/`, and every line is a summary, never a
transcript:

```
2026-12-02T20:57:44+00:00 | session | The user said hi. The assistant replied ...
```

Two things write here. When old turns are folded into a live digest, the digest
chunk is appended as a `fold` line. When the exit summary is written, it is
appended as a `session` line. No extra model call is spent on the diary: it reuses
summaries that Hive was going to produce anyway, which is why it can afford to be
verbose.

Every line is also indexed into `journal` + `journal_fts` in `memory.db`, so the
prompt can carry a "From the diary" block on any turn that matches. If the database
is ever wiped but the files survive, startup re-indexes them: the files are the
source of truth, the index is a cache. Duplicate lines are dropped by content hash,
so re-indexing is safe and cheap.

At startup, any finished week with no digest gets condensed: the seven day files
become one page in `data/journal/weeks/2026-W49.txt`, by one model call per week
(`[journal] weekly_limit` caps it at two per startup). The day files are not
deleted. The weekly page is what you read a month later, the daily files are the
receipt. `/journal roll` does the same thing on demand.

`/memory export` includes the diary, `/memory wipe` deletes the day and week files
too after the typed confirmation. The files are plain text with your permissions
and are not encrypted; `[journal] enabled = false` turns the whole tier off.

## Turn log

One JSON line per turn in `data/logs/turns.jsonl`, append-only. It carries the route,
timings, token counts, `input` (`text` / `voice`), persona, tool names and approval
decisions. The words themselves are stored as `{"sha256": ..., "chars": ...}` unless
`[logging] store_text = true`, so a default install records that a turn happened and
which tools fired without keeping a transcript of your private life. Approval arguments
are hashed the same way.

The live file rotates at `max_bytes` (5 MB) into `turns-YYYYMMDD-HHMMSS.jsonl`, and
`retention_days` (30) deletes rotated files on startup. The live file is never deleted
by retention. Nothing here is encrypted: this is a local file with your permissions, and
`store_text = false` is the only privacy setting it has.

## Voice in

Push to talk, per the spec's own fallback: "a push-to-talk loop ... is the
deliverable." `--voice` makes an empty Enter start recording. Nothing is captured
before you press Enter, and nothing is written to disk: the clip lives in RAM,
gets transcribed, and is dropped (`store_audio: false`).

- Capture is `arecord` on a pipe as raw PCM. Raw, not WAV, because a killed
  `arecord` leaves a WAV header claiming zero frames. It is hard capped by
  `arecord -d`: the cap was **15 seconds and really did cut longer utterances
  off**. The default is now **45 seconds**, the limit prints while recording,
  and hitting it prints an obvious warning instead of silently losing the end.
- Transcription is a review step, not an instant dispatch. The transcript is put
  on an editable input line with readline; Enter sends exactly what is on screen,
  backspace/arrows correct it, `/cancel` discards it. Piped sessions auto-send
  because there is nobody at a terminal to edit.
- Transcription is `faster-whisper` on the **CPU** (int8). The GPU stays free for
  ComfyUI, and it is fast enough that fighting for VRAM buys nothing:
  `base.en` is **0.42s** for a 3.5-second utterance, `small.en` is 1.11s on the
  same clip. Default is `base.en`.
- Whisper is fed a numpy array, not a path. Its file decoder wants a specific PyAV
  build and this is not worth a dependency fight.
- Silence is checked *before* paying for transcription: peak below
  `silence_floor` prints "heard nothing" plus the measured peak, instead of
  handing silence to Whisper and getting a hallucinated sentence back.
- `arecord` needs **~0.25s** before the first sample arrives (`pw-record` is
  ~0.15s), so the first syllable of a very fast press can be clipped. Real fix is
  the M4 ring buffer: keep the mic open in RAM and hand over the last two seconds
  on demand. Push-to-talk does not pay for that yet.
- The blip is the acknowledgement: a 130 ms two-tone WAV falls right after you
  stop talking. Speech cannot be the acknowledgement here, because this provider
  has a ~4s floor before any words exist. The blip never pretends otherwise.

`[voice]` knobs: `device` (PipeWire source name, `default` here), `stt_model`,
`stt_threads`, `max_seconds`, `silence_floor`, `ack`, `warm`, `profile`, `learn`.

If `/level` reports `silent`, the mic or its gain is the problem, not the code:
plug into input 1 of the Scarlett, turn the gain up, and try again. Near-field
speech normally peaks in the thousands, not the hundreds.

## Output limits and punctuation

- Replies now request up to **1024 tokens** (`[brain] max_output_tokens`) instead
  of silently inheriting the provider's default. The adapter checks
  `finish_reason`; if the model still stops at `"length"`, the UI prints that the
  reply was cut off and tells you to ask for a continuation.
- Hive replies never include an em dash. The system prompt says so, and
  `clean_reply()` enforces it anyway: em dashes become commas, en dashes become
  plain hyphens. It runs on the text stored in history and the turn log too.

## Typo handling

`normalize.py` fixes input before the model sees it, in three layers:

1. A curated map of common typos (`teh`, `recieve`, `definately`, `wnat`, and chat-speak like `u`, `dont`).
2. A fuzzy pass: unknown lowercase words only, one edit from a common English word, frequency-guarded.
3. `terms.txt` names are loaded into the dictionary, so `quorra` never becomes `verona`.

Capitalized tokens are never touched. Every fix shows in the trace line (`fixed teh->the`). If it mangles a name, `/terms <name>` fixes it for good.

## Web and vision

- `web.search` uses ddgs plus the Wikipedia API. `web.fetch` reads a page and strips it to text.
- A URL in your message is fetched automatically and passed in as `<untrusted-content>`, so "summarize this link" is one step.
- Images go in as `image_url` parts. The model behind this config is multimodal, so `/img` just works.
- Fetch refuses non-public hosts (localhost, private ranges, `file://`).

## Learning your voice

`voice/profile.py` is a small local model of how you talk. It is bias and
cleanup, not training: nothing is fine-tuned and nothing leaves the machine.

- **Before listening**, whisper gets `hotwords` (your `terms.txt` names first,
  then the words you actually say, most frequent first, capped to a prompt
  window) and an `initial_prompt` listing your names, which sets casing and
  spelling for the weird ones.
- **After listening**, `destutter()` cleans the transcript: `w-w-what` becomes
  `what`, `I I I want` becomes `I want`, bare `uh`/`um` fillers are dropped.
  Deliberately conservative: only short function words collapse, and only when
  they repeat back to back, so "no no no" survives. Real hyphenated words
  (`e-mail`) are untouched.
- **Learning** is a word counter. Every voice utterance adds its content words to
  `data/voice/profile.json` (stopwords and names excluded), and the frequent ones
  bias the next utterance. No sentences, no audio, nothing to leak.
- **Corrections**: `/fix w-w-verona => Quorra` writes a swap into the same file,
  applied word-bounded before destuttering. `/terms <name>` covers the spelling
  case. `/words` shows the profile any time.

Set `learn = false` in `[voice]` to keep reading the profile without writing to it.

## Typing effect

`[ui] typewriter = true` reveals each reply **one letter at a time**, with the
same animated dots as the waiting indicator trailing the cursor: `hive> Frank..`
becomes `hive> Frank Her...` and so on until the line is whole. The dots advance
on wall time (120 ms a frame), so they keep their rhythm no matter the letter
speed. `typewriter_cps` is letters per second: **140** reads as typing, 500 looked
instant. Small pause after sentence ends.

While the model is working, those dots sit *on the reply line* (`hive> ...`), so a
slow provider is one line that resolves instead of a spinner that vanishes and a
reply that appears elsewhere. Both indicators turn themselves off when stdout is
not a terminal, so piping stays plain.

This is still a reveal, not real streaming: the provider buffers whole replies
(14.4s to first token, 14.4s total when tested). Anything else would be a lie
about the network.

## Provider failures

`[brain] attempts = 3`, `backoff_s = 2.0`. A 503 like the provider's "Model Ini
Sementara Tidak Tersedia" is their bad day, not your request: H.I.V.E. retries it
(twice, at 2s and 4s, honouring `Retry-After`), then gives a readable message in
plain English plus what the provider actually said. 401/402/404 are not retried,
because retrying a dead key only burns your time. The spinner stays up during
retries, so you can see it is waiting rather than dead.

## Speed

Measured on this provider, not guessed: a **~4s fixed floor** per call, then about
**24 tokens/sec**, with wild jitter (same request: 2.8s to 28s). Streaming does
not help, the server buffers the whole reply (14.4s to first token, 14.4s total).
Reasoning cannot be turned off without breaking tool calls.

So the wins are all about making **fewer calls**, not faster calls:

1. The current time is in the system prompt, so "what time is it" answers in one call instead of two.
2. A question naming something no dictionary knows (`Quorra`, `Nebula Drift`) gets one
   prefetched search attached, and `web.search` is then removed from the tool list for
   that turn. One call instead of two or five. Known names (`Dune`) skip this.
3. Tool budget capped at `max_tool_calls = 3`; after that tools are withdrawn and the
   model must answer from what it already has. One search turn went from 5 calls (28.8s)
   to 1 call.
4. Parallel tool dispatch: two searches in one message run at once.
5. `[router] mode = "heuristic"` never spends a model call to classify.
6. History is trimmed to `history_messages`, so prefill stops growing.
7. One kept-alive HTTPS connection, opened at startup.

Typical turn after this: **3-8s**. Before: **9-36s**.

Knobs in `[brain]`: `inject_clock`, `prefetch_search`, `warm_connection`,
`history_messages`, `max_tool_calls`, `timeout_s`.

Note: search quality from DuckDuckGo is a coin flip per call, so `web.search` retries
with `"<name> wiki"` / `"<name> fandom"` variants and merges. `Quorra` went 5/5 relevant.

## What works

- One text loop with a full tool-call round trip (model asks, registry dispatches, model answers).
- Skills: `clock.now`, `web.search`, `web.fetch`, `memory.remember`, `memory.recall`,
  `memory.forget`, `file.read/list/search/write/replace`, `shell.run`, and the
  persona handoff. Each is one file, one schema, one handler.
- Long-term memory: versioned facts and per-session episodes in one SQLite file,
  retrieved under a token budget and always in the prompt. Proposals wait for a yes.
- Working memory: the last turns verbatim, older turns folded into a session digest
  by one background summary call instead of being dropped.
- A diary: one text file per day holding every summary Hive already writes, indexed
  for search, condensed into one page per week at startup.
- A window: saved sessions with rename/delete/reopen, persona chips, live job
  events, approval cards and memory/diary panes, over the same pipeline as the REPL.
- A permission gate on every write: exact args shown, yes / always / no, deny by
  default when nobody can answer.
- Personas: `hive` to start, more added in Settings, swapped with `/persona`, `@name`, plain phrases,
  or a live model handoff through `persona.switch`. Same memory, different voice.
- A `User.md` profile injected into every prompt, editable from the Profile pane.
- Modes: Chat (read only), Write (edit files), Code (files plus gated shell), per session.
- A Safety pane that turns asking off per group (file writes, shell, memory changes),
  with `block` as the third choice and `ask` as the fallback for anything unset.
- Message actions in the window: copy, edit a user line back into the composer,
  retry the newest reply in place, and revert any turn (remove it and everything
  after it). A reply's reasoning opens under it when the provider sends
  `reasoning_content`, and a running turn has a clickable trace of its status and
  tool calls.
- A `worked` block on coding turns listing the files changed, commands run and
  failures, from the tool records rather than a second model call, saved with the
  message.
- Automatic persona picking on unaddressed messages when `[personas] auto` is on,
  with the current voice kept on any classifier failure.
- A feedback note that is saved locally first and optionally forwarded to a webhook.
- Typo normalization with name protection and a visible fix trace.
- Web lookup, automatic link reading, prefetched search for unknown names, and image input.
- Push-to-talk voice in: `arecord` capture, faster-whisper on CPU, transcript into the same loop.
- A speech profile that learns your vocabulary, cleans stutters, and takes corrections with `/fix`.
- Reply-line dots plus a letter-at-a-time reveal, and automatic retries on provider 503s.
- Heuristic router picking intent and complexity, no model call to classify.
- One JSON line per turn in `data/logs/turns.jsonl`, with route, timing, token counts, and `input` (`text` / `voice`). Transcripts are hashed unless `[logging] store_text = true`; the file rotates at 5 MB and rotated files expire after 30 days.

## What does not work yet

- No audio out (TTS skipped by request), no wake word (M4).
- File undo covers Hive's file tools only, not what a `shell.run` command changes.
- Diagnostics are per-file checkers, not a language server: no cross-file type
  errors unless you configure a project checker such as `tsc` or `mypy`.
- MCP is stdio only; no HTTP/SSE transport, prompts or resources yet.
- Voice is push-to-talk in the terminal and a button in the window. Recording does
  stop on silence, but the wake word (M4) is what removes the click.
- Memory has no embeddings and no automatic fact extraction during a turn: the model has
  to call `memory.remember`. Summaries only land at exit.
- `stop` is classified but there is nothing to stop in a text loop.
- Turn log is privacy-first but not encrypted: hashes by default, plain text only if you opt in.
- Search is scraped DuckDuckGo plus Wikipedia. A paid search key is the fix if it gets flaky.
- Every other model on this account returns 402 (balance out), and RunComputer has
  since dropped `kimi-k3` from its free list, so `coder` is empty again. `subagent`
  stays empty until the account is topped up or Claude arrives.

## Layout

```
config.toml           # one config file
src/jarvis/
  config.py           # typed loader (tomllib + .env)
  brain.py            # one chat() adapter, OpenAI-compatible
  router.py           # intent + complexity + model choice
  chat.py             # the turn pipeline, no terminal attached
  loop.py             # terminal front end over chat.Conversation
  sessions.py         # SQLite session + message store for the window
  server.py           # stdlib HTTP service, job events, approvals
  web/                # index.html, app.js, style.css (no build step)
  turnlog.py          # one JSON line per turn
  ui.py               # letter-at-a-time reveal + reply-line dots
  normalize.py        # typo fix with name protection
  personas.py         # persona files, live switching, handoff detection
  memory.py           # facts, episodes, budgeted retrieval (SQLite + FTS5)
  permissions.py      # the gate: read passes, writes ask, pipes deny
  vision.py           # image -> image_url part
  voice/
    capture.py        # arecord on a pipe, raw PCM, in RAM only
    stt.py            # faster-whisper on CPU, int8, warm
    ack.py            # the 130 ms blip, not speech
    profile.py        # your vocabulary, stutter cleanup, corrections
  prompts/router.md   # classifier prompt
  tools/registry.py   # skill contract + dispatch
  tools/clock.py      # the first skill
  tools/persona.py    # persona.switch, queued then applied by the loop
  tools/memory.py     # remember / recall / forget
  tools/files.py      # read/list/glob/search/write/replace/multi_edit/shell
  tools/todo.py       # todo.write / todo.read
  tools/agent.py      # agent.task subagents
  workspace.py        # per-session workdir, AGENTS.md loading, todos
  snapshots.py        # file states before each turn, for revert and /undo
  diagnostics.py      # post-write checks per file type
  commands.py         # markdown slash commands
  mcp.py              # MCP stdio client, tools as skills
  web/orb.js          # the animated Hive core
  web/md.js           # safe markdown renderer for replies
personas/             # hive.toml + hive.md, plus any you add
data/memory.db        # facts and episodes, gitignored
data/sessions.db      # session transcripts for the window, gitignored
tests/                # 300 unit tests, no network, no model load
```
