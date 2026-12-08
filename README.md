# H.I.V.E.

**H**ybrid **I**ntelligent **V**irtual **E**ntities: an AI assistant that lives
on your own computer. Chat with it, let it work on code in a folder you choose,
give it different personalities, and check on it from your phone.

> **Beta.** Things work, things change, some things break. If something feels
> off, the **send feedback** box in the bottom left of the window is the fastest
> way to say so.

## What it can do

- **Chat, write and code.** Three modes. In *code* mode Hive reads, edits and
  runs things in a project folder, keeps a to-do list, and can undo its own
  file changes.
- **Personas.** One shared brain, many voices. A fresh install has one persona,
  **Hive**. Make your own in a minute: a name, a colour, a few lines about how
  it should talk.
- **Any model you like.** Works with any service that speaks the OpenAI chat
  API, and with Claude. Switch models per chat from the picker under the
  message box.
- **Asks before it acts.** Running commands, writing files, browsing: you
  choose *allow*, *ask* or *deny* for each kind of action, and dangerous
  commands always ask.
- **Remembers what matters.** Facts you tell it, short summaries of past
  chats, and a diary. All of it is stored on your computer, and you can view or
  wipe it.
- **Phone app.** See what Hive is doing, answer its questions, and get a
  notification when it needs a yes or finishes. See [Phone app](#phone-app).
- **Voice in** (optional). Push to talk, transcribed locally.
- **Bring your setup.** It can import MCP servers, providers and commands from
  OpenCode or Claude Code.

## Getting started

You need **Python 3.12 or newer** and one of these: an account with an AI
provider, a model running on your own machine, or **Claude Code** signed in
with a claude.ai subscription.

### Windows

1. Install Python from [python.org](https://www.python.org/downloads/) and tick
   **Add python.exe to PATH** in the installer.
2. Download `hive-beta-…zip` from the Releases page and unzip it anywhere.
3. Double-click **`setup.cmd`**. It sets everything up and opens your `.env`
   file in Notepad: paste your key and save (Claude Code users can skip this).
4. Double-click **`hive.cmd`**. Hive opens in its own window (Edge app mode,
   or your browser). Keep the black console window open while you use it:
   closing it stops Hive.

`hive.cmd text` chats in the terminal instead. On Windows, commands Hive runs
for you go through PowerShell.

### Linux

Copy this repository's address from the green **Code** button at the top of
the page (or download the release), then:

```bash
git clone <that address> hive
cd hive
make setup               # makes a private Python environment in .venv
cp .env.example .env     # your keys go here, and never leave your computer
make serve               # then open http://127.0.0.1:8777
```

Open `.env` in any text editor and paste in the key for your provider. The
window walks you through the rest: **Settings → Models** to pick a provider and
a model, **Settings → Personas** to make your own.

**A desktop window instead of a browser tab:** `./hive` opens Hive in its own
window. It needs GTK and WebKitGTK (`python-gobject` and `webkit2gtk-4.1` on
most distributions). The browser works the same, and needs nothing extra.

**Just the terminal:** `make text` starts a chat in the terminal. `/help`
lists the commands.

### Updating

When a new version is out, Hive shows a note at the top. Click **update now**:
Hive closes, updates itself and opens again. Your `.env`, `config.toml`,
memory, profile and personas are kept.

Without the app open you can also double-click **`update.cmd`** (Windows) or
run `./hive update` (Linux). If a new version misbehaves,
`hive.cmd update --undo` (Linux: `./hive update --undo`) puts the previous one
back.

**On v0.1 or v0.2?** Those have no update button yet. Close Hive, open
PowerShell and paste this one line; it finds your Hive folder by itself:

```powershell
irm https://raw.githubusercontent.com/TheFemboyMochi/hive-beta/main/upgrade.ps1 | iex
```

On Linux, inside your Hive folder:

```bash
curl -fsSL https://raw.githubusercontent.com/TheFemboyMochi/hive-beta/main/upgrade.sh | bash
```

After that, updates are the button. If you cloned with git, `git pull` is all
you need.

### Choosing a model

Hive ships pointed at one OpenAI-style provider, and you can add as many as
you want in **Settings → Models → new source**: a name, an address and the
name of the key in `.env`. Services such as OpenRouter or a local Ollama speak that same
API.

### Claude

**With a claude.ai subscription (Pro, Max, …):** install
[Claude Code](https://claude.com/claude-code) and sign in once by running
`claude`. Hive finds it by itself: pick `claude-code/default` in the model
picker. Hive runs Claude Code for you and shows its answer, using your plan's
usage, not API credits. If Claude is the only AI you have, go to
**Settings → Models → Claude Code (subscription) → make default**, and all of
Hive runs on it.

In Chat and Write mode Claude Code can only read. In Code mode it can edit
files and run commands only if you set those to *allow* in
**Settings → Safety**; anything it was not allowed to do is listed under its
reply. It is slower than a regular chat model, since each reply is a full
Claude Code run.

**With API credits:** install the Claude extra and sign in:

```bash
.venv/bin/pip install -e '.[claude]'     # Windows: .venv\Scripts\pip install -e ".[claude]"
ant auth login                           # or put ANTHROPIC_API_KEY=... in .env
```

Then choose any `claude-…` model from the picker. API usage is billed by
Anthropic separately from a claude.ai subscription.

### Coming from OpenCode or Claude Code?

**Settings → Import** finds your existing MCP servers, providers, custom
commands and permission rules, and shows what it found. Nothing is copied
until you tick it.

## Phone app

Keep an eye on Hive from the couch: what it is working on, the chats
themselves, and its questions with **Allow** and **Deny** buttons. With
background alerts on, your phone gets a notification when Hive needs you or
finishes.

1. On the computer: **Settings → Phone → turn on**. It shows an address and a
   6-digit code.
2. On the phone: install **Hive Remote** (`hive-remote.apk`, from this repo's
   Releases page, or build it yourself, see below). Android may ask you to
   allow installs from your browser or file manager.
3. Type the address, then the code. Done.

Your phone and computer need to be on the same Wi-Fi, or both on a private
network such as [Tailscale](https://tailscale.com) if you want it away from
home. iPhone, or rather not install an app? Open the same address in the phone's
browser. It is the same page.

**How safe is it?** The phone door is off until you turn it on, and it is a
separate door from the window's. Only phones you paired can use it. A paired
phone can read chats, send messages and answer approvals, but it cannot change
settings, safety rules or keys. **Settings → Phone** lists every paired phone,
and any of them can be removed with one click. Pair only on networks you
trust: the connection is not encrypted, so on a shared network use Tailscale.

**Building the app yourself:** with a JDK and the Android SDK (build-tools and
one platform) installed,

```bash
python3 tools/build_apk.py     # makes dist/hive-remote.apk
```

No Gradle needed. The first build creates a signing key in
`~/.config/hive/`. Keep it, because Android only accepts updates signed with
the same key.

## Your data stays yours

- Chats, memory, the diary and settings live in `data/` and `config.toml` on
  your computer. Nothing is uploaded anywhere except the messages you send to
  the AI provider you picked, which is how it answers.
- Your keys live in `.env`, which git ignores.
- **Settings → Profile** shows what Hive knows about you. `/memory` in the
  terminal lists every stored fact, and `/memory wipe` deletes them.

## Making it yours

- **Personas:** **Settings → Personas → new**. Give it a name, a colour
  palette for the orb, a description and a few lines of personality. In chat,
  start a message with `@name` to switch.
- **The name:** `[identity] name` in `config.toml`. Rename the assistant and
  the whole app follows.
- **Safety:** **Settings → Safety** has presets (careful, balanced, trusting)
  and a switch per kind of action, plus allow and deny lists for commands.

## Voice (optional)

Push to talk, transcribed on your own computer, so nothing is sent for
speech-to-text. Linux only for now. Needs `arecord` (alsa-utils) and
`faster-whisper`:

```bash
.venv/bin/pip install faster-whisper
make voice
```

The window has a microphone button once that is installed. Hive does not talk
back out loud. That is on purpose.

## Good to know

- Hive is a beta built by one person, with help from Claude. Expect rough
  edges.
- It runs on Linux and Windows. Voice input is Linux only for now. macOS may
  work through `make serve`, but it has not been tried.
- Something broke? Click **copy error report** (next to the error, or in
  Settings → Feedback) and paste it to whoever helps you. It leaves out your
  keys, name and e-mail.
- Undo covers Hive's own file edits, not what a shell command changes.
  Keep **shell** on *ask* if that worries you.
- The full reference, with every setting, command and design decision, is in
  [docs/GUIDE.md](docs/GUIDE.md).

## For developers

```bash
make test        # the whole test suite, no network needed
```

On Windows: `.venv\Scripts\python -X utf8 -m unittest discover -s tests`
with `PYTHONPATH=src`.

The code is plain Python with almost no dependencies, in `src/jarvis/` (the
package kept its original working name). The window is the web app in
`src/jarvis/web/`, and the phone app is in `android/`.
[docs/GUIDE.md](docs/GUIDE.md) explains how it all fits together.
