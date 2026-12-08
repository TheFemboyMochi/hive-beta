"""The core loop: normalize, route, model, tools, reply."""

from __future__ import annotations

import math
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .brain import BrainError
from .brains import BrainPool
from .chat import (
    Conversation,
    Prepared,
    build_user_message,
    compact_messages,  # re-exported: tests import these from jarvis.loop
    merge_digest,
    run_turn,
    work_detail,
)
from .config import Config
from .journal import Journal
from .memory import MemoryStore
from .normalize import Normalizer, clean_reply
from .permissions import Guard
from .personas import PersonaHub
from .profile import Profile
from .router import Router
from .diagnostics import Diagnostics
from .mcp import McpManager
from .snapshots import ChangeTracker
from .tools import build_registry
from .tools.todo import render as render_todos
from .workspace import Workspace, find_instructions
from .turnlog import TurnLog
from .ui import Busy, Pending, Typewriter
from .voice import Ack, CaptureError, Recorder, SpeechProfile, SttError, Transcriber
from .voice.capture import load_wav


def edit_transcript(
    text: str, reader=None, interactive: bool = True, input_fn=input
) -> str | None:
    """Hold the transcript for editing before anything reaches the model.

    Blank input keeps the original transcript, so an untouched Enter is the fast
    path. A piped session stays automatic because there is nobody there to edit.
    """
    if not interactive:
        return text
    print("  [edit if needed, Enter to send, /cancel to discard]")
    if reader is not None:
        reader.insert_text(text)

        def clear() -> None:
            reader.set_startup_hook(None)

        reader.set_startup_hook(clear)
    try:
        answer = input_fn("  heard: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    answer = answer.strip()
    if answer == "/cancel":
        return None
    return answer or text


def run_text(cfg: Config, voice_mode: bool = False) -> int:
    readline = None
    try:
        import readline  # noqa: F401  (enables arrow-key history)

        readline.set_history_length(200)
    except ImportError:
        pass

    brain = BrainPool(cfg)
    hub = PersonaHub(
        cfg.personas.directory,
        cfg.identity.name,
        cfg.identity.user,
        cfg.personas.default,
    )
    guard = Guard.from_config(cfg)
    store = MemoryStore(cfg.memory.path, cfg.memory.budget_tokens)
    purged = store.purge_episodes(90)
    journal = Journal(cfg.journal.directory, enabled=cfg.journal.enabled)
    reindexed = 0
    for day, when, kind, text in list(journal.iter_entries()):
        if store.add_journal(day, kind, text, when=when):
            reindexed += 1
    session_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    tracker = ChangeTracker(cfg.tools.snapshots)
    workspace = Workspace(
        workdir=Path(cfg.tools.workdir or cfg.tools.roots[0]),
        session_id=f"repl-{session_id}",
        tracker=tracker,
    )
    mcp = McpManager(list(cfg.mcp))
    if mcp.servers:
        print(f"  (mcp: starting {', '.join(s.name for s in mcp.servers)})")
        mcp.start(background=False)
        for name, error in mcp.errors.items():
            print(f"  (mcp: {name} failed: {error})")
    registry = build_registry(
        hub,
        guard,
        store,
        roots=cfg.tools.roots,
        mode=cfg.tools.mode,
        workspace=workspace,
        diagnostics=Diagnostics(
            enabled=cfg.diagnostics.enabled,
            commands=cfg.diagnostics.commands,
            timeout_s=cfg.diagnostics.timeout_s,
        ),
        extra=mcp.skills(),
    )
    guard.workspace = workspace
    router = Router(cfg.router, cfg.models, brain)
    normalizer = Normalizer(cfg.root / "terms.txt")
    typer = Typewriter(cfg.ui.typewriter_cps, cfg.ui.typewriter)
    log = TurnLog(
        cfg.log.turns,
        store_text=cfg.log.store_text,
        retention_days=cfg.log.retention_days,
        max_bytes=cfg.log.max_bytes,
    )
    pruned = log.prune()
    recorder = Recorder(
        device=cfg.voice.device,
        max_seconds=cfg.voice.max_seconds,
        auto_stop=cfg.voice.auto_stop,
        silence_s=cfg.voice.stop_silence_s,
        speech_floor=cfg.voice.silence_floor,
        no_speech_s=cfg.voice.no_speech_s,
    )
    ear = Transcriber(model_name=cfg.voice.stt_model, threads=cfg.voice.stt_threads)
    ack = Ack(cfg.root / "data" / "ack.wav", enabled=cfg.voice.ack)
    speech = SpeechProfile(cfg.root / cfg.voice.profile, cfg.root / "terms.txt")
    conv = Conversation(
        cfg,
        brain,
        hub,
        store,
        registry,
        guard,
        router,
        normalizer,
        journal,
        log,
        session_id=session_id,
        profile=Profile(cfg.root / "User.md"),
        mode=cfg.tools.mode,
        workspace=workspace,
    )
    conv.on_tool = lambda name, args, outcome: print(
        f"\r\033[K  [{'ok' if outcome.ok else 'failed'}] {name} {work_detail(name, args)}".rstrip(),
        flush=True,
    )

    def condense_week(source: str) -> str:
        """One page for a week of diary lines. Runs in the background at startup."""
        request = [
            {
                "role": "system",
                "content": (
                    "Condense these daily diary entries into one compact page for "
                    "the week. Keep names, dates, numbers, project names, decisions "
                    "and open threads exact. Plain prose, under 400 words. No "
                    "markdown. Never use an em dash."
                ),
            },
            {"role": "user", "content": source},
        ]
        try:
            result = brain.chat(request, None, model=cfg.models.reasoner)
        except BrainError:
            return ""
        return clean_reply((result.message.get("content") or "").strip())

    if cfg.brain.warm_connection:
        brain.warm()
    if cfg.voice.warm:
        # Warm, not hot: loading on the first question would blow the turn.
        try:
            with Busy("warming ear", cfg.ui.spinner):
                ear.load()
        except SttError as exc:
            print(f"  (voice off) {exc}")

    def review_transcript(text: str) -> str | None:
        interactive = sys.stdin.isatty()
        if not interactive:
            print(f"you (voice)> {text}")
        return edit_transcript(text, reader=readline, interactive=interactive)

    def listen(clip, show: bool = True) -> str | None:
        """Transcribe with the user's vocabulary, clean the stutter, learn the words."""
        try:
            with Busy("hearing", cfg.ui.spinner):
                text = ear.transcribe(
                    clip,
                    initial_prompt=speech.bias(),
                    hotwords=speech.hotwords(),
                )
        except SttError as exc:
            print(f"  (stt) {exc}\n")
            return None
        text = speech.correct(text)
        if not text:
            print("  (didn't catch that, try again a little closer to the mic)\n")
            return None
        if cfg.voice.learn:
            speech.remember(text)
        if show:
            print(f"you (voice)> {text}")
        return text

    def hear() -> str | None:
        """One utterance. Returns the transcript, or None."""
        if recorder.auto_stop:
            print(
                f"  [listening: stops after {recorder.silence_s:g}s of quiet, "
                f"{recorder.max_seconds:g}s max, Ctrl+C to stop early]",
                flush=True,
            )
        else:
            print(f"  [listening, Enter to stop, {recorder.max_seconds:g}s max]", flush=True)
        try:
            recorder.start()
        except CaptureError as exc:
            print(f"  (mic) {exc}\n")
            return None
        recorder.wait()
        try:
            clip = recorder.stop()
        except CaptureError as exc:
            print(f"  (mic) {exc}\n")
            return None
        # The blip is the acknowledgement the spec asks for inside a second.
        # Speech cannot do that here: this provider has a ~4s floor.
        ack.play_async()
        if recorder.reason == "no-speech":
            print(
                f"  (no voice in {recorder.no_speech_s:g}s: check the mic and its gain)\n"
            )
            return None
        if clip.seconds >= recorder.max_seconds - 0.25:
            print(
                f"  (recording hit the {recorder.max_seconds:g}s cap; raise "
                "[voice] max_seconds if it cut you off)"
            )
        if clip.seconds < 0.15:
            print(f"  (caught {clip.seconds:.2f}s, too short: hold the recording a moment)\n")
            return None
        if clip.is_silent(cfg.voice.silence_floor):
            print(
                f"  (heard nothing: peak {clip.peak()}, floor {cfg.voice.silence_floor})"
            )
            print("  check the mic is plugged in and the gain is up\n")
            return None
        text = listen(clip, show=False)
        if not text:
            return None
        return review_transcript(text)

    def send(prepared: Prepared, via: str = "text") -> None:
        if not prepared.transcript:
            return
        pending = Pending(f"{hub.current.short}> ", enabled=cfg.ui.spinner).start()
        try:
            report = conv.send(prepared, via)
        except BrainError as exc:
            pending.clear()
            # Conversation.send trims back to the question; drop it too so the
            # next line does not follow an unanswered user message.
            if len(conv.messages) > 1 and conv.messages[-1].get("role") == "user":
                conv.messages.pop()
            conv.turn -= 1
            print(f"  (brain error) {exc}\n")
            return

        # The dots were sitting on the reply line; the letters take over here.
        # A handoff mid-turn changes who is answering, so the prefix follows it.
        pending.retitle(f"{report.persona_short}> ")
        prefix = "" if pending.release() else f"{report.persona_short}> "
        typer.write(prefix + report.reply)
        if report.truncated:
            print(
                f"  (the reply hit the {cfg.brain.max_output_tokens}-token output "
                "limit and was cut off; ask it to continue)"
            )
        trace = f"route {report.route}"
        if report.tool_calls:
            trace = f"tools {', '.join(report.tool_calls)} | " + trace
        if report.approvals:
            granted = sum(1 for item in report.approvals if item["allowed"])
            trace = f"approvals {granted}/{len(report.approvals)} | " + trace
        if report.shown:
            trace = f"{report.shown} | " + trace
        cost = f"{report.usage.get('completion_tokens', 0)} tok"
        cached = report.usage.get("prompt_cache_hit_tokens", 0)
        if cached:
            cost += f", {cached} cached"
        print(f"        [{trace} | {report.llm_ms} ms llm | {report.total_ms} ms | {cost}]\n")
        if report.folded:
            print("  (context: older turns folded into a summary)\n")

    def respond(raw: str, via: str = "text") -> None:
        prepared = conv.prepare(raw)
        if prepared is None:
            return
        if prepared.switched:
            print(f"  (now speaking as {prepared.switched})")
            if not prepared.transcript:
                print()
                return
        send(prepared, via)

    mode = "voice" if voice_mode else "text"
    print(f"{cfg.identity.name} - M2 {mode} loop")
    print(
        f"model: {cfg.models.reasoner} | router: {cfg.router.mode} "
        f"| ear: {cfg.voice.stt_model} | coder: {cfg.models.coder or 'none'} "
        f"| subagent: {cfg.models.subagent or 'none'}"
    )
    stats = store.stats()
    facts_word = "fact" if stats["open_facts"] == 1 else "facts"
    proposed = f" ({stats['proposed_facts']} proposed)" if stats["proposed_facts"] else ""
    print(f"personas: {hub.names_text()} | now: {hub.current.short}")
    print(
        f"memory: {stats['open_facts']} {facts_word}{proposed}, "
        f"{stats['episodes']} sessions | {stats['path']}"
    )
    if purged:
        print(f"  (memory: dropped {purged} session summaries older than 90 days)")
    if pruned:
        print(f"  (log: dropped {pruned} rotated file(s) older than {cfg.log.retention_days} days)")
    if not cfg.log.store_text:
        print("log: transcripts hashed (set [logging] store_text = true to keep the words)")
    if cfg.journal.enabled:
        jstats = journal.stats()
        print(
            f"journal: {jstats['days']} days, {jstats['entries']} entries, "
            f"{jstats['weeks']} weeks | {jstats['path']}"
        )
        if reindexed:
            print(f"  (journal: indexed {reindexed} new line(s) from disk)")
        pending_weeks = journal.complete_weeks() if cfg.journal.weekly else []
        if pending_weeks:

            def roll_weeks() -> None:
                for week_id in pending_weeks[: cfg.journal.weekly_limit]:
                    path = journal.roll_week(week_id, condense_week)
                    if path is not None:
                        print(
                            f"\n  (journal: condensed {week_id} into {path.name})\n",
                            flush=True,
                        )

            threading.Thread(target=roll_weeks, daemon=True).start()
    if voice_mode:
        print("Enter records, Enter again stops, then edit the transcript or Enter to send.")
    print(
        "Commands: /talk  /ear <file.wav>  /level  /persona [name]  /memory  "
        "/journal  /img <path> [question]  /help  /exit\n"
        "Coding: /cd <dir>  /mode <chat|write|code>  /undo  /changes  /todo  "
        "/compact  /commands  /mcp"
    )
    print(f"workdir: {workspace.workdir} | mode: {conv.mode}\n")

    def finish() -> None:
        """One episode per session, written by the model from the real turns."""
        if conv.turn == 0 or not cfg.memory.summaries:
            return
        try:
            with Busy("saving memory", cfg.ui.spinner):
                summary = conv.finish()
        except Exception as exc:  # memory must never crash the exit
            print(f"  (memory: could not save, {exc})\n")
            return
        if summary:
            print("  (memory: saved a session summary)\n")

    while True:
        try:
            raw = input("talk> " if voice_mode else "you> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not raw:
            if voice_mode:
                transcript = hear()
                if transcript:
                    respond(transcript, "voice")
            continue
        lowered = raw.lower()

        if lowered in {"/talk", "/t"}:
            transcript = hear()
            if transcript:
                respond(transcript, "voice")
            continue
        if lowered in {"/level", "/lvl"}:
            print("  [2 seconds, say something]", flush=True)
            auto = recorder.auto_stop
            recorder.auto_stop = False
            try:
                recorder.start()
                time.sleep(2.0)
                clip = recorder.stop()
            except CaptureError as exc:
                print(f"  (mic) {exc}\n")
                continue
            finally:
                recorder.auto_stop = auto
            db = 20 * math.log10(max(clip.peak(), 1) / 32767)
            verdict = "silent" if clip.is_silent(cfg.voice.silence_floor) else "audible"
            print(f"  peak {clip.peak()} ({db:.0f} dBFS) over {clip.seconds:.1f}s: {verdict}\n")
            continue
        if lowered.startswith("/ear"):
            path = raw[4:].strip()
            if not path:
                print("  usage: /ear <file.wav>  transcribe a file and run the turn\n")
                continue
            try:
                clip = load_wav(Path(path).expanduser())
            except CaptureError as exc:
                print(f"  {exc}\n")
                continue
            text = listen(clip, show=False)
            if not text:
                continue
            text = review_transcript(text)
            if text:
                respond(text, "voice")
            continue
        if lowered in {"/exit", "/quit", ":q"}:
            break
        if lowered == "/cd" or lowered.startswith("/cd "):
            target = raw[3:].strip()
            if not target:
                print(f"  workdir: {workspace.workdir}\n")
                continue
            try:
                where = conv.set_workdir(target)
            except ValueError as exc:
                print(f"  {exc}\n")
                continue
            files = find_instructions(where)
            note = f", instructions: {', '.join(p.name for p in files)}" if files else ""
            print(f"  workdir: {where}{note}\n")
            continue
        if lowered == "/model" or lowered.startswith("/model "):
            arg = raw[6:].strip()
            if arg:
                conv.model_override = "" if arg.lower() in {"auto", "default"} else arg
            print(f"  model: {conv.model_override or 'auto (the router picks)'}\n")
            continue
        if lowered == "/mode" or lowered.startswith("/mode "):
            arg = raw[5:].strip()
            if arg:
                conv.set_mode(arg)
            print(f"  mode: {conv.mode}\n")
            continue
        if lowered == "/undo":
            if conv.turn == 0:
                print("  nothing to undo\n")
                continue
            result = tracker.restore(workspace.session_id, conv.turn)
            # Take the last exchange out of the model's view as well.
            while len(conv.messages) > 1 and conv.messages[-1].get("role") != "user":
                conv.messages.pop()
            if len(conv.messages) > 1:
                conv.messages.pop()
            conv.turn -= 1
            touched = result["restored"] + result["removed"]
            print(f"  undid the last turn; files restored: {len(touched)}")
            for path in touched:
                print(f"    {path}")
            for item in result["failed"]:
                print(f"    could not restore {item['path']}: {item['error']}")
            print()
            continue
        if lowered == "/changes":
            changes = tracker.changes(workspace.session_id, 0)
            if not changes:
                print("  no file changes this session\n")
                continue
            for item in changes:
                print(f"  {item['kind']:<9} {item['path']}  +{item['added']} -{item['removed']}")
            print()
            continue
        if lowered in {"/todo", "/todos"}:
            print("  " + render_todos(workspace.todos).replace("\n", "\n  ") + "\n")
            continue
        if lowered == "/compact":
            with Busy("compacting", cfg.ui.spinner):
                folded = conv.compact(force=True)
            print(f"  {'folded into the digest: ' + folded if folded else 'nothing to compact'}\n")
            continue
        if lowered == "/commands":
            for command in sorted(conv.commands().values(), key=lambda c: c.name):
                print(f"  /{command.name:<14} {command.description}")
            print()
            continue
        if lowered == "/mcp":
            if not mcp.servers:
                print("  no MCP servers configured ([mcp.<name>] in config.toml)\n")
                continue
            for row in mcp.status():
                state = "running" if row["running"] else f"failed: {row['error']}"
                print(f"  {row['name']}: {state}, {len(row['tools'])} tools")
            print()
            continue
        if lowered == "/persona" or lowered.startswith(("/persona ", "/personas")):
            arg = raw.split(" ", 1)[1].strip() if " " in raw else ""
            if not arg:
                print(hub.listing())
                print("  usage: /persona <name>   or say @name / hey Name\n")
                continue
            target = conv.set_persona(arg)
            if target is None:
                print(f"  no persona {arg!r}; try one of: {hub.names_text()}\n")
                continue
            print(f"  now speaking as {target.name}\n")
            continue
        if lowered == "/memory" or lowered.startswith("/memory ") or lowered == "/mem":
            arg = raw.split(" ", 1)[1].strip() if " " in raw else ""
            stats = store.stats()
            facts_word = "fact" if stats["open_facts"] == 1 else "facts"
            if arg in {"", "list"}:
                print(
                    f"  {stats['open_facts']} {facts_word}, {stats['closed_facts']} closed, "
                    f"{stats['proposed_facts']} proposed, {stats['episodes']} sessions, "
                    f"{stats['journal_entries']} diary lines"
                    f" | {stats['path']}\n"
                )
                facts = store.open_facts()
                for fact in facts[:20]:
                    print(f"   {fact.id:>3}  {fact.line()[2:]}")
                if len(facts) > 20:
                    print(f"   ... and {len(facts) - 20} more")
                if facts:
                    print()
                continue
            if arg == "proposed":
                proposed = store.proposed_facts()
                if not proposed:
                    print("  nothing proposed; every stored fact has been confirmed\n")
                    continue
                for fact in proposed:
                    print(f"   {fact.id:>3}  {fact.line()[2:]}")
                print("  /memory confirm <id>   /memory drop <id>\n")
                continue
            if arg.startswith("confirm "):
                fact_id = arg.split(" ", 1)[1].strip()
                outcome = store.confirm(int(fact_id)) if fact_id.isdigit() else None
                if outcome is None:
                    print(f"  no proposed fact with id {fact_id!r}\n")
                    continue
                fact, closed = outcome
                note = f", replaced {closed}" if closed else ""
                print(f"  confirmed: {fact.line()[2:]}{note}\n")
                continue
            if arg.startswith("drop "):
                fact_id = arg.split(" ", 1)[1].strip()
                if not fact_id.isdigit():
                    print("  usage: /memory drop <id>\n")
                    continue
                fact = store.by_id(int(fact_id))
                if fact is None or fact.status != "proposed" or fact.valid_to:
                    print(f"  no proposed fact with id {fact_id}\n")
                    continue
                store.forget(subject=fact.subject, predicate=fact.predicate, object=fact.object)
                print(f"  dropped: {fact.line()[2:]}\n")
                continue
            if arg.startswith("export"):
                target = arg[len("export") :].strip() or "data/memory-export.json"
                path = Path(target).expanduser()
                if not path.is_absolute():
                    path = cfg.root / path
                written = store.export(path)
                print(f"  wrote {written}\n")
                continue
            if arg == "wipe":
                diary = journal.stats() if cfg.journal.enabled else {"days": 0, "entries": 0}
                print(
                    f"  this deletes {stats['open_facts']} facts, {stats['episodes']} "
                    f"sessions, {stats['journal_entries']} diary lines "
                    f"({diary['days']} day files), and cannot be undone."
                )
                try:
                    answer = input("  type wipe to confirm: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print()
                    answer = ""
                if answer != "wipe":
                    print("  kept everything\n")
                    continue
                store.wipe()
                journal.wipe()
                print("  memory is empty\n")
                continue
            print("  usage: /memory [proposed | confirm <id> | drop <id> | export [path] | wipe]\n")
            continue
        if lowered == "/journal" or lowered.startswith("/journal "):
            arg = raw.split(" ", 1)[1].strip() if " " in raw else ""
            jstats = journal.stats()
            if arg in {"", "stats"}:
                today = datetime.now().astimezone().date()
                day_path = journal.day_path(today)
                state = "written" if day_path.exists() else "empty"
                print(
                    f"  {jstats['days']} days, {jstats['entries']} entries, "
                    f"{jstats['weeks']} weeks, {jstats['bytes']} bytes | {jstats['path']}"
                )
                print(f"  today: {day_path.name} ({state})\n")
                continue
            if arg == "today":
                text = journal.read_day(datetime.now().astimezone().date()).strip()
                print((text or "  nothing written today") + "\n")
                continue
            if arg == "roll":
                pending = journal.complete_weeks()
                if not pending:
                    print("  no finished week needs condensing\n")
                    continue
                with Busy("condensing weeks", cfg.ui.spinner):
                    done = [
                        week_id
                        for week_id in pending[: cfg.journal.weekly_limit]
                        if journal.roll_week(week_id, condense_week)
                    ]
                print(f"  condensed: {', '.join(done) or 'none'}\n")
                continue
            print("  usage: /journal [today | stats | roll]\n")
            continue
        if lowered in {"/help", "?"}:
            print("  /talk                   record one utterance (push to talk)")
            print("  /ear <file.wav>         transcribe a file and run the turn")
            print("  /level                  2-second mic check with peak level")
            print("  /persona [name]         list personas or switch to one")
            print("  /memory                 what is stored about you")
            print("  /memory proposed        facts waiting for a yes")
            print("  /memory confirm|drop <id>  promote or discard a proposal")
            print("  /memory export [path]   write facts and sessions to JSON")
            print("  /memory wipe            delete everything, after you type wipe")
            print("  /journal                the diary: days, entries, weeks")
            print("  /journal today          today's diary lines")
            print("  /journal roll           condense finished weeks now")
            print("  /fix <heard> => <meant> teach the ear a correction")
            print("  /words                  show what the ear has learned about your voice")
            print("  /img <path> [question]  ask about an image")
            print("  /terms <word>           protect a name from autocorrect and bias the ear")
            print("  /cd <dir>               set the working directory (AGENTS.md is read from it)")
            print("  /mode <chat|write|code> what Hive may change")
            print("  /model [name|auto]      pin a model for this session, or follow the router")
            print("  /undo                   undo the last turn, including its file edits")
            print("  /changes                files changed this session")
            print("  /todo                   the current todo list")
            print("  /compact                fold the history into a summary now")
            print("  /commands               custom slash commands (/init, /review, ...)")
            print("  /mcp                    MCP servers and their tools")
            print("  /exit                   leave\n")
            continue
        if lowered.startswith("/terms"):
            term = raw[6:].strip()
            if term:
                normalizer.add_term(term)
                with (cfg.root / "terms.txt").open("a", encoding="utf-8") as fh:
                    fh.write(term + "\n")
                speech.reload_terms()
                print(f"  added {term!r}\n")
            continue
        if lowered.startswith("/fix"):
            rest = raw[4:].strip()
            wrong, _, right = rest.partition("=>")
            if not wrong.strip() or not right.strip():
                print('  usage: /fix <heard> => <meant>   e.g. /fix kwo ra => Quorra\n')
                continue
            speech.teach(wrong, right)
            print(f"  learned {wrong.strip()!r} -> {right.strip()!r}\n")
            continue
        if lowered in {"/words", "/profile"}:
            print(f"  {speech.summary()}")
            print(f"  file: {speech.path}\n")
            continue
        if lowered.startswith("/img"):
            rest = raw[4:].strip()
            if not rest:
                print("  usage: /img <path> [question]\n")
                continue
            path, _, question = rest.partition(" ")
            try:
                message = build_user_message(normalizer.normalize(question).text, path, None)
            except (FileNotFoundError, ValueError) as exc:
                print(f"  {exc}\n")
                continue
            send(Prepared(user_message=message, transcript=f"[image] {question}".strip()))
            continue

        respond(raw)

    finish()
    mcp.stop()
    return 0
