"""Deterministic style checks: em dashes, semicolons, banned words and
phrases from config/monthly_style.md. Allowlisted proper nouns and program
names, and anything inside double quotes, are exempt."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STYLE = ROOT / "config" / "monthly_style.md"

# Program and proper names that contain a banned word.
ALLOWLIST = [
    "Transport Layer", "Tracking Layer", "Integrated Air and Missile Defense",
    "Integrated Battle Command System", "flag officer", "flag officers",
    "Adaptive Engine", "Breakthrough Energy", "accelerator", "accelerators",
    "Integrated Review",
    "Accelerated Capability Event", "Accelerated Capability Events",
    "Thor Dynamics", "General Dynamics", "Dynamic Force Employment",
]
DASHES = ("—", "–")  # em dash, en dash used as a dash


def _block(text, label):
    m = re.search(rf"{label}[^:]*:\s*(.+?)(?:\n\s*\n|\Z)", text, re.S)
    if not m:
        return []
    items = m.group(1).replace("\n", " ").rstrip(". ").split(",")
    return [re.sub(r"\(.*?\)", "", i).strip().lower() for i in items if i.strip()]


def _forms(word):
    """A word and its common inflections: map -> maps, mapped, mapping."""
    if " " in word or "-" in word:
        return {word}
    out = {word, word + "s", word + "ing", word + "ly", word + "ally"}
    if re.search(r"(s|x|z|ch|sh)$", word):
        out.add(word + "es")
    if word.endswith("e"):
        out |= {word + "d", word[:-1] + "ing", word[:-1] + "ion", word[:-1] + "ions"}
    else:
        out.add(word + "ed")
    if word.endswith("y"):
        out |= {word[:-1] + "ies", word[:-1] + "ied", word[:-1] + "ily"}
    if re.search(r"[^aeiou][aeiou][bdgmnprt]$", word):  # map -> mapping, sit -> sitting
        out |= {word + word[-1] + "ing", word + word[-1] + "ed"}
    return out


def load_rules(style_text=None):
    text = style_text if style_text is not None else STYLE.read_text()
    words = sorted({f for w in _block(text, "Banned words") for f in _forms(w)})
    phrases = _block(text, "Banned phrases")
    return words, phrases


def _blank_exempt(sentence):
    """Replace quoted text and allowlisted names with spaces so they can't match."""
    s = re.sub(r'"[^"]*"|“[^”]*”', lambda m: " " * len(m.group()), sentence)
    for name in ALLOWLIST:
        s = re.sub(re.escape(name), lambda m: " " * len(m.group()), s, flags=re.I)
    return s


def problems(sentence, rules=None):
    """The style problems in one piece of text, as short strings."""
    words, phrases = rules or load_rules()
    s = _blank_exempt(sentence)
    found = []
    if any(d in s for d in DASHES):
        found.append("dash")
    if ";" in s:
        found.append("semicolon")
    low = s.lower().replace("’", "'")
    for p in phrases:
        if re.search(rf"\b{re.escape(p)}\b", low):
            found.append(f"phrase: {p}")
    for w in words:
        if re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", low):
            found.append(f"word: {w}")
    return found


def walk_text(digest):
    """Yields (path, text) for every prose field in a digest."""
    def walk(o, path):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("url", "id", "date", "minutes"):
                    continue
                yield from walk(v, path + [k])
        elif isinstance(o, list):
            for i, v in enumerate(o):
                yield from walk(v, path + [i])
        elif isinstance(o, str) and o.strip():
            yield path, o
    yield from walk(digest, [])


def split_sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\"(“$0-9])", text) if s.strip()]


def lint(digest, rules=None):
    """Every failing sentence in the digest: [(path, sentence, [problems])]."""
    rules = rules or load_rules()
    out = []
    for path, text in walk_text(digest):
        for sentence in split_sentences(text):
            p = problems(sentence, rules)
            if p:
                out.append((path, sentence, p))
    return out


def replace_sentence(digest, path, old, new):
    """Swaps one sentence inside the field at `path`."""
    node = digest
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = node[path[-1]].replace(old, new, 1)
