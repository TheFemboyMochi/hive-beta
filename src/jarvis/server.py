"""The local server behind the web client.

OpenCode's shape: a service owns sessions, personas, memory and permissions, and
clients connect to it. There is no public network here. The server binds
127.0.0.1 unless told otherwise, refuses cross-site writes by comparing Origin
to Host, and speaks JSON plus one long poll for job events.

Why long polling and not websockets: one dependency-free loop, one endpoint,
and it survives a browser tab sleeping. The model buffers whole replies anyway,
so there is no token stream worth pushing.
"""

from __future__ import annotations

import json
import os
import mimetypes
import re
import threading
import time
from datetime import datetime
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import modes, update
from . import report as error_report
from .brain import BrainError, TurnCancelled
from . import __version__
from .brains import BrainPool
from .claude import claude_signed_in
from .claude_code import find_claude
from .chat import STOPPED_REPLY, Conversation, Prepared, work_summary
from .config import IDLE_MAX_MINUTES, Config, load_config
from .diagnostics import Diagnostics
from .feedback import Feedback
from .journal import Journal
from .mcp import McpManager
from .memory import MemoryStore
from .mic import Mic
from .normalize import Normalizer
from .permissions import Guard
from .personas import (
    PersonaHub,
    persona_source,
    remove_persona,
    write_persona,
)
from .profile import Profile
from .router import Router
from .sessions import SessionStore, new_id
from .settings import remove_table, set_env, set_table, valid_name
from .snapshots import ChangeTracker
from .tools import build_registry
from .turnlog import TurnLog
from .workspace import Workspace

WEB_ROOT = Path(__file__).with_name("web")
APPROVAL_TIMEOUT_S = 30 * 60  # a card waits this long, then counts as a no
POLL_STEP_S = 0.05


# -- jobs ---------------------------------------------------------------


@dataclass
class Approval:
    name: str
    risk: str
    args: dict
    event: threading.Event = field(default_factory=threading.Event)
    answer: str = "no"

    def decide(self, answer: str) -> None:
        self.answer = answer
        self.event.set()


class Job:
    """One turn in flight: an ordered event log plus a waiting approval."""

    def __init__(self, session_id: str):
        self.id = f"j-{new_id().split('-', 1)[1]}"
        self.session_id = session_id
        self.events: list[dict] = []
        self.status = "running"
        self.error = ""
        self.created_at = time.time()
        self.lock = threading.Lock()
        self.approval: Approval | None = None
        self.stop = threading.Event()  # set by the user's Stop
        self.committing = False  # the reply is being saved: too late to stop

    def emit(self, kind: str, **data: Any) -> dict:
        with self.lock:
            event = {"seq": len(self.events) + 1, "type": kind, **data}
            self.events.append(event)
            return event

    def since(self, after: int) -> list[dict]:
        with self.lock:
            return [event for event in self.events if event["seq"] > after]

    def finish(self, status: str = "done", error: str = "") -> None:
        with self.lock:
            if self.status != "running":
                return  # already stopped: the worker's late finish is a no-op
            self.status = status
            self.error = error
        if status == "error":
            error_report.note("turn", error)
        self.emit("done", status=status, error=error)

    def cancel(self) -> bool:
        """Stop the turn now, as far as the client can tell.

        The worker thread may still be waiting on the model; it notices the
        flag at its next check and throws the result away. Returns False when
        the turn already finished or its reply is being saved.
        """
        with self.lock:
            if self.status != "running" or self.committing:
                return False
            self.stop.set()
            approval = self.approval
            self.approval = None
        if approval is not None:
            approval.decide("no")  # a tool waiting for approval gives up
        self.finish("cancelled")
        return True

    def commit(self) -> bool:
        """Claim the right to save a reply. False if the user stopped first."""
        with self.lock:
            if self.stop.is_set():
                return False
            self.committing = True
            return True

    def ask(self, name: str, risk: str, args: dict) -> Approval:
        approval = Approval(name, risk, args)
        with self.lock:
            if self.stop.is_set():
                approval.decide("no")  # stopped: never show a card for a dead turn
                return approval
            self.approval = approval
        self.emit("approval", name=name, risk=risk, args=args)
        return approval

    def expire(self, approval: Approval) -> None:
        """Nobody answered in time: take the card down and say why."""
        with self.lock:
            if self.approval is not approval:
                return
            self.approval = None
        approval.decide("no")
        self.emit("approval_done", decision="expired")

    def answer(self, decision: str) -> bool:
        with self.lock:
            approval = self.approval
            self.approval = None  # one answer per request, no late re-answers
        if approval is None:
            return False
        approval.decide(decision)
        self.emit("approval_done", decision=decision)
        return True


# -- the service --------------------------------------------------------


class Service:
    def __init__(self, cfg: Config, profile: Profile | None = None):
        self.cfg = cfg
        # An explicit profile survives a config reload, which is what the
        # tests want and what an alternate profile path would need later.
        self._profile = profile
        self.brain = BrainPool(cfg)
        self.store = MemoryStore(cfg.memory.path, cfg.memory.budget_tokens)
        self.store.purge_episodes(90)
        self.journal = Journal(cfg.journal.directory, enabled=cfg.journal.enabled)
        for day, when, kind, text in list(self.journal.iter_entries()):
            self.store.add_journal(day, kind, text, when=when)
        self.sessions = SessionStore(cfg.server.sessions)
        self.profile = self._profile or Profile(cfg.root / "User.md")
        self.feedback = Feedback(
            cfg.feedback.directory,
            cfg.feedback.webhook,
            fmt=cfg.feedback.format,
            issues=cfg.feedback.issues,
        )
        self.router = Router(cfg.router, cfg.models, self.brain)
        self.normalizer = Normalizer(cfg.root / "terms.txt")
        self.log = TurnLog(
            cfg.log.turns,
            store_text=cfg.log.store_text,
            retention_days=cfg.log.retention_days,
            max_bytes=cfg.log.max_bytes,
        )
        self.log.prune()
        self.conversations: dict[str, Conversation] = {}
        self.jobs: dict[str, Job] = {}
        from .remote import RemoteAccess

        self.remote = RemoteAccess(cfg.remote.state)
        self.remote_listener = None  # set by serve(); None in tests and the REPL
        self.port = 0  # the port actually bound, set by serve() and the window
        self.active: dict[str, Job] = {}
        self.turn_locks: dict[str, threading.Lock] = {}
        self.lock = threading.RLock()
        self._mic: Mic | None = None
        self.tracker = ChangeTracker(cfg.tools.snapshots)
        self.diagnostics = self._diagnostics(cfg)
        self.mcp = McpManager(list(cfg.mcp))
        self.mcp.start()
        self.mcp.on_ready(self._add_mcp_skills)

    @staticmethod
    def _diagnostics(cfg: Config) -> Diagnostics:
        return Diagnostics(
            enabled=cfg.diagnostics.enabled,
            commands=cfg.diagnostics.commands,
            timeout_s=cfg.diagnostics.timeout_s,
        )

    def _add_mcp_skills(self, skills) -> None:
        """MCP servers start in the background; late tools join open sessions."""
        with self.lock:
            conversations = list(self.conversations.values())
        for conv in conversations:
            for skill in skills:
                if conv.registry.get(skill.name) is None:
                    conv.registry.register(skill)

    def default_workdir(self) -> Path:
        return Path(self.cfg.tools.workdir or self.cfg.tools.roots[0])

    # -- updates --------------------------------------------------------

    UPDATE_CHECK_S = 6 * 3600
    _update_cache: tuple[float, dict] | None = None

    def update_status(self, *, root: Path | None = None, fetch_json=None) -> dict:
        """Is a newer release out? Asks GitHub at most every few hours."""
        root = root or error_report.install_root()
        current = update.read_release(root)
        base = {"available": False, "current": current, "version": __version__}
        if update.is_source_install(root):
            return {**base, "reason": "source install"}
        repo = update.find_repo(root, self.cfg.feedback.issues)
        if not repo or not current:
            return {**base, "reason": "no release to compare with"}
        cached = self._update_cache
        if cached and time.time() - cached[0] < self.UPDATE_CHECK_S and cached[1].get("repo") == repo:
            latest = cached[1]
        else:
            try:
                latest = update.latest_release(repo, fetch_json or update._fetch_json)
            except update.UpdateError as exc:
                return {**base, "reason": str(exc)}
            latest = {**latest, "repo": repo}
            self._update_cache = (time.time(), latest)
        tag = latest.get("tag", "")
        windows = os.name == "nt"
        return {
            **base,
            "available": update.newer(tag, current),
            "latest": tag,
            "name": latest.get("name", tag),
            "url": latest.get("url", ""),
            "notes": latest.get("notes", ""),
            "command": "double-click update.cmd" if windows else "./hive update",
        }

    def start_update(self, *, root: Path | None = None, spawn=None, exit_after: float | None = 1.0) -> dict:
        """The "update now" button: hand over to the updater, then close.

        The updater runs in its own process, waits for this one to let go of
        the port, updates, and opens Hive again in the same mode. Hive has to
        be closed for that: on Windows a running Hive holds files pip needs.
        """
        import subprocess
        import sys

        root = root or error_report.install_root()
        if update.is_source_install(root):
            raise ValueError("this is the source install; it is never updated from GitHub")
        if self.active:
            raise ValueError("a reply is still being written; wait for it or press Stop, then update")
        mode = os.environ.get("HIVE_LAUNCH_MODE", "serve")
        command = [
            sys.executable, "-X", "utf8", "-m", "jarvis", "update",
            "--wait", "--port", str(self.port or self.cfg.server.port), "--relaunch", mode,
        ]
        env = dict(os.environ, PYTHONPATH="src")
        env.pop("HIVE_NO_UTF8_RERUN", None)
        if spawn is None:
            if os.name == "nt":
                # Its own console window, so the user can watch it work.
                subprocess.Popen(command, cwd=root, env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
            else:
                log_path = root / "data" / "logs" / "update.log"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log = open(log_path, "a", encoding="utf-8")
                subprocess.Popen(
                    command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                )
        else:
            spawn(command, root, env)
        if exit_after is not None:
            threading.Thread(target=self._exit_for_update, args=(exit_after,), daemon=True).start()
        return {"started": True, "mode": mode}

    def _exit_for_update(self, delay: float) -> None:
        time.sleep(delay)  # let the answer reach the page first
        try:
            if self.remote_listener is not None:
                self.remote_listener.stop()
        except Exception:
            pass
        worker = threading.Thread(target=self.shutdown, daemon=True)
        worker.start()
        worker.join(20)  # session summaries, but never hold the update for long
        os._exit(0)

    def whats_new(self, root: Path | None = None) -> dict:
        """This version's section of CHANGELOG.md."""
        root = root or error_report.install_root()
        try:
            text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        except OSError:
            return {"version": __version__, "notes": ""}
        match = re.search(
            rf"^## {re.escape(__version__)}\s*$(.*?)(?=^## |\Z)", text, flags=re.M | re.S
        )
        return {"version": __version__, "notes": match.group(1).strip() if match else ""}

    def _check_workdir(self, raw: str) -> Path:
        target = Path(str(raw)).expanduser().resolve()
        if not target.is_dir():
            raise ValueError(f"{target} is not a directory")
        roots = [Path(root).resolve() for root in self.cfg.tools.roots]
        if not any(target == root or root in target.parents for root in roots):
            raise ValueError(f"{target} is outside the allowed roots")
        return target

    # -- sessions -------------------------------------------------------

    def create(
        self, title: str = "", persona: str = "", mode: str = "", workdir: str = ""
    ) -> dict:
        persona = persona or self.cfg.personas.default
        chosen = modes.parse(mode or self.cfg.tools.mode)
        where = self._check_workdir(workdir) if workdir else self.default_workdir()
        return self.sessions.create(
            title=title, persona=persona, mode=chosen, workdir=str(where)
        )

    def open(self, session_id: str) -> Conversation:
        with self.lock:
            cached = self.conversations.get(session_id)
            if cached is not None:
                return cached
            row = self.sessions.get(session_id)
            if row is None:
                raise KeyError(session_id)
            hub = PersonaHub(
                self.cfg.personas.directory,
                self.cfg.identity.name,
                self.cfg.identity.user,
                row["persona"] or self.cfg.personas.default,
            )
            guard = Guard.from_config(
                self.cfg,
                ask=lambda name, risk, args: self._ask(session_id, name, risk, args),
                interactive=True,
            )
            workdir = Path(row.get("workdir") or self.default_workdir())
            if not workdir.is_dir():
                workdir = self.default_workdir()
            workspace = Workspace(
                workdir=workdir,
                session_id=session_id,
                tracker=self.tracker,
                todos=list(row.get("todos") or []),
                on_todos=lambda todos: self._todos_changed(session_id, todos),
            )
            guard.workspace = workspace
            registry = build_registry(
                hub,
                guard,
                self.store,
                roots=self.cfg.tools.roots,
                mode=row["mode"],
                workspace=workspace,
                diagnostics=self.diagnostics,
                extra=self.mcp.skills(),
            )
            conv = Conversation(
                self.cfg,
                self.brain,
                hub,
                self.store,
                registry,
                guard,
                self.router,
                self.normalizer,
                self.journal,
                self.log,
                session_id=session_id,
                profile=self.profile,
                mode=row["mode"],
                started_at=row["created_at"],
                messages=self.sessions.messages(session_id),
                digest=row["digest"],
                workspace=workspace,
            )
            conv.model_override = row.get("model") or ""
            self.conversations[session_id] = conv
            conv.on_tool = lambda name, args, outcome: self._tool_event(
                session_id, name, args, outcome
            )
            self.turn_locks.setdefault(session_id, threading.Lock())
            return conv

    def turn_lock(self, session_id: str) -> threading.Lock:
        with self.lock:
            return self.turn_locks.setdefault(session_id, threading.Lock())

    def set_mode(self, session_id: str, mode: str) -> str:
        chosen = modes.parse(mode)
        self.open(session_id).set_mode(chosen)
        self.sessions.set_mode(session_id, chosen)
        return chosen

    def set_workdir(self, session_id: str, path: str) -> str:
        if session_id in self.active:
            raise ValueError("a turn is still running")
        target = self.open(session_id).set_workdir(str(self._check_workdir(path)))
        self.sessions.set_workdir(session_id, str(target))
        return str(target)

    # -- the phone ------------------------------------------------------

    def remote_status(self) -> dict:
        from .remote import addresses

        listener = self.remote_listener
        port = self.cfg.remote.port
        return {
            "enabled": self.cfg.remote.enabled,
            "listening": bool(listener and listener.running),
            "error": listener.error if listener else "",
            "port": port,
            "addresses": [
                {**row, "url": f"http://{row['ip']}:{port}"} for row in addresses()
            ],
            "devices": self.remote.view(),
        }

    def set_remote(self, enabled: bool) -> dict:
        set_table(self.config_path(), "remote", {"enabled": enabled})
        self.cfg = replace(self.cfg, remote=replace(self.cfg.remote, enabled=enabled))
        listener = self.remote_listener
        if listener is not None:
            if enabled:
                listener.start()
            else:
                listener.stop()
        return self.remote_status()

    def set_model(self, session_id: str, model: str) -> str:
        """Pin a model for this session, or "" to go back to the router."""
        model = str(model or "").strip()
        if len(model) > 200 or any(ch.isspace() for ch in model):
            raise ValueError("a model name is one word, at most 200 characters")
        self.open(session_id).model_override = model
        self.sessions.set_model(session_id, model)
        return model

    def models(self, refresh: bool = False) -> dict:
        """What the model picker offers: configured roles, then each provider's list."""
        cfg = self.cfg
        now = time.time()
        cache = getattr(self, "_model_cache", None)
        if refresh or cache is None or now - cache[0] > 600:
            providers = []
            for provider in cfg.providers.values():
                listed = self.brain.catalog(provider.name) if hasattr(self.brain, "catalog") else {
                    "ok": False, "models": [], "error": "no catalog"
                }
                prefix = "" if provider.name == cfg.default_provider else f"{provider.name}/"
                providers.append(
                    {
                        "name": provider.name,
                        "label": provider.label or provider.name,
                        "default": provider.name == cfg.default_provider,
                        "models": [f"{prefix}{name}" for name in listed.get("models", [])],
                        "error": listed.get("error", ""),
                    }
                )
            cache = (now, providers)
            self._model_cache = cache
        roles = {
            role: value
            for role, value in (
                ("reasoner", cfg.models.reasoner),
                ("coder", cfg.models.coder),
                ("subagent", cfg.models.subagent),
                ("router", cfg.models.router),
            )
            if value
        }
        return {"roles": roles, "providers": cache[1]}

    def _todos_changed(self, session_id: str, todos: list[dict]) -> None:
        self.sessions.set_todos(session_id, todos)
        job = self.active.get(session_id)
        if job is not None:
            job.emit("todos", todos=todos)

    def changes(self, session_id: str, message_id: int = 0) -> dict:
        """Files this session changed on disk, with diffs, from a message on."""
        if self.sessions.get(session_id) is None:
            raise KeyError(session_id)
        since = 0
        if message_id:
            since = self.sessions.user_turn_for(session_id, message_id) or message_id
        return {"changes": self.tracker.changes(session_id, since)}

    def commands(self, session_id: str = "") -> list[dict]:
        if session_id:
            found = self.open(session_id).commands()
        else:
            from .commands import load_commands

            found = load_commands(self.cfg.root, self.default_workdir())
        return [
            {"name": c.name, "description": c.description, "source": c.source}
            for c in sorted(found.values(), key=lambda c: c.name)
        ]

    def set_persona(self, session_id: str, token: str) -> dict | None:
        conv = self.open(session_id)
        target = conv.set_persona(token)
        if target is None:
            return None
        self.sessions.set_persona(session_id, target.key)
        return self.persona_dict(target)

    def delete(self, session_id: str) -> bool:
        with self.lock:
            self.conversations.pop(session_id, None)
            self.turn_locks.pop(session_id, None)
        return self.sessions.delete(session_id)

    def personas(self) -> list[dict]:
        hub = PersonaHub(
            self.cfg.personas.directory,
            self.cfg.identity.name,
            self.cfg.identity.user,
            self.cfg.personas.default,
        )
        return [self.persona_dict(item) for item in hub.names()]

    @staticmethod
    def persona_dict(persona) -> dict:
        return {
            "key": persona.key,
            "name": persona.name,
            "short": persona.short,
            "description": persona.description,
            "palette": persona.palette,
            "model": persona.model,
        }

    # -- the turn -------------------------------------------------------

    def _remember(self, job: Job) -> None:
        """Keep the job log bounded; a server can run for days."""
        with self.lock:
            self.jobs[job.id] = job
            if len(self.jobs) <= 200:
                return
            for key, old in list(self.jobs.items()):
                if old.status == "running":
                    continue
                self.jobs.pop(key, None)
                if len(self.jobs) <= 150:
                    break

    def send(self, session_id: str, text: str, via: str = "text") -> Job:
        if not text.strip():
            raise ValueError("empty message")
        self.open(session_id)
        job = Job(session_id)
        self._remember(job)
        thread = threading.Thread(
            target=self._drive,
            args=(session_id, job, text, via),
            daemon=True,
        )
        thread.start()
        return job

    def cancel(self, session_id: str) -> dict:
        """The Stop button / double Esc: end the session's running turn."""
        job = self.active.get(session_id)
        if job is None:
            return {"stopped": False, "job": ""}
        return {"stopped": job.cancel(), "job": job.id}

    def _stopped(self, session_id: str, via: str) -> None:
        """Record a stopped turn: the question stays, the answer says it was cut off."""
        conv = self.conversations.get(session_id)
        persona = conv.hub.current.key if conv is not None else ""
        self.sessions.add_message(session_id, "assistant", STOPPED_REPLY, persona, via)
        if conv is not None:
            self.sessions.set_digest(session_id, conv.digest)

    def retry(self, session_id: str) -> Job:
        """Replace the newest reply by re-running the user turn that earned it."""
        if self.sessions.get(session_id) is None:
            raise KeyError(session_id)
        text = self.sessions.last_user_text(session_id)
        if not text:
            raise ValueError("nothing to retry")
        conv = self.open(session_id)
        if not self.sessions.drop_last_assistant(session_id):
            raise ValueError("nothing to retry")
        job = Job(session_id)
        self._remember(job)
        thread = threading.Thread(
            target=self._rerun,
            args=(conv, session_id, job, text),
            daemon=True,
        )
        thread.start()
        return job

    def revert(self, session_id: str, message_id: int, files: bool = True) -> dict:
        """Drop one message and everything after it, then reopen the session.

        With `files` (the default), every file Hive's tools changed from that
        turn on goes back to how it was before, and files it created are
        removed. Reverting an answer undoes the edits of the turn that produced
        it. Changes made by shell commands are not tracked; `shell_ran` says
        when the reverted turns ran any, so the client can warn.
        """
        if self.sessions.get(session_id) is None:
            raise KeyError(session_id)
        with self.turn_lock(session_id):
            if session_id in self.active:
                raise ValueError("a turn is still running")
            turn = self.sessions.user_turn_for(session_id, message_id)
            doomed = [
                m for m in self.sessions.messages(session_id) if m["id"] >= message_id
            ]
            deleted = self.sessions.delete_from(session_id, message_id)
            if not deleted:
                raise ValueError("no such message")
            restored = {"restored": [], "removed": [], "failed": []}
            if files:
                restored = self.tracker.restore(session_id, turn or message_id)
            shell_ran = any(
                item.get("name") == "shell.run" and item.get("ok")
                for message in doomed
                for item in message.get("work") or []
            )
            with self.lock:
                self.conversations.pop(session_id, None)
            return {
                "deleted": deleted,
                "files": restored,
                "shell_ran": shell_ran,
                "session": self.sessions.get(session_id),
                "messages": self.sessions.messages(session_id),
            }

    def undo(self, session_id: str) -> dict:
        """Revert the newest user turn: its messages and its file changes."""
        messages = self.sessions.messages(session_id)
        users = [m for m in messages if m["role"] == "user"]
        if not users:
            raise ValueError("nothing to undo")
        return self.revert(session_id, users[-1]["id"])

    def compact(self, session_id: str) -> Job:
        """Fold the session's history into its digest now (the /compact command)."""
        conv = self.open(session_id)
        job = Job(session_id)
        self._remember(job)

        def run() -> None:
            with self.turn_lock(session_id):
                self.active[session_id] = job
                try:
                    job.emit("status", text="compacting")
                    folded = conv.compact(force=True)
                    self.sessions.set_digest(session_id, conv.digest)
                    job.emit("compacted", text=folded, digest=conv.digest)
                    job.finish("done")
                except Exception as exc:
                    job.finish("error", f"{type(exc).__name__}: {exc}")
                finally:
                    self.active.pop(session_id, None)

        threading.Thread(target=run, daemon=True).start()
        return job

    def _rerun(self, conv, session_id: str, job: Job, text: str) -> None:
        with self.turn_lock(session_id):
            self.active[session_id] = job
            try:
                job.emit("status", text="thinking")
                conv.cancelled = job.stop.is_set
                turn = self.sessions.user_turn_for(session_id, 1 << 62)
                report = conv.retry(text, turn_key=turn)
                if report is None:
                    job.finish("error", "no user turn to retry")
                    return
                self._save_report(conv, session_id, job, report, "retry")
                job.finish("done")
            except TurnCancelled:
                self._stopped(session_id, "retry")
            except BrainError as exc:
                job.finish("error", str(exc))
            except Exception as exc:
                job.finish("error", f"{type(exc).__name__}: {exc}")
            finally:
                self.active.pop(session_id, None)

    def _drive(self, session_id: str, job: Job, text: str, via: str) -> None:
        with self.turn_lock(session_id):
            self.active[session_id] = job
            try:
                self._turn(session_id, job, text, via)
            except TurnCancelled:
                self._stopped(session_id, via)
            except BrainError as exc:
                job.finish("error", str(exc))
            except Exception as exc:  # never leave a job running forever
                job.finish("error", f"{type(exc).__name__}: {exc}")
            finally:
                self.active.pop(session_id, None)

    def _turn(self, session_id: str, job: Job, text: str, via: str) -> None:
        conv = self.open(session_id)
        job.emit("status", text="reading")
        prepared: Prepared | None = conv.prepare(text)
        if prepared is None:
            job.finish("error", "could not read that turn")
            return
        if prepared.switched:
            self.sessions.set_persona(session_id, conv.hub.current.key)
            job.emit(
                "persona",
                key=conv.hub.current.key,
                short=conv.hub.current.short,
                name=conv.hub.current.name,
            )
        if not prepared.transcript:
            job.finish("done")
            return
        if prepared.shown:
            job.emit("status", text="checked")
        saved = self.sessions.add_message(
            session_id,
            "user",
            prepared.transcript,
            conv.hub.current.key,
            via,
        )
        job.emit("user", message=saved)
        if prepared.command_mode and prepared.command_mode != conv.mode:
            self.sessions.set_mode(session_id, prepared.command_mode)
            job.emit("mode", mode=prepared.command_mode)
        job.emit("status", text="thinking")
        conv.cancelled = job.stop.is_set
        report = conv.send(prepared, via, turn_key=saved["id"])
        self._save_report(conv, session_id, job, report, via)
        job.finish("done")

    def _save_report(self, conv, session_id: str, job: Job, report, via: str) -> None:
        if not job.commit():
            # Stopped after the model answered but before it was saved. The
            # conversation already holds the reply; swap it for the marker so
            # memory and the database agree.
            if conv.messages and conv.messages[-1].get("role") == "assistant":
                conv.messages[-1] = {"role": "assistant", "content": STOPPED_REPLY}
            raise TurnCancelled()
        self.sessions.add_message(
            session_id,
            "assistant",
            report.reply,
            report.persona,
            via,
            report.thinking,
            report.work,
        )
        self.sessions.set_digest(session_id, conv.digest)
        self.sessions.set_persona(session_id, report.persona)
        job.emit(
            "reply",
            text=report.reply,
            persona=report.persona,
            short=report.persona_short,
            name=report.persona_name,
            thinking=report.thinking,
            via=via,
            work=report.work,
            work_summary=work_summary(report.work),
            meta={
                "route": report.route,
                "tools": report.tool_calls,
                "llm_ms": report.llm_ms,
                "total_ms": report.total_ms,
                "model": report.model,
                "usage": report.usage,
                "truncated": report.truncated,
                "folded": report.folded,
                "fixed": report.shown,
            },
        )

    def finish(self, session_id: str) -> Job:
        job = Job(session_id)
        self._remember(job)
        thread = threading.Thread(target=self._finish, args=(session_id, job), daemon=True)
        thread.start()
        return job

    def _finish(self, session_id: str, job: Job) -> None:
        with self.turn_lock(session_id):
            self.active[session_id] = job
            try:
                conv = self.open(session_id)
                if conv.turn == 0:
                    job.finish("done")
                    return
                job.emit("status", text="saving memory")
                summary = conv.finish()
                if summary:
                    self.sessions.mark_summarised(session_id)
                    job.emit("summary", text=summary)
                job.finish("done")
            except Exception as exc:
                job.finish("error", f"{type(exc).__name__}: {exc}")
            finally:
                self.active.pop(session_id, None)

    def _tool_event(
        self, session_id: str, name: str, args: dict, outcome
    ) -> None:
        """Feed the client's activity trail while a turn is still running."""
        job = self.active.get(session_id)
        if job is None:
            return
        detail = ""
        for value in (args or {}).values():
            if isinstance(value, str) and value.strip():
                detail = value.strip()
                break
        job.emit(
            "tool",
            name=name,
            detail=detail[:120],
            ok=bool(getattr(outcome, "ok", False)),
        )

    def _ask(self, session_id: str, name: str, risk: str, args: dict) -> str:
        job = self.active.get(session_id)
        if job is None:
            return "no"
        approval = job.ask(name, risk, args)
        if not approval.event.wait(APPROVAL_TIMEOUT_S):
            job.expire(approval)
            return "no"
        return approval.answer

    # -- microphone -----------------------------------------------------

    def mic(self) -> Mic:
        """Built on first use so a headless test never loads whisper."""
        with self.lock:
            if self._mic is None:
                self._mic = Mic(self.cfg)
            return self._mic

    def warm_voice(self) -> None:
        threading.Thread(target=self.mic().warm, daemon=True).start()

    # -- settings -------------------------------------------------------

    def config_path(self) -> Path:
        return self.cfg.root / "config.toml"

    def env_path(self) -> Path:
        return self.cfg.root / ".env"

    def settings_view(self) -> dict:
        cfg = self.cfg
        providers = []
        for provider in cfg.providers.values():
            key = cfg.key_for(provider.name)
            signed_in = not key and (
                (provider.kind == "anthropic" and claude_signed_in())
                or (provider.kind == "claude-code" and find_claude() is not None)
            )
            providers.append(
                {
                    "name": provider.name,
                    "label": provider.label or provider.name,
                    "base_url": provider.base_url,
                    "key_env": provider.key_env,
                    "has_key": bool(key) or signed_in,
                    "signed_in": signed_in,
                    "kind": provider.kind,
                    "key_hint": f"...{key[-4:]}" if len(key) >= 8 else "",
                    "default": provider.name == cfg.default_provider,
                }
            )
        return {
            "identity": {
                "name": cfg.identity.name,
                "short": cfg.identity.short,
                "user": cfg.identity.user,
            },
            "default_provider": cfg.default_provider,
            "providers": providers,
            "models": {
                "reasoner": cfg.models.reasoner,
                "router": cfg.models.router,
                "coder": cfg.models.coder,
                "subagent": cfg.models.subagent,
            },
            "voice": {
                "stt_model": cfg.voice.stt_model,
                "max_seconds": cfg.voice.max_seconds,
                "auto_stop": cfg.voice.auto_stop,
                "silence_floor": cfg.voice.silence_floor,
            },
            "modes": {"current": cfg.tools.mode, "labels": modes.LABELS},
            "ui": {"idle_minutes": cfg.ui.idle_minutes},
            "safety": cfg.safety.as_view(),
            "feedback": {
                "webhook": bool(cfg.feedback.webhook),
                "format": cfg.feedback.format,
                "pending": len(self.feedback.pending()),
                "issues": bool(cfg.feedback.issues),
            },
            "paths": {
                "config": str(self.config_path()),
                "env": str(self.env_path()),
                "sessions": str(cfg.server.sessions),
                "memory": str(cfg.memory.path),
                "profile": str(self.profile.path),
                "feedback": str(self.feedback.directory),
                "roots": [str(root) for root in cfg.tools.roots],
            },
        }

    def reload(self) -> None:
        """Re-read config.toml and rebuild what depends on it. Sessions survive."""
        with self.lock:
            self.cfg = load_config(self.config_path())
            self.profile = self._profile or Profile(self.cfg.root / "User.md")
            self.brain = BrainPool(self.cfg)
            self._model_cache = None  # providers or keys may have changed
            self.router = Router(self.cfg.router, self.cfg.models, self.brain)
            self.diagnostics = self._diagnostics(self.cfg)
            self.conversations.clear()
            if self._mic is not None:
                self._mic.cancel()
            self._mic = None

    def save_provider(self, data: dict) -> dict:
        name = str(data.get("name") or "").strip().lower()
        if not valid_name(name):
            raise ValueError("a provider name is 2-32 of a-z, 0-9, - and _")
        base_url = str(data.get("base_url") or "").strip().rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        known = self.cfg.providers.get(name)
        key_env = str(data.get("key_env") or (known.key_env if known else "")).strip()
        if not key_env:
            key_env = f"{name.upper().replace('-', '_')}_API_KEY"
        label = str(data.get("label") or (known.label if known else "")).strip()
        set_table(
            self.config_path(),
            f"providers.{name}",
            {"base_url": base_url, "key_env": key_env},
        )
        mute = str(data.get("api_key") or "").strip()
        if mute:
            set_env(self.env_path(), key_env, mute)
            os.environ[key_env] = mute
        self.reload()
        return {"provider": next(p for p in self.settings_view()["providers"] if p["name"] == name)}

    def delete_provider(self, name: str) -> bool:
        if name == self.cfg.default_provider:
            raise ValueError("the default provider cannot be removed")
        if name not in self.cfg.providers:
            raise KeyError(name)
        remove_table(self.config_path(), f"providers.{name}")
        self.reload()
        return True

    def set_default_provider(self, name: str) -> dict:
        if name not in self.cfg.providers:
            raise KeyError(name)
        set_table(self.config_path(), "brain", {"provider": name})
        self.reload()
        return self.settings_view()

    def save_models(self, data: dict) -> dict:
        current = {
            "reasoner": self.cfg.models.reasoner,
            "router": self.cfg.models.router,
            "coder": self.cfg.models.coder,
        }
        values = {}
        for role in ("reasoner", "router", "coder"):
            if role in data:
                value = str(data.get(role) or "").strip()
                if role != "coder" and not value:
                    raise ValueError(f"{role} cannot be empty")
                # An empty coder is meaningful: the reasoner answers instead.
                values[role] = value if role == "coder" else (value or current[role])
        if values:
            set_table(self.config_path(), "models", values)
            self.reload()
        return self.settings_view()

    def save_ui(self, data: dict) -> dict:
        """Window preferences from the Settings sheet (the sleep screen)."""
        values: dict = {}
        if "idle_minutes" in data:
            try:
                minutes = int(data.get("idle_minutes"))
            except (TypeError, ValueError):
                raise ValueError("idle_minutes must be a whole number") from None
            if not 0 <= minutes <= IDLE_MAX_MINUTES:
                raise ValueError(f"idle_minutes must be 0 (off) to {IDLE_MAX_MINUTES}")
            values["idle_minutes"] = minutes
        if values:
            set_table(self.config_path(), "ui", values)
            self.reload()
        return self.settings_view()

    def probe(self, name: str) -> dict:
        if name not in self.cfg.providers:
            raise KeyError(name)
        return self.brain.catalog(name)

    SAFETY_POLICIES = (
        "file_writes", "shell", "memory_writes", "mcp", "web", "subagents",
        "persona_switch", "outside_workdir", "dangerous_commands",
    )
    SAFETY_LISTS = ("shell_allow", "shell_deny", "protected_paths")

    def save_safety(self, data: dict) -> dict:
        values: dict = {}
        for key in self.SAFETY_POLICIES:
            if key in data:
                value = str(data.get(key) or "").strip().lower()
                if value not in {"ask", "allow", "block"}:
                    raise ValueError(f"{key} must be ask, allow or block")
                values[key] = value
        for key in self.SAFETY_LISTS:
            if key in data:
                raw = data.get(key)
                if isinstance(raw, str):
                    raw = raw.splitlines()
                if not isinstance(raw, list):
                    raise ValueError(f"{key} must be a list of patterns")
                items = [str(item).strip() for item in raw if str(item).strip()]
                if any(len(item) > 300 for item in items) or len(items) > 200:
                    raise ValueError(f"{key} has too many or too long entries")
                values[key] = items
        if values:
            set_table(self.config_path(), "safety", values)
            self.reload()
        return self.settings_view()

    def save_profile(self, data: dict) -> dict:
        self.profile.save(data)
        return self.profile.view()

    def leave_feedback(self, data: dict) -> dict:
        """One note from a tester. Saved first, forwarded second."""
        text = str(data.get("text") or "").strip()
        if not text:
            raise ValueError("feedback is empty")
        context = data.get("context")
        if not isinstance(context, dict):
            context = {}
        clean_context = {
            str(key)[:40]: str(value)[:200]
            for key, value in list(context.items())[:8]
        }
        return self.feedback.submit(
            text,
            contact=str(data.get("contact") or ""),
            context=clean_context,
            version=str(data.get("version") or "") or __version__,
        )

    def open_issue(self, data: dict) -> dict:
        """Open a pre-filled GitHub issue in the desktop browser.

        Only a URL this server built from `[feedback] issues` is opened, so a
        page cannot use this to launch an arbitrary address.
        """
        url = str(data.get("url") or "")
        repo = self.cfg.feedback.issues.strip().removesuffix(".git").rstrip("/")
        if not repo or not url.startswith(repo + "/issues/new?"):
            raise ValueError("not this build's issue link")
        import webbrowser

        opened = False
        try:
            opened = bool(webbrowser.open(url))
        except Exception:
            opened = False
        return {"opened": opened, "url": url}

    def flush_feedback(self) -> dict:
        """Retry every note on disk that never reached the webhook."""
        return self.feedback.flush()

    # -- persona files --------------------------------------------------

    def persona_files(self) -> list[dict]:
        return [
            persona_source(self.cfg.personas.directory, p["key"]) or {}
            for p in self.personas()
        ]

    def save_persona(self, key: str, data: dict) -> dict:
        saved = write_persona(self.cfg.personas.directory, key, data)
        self.reload()
        return saved

    def delete_persona(self, key: str) -> bool:
        if key == self.cfg.personas.default:
            raise ValueError("the default persona cannot be removed")
        if key not in {persona["key"] for persona in self.personas()}:
            raise KeyError(key)
        if len(self.personas()) <= 1:
            raise ValueError("at least one persona has to stay")
        remove_persona(self.cfg.personas.directory, key)
        self.reload()
        return True

    # -- shutdown -------------------------------------------------------

    def shutdown(self) -> None:
        """One episode per touched session, so a closed tab still remembers."""
        if self._mic is not None:
            self._mic.cancel()
        self.mcp.stop()
        conversations = list(self.conversations.values())
        for conv in conversations:
            if conv.turn == 0:
                continue
            try:
                summary = conv.finish()
            except Exception:
                continue
            if summary:
                self.sessions.mark_summarised(conv.session_id)
                self.sessions.set_digest(conv.session_id, conv.digest)


# -- HTTP ---------------------------------------------------------------


def _json_default(value: Any) -> Any:
    return str(value)


class Handler(BaseHTTPRequestHandler):
    server_version = f"Hive/{__version__}"
    protocol_version = "HTTP/1.1"
    service: Service

    # -- plumbing -------------------------------------------------------

    def log_message(self, fmt: str, *args: Any) -> None:
        if self.server.quiet:  # type: ignore[attr-defined]
            return
        super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, default=_json_default).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        if status >= 500:
            error_report.note(f"{self.command} {urlparse(self.path).path}", message)
        self._json({"error": message}, status)

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("bad length")
        if length <= 0 or length > 1_000_000:
            raise ValueError("bad body")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("body is not JSON")
        if not isinstance(data, dict):
            raise ValueError("body is not an object")
        return data

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # curl and the tests
        host = self.headers.get("Host") or ""
        try:
            parsed = urlparse(origin)
        except ValueError:
            return False
        return parsed.netloc == host

    _LOOPBACK = {"localhost", "127.0.0.1", "::1"}

    def _host_ok(self) -> bool:
        """Refuse requests addressed to a name other than this machine.

        Without this a web page could use DNS rebinding to point its own
        domain at 127.0.0.1 and drive the API (Origin would match Host).
        """
        raw = (self.headers.get("Host") or "").strip().lower()
        if not raw:
            return True  # HTTP/1.0 clients and the tests
        if raw.startswith("["):
            name = raw[1:].split("]", 1)[0]
        else:
            name = raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw
        if name in self._LOOPBACK or name.endswith(".localhost"):
            return True
        bound = str(self.server.server_address[0]).lower()
        return bool(bound) and bound not in {"0.0.0.0", "::"} and name == bound

    # -- routes ---------------------------------------------------------

    def do_GET(self) -> None:
        if not self._host_ok():
            self._error(403, "unexpected Host header")
            return
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self._api_get(path, query)
            else:
                self._static(path)
        except BrokenPipeError:
            return
        except KeyError as exc:
            self._error(404, f"no such session {exc}")
        except ValueError as exc:
            self._error(400, str(exc))
        except Exception as exc:
            self._error(500, f"{type(exc).__name__}: {exc}")

    def do_POST(self) -> None:
        self._write("POST")

    def do_PATCH(self) -> None:
        self._write("PATCH")

    def do_PUT(self) -> None:
        self._write("PUT")

    def do_DELETE(self) -> None:
        self._write("DELETE")

    def _write(self, method: str) -> None:
        if not self._host_ok():
            self._error(403, "unexpected Host header")
            return
        if not self._same_origin():
            self._error(403, "cross-origin write refused")
            return
        parsed = urlparse(self.path)
        try:
            self._api_write(method, parsed.path)
        except KeyError as exc:
            self._error(404, f"no such session {exc}")
        except ValueError as exc:
            self._error(400, str(exc))
        except Exception as exc:
            self._error(500, f"{type(exc).__name__}: {exc}")

    def _api_get(self, path: str, query: dict) -> None:
        service = self.service
        if path == "/api/state":
            self._json(
                {
                    "identity": {
                        "name": self.service.cfg.identity.name,
                        "short": self.service.cfg.identity.short,
                        "user": self.service.cfg.identity.user,
                    },
                    "model": self.service.cfg.models.reasoner,
                    "mode": self.service.cfg.tools.mode,
                    "modes": modes.LABELS,
                    "personas": service.personas(),
                    "default_persona": self.service.cfg.personas.default,
                    "memory": service.store.stats(),
                    "journal": service.journal.stats(),
                    "sessions": service.sessions.stats(),
                    "version": __version__,
                    "workdir": str(service.default_workdir()),
                    "mcp": service.mcp.status(),
                }
            )
            return
        if path == "/api/report":
            self._json({"text": error_report.build(service.cfg)})
            return
        if path == "/api/setup-check":
            self._json({"problems": error_report.setup_problems(service.cfg)})
            return
        if path == "/api/update":
            self._json(service.update_status())
            return
        if path == "/api/whatsnew":
            self._json(service.whats_new())
            return
        if path == "/api/sessions":
            self._json({"sessions": service.sessions.list()})
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)", path)
        if match:
            session_id = match.group(1)
            row = service.sessions.get(session_id)
            if row is None:
                self._error(404, "no such session")
                return
            self._json(
                {
                    "session": row,
                    "messages": service.sessions.messages(session_id),
                    "persona": service.persona_dict(service.open(session_id).hub.current),
                }
            )
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/changes", path)
        if match:
            since = int((query.get("since") or ["0"])[0] or 0)
            self._json(service.changes(match.group(1), since))
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/commands", path)
        if match:
            if service.sessions.get(match.group(1)) is None:
                raise KeyError(match.group(1))
            self._json({"commands": service.commands(match.group(1))})
            return
        if path == "/api/commands":
            self._json({"commands": service.commands()})
            return
        if path == "/api/remote":
            self._json(service.remote_status())
            return
        if path == "/api/remote/activity":
            from .remote import activity

            self._json(activity(service))
            return
        if path == "/api/import":
            from .importer import scan

            self._json({"items": [item.view() for item in scan(service.config_path(), service.default_workdir())]})
            return
        if path == "/api/models":
            refresh = (query.get("refresh") or ["0"])[0] == "1"
            self._json(service.models(refresh))
            return
        if path == "/api/mcp":
            self._json({"servers": service.mcp.status()})
            return
        match = re.fullmatch(r"/api/jobs/([\w-]+)", path)
        if match:
            job = service.jobs.get(match.group(1))
            if job is None:
                self._error(404, "no such job")
                return
            after = int((query.get("after") or ["0"])[0] or 0)
            wait = min(float((query.get("wait") or ["0"])[0] or 0), 25.0)
            deadline = time.monotonic() + wait
            events = job.since(after)
            while not events and job.status == "running" and time.monotonic() < deadline:
                time.sleep(POLL_STEP_S)
                events = job.since(after)
            self._json(
                {
                    "id": job.id,
                    "status": job.status,
                    "error": job.error,
                    "events": events,
                }
            )
            return
        if path == "/api/mic":
            self._json(service.mic().status())
            return
        if path == "/api/settings":
            self._json(service.settings_view())
            return
        if path == "/api/profile":
            self._json({"profile": service.profile.view()})
            return
        match = re.fullmatch(r"/api/settings/providers/([\w-]+)/models", path)
        if match:
            self._json(service.probe(match.group(1)))
            return
        if path == "/api/personas":
            self._json({"personas": service.persona_files()})
            return
        match = re.fullmatch(r"/api/personas/([\w-]+)", path)
        if match:
            found = service.persona_files()
            detail = next((row for row in found if row.get("key") == match.group(1)), None)
            if detail is None:
                self._error(404, "no such persona")
                return
            self._json({"persona": detail})
            return
        if path == "/api/memory":
            self._json(
                {
                    "stats": service.store.stats(),
                    "facts": [fact.as_dict() for fact in service.store.open_facts()],
                    "proposed": [
                        fact.as_dict() for fact in service.store.proposed_facts()
                    ],
                }
            )
            return
        if path == "/api/journal":
            today = service.journal.read_day(datetime.now().astimezone().date())
            self._json(
                {
                    "stats": service.journal.stats(),
                    "today": today,
                    "weeks": [name for name, _ in service.journal.iter_weeks()],
                }
            )
            return
        self._error(404, "no such endpoint")

    def _api_write(self, method: str, path: str) -> None:
        service = self.service
        if method == "POST" and path == "/api/mic/start":
            self._json(service.mic().start())
            return
        if method == "POST" and path == "/api/mic/stop":
            self._json(service.mic().stop())
            return
        if path == "/api/personas" and method == "POST":
            data = self._body()
            key = str(data.get("key") or "").strip().lower()
            saved = service.save_persona(key, data)
            self._json({"persona": saved}, 201)
            return
        match = re.fullmatch(r"/api/personas/([\w-]+)", path)
        if match and method in {"PUT", "PATCH"}:
            saved = service.save_persona(match.group(1), {**self._body(), "key": match.group(1)})
            self._json({"persona": saved})
            return
        if match and method == "DELETE":
            service.delete_persona(match.group(1))
            self._json({"deleted": match.group(1)})
            return
        if path == "/api/remote/code" and method == "POST":
            self._json(service.remote.new_code())
            return
        if path == "/api/remote/enable" and method == "POST":
            data = self._body()
            self._json(service.set_remote(bool(data.get("enabled"))))
            return
        if path == "/api/remote/revoke" and method == "POST":
            data = self._body()
            service.remote.revoke(str(data.get("device") or ""))
            self._json(service.remote_status())
            return
        if path == "/api/import" and method == "POST":
            from .importer import apply

            data = self._body()
            ids = data.get("ids")
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise ValueError("ids must be a list of item ids")
            results = apply(ids, service.config_path(), service.env_path(), service.default_workdir())
            if any(r["ok"] for r in results):
                service.reload()
            self._json({"results": results, "settings": service.settings_view()})
            return
        if path == "/api/settings/providers" and method == "POST":
            self._json(service.save_provider(self._body()))
            return
        match = re.fullmatch(r"/api/settings/providers/([\w-]+)", path)
        if match and method == "DELETE":
            service.delete_provider(match.group(1))
            self._json({"deleted": match.group(1)})
            return
        match = re.fullmatch(r"/api/settings/providers/([\w-]+)/default", path)
        if match and method == "POST":
            self._json(service.set_default_provider(match.group(1)))
            return
        if path == "/api/settings/models" and method == "POST":
            self._json(service.save_models(self._body()))
            return
        if path == "/api/settings/ui" and method == "POST":
            self._json(service.save_ui(self._body()))
            return
        if path == "/api/settings/safety" and method == "POST":
            self._json(service.save_safety(self._body()))
            return
        if path == "/api/profile" and method in {"PUT", "POST"}:
            self._json({"profile": service.save_profile(self._body())})
            return
        if method == "POST" and path == "/api/sessions":
            data = self._body()
            row = service.create(
                title=str(data.get("title") or ""),
                persona=str(data.get("persona") or ""),
                mode=str(data.get("mode") or ""),
                workdir=str(data.get("workdir") or ""),
            )
            service.open(row["id"])
            self._json({"session": row}, 201)
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)", path)
        if match:
            session_id = match.group(1)
            if service.sessions.get(session_id) is None:
                raise KeyError(session_id)
            if method == "DELETE":
                service.delete(session_id)
                self._json({"deleted": session_id})
                return
            if method == "PATCH":
                data = self._body()
                if "title" in data:
                    service.sessions.rename(session_id, str(data["title"]))
                if "persona" in data:
                    target = service.set_persona(session_id, str(data["persona"]))
                    if target is None:
                        raise ValueError("no such persona")
                if "mode" in data:
                    service.set_mode(session_id, str(data["mode"]))
                if "workdir" in data:
                    service.set_workdir(session_id, str(data["workdir"]))
                if "model" in data:
                    service.set_model(session_id, str(data["model"] or ""))
                self._json({"session": service.sessions.get(session_id)})
                return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/messages", path)
        if match and method == "POST":
            data = self._body()
            job = service.send(
                match.group(1),
                str(data.get("text") or ""),
                str(data.get("via") or "text"),
            )
            self._json({"job": job.id}, 202)
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/finish", path)
        if match and method == "POST":
            job = service.finish(match.group(1))
            self._json({"job": job.id}, 202)
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/cancel", path)
        if match and method == "POST":
            self._json(service.cancel(match.group(1)))
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/retry", path)
        if match and method == "POST":
            job = service.retry(match.group(1))
            self._json({"job": job.id}, 202)
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/revert", path)
        if match and method == "POST":
            data = self._body()
            try:
                message_id = int(data.get("message_id") or 0)
            except (TypeError, ValueError):
                raise ValueError("message_id must be a number") from None
            if message_id <= 0:
                raise ValueError("message_id must be a number")
            files = data.get("files", True) is not False
            self._json(service.revert(match.group(1), message_id, files=files))
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/undo", path)
        if match and method == "POST":
            self._json(service.undo(match.group(1)))
            return
        match = re.fullmatch(r"/api/sessions/([\w-]+)/compact", path)
        if match and method == "POST":
            if service.sessions.get(match.group(1)) is None:
                raise KeyError(match.group(1))
            job = service.compact(match.group(1))
            self._json({"job": job.id}, 202)
            return
        if path == "/api/update/apply" and method == "POST":
            self._json(service.start_update(), 202)
            return
        if path == "/api/feedback" and method == "POST":
            self._json(service.leave_feedback(self._body()))
            return
        if path == "/api/feedback/issue" and method == "POST":
            self._json(service.open_issue(self._body()))
            return
        if path == "/api/feedback/flush" and method == "POST":
            self._json(service.flush_feedback())
            return
        match = re.fullmatch(r"/api/jobs/([\w-]+)/approval", path)
        if match and method == "POST":
            data = self._body()
            decision = str(data.get("decision") or "no").lower()
            if decision not in {"yes", "always", "no"}:
                raise ValueError("decision must be yes, always or no")
            job = service.jobs.get(match.group(1))
            if job is None:
                raise KeyError(match.group(1))
            if not job.answer(decision):
                raise ValueError("this job is not waiting for approval")
            self._json({"ok": True})
            return
        self._error(404, "no such endpoint")

    def _static(self, path: str) -> None:
        name = "index.html" if path in {"", "/"} else unquote(path.lstrip("/"))
        if "/" in name or "\\" in name or name.startswith("."):
            self._error(404, "not found")
            return
        target = WEB_ROOT / name
        if not target.is_file():
            self._error(404, "not found")
            return
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind in {"application/javascript"}:
            kind += "; charset=utf-8"
        body = target.read_bytes()
        self._send(200, body, kind)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, service: Service, quiet: bool = False):
        self.service = service
        self.quiet = quiet
        Handler.service = service
        super().__init__(address, Handler)


# -- the phone's door ----------------------------------------------------

# What a paired phone may do: look, approve, talk. Never settings, memory edits,
# imports or anything that changes how Hive itself is set up.
REMOTE_GET = [
    r"/api/state",
    r"/api/sessions",
    r"/api/sessions/[\w-]+",
    r"/api/jobs/[\w-]+",
    r"/api/remote/activity",
]
REMOTE_WRITE = [
    ("POST", r"/api/sessions"),
    ("POST", r"/api/sessions/[\w-]+/messages"),
    ("POST", r"/api/sessions/[\w-]+/cancel"),
    ("POST", r"/api/jobs/[\w-]+/approval"),
]
REMOTE_STATIC = {"mobile.html", "mobile.js", "mobile.css", "md.js", "orb.js"}


class RemoteHandler(Handler):
    """The LAN-facing handler: a mobile page, and the API behind a device token."""

    def _host_ok(self) -> bool:
        return True  # reached over the LAN by address; every call needs a device token

    def _device(self) -> dict | None:
        header = self.headers.get("Authorization") or ""
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        return self.service.remote.check(token)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            name = "mobile.html" if path in {"", "/"} else unquote(path.lstrip("/"))
            if name not in REMOTE_STATIC:
                self._error(404, "not found")
                return
            self._static("/" + name)
            return
        if not any(re.fullmatch(pattern, path) for pattern in REMOTE_GET):
            self._error(403, "not available from the phone")
            return
        if self._device() is None:
            self._error(401, "pair this device first")
            return
        super().do_GET()

    def _write(self, method: str) -> None:
        path = urlparse(self.path).path
        if method == "POST" and path == "/api/pair":
            try:
                data = self._body()
                result = self.service.remote.pair(str(data.get("code") or ""), str(data.get("name") or ""))
            except ValueError as exc:
                self._error(403 if "code" in str(exc) else 400, str(exc))
                return
            self._json(result)
            return
        if not any(m == method and re.fullmatch(p, path) for m, p in REMOTE_WRITE):
            self._error(403, "not available from the phone")
            return
        if self._device() is None:
            self._error(401, "pair this device first")
            return
        super()._write(method)


class RemoteListener:
    """Start and stop the phone's listener without touching the main one."""

    def __init__(self, service: Service, quiet: bool = True):
        self.service = service
        self.quiet = quiet
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.error = ""

    @property
    def running(self) -> bool:
        return self.httpd is not None

    def start(self) -> bool:
        if self.httpd is not None:
            return True
        cfg = self.service.cfg.remote
        try:
            httpd = ThreadingHTTPServer((cfg.host, cfg.port), RemoteHandler)
        except OSError as exc:
            self.error = f"could not listen on {cfg.host}:{cfg.port}: {exc}"
            return False
        httpd.daemon_threads = True
        httpd.quiet = self.quiet  # type: ignore[attr-defined]
        RemoteHandler.service = self.service
        self.httpd = httpd
        self.error = ""
        self.thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.3}, daemon=True)
        self.thread.start()
        return True

    def stop(self) -> None:
        httpd, self.httpd = self.httpd, None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()


def serve(cfg: Config, host: str = "127.0.0.1", port: int = 8777, quiet: bool = False) -> int:
    service = Service(cfg)
    Handler.service = service
    httpd = Server((host, port), service, quiet=quiet)
    service.remote_listener = RemoteListener(service, quiet=quiet)
    if cfg.remote.enabled:
        if service.remote_listener.start():
            print(f"phone app: listening on {cfg.remote.host}:{cfg.remote.port} (paired devices only)")
        else:
            print(f"phone app: {service.remote_listener.error}")
    actual_port = httpd.server_address[1]
    service.port = actual_port
    print(f"{cfg.identity.name} is listening on http://{host}:{actual_port}")
    stats = service.store.stats()
    print(
        f"memory: {stats['open_facts']} facts, {stats['episodes']} sessions | "
        f"{stats['path']}"
    )
    print(f"sessions: {service.sessions.stats()['sessions']} on disk")
    if not cfg.log.store_text:
        print("log: transcripts hashed (set [logging] store_text = true to keep the words)")
    if cfg.voice.warm:
        service.warm_voice()
    print("Ctrl+C stops the server and saves one memory summary per open session.")
    try:
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        service.remote_listener.stop()
        httpd.server_close()
        service.shutdown()
    return 0
