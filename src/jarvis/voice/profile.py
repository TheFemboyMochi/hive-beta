"""A small local model of how the user talks.

Nothing here is trained. Whisper is *biased* before it listens (hotwords and an
initial prompt) and the transcript is *cleaned* after it answers (learned word
swaps, stutter collapse). The vocabulary file grows by itself as the user talks, which
is the only kind of "learning" that survives a restart and costs no latency.

Why bias instead of fine-tune: whisper already handles accents badly enough, and
a wrong word repeated in every reply is expensive to undo. A hotword list costs
nothing and fixes the names it gets wrong.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

# Words that a stutter repeats and that no sentence needs twice in a row.
# Deliberately short: "no no no" and "really really" are meaning, not stutter.
STUTTER_WORDS = frozenset(
    """
    i a an the and but so or it is was were be been to of in on at for with that
    this these those we you they he she my me our your
    """.split()
)

# Unambiguous fillers. "ah" and "like" are left alone because they carry meaning.
FILLERS = ("uh", "um", "erm", "uhh", "umm", "hmm")

# Learned words that are too common to be worth biasing toward.
STOPWORDS = frozenset(
    """
    the and for that this with have from they will would there their what about
    which when make like time just know take into your some them than then only
    come could should because been were are was you can not all but his her its
    our out who get got one two how why did does doing done say says said
    """.split()
)

FRAGMENT_CHAIN = re.compile(r"\b(?:(?:[A-Za-z]{1,3})-\s*)+([A-Za-z]+)")


def _unsplit_fragment(match: re.Match) -> str:
    """`w-w-what` -> `what`, but `e-mail` and `re-do` survive.

    Only fires when the fragment is a prefix of the word that follows, so real
    hyphenated words are left alone.
    """
    full = match.group(0)
    word = match.group(1)
    first = full.split("-")[0].strip().lower()
    if word.lower().startswith(first):
        return word
    return full


def destutter(text: str) -> str:
    """Collapse the parts of speech that are a mouth, not a sentence.

    Three passes, all conservative:
      1. `w-w-what` and `th- the` fragments, only when they are a prefix of the
         word that follows.
      2. Immediate repeats of short function words (`I I I want`).
      3. Bare filler noises (`uh`, `um`) that whisper sometimes leaves in.
    """
    text = FRAGMENT_CHAIN.sub(_unsplit_fragment, text)

    def _collapse(match: re.Match) -> str:
        word = match.group(1)
        if word.lower() in STUTTER_WORDS:
            return word
        return match.group(0)

    text = re.sub(
        r"\b([A-Za-z']+)(?:\s+\1\b)+",
        _collapse,
        text,
        flags=re.IGNORECASE,
    )

    fillers = "|".join(FILLERS)
    text = re.sub(rf"\b(?:{fillers})\b[,\s]*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if text and text[0].islower():
        text = text[0].upper() + text[1:]
    return text


class SpeechProfile:
    """Learned hotwords, curated names, and corrections. One JSON file."""

    def __init__(
        self,
        path: Path,
        terms_path: Path | None = None,
        max_words: int = 400,
        hotword_chars: int = 400,
    ):
        self.path = path
        self.terms_path = terms_path
        self.max_words = max_words
        self.hotword_chars = hotword_chars
        self.terms: list[str] = []
        self.words: dict[str, int] = {}
        self.swaps: dict[str, str] = {}
        self.load()

    # -- disk -------------------------------------------------------------
    def load(self) -> None:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
            if isinstance(data, dict):
                words = data.get("words") or {}
                if isinstance(words, dict):
                    self.words = {
                        str(k): int(v) for k, v in words.items() if isinstance(v, int)
                    }
                swaps = data.get("swaps") or {}
                if isinstance(swaps, dict):
                    self.swaps = {str(k): str(v) for k, v in swaps.items()}
        self.terms = self._read_terms()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "words": self.words, "swaps": self.swaps}
        self.path.write_text(
            json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def _read_terms(self) -> list[str]:
        if self.terms_path is None or not self.terms_path.exists():
            return []
        terms = []
        for raw in self.terms_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                terms.append(line)
        return terms

    def reload_terms(self) -> None:
        """`/terms` writes the file, so the bias needs to see it this session."""
        self.terms = self._read_terms()

    # -- before listening -------------------------------------------------
    def hotwords(self) -> str:
        """Names first, then what the user actually says, capped to a prompt window."""
        ordered = list(self.terms)
        known = {word.lower() for word in ordered}
        for word, _count in sorted(self.words.items(), key=lambda kv: (-kv[1], kv[0])):
            if word.lower() not in known:
                ordered.append(word)
                known.add(word.lower())
            if len(ordered) >= 60:
                break
        text = ""
        for word in ordered:
            candidate = word if not text else f"{text}, {word}"
            if len(candidate) > self.hotword_chars:
                break
            text = candidate
        return text

    def bias(self) -> str:
        """Initial prompt: casing and proper nouns, not a style instruction."""
        if not self.terms:
            return ""
        names = ", ".join(self.terms[:12])
        return f"Names I use: {names}."

    # -- after listening --------------------------------------------------
    def correct(self, text: str) -> str:
        for wrong, right in self.swaps.items():
            if not wrong:
                continue
            text = re.sub(
                rf"\b{re.escape(wrong)}\b", right, text, flags=re.IGNORECASE
            )
        return destutter(text)

    def remember(self, text: str) -> None:
        """Count the words the user says. No sentences, no audio, nothing to leak."""
        changed = False
        for token in re.findall(r"[A-Za-z][A-Za-z'\-]{2,}", text):
            word = token.strip("'-").lower()
            if len(word) < 3 or word in STOPWORDS or word.isdigit():
                continue
            if any(word == term.lower() for term in self.terms):
                continue
            self.words[word] = self.words.get(word, 0) + 1
            changed = True
        if not changed:
            return
        if len(self.words) > self.max_words:
            keep = sorted(self.words.items(), key=lambda kv: (-kv[1], kv[0]))[
                : self.max_words
            ]
            self.words = dict(keep)
        self.save()

    def teach(self, wrong: str, right: str) -> None:
        self.swaps[wrong.strip()] = right.strip()
        self.save()

    def summary(self) -> str:
        top = [word for word, _ in sorted(self.words.items(), key=lambda kv: -kv[1])[:8]]
        parts = [f"{len(self.words)} learned words", f"{len(self.terms)} names"]
        if top:
            parts.append("mostly: " + ", ".join(top))
        if self.swaps:
            parts.append(
                "fixes: "
                + ", ".join(f"{a}->{b}" for a, b in list(self.swaps.items())[:5])
            )
        return " | ".join(parts)
