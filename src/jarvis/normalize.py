"""Typo help that does not rewrite names.

Three layers, most conservative first:
1. A curated map of common English typos (teh, recieve, definately, wnat).
2. A fuzzy pass: unknown lowercase words only, exactly one plausible
   high-frequency correction one edit away.
3. Protection: terms.txt words are loaded into the dictionary, so real names
   are never "fixed". `quorra` stays `quorra`; `verona` is 873th-frequency
   English, below the guard, so even unlisted names survive.
Capitalized tokens are never touched. The model reads typos far better than it
reads a wrong name.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from spellchecker import SpellChecker

_TOKEN = re.compile(r"\b[a-z]+\b")
_URL = re.compile(r"https?://\S+|www\.\S+")
# Code-shaped text is never a typo: `inline code`, fenced blocks, file names
# (calc.py, config.toml), paths (src/app, ~/x, ./run), flags (--verbose) and
# identifiers (snake_case, dotted.names). Autocorrect once turned "calc.py"
# into "call.py" and the model went looking for a file that did not exist.
_CODE = re.compile(
    r"```.*?```"
    r"|`[^`\n]+`"
    r"|(?<!\w)--?[A-Za-z][\w-]*"
    r"|[\w~.-]*[/\\][\w./\\~-]*"
    r"|\b\w+(?:\.\w+)+\b"
    r"|\b\w*_\w*\b",
    re.DOTALL,
)

TYPO_MAP = {
    "teh": "the", "adn": "and", "recieve": "receive", "seperate": "separate",
    "definately": "definitely", "occured": "occurred", "wich": "which",
    "thier": "their", "becuase": "because", "beacuse": "because",
    "freind": "friend", "liek": "like", "waht": "what", "wnat": "want",
    "taht": "that", "jsut": "just", "ect": "etc", "alot": "a lot",
    "dont": "don't", "cant": "can't", "wont": "won't", "im": "i'm",
    "ive": "i've", "thats": "that's", "whats": "what's",
    "doesnt": "doesn't", "didnt": "didn't", "youre": "you're",
    "theyre": "they're", "couldnt": "couldn't", "shouldnt": "shouldn't",
    "wouldnt": "wouldn't", "u": "you", "ur": "your", "pls": "please",
}
MIN_FREQ = 1000


@dataclass
class Normalized:
    text: str
    corrections: list[tuple[str, str]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.corrections)

    def note(self) -> str:
        return ", ".join(f"{a}->{b}" for a, b in self.corrections)


def _one_edit(a: str, b: str) -> bool:
    """True when a and b are at most one insert, delete or substitution apart."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diffs = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diffs) <= 1:
            return True
        if len(diffs) == 2:
            i, j = diffs
            return a[i] == b[j] and a[j] == b[i]  # one transposition
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = 0
    skipped = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        if skipped:
            return False
        skipped = True
        j += 1
    return True


class Normalizer:
    def __init__(self, terms_path: Path | None = None):
        self.spell = SpellChecker()
        # A pristine dictionary with none of your terms loaded. Used to decide
        # whether a name is unknown *to the world*, which is a different question
        # from whether it is protected from autocorrect.
        self.world = SpellChecker()
        self.protected: set[str] = set()
        if terms_path and terms_path.exists():
            self._load_terms(terms_path.read_text(encoding="utf-8"))

    def _load_terms(self, raw: str) -> None:
        words = []
        for line in raw.splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                words.append(line.lower())
        self.protected.update(words)
        if words:
            self.spell.word_frequency.load_words(words)

    def add_term(self, term: str) -> None:
        term = term.strip().lower()
        if term:
            self.protected.add(term)
            self.spell.word_frequency.load_words([term])

    def normalize(self, text: str) -> Normalized:
        masked: list[str] = []

        def hide(match: re.Match[str]) -> str:
            masked.append(match.group(0))
            return f"\x00LAST{len(masked) - 1}\x00"

        work = _URL.sub(hide, text)
        work = _CODE.sub(hide, work)
        corrections: list[tuple[str, str]] = []

        def fix(match: re.Match[str]) -> str:
            word = match.group(0)
            if word in TYPO_MAP:
                corrections.append((word, TYPO_MAP[word]))
                return TYPO_MAP[word]
            if word in self.protected or len(word) < 4 or not self.spell.unknown([word]):
                return word
            best = self.spell.correction(word)
            if (
                best
                and best != word
                and _one_edit(word, best)
                and self.spell.word_frequency[best] > MIN_FREQ
            ):
                corrections.append((word, best))
                return best
            return word

        work = _TOKEN.sub(fix, work)
        for i, original in enumerate(masked):
            work = work.replace(f"\x00LAST{i}\x00", original)
        return Normalized(text=work, corrections=corrections)


# The leak is not always the same bytes. The free RunComputer model sometimes
# writes U+FF5C (fullwidth vertical line) and fullwidth angle brackets instead of
# ASCII, which looks identical in the transcript and matches none of the
# patterns below. Fold the lookalikes before parsing. Only applied when the text
# mentions DSML, so normal prose is never rewritten.
_LOOKALIKES = str.maketrans({
    "\uff5c": "|",  # ｜ fullwidth vertical line
    "\uff1c": "<",  # ＜
    "\uff1e": ">",  # ＞
    "\uff02": '"',  # ＂
    "\u201c": '"',  # “
    "\u201d": '"',  # ”
    "\uff0f": "/",  # ／
    "\u00a0": " ",  # nbsp
    "\u3000": " ",  # ideographic space
})


def _fold_lookalikes(text: str) -> str:
    return text.translate(_LOOKALIKES) if "dsml" in text.lower() else text


_DSML_BLOCK = re.compile(
    r"<\|\s*DSML\s*\|\s*calls?\s*>.*?(?:</\|\s*DSML\s*\|\s*calls?\s*>|$)", re.S
)
_DSML_INVOKE = re.compile(
    r"<\|\s*DSML\s*\|\s*invoke\s+name=\"([^\"]+)\"\s*>(.*?)</\|\s*DSML\s*\|\s*invoke\s*>",
    re.S,
)
_DSML_PARAM = re.compile(
    r"<\|\s*DSML\s*\|\s*parameter\s+name=\"([^\"]+)\"(?:\s+string=\"(true|false)\")?\s*>"
    r"(.*?)</\|\s*DSML\s*\|\s*parameter\s*>",
    re.S,
)
_DSML_JUNK = re.compile(r"</?\|\s*DSML\s*\|[^>]*>")
_DSML_XML = re.compile(r"<\|\s*[a-z_]+\s*\|[^>]*>")


def split_tool_markup(text: str) -> tuple[str, list[dict]]:
    """Pick tool calls out of a reply that wrote them as text.

    A few providers (the free RunComputer tier is one) leak their tool-call
    template into `content` instead of filling the `tool_calls` field, so the
    turn ends with markup instead of an answer. Removing the markup is the
    minimum; recovering the calls means a leaked `persona.switch` still happens
    instead of being printed at the user. Returns (clean_text, calls) where each
    call is {"name": str, "args": dict}.
    """
    text = _fold_lookalikes(text)
    if "<|" not in text:
        return text, []
    calls: list[dict] = []
    for match in _DSML_INVOKE.finditer(text):
        name = match.group(1).strip()
        args: dict = {}
        for param in _DSML_PARAM.finditer(match.group(2)):
            key = param.group(1)
            raw = param.group(3)
            if param.group(2) == "false":
                try:
                    args[key] = json.loads(raw)
                    continue
                except json.JSONDecodeError:
                    pass
            args[key] = raw.strip()
        if name:
            calls.append({"name": name, "args": args})
    clean = _DSML_BLOCK.sub(" ", text)
    clean = _DSML_JUNK.sub(" ", clean)
    clean = _DSML_XML.sub(" ", clean)
    clean = re.sub(r"[ \t]{2,}", " ", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    return clean.strip(), calls


def clean_reply(text: str) -> str:
    """House style for every model, even the ones that ignore the prompt.

    Em dashes become commas. En dashes become plain hyphens, including numeric
    ranges. The point is not typography, it is that no generated reply should
    carry the loudest AI punctuation tell. Tool-call markup is stripped too, so
    a leaked template never reaches the transcript.
    """
    text, _ = split_tool_markup(text)
    if "dsml" in text.lower():
        # Backstop for a variant the parser does not recognise: never let a tool
        # template reach the transcript, even if the recovery misses it.
        text = re.sub(r"(?is)<[^<>]*dsml[^<>]*>", " ", text)
    text = re.sub(r"\s*\u2014\s*", ", ", text)
    text = re.sub(r"\s*\u2013\s*", "-", text)
    return text[2:] if text.startswith(", ") else text
