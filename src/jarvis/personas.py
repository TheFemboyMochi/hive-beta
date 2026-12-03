"""Personality files. One hub, several masks.

A persona is a small TOML file plus a markdown system prompt. Hive owns the
models, memory, tools, permissions and logs; a persona only changes the voice on
top of that. Switching keeps the whole conversation, so nobody has to explain
Coinforge twice.
"""

from __future__ import annotations

import re
import tomllib
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from .settings import atomic_write, toml_value, valid_name

GREETINGS = ("hey", "hi", "hello", "yo", "oi", "ok", "okay")
SWITCH_LEADS = (
    "switch to",
    "talk to",
    "hand me to",
    "hand this to",
    "hand off to",
    "go to",
    "call",
)
_AT_RE = re.compile(r"^@([a-z0-9_]+)\b[,:]?\s*", re.IGNORECASE)
_GREETING_RE = re.compile(
    r"^(?:" + "|".join(GREETINGS) + r")[,\s]+@?([a-z0-9_]+)\b[,:]?\s*",
    re.IGNORECASE,
)
# "anyways Hive, ..." and "back to Muse" are addresses too, not just greetings.
_FILLER_RE = re.compile(
    r"^(?:anyway[s]?|back to|ok(?:ay)? so?|alright|so|now|right|and|well|also|then|hmm)"
    r"[,\s]+@?([a-z0-9_]+)\b[,:]?\s*",
    re.IGNORECASE,
)
# A filler word in front of a name is only an address when what follows is a
# request, not a statement about the name. "so Muse art is fun" is a topic.
ADDRESS_WORDS = frozenset(
    {
        "read", "check", "look", "can", "could", "would", "will", "tell", "show",
        "open", "run", "do", "fix", "write", "make", "help", "what", "why", "how",
        "who", "where", "when", "switch", "take", "come", "answer", "explain",
        "give", "see", "stop", "wait", "please", "just", "again", "get", "grab",
        "bring", "put", "send", "find", "search",
    }
)


def _addressed(rest: str) -> bool:
    """True when the words after the name start a request rather than a claim."""
    rest = rest.lstrip()
    if not rest:
        return True
    if rest[0] in ",:!?.":
        return True
    word = re.split(r"\W+", rest, maxsplit=1)[0].lower()
    return word in ADDRESS_WORDS
# "Muse, ..." with the comma doing the addressing. A bare "muse art" stays a
# topic, which is why the comma is required here.
_ADDRESS_RE = re.compile(r"^@?([a-z0-9_]+),+\s*", re.IGNORECASE)
_LEAD_RE = re.compile(
    r"^(?:(?:let me|can you|please|would you)\s+)?(?:"
    + "|".join(re.escape(lead) for lead in SWITCH_LEADS)
    + r")\s+@?([a-z0-9_]+)\b[,:]?\s*",
    re.IGNORECASE,
)
_CLEAN_RE = re.compile(r"[^a-z0-9_]+")
BUILTIN_PROMPT = (
    "You are {{NAME}}, a voice-first personal assistant running on {{USER}}'s "
    "own machine. Answer in one or two short sentences. Never use an em dash."
)


class PersonaError(Exception):
    """A persona directory that cannot produce a single usable persona."""


@dataclass(frozen=True)
class Persona:
    key: str
    name: str
    short: str
    prompt: str
    description: str = ""
    aliases: tuple[str, ...] = ()
    palette: dict = field(default_factory=dict)
    model: str = ""  # answer on this model instead of the router's pick

    def matches(self, token: str) -> bool:
        needle = _CLEAN_RE.sub("", token.lower())
        if not needle:
            return False
        candidates = {self.key, self.name.lower(), self.short.lower()}
        candidates.update(alias.lower() for alias in self.aliases)
        return needle in {_CLEAN_RE.sub("", c) for c in candidates}

    def render(self, app: str, user: str) -> str:
        return (
            self.prompt.replace("{{NAME}}", self.name)
            .replace("{{APP}}", app)
            .replace("{{USER}}", user)
        )


# Each persona paints the window and the orb in its own colours:
#   accent  names, buttons, links, the active UI highlight
#   core    the bright heart of the orb
#   ring    the orb's rings and shell
#   spark   particles and the hottest highlights
PALETTE_KEYS = ("accent", "core", "ring", "spark")
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_PALETTES = {
    "hive": {"accent": "#f0b172", "core": "#ffe2b0", "ring": "#e8913f", "spark": "#fff4dc"},
    "muse": {"accent": "#f2a7b8", "core": "#ffd6e6", "ring": "#e2558f", "spark": "#fff0f6"},
    "vex": {"accent": "#93bccb", "core": "#d8f6ff", "ring": "#3fa9d6", "spark": "#effcff"},
    "muse": {"accent": "#c3a6f2", "core": "#eadcff", "ring": "#8f5ee8", "spark": "#f7f0ff"},
}


def _hsl_hex(h: float, s: float, l: float) -> str:
    import colorsys

    r, g, b = colorsys.hls_to_rgb(h % 1.0, l, s)
    return "#{:02x}{:02x}{:02x}".format(round(r * 255), round(g * 255), round(b * 255))


def derived_palette(key: str) -> dict:
    """A stable palette for a persona that did not pick one: hue from the key."""
    hue = int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:4], 16) / 0xFFFF
    return {
        "accent": _hsl_hex(hue, 0.65, 0.75),
        "core": _hsl_hex(hue, 0.9, 0.88),
        "ring": _hsl_hex(hue, 0.7, 0.55),
        "spark": _hsl_hex(hue, 0.9, 0.96),
    }


def clean_palette(raw, key: str) -> dict:
    """Valid #rrggbb values from `raw`, the rest filled from the defaults."""
    base = dict(DEFAULT_PALETTES.get(key) or derived_palette(key))
    if isinstance(raw, dict):
        for name in PALETTE_KEYS:
            value = str(raw.get(name) or "").strip()
            if _HEX_RE.match(value):
                base[name] = value.lower()
    return base


def parse_persona(path: Path, data: dict) -> Persona:
    key = path.stem.lower()
    name = str(data.get("name") or key)
    short = str(data.get("short") or key)
    prompt_name = str(data.get("prompt") or f"{key}.md")
    prompt_path = path.parent / prompt_name
    if not prompt_path.is_file():
        raise PersonaError(f"{path.name} points at missing prompt {prompt_name!r}")
    aliases = data.get("aliases") or []
    if not isinstance(aliases, list):
        raise PersonaError(f"{path.name}: aliases must be a list")
    return Persona(
        key=key,
        name=name,
        short=short,
        prompt=prompt_path.read_text(encoding="utf-8").strip(),
        description=str(data.get("description") or ""),
        aliases=tuple(str(alias) for alias in aliases),
        palette=clean_palette(data.get("palette"), key),
        model=_model_name(data.get("model")),
    )


def _model_name(value: object) -> str:
    text = str(value or "").strip()
    return text if len(text) <= 200 and not any(ch.isspace() for ch in text) else ""


def load_personas(directory: Path) -> dict[str, Persona]:
    found: dict[str, Persona] = {}
    if directory.is_dir():
        for path in sorted(directory.glob("*.toml")):
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as exc:
                raise PersonaError(f"{path.name}: {exc}") from exc
            persona = parse_persona(path, data)
            if persona.key in found:
                raise PersonaError(f"duplicate persona {persona.key!r}")
            found[persona.key] = persona
    if not found:
        found["hive"] = Persona(
            key="hive",
            name="H.I.V.E.",
            short="hive",
            prompt=BUILTIN_PROMPT,
            description="neutral default",
            palette=clean_palette(None, "hive"),
        )
    return found


class PersonaHub:
    """Holds the loaded personas, the active one, and any pending handoff."""

    def __init__(
        self,
        directory: Path,
        app: str,
        user: str,
        default: str = "hive",
    ):
        self.directory = Path(directory)
        self.app = app
        self.user = user
        self.personas = load_personas(self.directory)
        self.current = self.get(default) or next(iter(self.personas.values()))
        self.pending: str | None = None

    # -- lookup ---------------------------------------------------------

    def get(self, token: str) -> Persona | None:
        if not token:
            return None
        cleaned = token.strip().lstrip("@").rstrip(",.!:;?")
        for persona in self.personas.values():
            if persona.key == cleaned.lower():
                return persona
        for persona in self.personas.values():
            if persona.matches(cleaned):
                return persona
        return None

    def names(self) -> list[Persona]:
        return list(self.personas.values())

    def names_text(self) -> str:
        return ", ".join(f"{p.key} ({p.name})" for p in self.personas.values())

    # -- switching ------------------------------------------------------

    def use(self, token: str) -> Persona | None:
        persona = self.get(token)
        if persona is None:
            return None
        self.current = persona
        self.pending = None
        return persona

    def request(self, token: str) -> Persona | None:
        """Queue a handoff. The loop applies it before the next model round."""
        persona = self.get(token)
        if persona is None or persona.key == self.current.key:
            return None
        self.pending = persona.key
        return persona

    def take_pending(self) -> Persona | None:
        if not self.pending:
            return None
        queued = self.personas.get(self.pending)
        self.pending = None
        if queued is None:
            return None
        self.current = queued
        return queued

    # -- prompts --------------------------------------------------------

    def system_prompt(self) -> str:
        prompt = self.current.render(self.app, self.user)
        # Providers occasionally echo their tool template into the reply text.
        # The parser recovers those calls, but asking once is cheaper than
        # recovering every time.
        prompt = (
            f"{prompt}\n\nTools are called through the API, never written out. Do not "
            "print tool-call markup, XML, or invoke blocks in a reply. If a tool is "
            "needed, call it."
        )
        others = [p for p in self.personas.values() if p.key != self.current.key]
        if not others:
            return prompt
        listed = "; ".join(
            f"{p.key} ({p.name}{', ' + p.description if p.description else ''})"
            for p in others
        )
        handoff = (
            f"You are speaking as {self.current.name}. When a request clearly belongs "
            f"to another persona, call persona.switch immediately with one of: {listed}. "
            "Do not refuse, apologise, or ask permission first. The switch happens "
            "inside this turn and the other persona answers. Switching keeps the "
            "conversation and memory intact."
        )
        return f"{prompt}\n\n{handoff}"

    # -- natural-language switching -------------------------------------

    def detect(self, raw: str) -> tuple[Persona | None, str]:
        """Split "@muse do this" or "hey Vex, do that" into persona + request."""
        text = raw.strip()
        if not text:
            return None, raw
        for pattern in (_AT_RE, _GREETING_RE, _LEAD_RE, _FILLER_RE, _ADDRESS_RE):
            match = pattern.match(text)
            if not match:
                continue
            if pattern is _FILLER_RE and not _addressed(text[match.end() :]):
                continue
            persona = self.get(match.group(1))
            if persona is not None:
                return persona, text[match.end() :].strip()
        return None, raw

    def listing(self) -> str:
        lines = []
        for persona in self.personas.values():
            mark = "*" if persona.key == self.current.key else " "
            detail = f" - {persona.description}" if persona.description else ""
            lines.append(f"  {mark} {persona.key:<8} {persona.name}{detail}")
        return "\n".join(lines)


def choose(
    brain,
    model: str,
    personas: dict[str, Persona],
    text: str,
    current: Persona,
    history: list[dict] | None = None,
) -> str | None:
    """Ask the model which voice fits an unaddressed message.

    Returns a key, or None for "keep the current voice". Any failure returns
    None: a broken classifier must never cost the user a turn.
    """
    if not personas or not text.strip():
        return None
    catalog = "\n".join(
        f"- {persona.key}: {persona.description or persona.name}"
        for persona in personas.values()
    )
    system = (
        "You choose the voice for one message. Answer with one key from the list "
        "and nothing else. Use keep when the message is small talk or fits the "
        f"current voice ({current.key}).\n{catalog}"
    )
    recent = "\n".join(
        f"{message.get('role')}: {str(message.get('content'))[:200]}"
        for message in (history or [])[-4:]
        if message.get("role") in {"user", "assistant"}
    )
    user = f"Recent context:\n{recent}\n\nNew message:\n{text}" if recent else text
    try:
        result = brain.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            None,
            model=model,
        )
    except Exception:
        return None
    answer = str(result.message.get("content") or "").strip().lower()
    token = re.split(r"[^a-z0-9_]+", answer)[0] if answer else ""
    if token in {"", "keep", "none", "current"}:
        return None
    for persona in personas.values():
        if token in {persona.key, persona.short, _CLEAN_RE.sub("", persona.name.lower())}:
            return persona.key
    return None


# -- editing from the settings pane -------------------------------------


def persona_source(directory: Path, key: str) -> dict | None:
    """The raw file contents, for the editor. None when it is not there."""
    path = Path(directory) / f"{key}.toml"
    if not valid_name(key) or not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        data = {}
    prompt_name = str(data.get("prompt") or f"{key}.md")
    prompt_path = Path(directory) / prompt_name
    prompt = prompt_path.read_text(encoding="utf-8").strip() if prompt_path.is_file() else ""
    aliases = data.get("aliases") or []
    return {
        "key": key,
        "name": str(data.get("name") or key),
        "short": str(data.get("short") or key),
        "description": str(data.get("description") or ""),
        "aliases": [str(alias) for alias in aliases] if isinstance(aliases, list) else [],
        "prompt": prompt,
        "palette": clean_palette(data.get("palette"), key),
        "model": _model_name(data.get("model")),
    }


def write_persona(directory: Path, key: str, data: dict) -> dict:
    """One toml plus one markdown file. The key is the filename, so validate it."""
    if not valid_name(key):
        raise ValueError("a persona key is 2-32 of a-z, 0-9, - and _")
    name = str(data.get("name") or key).strip()
    short = str(data.get("short") or key).strip()
    if not name or not short:
        raise ValueError("name and short are required")
    if len(short) > 12 or any(ch.isspace() for ch in short):
        raise ValueError("short is one word, at most 12 characters")
    prompt = str(data.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("the prompt cannot be empty")
    aliases = data.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [part.strip() for part in aliases.split(",") if part.strip()]
    if not isinstance(aliases, list):
        raise ValueError("aliases must be a list")
    aliases = [str(alias).strip().lower() for alias in aliases if str(alias).strip()]

    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    toml_lines = [
        f"name = {toml_value(name)}",
        f"short = {toml_value(short)}",
        f"description = {toml_value(str(data.get('description') or '').strip())}",
        f"prompt = {toml_value(f'{key}.md')}",
        f"aliases = {toml_value([key, *aliases])}",
    ]
    model = _model_name(data.get("model"))
    if "model" not in data:  # an edit that does not mention it keeps it
        try:
            model = _model_name(tomllib.loads((folder / f"{key}.toml").read_text(encoding="utf-8")).get("model"))
        except (OSError, tomllib.TOMLDecodeError):
            model = ""
    if model:
        toml_lines.append(f"model = {toml_value(model)}")
    # Keep the colours: the editor sends them, and an edit without them must not
    # reset a persona to the default palette.
    palette_raw = data.get("palette")
    if not isinstance(palette_raw, dict):
        existing = folder / f"{key}.toml"
        try:
            palette_raw = tomllib.loads(existing.read_text(encoding="utf-8")).get("palette")
        except (OSError, tomllib.TOMLDecodeError):
            palette_raw = None
    palette = clean_palette(palette_raw, key)
    toml_lines += ["", "[palette]"] + [f"{name} = {toml_value(palette[name])}" for name in PALETTE_KEYS]
    atomic_write(folder / f"{key}.toml", "\n".join(toml_lines) + "\n")
    atomic_write(folder / f"{key}.md", prompt.rstrip("\n") + "\n")
    return persona_source(folder, key) or {}


def remove_persona(directory: Path, key: str) -> bool:
    """Remove both files. The caller decides whether the key may go."""
    if not valid_name(key):
        return False
    folder = Path(directory)
    removed = False
    for suffix in (".toml", ".md"):
        path = folder / f"{key}{suffix}"
        if path.is_file():
            path.unlink()
            removed = True
    return removed
