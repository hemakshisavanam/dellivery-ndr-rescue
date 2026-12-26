import re

DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")

HINGLISH_MARKERS = {
    "nahi", "nahin", "nhi", "haan", "han", "ha", "kal", "parso", "aaj", "subah",
    "dopahar", "shaam", "sham", "ghar", "theek", "thik", "sahi", "galat", "pata",
    "bhej", "bhejo", "karo", "kardo", "kar", "do", "dedo", "chahiye", "mera", "meri",
    "maine", "main", "mai", "hun", "hoon", "hai", "hain", "tha", "thi", "ke", "ka",
    "ki", "ko", "pe", "par", "se", "toh", "to", "le", "lunga", "lungi", "abhi",
    "paas", "pagal", "kyun", "kya", "baar", "wapas", "waapis", "mat", "order hi",
    "samajh", "deliver karo", "cheyandi", "undi", "nenu", "cheyyaledu",
    "kaun", "jeeta", "chhoot", "chut", "paisa", "paise", "cash nahi",
}


def detect_language(text: str | None, fallback: str | None = None) -> str:
    """Detect customer language: 'en', 'hi', 'hinglish', or 'ta'."""
    if text:
        t = text.strip()
        if TAMIL_RE.search(t):
            return "ta"
        if DEVANAGARI_RE.search(t):
            return "hi"
        low = t.lower()
        tokens = set(re.findall(r"[a-z]+", low))
        hits = len(tokens & HINGLISH_MARKERS)
        if hits >= 2:
            return "hinglish"
        # Strong single-word Hinglish/Indic Roman markers
        strong_single = {
            "kal", "parso", "subah", "dopahar", "shaam", "nahi", "nhi", "haan",
            "galat", "theek", "sahi", "karo", "bhejo", "bhej", "pagal", "kyun",
            "cheyandi", "undi", "cheyyaledu", "paas", "toh", "lunga", "lungi",
        }
        if tokens & strong_single:
            return "hinglish"
        if any(phrase in low for phrase in ("ke paas", "ghar pe", "order hi nahi", "baar baar", "kaun jeeta")):
            return "hinglish"
        if low in {"yes", "no", "stop", "ok", "okay", "cancel", "yes, correct", "correct"}:
            return fallback if fallback in {"en", "hi", "hinglish", "ta"} else "en"
        return "en"

    if fallback in {"en", "hi", "hinglish", "ta"}:
        return fallback
    return "en"
