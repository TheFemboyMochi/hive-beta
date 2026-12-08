"""Typed settings loader. One config file, secrets in .env."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_NAME = "H.I.V.E."


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE pairs. Real environment values are never overwritten."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Identity:
    name: str = DEFAULT_NAME
    short: str = "jarvis"
    user: str = "the user"


@dataclass(frozen=True)
class ProviderConfig:
    """One endpoint. A key is looked up by env var name.

    kind "openai" speaks chat completions; kind "anthropic" speaks Claude's
    Messages API through the official SDK (see claude.py); kind "claude-code"
    runs the local Claude Code CLI on the user's subscription (claude_code.py).
    """

    name: str
    base_url: str
    key_env: str
    label: str = ""
    kind: str = "openai"


@dataclass(frozen=True)
class BrainConfig:
    base_url: str
    api_key_env: str
    max_tool_rounds: int = 4
    max_tool_calls: int = 3
    timeout_s: int = 30
    temperature: float = 0.4
    history_messages: int = 12
    history_batch: int = 8  # older turns leave in batches, after a digest is written
    warm_connection: bool = True
    inject_clock: bool = True
    prefetch_search: bool = True
    attempts: int = 3  # a 503 from the provider is usually a few minutes long
    backoff_s: float = 2.0
    max_output_tokens: int = 1024  # do not silently inherit a tiny provider default
    # Code mode is agentic: reading, editing and testing takes many rounds, so
    # it gets its own, larger budget. Chat and Write keep the small one above.
    code_tool_rounds: int = 24
    code_tool_calls: int = 40
    # Each subagent gets this budget, inside one call of its parent.
    agent_tool_rounds: int = 16
    agent_tool_calls: int = 30
    # Rough size of the model's window. Old tool output inside a turn is pruned
    # past ~70% of it, and history is folded into the digest past ~75%.
    context_tokens: int = 48000
    # Reasoning models spend output tokens thinking before they answer. 1024
    # was enough for chat but a coding turn ran out mid-thought and never
    # wrote its answer, so Code mode gets more.
    code_output_tokens: int = 8192


@dataclass(frozen=True)
class ModelsConfig:
    reasoner: str
    router: str
    coder: str = ""  # code turns; empty until a free coding model is available again
    subagent: str = ""  # complex non-code turns, Claude when it arrives


@dataclass(frozen=True)
class RouterConfig:
    enabled: bool = True
    mode: str = "auto"  # auto | model | heuristic | off


@dataclass(frozen=True)
class LogConfig:
    turns: Path
    level: str = "INFO"
    store_text: bool = False  # hashes by default; flip this to keep full sentences
    retention_days: int = 30
    max_bytes: int = 5_000_000


@dataclass(frozen=True)
class PersonasConfig:
    directory: Path
    default: str = "hive"
    auto: bool = True  # let the model pick a voice for unaddressed messages


@dataclass(frozen=True)
class MemoryConfig:
    path: Path
    budget_tokens: int = 2500
    summaries: bool = True


@dataclass(frozen=True)
class UiConfig:
    typewriter: bool = True
    typewriter_cps: int = 500
    spinner: bool = True
    idle_minutes: int = 5  # sleep screen after this long untouched; 0 turns it off


IDLE_MAX_MINUTES = 240


@dataclass(frozen=True)
class VoiceConfig:
    device: str = "default"
    stt_model: str = "base.en"
    stt_threads: int = 4
    max_seconds: float = 45.0
    silence_floor: int = 300
    auto_stop: bool = True  # stop on a run of silence instead of a second Enter
    stop_silence_s: float = 1.2  # how long the quiet has to last
    no_speech_s: float = 12.0  # give up if nothing loud arrives (0 disables)
    ack: bool = True
    warm: bool = True  # load the ear at startup instead of on first question
    profile: str = "data/voice/profile.json"
    learn: bool = True  # count the words the user says, to bias whisper next time


@dataclass(frozen=True)
class ToolsConfig:
    """Where the file and shell tools are allowed to touch.

    `roots` is a real boundary, not a hint: every path resolves inside one of
    them and anything else is refused. `mode` is the mode a new session starts
    in; chat, write or code.
    """

    roots: tuple[Path, ...] = (Path.home(),)
    mode: str = "code"
    workdir: Path | None = None  # where a new session starts; None means the first root
    snapshots: Path = Path("data/snapshots.db")  # file states for revert and undo


@dataclass(frozen=True)
class DiagnosticsConfig:
    enabled: bool = True
    timeout_s: float = 20.0
    commands: dict = field(default_factory=dict)  # ".ts" = "npx tsc --noEmit {file}"


@dataclass(frozen=True)
class SafetyConfig:
    """What the gate asks about, per group of side effects.

    `ask` stops and waits, `allow` runs without asking, `block` refuses. Reads
    never ask; these settings only touch skills that change something.
    """

    file_writes: str = "ask"  # file.write, file.replace
    shell: str = "ask"  # shell.run
    memory_writes: str = "ask"  # memory.remember, memory.forget, memory.confirm
    mcp: str = "ask"  # MCP tools that do not declare themselves read-only
    web: str = "allow"  # web.search, web.fetch
    subagents: str = "allow"  # agent.task
    persona_switch: str = "allow"  # the model handing the turn to another persona
    # Escalations: these can make a call stricter than its group, never looser.
    outside_workdir: str = "ask"  # file writes outside the session's working directory
    dangerous_commands: str = "ask"  # rm -rf, sudo, git push --force, curl | sh, ...
    # Shell patterns (fnmatch, matched per command in a && ; | chain).
    shell_allow: tuple[str, ...] = ()  # never ask, e.g. "git status*", "pytest*"
    shell_deny: tuple[str, ...] = ()  # always refused
    protected_paths: tuple[str, ...] = ()  # file writes here are always refused

    def as_policy(self) -> dict[str, str]:
        return {
            "file_writes": self.file_writes,
            "shell": self.shell,
            "memory_writes": self.memory_writes,
            "mcp": self.mcp,
            "web": self.web,
            "subagents": self.subagents,
            "persona_switch": self.persona_switch,
            "outside_workdir": self.outside_workdir,
            "dangerous_commands": self.dangerous_commands,
        }

    def as_view(self) -> dict:
        return {
            **self.as_policy(),
            "shell_allow": list(self.shell_allow),
            "shell_deny": list(self.shell_deny),
            "protected_paths": list(self.protected_paths),
        }


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"  # loopback only; this box has no public door
    port: int = 8777
    sessions: Path = Path("data/sessions.db")
    quiet: bool = False


@dataclass(frozen=True)
class RemoteConfig:
    """The phone app's door. Off until you turn it on; every call needs a paired token."""

    enabled: bool = False
    host: str = "0.0.0.0"  # every interface: LAN, Tailscale. Pairing is the lock
    port: int = 8778
    state: Path = Path("data/remote.json")  # paired devices (hashed tokens)


@dataclass(frozen=True)
class FeedbackConfig:
    directory: Path
    webhook: str = ""  # optional POST target; empty keeps feedback on disk
    format: str = "auto"  # auto, json, discord or ntfy
    issues: str = ""  # a GitHub repo URL; offers "post as an issue" when sending fails


@dataclass(frozen=True)
class JournalConfig:
    directory: Path
    enabled: bool = True
    weekly: bool = True  # condense finished weeks into one file
    weekly_limit: int = 2  # at most this many condense calls per startup


@dataclass(frozen=True)
class Config:
    identity: Identity
    brain: BrainConfig
    models: ModelsConfig
    router: RouterConfig
    personas: PersonasConfig
    memory: MemoryConfig
    log: LogConfig
    journal: JournalConfig
    tools: ToolsConfig
    safety: SafetyConfig
    feedback: FeedbackConfig
    server: ServerConfig
    ui: UiConfig
    voice: VoiceConfig
    root: Path
    providers: dict[str, ProviderConfig] = field(default_factory=dict)
    default_provider: str = ""
    diagnostics: DiagnosticsConfig = field(default_factory=DiagnosticsConfig)
    mcp: tuple = ()  # McpServerConfig rows from [mcp.<name>] tables
    remote: RemoteConfig = field(default_factory=RemoteConfig)

    @property
    def api_key(self) -> str:
        key = os.environ.get(self.brain.api_key_env, "")
        if not key:
            raise SystemExit(
                f"No API key. Set {self.brain.api_key_env} in {self.root / '.env'}"
            )
        return key

    def provider(self, name: str = "") -> ProviderConfig:
        """A named provider, or the default one. Unknown names fall back."""
        chosen = name or self.default_provider
        return self.providers.get(chosen) or self.providers[self.default_provider]

    def key_for(self, name: str = "") -> str:
        return os.environ.get(self.provider(name).key_env, "")


def _policy(value: object, default: str = "ask") -> str:
    """A misspelled safety value must fail toward asking; a missing one takes the default."""
    if value is None or value == "":
        return default
    text = str(value).strip().lower()
    return text if text in {"ask", "allow", "block"} else "ask"


def _under(root: Path, value: object) -> Path:
    path = Path(str(value))
    return path if path.is_absolute() else root / path


def _provider_kind(table: dict) -> str:
    kind = str(table.get("kind") or "").strip().lower()
    if kind in {"openai", "anthropic", "claude-code"}:
        return kind
    return "anthropic" if "api.anthropic.com" in str(table.get("base_url") or "") else "openai"


def _patterns(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        value = value.splitlines()
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def load_config(path: Path | None = None) -> Config:
    config_path = Path(path) if path else REPO_ROOT / "config.toml"
    root = config_path.parent
    load_dotenv(root / ".env")
    with config_path.open("rb") as fh:
        raw = tomllib.load(fh)

    ident = raw.get("identity", {})
    brain = raw["brain"]
    models = raw["models"]
    providers_raw = raw.get("providers", {})
    default_provider = str(brain.get("provider") or "")
    router = raw.get("router", {})
    personas = raw.get("personas", {})
    memory = raw.get("memory", {})
    journal_cfg = raw.get("journal", {})
    log = raw.get("logging", {})
    ui = raw.get("ui", {})
    voice = raw.get("voice", {})

    turns = Path(log.get("turns", "data/logs/turns.jsonl"))
    if not turns.is_absolute():
        turns = root / turns

    persona_dir = Path(personas.get("dir", "personas"))
    if not persona_dir.is_absolute():
        persona_dir = root / persona_dir

    memory_path = Path(memory.get("path", "data/memory.db"))
    if not memory_path.is_absolute():
        memory_path = root / memory_path

    journal_dir = Path(journal_cfg.get("dir", "data/journal"))
    if not journal_dir.is_absolute():
        journal_dir = root / journal_dir

    server = raw.get("server", {})
    remote_cfg = raw.get("remote", {})
    sessions_path = Path(server.get("sessions", "data/sessions.db"))
    if not sessions_path.is_absolute():
        sessions_path = root / sessions_path

    safety_cfg = raw.get("safety", {})
    feedback_cfg = raw.get("feedback", {})
    feedback_dir = Path(feedback_cfg.get("dir", "data/feedback"))
    if not feedback_dir.is_absolute():
        feedback_dir = root / feedback_dir
    tools_cfg = raw.get("tools", {})
    roots_raw = tools_cfg.get("roots") or ["~"]
    roots: list[Path] = []
    for entry in roots_raw:
        candidate = Path(str(entry)).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        roots.append(candidate.resolve())
    workdir = None
    if tools_cfg.get("workdir"):
        workdir = Path(str(tools_cfg["workdir"])).expanduser()
        if not workdir.is_absolute():
            workdir = root / workdir
        workdir = workdir.resolve()
    snapshots_path = Path(str(tools_cfg.get("snapshots", "data/snapshots.db")))
    if not snapshots_path.is_absolute():
        snapshots_path = root / snapshots_path
    diag_cfg = raw.get("diagnostics", {})
    from .mcp import parse_servers  # late: mcp imports the tools package

    # One table per endpoint. A config without [providers] still works: the
    # [brain] base_url and api_key_env become the provider called "runcomputer".
    providers: dict[str, ProviderConfig] = {}
    for name, table in providers_raw.items():
        providers[str(name)] = ProviderConfig(
            name=str(name),
            base_url=str(table["base_url"]).rstrip("/"),
            key_env=str(
                table.get("key_env")
                or f"{str(name).upper().replace('-', '_').replace('.', '_')}_API_KEY"
            ),
            label=str(table.get("label") or name),
            kind=_provider_kind(table),
        )
    if not providers:
        fallback = default_provider or "runcomputer"
        providers[fallback] = ProviderConfig(
            name=fallback,
            base_url=str(brain["base_url"]).rstrip("/"),
            key_env=str(brain["api_key_env"]),
        )
    if default_provider not in providers:
        default_provider = next(iter(providers))
    default = providers[default_provider]
    # Claude is always there to pick, so `anthropic/claude-...` works with no
    # config at all: it only needs ANTHROPIC_API_KEY or an `ant auth login`.
    if not any(p.kind == "anthropic" for p in providers.values()) and "anthropic" not in providers:
        providers["anthropic"] = ProviderConfig(
            name="anthropic",
            base_url="https://api.anthropic.com",
            key_env="ANTHROPIC_API_KEY",
            label="Anthropic (Claude)",
            kind="anthropic",
        )
    # Claude Code on a claude.ai subscription: no key, it uses Claude Code's own login.
    if not any(p.kind == "claude-code" for p in providers.values()) and "claude-code" not in providers:
        providers["claude-code"] = ProviderConfig(
            name="claude-code",
            base_url="local: the claude command",
            key_env="",
            label="Claude Code (subscription)",
            kind="claude-code",
        )

    return Config(
        identity=Identity(
            name=ident.get("name", DEFAULT_NAME),
            short=ident.get("short", "jarvis"),
            user=ident.get("user", "the user"),
        ),
        brain=BrainConfig(
            base_url=default.base_url,
            api_key_env=default.key_env,
            max_tool_rounds=int(brain.get("max_tool_rounds", 4)),
            max_tool_calls=int(brain.get("max_tool_calls", 3)),
            timeout_s=int(brain.get("timeout_s", 30)),
            temperature=float(brain.get("temperature", 0.4)),
            history_messages=int(brain.get("history_messages", 12)),
            history_batch=int(brain.get("history_batch", 8)),
            warm_connection=bool(brain.get("warm_connection", True)),
            inject_clock=bool(brain.get("inject_clock", True)),
            prefetch_search=bool(brain.get("prefetch_search", True)),
            attempts=int(brain.get("attempts", 3)),
            backoff_s=float(brain.get("backoff_s", 2.0)),
            max_output_tokens=int(brain.get("max_output_tokens", 1024)),
            code_tool_rounds=int(brain.get("code_tool_rounds", 24)),
            code_tool_calls=int(brain.get("code_tool_calls", 40)),
            agent_tool_rounds=int(brain.get("agent_tool_rounds", 16)),
            agent_tool_calls=int(brain.get("agent_tool_calls", 30)),
            context_tokens=int(brain.get("context_tokens", 48000)),
            code_output_tokens=int(brain.get("code_output_tokens", 8192)),
        ),
        models=ModelsConfig(
            reasoner=models["reasoner"],
            router=models.get("router") or models["reasoner"],
            coder=models.get("coder", ""),
            subagent=models.get("subagent", ""),
        ),
        router=RouterConfig(
            enabled=bool(router.get("enabled", True)),
            mode=str(router.get("mode", "auto")),
        ),
        personas=PersonasConfig(
            directory=persona_dir,
            default=str(personas.get("default", "hive")),
            auto=bool(personas.get("auto", True)),
        ),
        memory=MemoryConfig(
            path=memory_path,
            budget_tokens=int(memory.get("budget_tokens", 2500)),
            summaries=bool(memory.get("summaries", True)),
        ),
        log=LogConfig(
            turns=turns,
            level=log.get("level", "INFO"),
            store_text=bool(log.get("store_text", False)),
            retention_days=int(log.get("retention_days", 30)),
            max_bytes=int(log.get("max_bytes", 5_000_000)),
        ),
        journal=JournalConfig(
            directory=journal_dir,
            enabled=bool(journal_cfg.get("enabled", True)),
            weekly=bool(journal_cfg.get("weekly", True)),
            weekly_limit=int(journal_cfg.get("weekly_limit", 2)),
        ),
        tools=ToolsConfig(
            roots=tuple(roots),
            mode=str(tools_cfg.get("mode", "code")),
            workdir=workdir,
            snapshots=snapshots_path,
        ),
        safety=SafetyConfig(
            file_writes=_policy(safety_cfg.get("file_writes")),
            shell=_policy(safety_cfg.get("shell")),
            memory_writes=_policy(safety_cfg.get("memory_writes")),
            mcp=_policy(safety_cfg.get("mcp")),
            web=_policy(safety_cfg.get("web"), "allow"),
            subagents=_policy(safety_cfg.get("subagents"), "allow"),
            persona_switch=_policy(safety_cfg.get("persona_switch"), "allow"),
            outside_workdir=_policy(safety_cfg.get("outside_workdir"), "ask"),
            dangerous_commands=_policy(safety_cfg.get("dangerous_commands"), "ask"),
            shell_allow=_patterns(safety_cfg.get("shell_allow")),
            shell_deny=_patterns(safety_cfg.get("shell_deny")),
            protected_paths=_patterns(safety_cfg.get("protected_paths")),
        ),
        feedback=FeedbackConfig(
            directory=feedback_dir,
            webhook=str(feedback_cfg.get("webhook", "")),
            format=str(feedback_cfg.get("format", "auto")),
            issues=str(feedback_cfg.get("issues", "")),
        ),
        server=ServerConfig(
            host=str(server.get("host", "127.0.0.1")),
            port=int(server.get("port", 8777)),
            sessions=sessions_path,
            quiet=bool(server.get("quiet", False)),
        ),
        ui=UiConfig(
            typewriter=bool(ui.get("typewriter", True)),
            typewriter_cps=int(ui.get("typewriter_cps", 500)),
            spinner=bool(ui.get("spinner", True)),
            idle_minutes=max(0, min(IDLE_MAX_MINUTES, int(ui.get("idle_minutes", 5)))),
        ),
        voice=VoiceConfig(
            device=str(voice.get("device", "default")),
            stt_model=str(voice.get("stt_model", "base.en")),
            stt_threads=int(voice.get("stt_threads", 4)),
            max_seconds=float(voice.get("max_seconds", 45)),
            silence_floor=int(voice.get("silence_floor", 300)),
            auto_stop=bool(voice.get("auto_stop", True)),
            stop_silence_s=float(voice.get("stop_silence_s", 1.2)),
            no_speech_s=float(voice.get("no_speech_s", 12)),
            ack=bool(voice.get("ack", True)),
            warm=bool(voice.get("warm", True)),
            profile=str(voice.get("profile", "data/voice/profile.json")),
            learn=bool(voice.get("learn", True)),
        ),
        root=root,
        providers=providers,
        default_provider=default_provider,
        diagnostics=DiagnosticsConfig(
            enabled=bool(diag_cfg.get("enabled", True)),
            timeout_s=float(diag_cfg.get("timeout_s", 20)),
            commands={str(k): str(v) for k, v in (diag_cfg.get("commands") or {}).items()},
        ),
        mcp=tuple(parse_servers(raw.get("mcp", {}))),
        remote=RemoteConfig(
            enabled=bool(remote_cfg.get("enabled", False)),
            host=str(remote_cfg.get("host", "0.0.0.0")),
            port=int(remote_cfg.get("port", 8778)),
            state=_under(root, remote_cfg.get("state", "data/remote.json")),
        ),
    )
