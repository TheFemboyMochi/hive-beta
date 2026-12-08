# Changelog

## 0.9.0

- **Update button**: when a newer release is out, Hive shows a note with **update now**. Hive closes, updates, reinstalls its packages and opens again by itself; the page reloads when it is back. After updating, it shows what's new once.
- **One line for old installs**: v0.1 and v0.2 have no button, so `irm .../upgrade.ps1 | iex` in PowerShell (or `curl .../upgrade.sh | bash` on Linux) finds the Hive folder and updates it in place, keeping keys, settings, memory and personas.
- Updater fixes: a download GitHub cuts short is retried instead of crashing; the Linux launcher keeps its executable bit after a zip update; a run with nothing new says "already up to date".
- **Updates come from releases**, not from whatever is on the main branch. `update --undo` goes back to the version before the last update. The updater refuses to run while Hive is open (that is what broke updates on Windows); `--force` overrides.
- **Copy error report**: next to any error, and in Settings → Feedback. Version, system, setup and the last errors with tracebacks, with keys, names, e-mail addresses, webhooks and home folders blanked out.
- **Setup check**: on start, Hive says in plain words when the chosen model has no API key (or Claude Code is not installed), with a button to the right settings page, instead of failing on the first message.
- **Notifications**: when the window is in the background, an approval card chimes and shows a system notification, and a finished reply or an error flashes the title. Hive asks for notification permission on your first message.
- **Edit and resend**: *edit* on one of your saved messages now rewinds to before it and puts the text back in the box to change and send. *retry* still regenerates the last reply.

## 0.8.0

- **Update without starting over**: `update.cmd` (or `hive.cmd update`) on Windows, `./hive update` on Linux. A git clone runs `git pull`; an unzipped download fetches the newest code from the beta repo. Your `.env`, `config.toml`, memory (`data/`), `User.md`, `terms.txt` and personas are never overwritten. Close Hive first, then start it again afterwards.
- Fixed: when the model asked for two approvals at once (two file writes in one step), the second card replaced the first. Answering one left the other saying "this job is not waiting for approval" while the hidden request sat for 10 minutes and then counted as a no. Approvals now come one at a time, and "always" covers the ones still waiting.
- An approval card nobody answers now says so after 30 minutes (it counts as deny) instead of failing silently. Cards answered from the phone show the answer on the PC too.
- Fixed: the window's server accepted requests addressed to any host name, so a web page could use DNS rebinding to reach Hive's API. It now only answers to localhost.
- Fixed: a provider error in the middle of a turn (a 503 after a tool call) left half a tool exchange in the conversation; the next turn and Retry now start clean.
- Fixed: `/img` in the terminal crashed every time.
- Fixed: the orb was blurry on high-DPI screens in the beta build.
- Token counts now include the final answer after a turn runs out of tool rounds.

## 0.7.0

- **Stop a reply**: Esc twice, or the Send button (it turns into Stop while a reply runs). The question stays in the session and the answer reads "(stopped by the user before answering)", so the model knows next turn. No more tools run once you stop, and a Claude Code run is killed outright.
- **Message queue**: type while a reply runs and Enter queues it; queued messages send one by one when the reply finishes. Click one to edit it, × to drop it. After a stop or an error the queue waits; Enter on an empty box sends the next.
- **Feedback from downloaded copies**: a note that was not delivered can be posted as a pre-filled GitHub issue on the beta repo (`[feedback] issues`). No webhook ships in the public build.
- Fixed: Hive read OpenCode's global `~/.config/opencode/AGENTS.md` into every session, so an OpenCode persona was stacked on top of Hive's own persona prompt. Only `~/.config/hive/AGENTS.md` (and the project's own AGENTS.md/CLAUDE.md) are read now; Settings, Import can copy the OpenCode file over if you want it.
- **Sleep screen**: leave the window untouched for 5 minutes and it shows the presence screen, like a screen saver. Any key wakes it. Never while a reply runs or the mic is on, and an approval wakes it. Settings, Window changes the time or turns it off (`[ui] idle_minutes`, 0 = off).
- **Windows**: `setup.cmd` and `hive.cmd`, an Edge/Chrome app window instead of GTK, PowerShell for the shell tool, UTF-8 mode, line-ending-safe file edits, and Windows-style risky commands always ask. Voice input stays Linux-only.
- Claude Code (subscription) works for anyone with Claude Code installed, on Linux and Windows; *make default* runs all of Hive on it.
- Fixed: the app window (`./hive`) never started the phone listener.
- Fixed: file search with --files-only lost the file name when a path contained a colon.
- **Claude on a claude.ai subscription**: a built-in "Claude Code (subscription)" source runs the local `claude -p`, so the claude persona works without API credits. Read-only outside Code mode; in Code mode it follows Hive's file-write and shell safety settings.
- **Hive Remote**, a phone app (Android APK, or any phone browser): see what Hive is doing, read and continue sessions, answer approvals, and get notifications when a turn needs a yes or finishes. Off until Settings, Phone turns it on. Phones pair with a 6-digit code and can only reach an allowlist of endpoints. `tools/build_apk.py` builds the APK without Gradle.
- **Import from OpenCode or Claude Code**: Settings, Import finds MCP servers, providers, commands, agents, AGENTS.md/CLAUDE.md and shell rules, and copies the ones you tick.
- Settings tabs wrap instead of hiding the last one.
- Claude joins Hive: a built-in `anthropic` provider using Anthropic's official SDK (`pip install anthropic`), and a "claude" persona that always answers on `claude-opus-5-5`. Any `claude-*` model can be picked in the model menu. Needs ANTHROPIC_API_KEY or `ant auth login`.
- Personas can pin a model with `model = "provider/name"` in their toml.

- Pick a model per session from the composer (or `/model` in the terminal); "auto" keeps the router.
- Safety: presets, gates for web, subagents and persona hand-offs, risky-command and outside-the-project checks, shell allow/deny patterns, and protected paths. Hive's own config.toml can never be written by a tool.
- Fixed: running the tests reset the real config's safety settings to "ask".
- Bigger orb in the chat header.

Code mode grew into an OpenCode-style coding agent.

- **Per-session working directory**, shown and editable in the header, `/cd` in
  the terminal, `--dir` on the command line, and passed by `./hive` from the
  directory it was launched in.
- **AGENTS.md / CLAUDE.md** from the working directory and its parents, plus
  `~/.config/hive/AGENTS.md`, join the system prompt. `/init` writes one.
- **Revert and `/undo` restore files.** File tools snapshot before writing;
  reverting a turn puts files back and deletes ones it created. The Work tab
  shows changed files with diffs.
- **New tools:** `file.glob`, `file.multi_edit`, `todo.write`/`todo.read`,
  `agent.task` (explore and general subagents). `file.search` gained context,
  case-insensitive and files-only options.
- **Diagnostics** after every write, from the checkers already installed.
- **Code mode budgets** of 24 rounds / 40 tool calls, separate from chat.
- **Context management:** old tool output is pruned inside long turns,
  finished tool traffic is dropped between turns, and history folds early by
  token estimate. `/compact` forces it.
- **Custom slash commands** from markdown, including OpenCode's and Claude
  Code's project command folders. Built in: `/init`, `/review`.
- **MCP client** for stdio servers configured as `[mcp.<name>]`, gated under
  the new `[safety] mcp` setting.
- **The Hive core:** an animated orb (particle globe, orbiting ribbons, HUD
  rings, a band of hex cells) in the header, on an empty session, and full
  screen in the presence view (click the orb, or Ctrl+.). It breathes when idle,
  spins up while working, ripples while listening and flares on a reply.
- **Persona palettes:** each persona has `[palette]` accent/core/ring/spark
  colours. The whole window and the orb repaint when the persona changes, and
  the persona editor has colour pickers with a live orb preview.
- **Replies render as markdown:** headings, lists, task lists, tables, quotes,
  links and code blocks with a copy button. The work block sits above the
  answer with friendly verbs ("edited", "ran") and a step count.
- **Fixed: coding turns ending in "Ran 8 commands, 1 call failed."** The
  reasoning model spent its 1024 output tokens thinking and never wrote an
  answer. Code mode now gets `code_output_tokens` (8192), and a turn that did
  work but ended silent or cut off gets one tool-free closing call asking for
  a proper report: outcome, files changed, how to run, checks, what is left.
- **Fixed: autocorrect rewrote file names** (`calc.py` to `call.py`,
  `config.toml` to `config.tool`). Code-shaped text (inline code, file names,
  paths, flags, snake_case) is now left alone.

## 0.6.0

The window grew a memory of what it did, and the profile became editable.

- **Turn actions:** copy, edit back into the composer, retry the newest reply,
  and revert any turn (delete it and everything after it). Revert asks first and
  never touches files on disk.
- **Thinking:** provider `reasoning_content` is saved on the message and shown as
  a closed expander under the reply, live and after reopening.
- **Live trail:** a running turn has a clickable status that opens the steps and
  every tool call with its first argument.
- **Work summary:** coding turns get a closed `worked` block built from the tool
  records (files changed, commands run, sources checked, failures), stored with
  the message.
- **Safety pane:** `[safety]` turns asking on or off per group (file writes,
  shell, memory writes), with `block` as the third choice.
- **Profile boxes:** `User.md` is edited as fields (name, nickname, pronouns,
  likes, dislikes, hyperfixations, projects, how to answer, notes), saved as
  `## Heading` sections, with a `.bak` before every overwrite.
- **Feedback:** a rail button and a Feedback tab write a note to
  `data/feedback/*.json` first, then POST it to `[feedback] webhook` if set.
- **Leaked tool markup is recovered:** a provider that prints its tool template
  into the reply text no longer shows XML; the call is parsed and dispatched, and
  the markup is scrubbed from every reply path. Fullwidth lookalikes (U+FF5C
  pipes, fullwidth brackets and quotes) are folded first, because the provider
  does not always emit ASCII.
- **Wordmark tagline:** "Hybrid. Intelligent. Virtual. Entities." sits under the
  HIVE glyph on an empty session.
- **Feedback delivery:** requests carry a `Hive/<version>` user agent, because
  Cloudflare rejects the default Python one with a misleading 403. Forwarded
  notes no longer carry the session/persona/mode line, which stays in the JSON
  on disk.
- **Feedback queue:** notes record whether they were forwarded, and
  `resend unsent notes` retries the ones that were not. Discord, ntfy and plain
  JSON endpoints are formatted for automatically.
- **Work summary wording:** local reads say "looked at 3 files" and only web
  calls say "checked N sources", so a coding turn does not claim it read the web.
- **Automatic persona picking:** `[personas] auto` lets the router model choose a
  voice for an unaddressed message, and keeps the current one on any failure.
- **Modes** are per session (Chat, Write, Code); tools are filtered by mode and
  the dispatcher refuses anything hidden.
- **Version:** one string, `0.6.0`, in the package, `/api/state`, the server
  header and every feedback note.
