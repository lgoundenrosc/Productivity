"""Deterministic style lint. The banned words and phrases come from
config/news_style.md, so editing the style guide changes the lint. Banned
words are allowed inside direct quotes, capitalized proper nouns and the
allowlist in config/news_profile.yaml."""
import re
from functools import lru_cache

from . import config

DASHES = re.compile(r"—|\s–\s|\s--\s")
FRAMINGS = [
    (re.compile(r"\b(isn't|is not|wasn't|was not|aren't|are not)\b[^.?!]{0,80}[,;:]\s*(it's|it is|they're|they are|this is|that's|but)\b", re.I),
     "rejects one framing and asserts another"),
    (re.compile(r"\bnot (just |only )?about\b[^.?!]{0,60}\babout\b", re.I), "rejects one framing and asserts another"),
    (re.compile(r"\bless \w+, more \w+", re.I), "'less X, more Y' construction"),
    (re.compile(r"^Not [^.?!]{1,60}\.\s+\S"), "'Not X. Y.' construction"),
    (re.compile(r"\bnot only\b[^.?!]{0,80}\bbut also\b", re.I), "'not only X but also Y' construction"),
    (re.compile(r"\b(pivotal moment|marks? an? (shift|turning point|new era|watershed)|sets? the stage|a turning point|watershed moment)\b", re.I),
     "significance inflation"),
    (re.compile(r",\s*(highlighting|underscoring|signaling|signalling|reflecting|showcasing|emphasizing|illustrating|demonstrating)\s+(the|a|an|how|its|that)\b", re.I),
     "'-ing' tail posing as analysis"),
    (re.compile(r"\b(serves as|stands as|boasts|represents an?)\b", re.I), "use 'is' or 'has'"),
    (re.compile(r"\b(this week we|in this (issue|briefing|digest|note))\b", re.I), "meta commentary"),
]
MODAL = r"(?:to|will|would|could|should|may|might|can|did|does|do|also)\s+"


def _word_pattern(word):
    word = word.strip().lower()
    verb_only = "(verb)" in word
    word = re.sub(r"\s*\(.*?\)", "", word).strip()
    if "-" in word or " " in word:
        w = re.escape(word).replace(r"\-", "[- ]").replace(r"\ ", "[- ]")
        if word == "game-changer":
            return r"game[- ]chang(?:er|ers|ing)"
        return w
    if verb_only:
        return rf"(?:{word}(?:s|ed|ing)|{MODAL}{word})"
    if word in ("actually", "exactly", "precisely", "holds", "straightforward", "proprietary", "unprecedented"):
        return word
    if word.endswith("ed"):          # integrated -> integrate, integration
        word = word[:-1]
    if word.endswith("e"):
        s = word[:-1]
        return rf"{s}(?:e|es|ed|ing|ion|ions|ely|ement|ements|er|ers)"
    if word.endswith("y"):
        s = word[:-1]
        return rf"{s}(?:y|ies|ied|ying|ily)"
    if word.endswith("ic"):
        return rf"{word}(?:s|ally)?"
    double = word + word[-1] if re.match(r".*[^aeiou][aeiou][bdgmnprt]$", word) and len(word) <= 5 else word
    plural = "es" if re.search(r"(s|x|z|ch|sh)$", word) else "s"
    return rf"(?:{word}(?:{plural}|ed|ing|ly|ness|ment|ments|er|ers|ity|ities)?|{double}(?:ed|ing|er|ers))"


@lru_cache(maxsize=None)
def rules():
    text = config.style()
    words = re.search(r"Banned words \(all forms\):(.*?)(?:\n\s*\n|$)", text, re.S).group(1)
    phrases = re.search(r"Banned phrases:(.*?)(?:\n\s*\n|$)", text, re.S).group(1)
    word_list = []
    for chunk in re.sub(r"\s+", " ", words).strip().rstrip(".").split(","):
        for w in chunk.split("/"):
            if w.strip():
                word_list.append(w.strip() if "(" not in chunk or "(" in w else w.strip() + chunk[chunk.index("("):])
    pats = []
    for w in word_list:
        label = re.sub(r"\s*\(.*?\)", "", w).strip()
        pats.append((label, re.compile(r"\b" + _word_pattern(w) + r"\b", re.I)))
    phrase_pats = []
    for p in re.sub(r"\s+", " ", phrases).strip().rstrip(".").split(","):
        p = p.strip()
        if p:
            esc = re.escape(p).replace("'", "['’]").replace(r"\ ", r"\s+")
            phrase_pats.append((p, re.compile(r"\b" + esc + r"\b", re.I)))
    allow = [a for a in config.profile().get("style_allowlist", [])]
    return pats, phrase_pats, allow


def split_sentences(text):
    parts = re.split(r"(?<=[.?!])[\"”)]?\s+(?=[\"“(]?[A-Z0-9$])", text.strip())
    return [p for p in parts if p.strip()]


def _mask(sentence, allow):
    masked = sentence
    for a in sorted(allow, key=len, reverse=True):
        masked = re.sub(re.escape(a), lambda m: "§" * len(m.group(0)), masked, flags=re.I)
    masked = re.sub(r"“[^”]*”|\"[^\"]*\"", lambda m: "§" * len(m.group(0)), masked)
    return masked


def sentence_problems(sentence):
    pats, phrase_pats, allow = rules()
    probs = []
    if DASHES.search(sentence):
        probs.append("em dash")
    if ";" in sentence:
        probs.append("semicolon")
    masked = _mask(sentence, allow)
    lead = len(sentence) - len(sentence.lstrip(" \"“("))
    flagged = set()
    for label, pat in pats:
        for m in pat.finditer(masked):
            word = sentence[m.start():m.end()]
            nxt = re.match(r"\s+([A-Z])", sentence[m.end():])
            if word[:1].isupper() and (m.start() > lead or nxt):
                continue  # part of a proper noun or program name
            if word.lower() not in flagged:
                flagged.add(word.lower())
                probs.append(f"banned word '{word}' ({label})")
            break
    for label, pat in phrase_pats:
        if pat.search(masked):
            probs.append(f"banned phrase '{label}'")
    for pat, label in FRAMINGS:
        if pat.search(sentence):
            probs.append(label)
    return probs


def lint_text(text):
    out = []
    for s in split_sentences(text or ""):
        p = sentence_problems(s)
        if p:
            out.append((s, p))
    return out


def fix_punctuation(text):
    """Last resort when a rewrite still has an em dash or semicolon."""
    text = re.sub(r"\s*(—|\s–\s|\s--\s)\s*", ", ", text)
    text = re.sub(r";\s*(\w)", lambda m: ". " + m.group(1).upper(), text)
    return text
