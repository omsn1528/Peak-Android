"""Hindi and Urdu in Roman letters ("Hinglish"), for captions: चूना जो उसको -> chuna jo usko, یار کیا ہے -> yaar kya hai.

Not a translation: the same word, spelled the way people type it in chats. The AI does this when it tidies a
clip's captions (brain.fix_caption_words); this is the fallback for when there is no AI, or it missed a word, so
that a caption is never drawn in Hindi or Urdu script. Urdu is written without most vowels, so common words come
from a list and the rest are spelled from their letters: readable, if not always how a person would type it."""
import re

_VOWELS = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e", "ऐ": "ai",
           "ओ": "o", "औ": "au", "ऑ": "o", "ऍ": "e"}
_SIGNS = {"ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o",
          "ौ": "au", "ॉ": "o", "ॅ": "e"}
_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
         "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh",
         "न": "n", "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v",
         "श": "sh", "ष": "sh", "स": "s", "ह": "h", "ळ": "l",
         "क़": "q", "ख़": "kh", "ग़": "gh", "ज़": "z", "फ़": "f", "ड़": "r", "ढ़": "rh", "य़": "y"}
_NUKTA = {"क": "q", "ख": "kh", "ग": "gh", "ज": "z", "फ": "f", "ड": "r", "ढ": "rh", "य": "y"}
_VIRAMA, _NUKTA_SIGN = "्", "़"
_NASAL = {"ं": "n", "ँ": "n"}
_OTHER = {"ः": "h", "।": ".", "॥": ".", "ॐ": "om", **{chr(0x0966 + i): str(i) for i in range(10)}}
_WORDS = {"में": "mein", "मैं": "main", "हैं": "hain", "है": "hai", "नहीं": "nahi", "नही": "nahi", "हूँ": "hoon",
          "हूं": "hoon", "क्या": "kya", "क्यों": "kyun", "क्यूँ": "kyun", "यह": "yeh", "वह": "woh", "और": "aur",
          "भी": "bhi", "ही": "hi", "की": "ki", "जी": "ji", "तो": "to", "हाँ": "haan", "हां": "haan", "यहाँ": "yahan",
          "यहां": "yahan", "वहाँ": "wahan", "वहां": "wahan", "कहाँ": "kahan", "कहां": "kahan", "थी": "thi",
          "रही": "rahi", "कभी": "kabhi", "अभी": "abhi", "सभी": "sabhi", "भाई": "bhai", "मुझे": "mujhe",
          "तुम": "tum", "हम": "hum", "आप": "aap", "बहुत": "bahut", "अच्छा": "accha", "ठीक": "theek", "लिए": "liye"}
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
OTHER_SCRIPT = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")


def has_hindi(text: str) -> bool:
    return bool(DEVANAGARI.search(text or ""))


CYRILLIC = re.compile(r"[\u0400-\u04FF]")
CYRILLIC_KEPT = set("АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯабвгдеёжзийклмнопрстуфхцчшщъыьэюяІіЇїЄєҐґЎў")


def has_cyrillic(text: str) -> bool:
    return bool(CYRILLIC.search(text or ""))


def _cyrillic_kept(word: str) -> bool:
    return all(ch in CYRILLIC_KEPT for ch in word)


def needs_roman(text: str) -> bool:
    text = text or ""
    return bool(DEVANAGARI.search(text) or OTHER_SCRIPT.search(text) or MORE_SCRIPTS.search(text)
                or not _cyrillic_kept("".join(CYRILLIC.findall(text))))


def drawable(text: str) -> bool:
    return not any(ch.isalpha() and not (ord(ch) < 0x250 or 0x1E00 <= ord(ch) <= 0x1EFF or ch in CYRILLIC_KEPT)
                   for ch in text or "")


MORE_SCRIPTS = re.compile(r"[\u0370-\u03FF\uAC00-\uD7A3]")
_CYR = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh", "з": "z", "и": "i", "й": "y",
        "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
        "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
        "я": "ya", "є": "ye", "і": "i", "ї": "yi", "ґ": "g", "ў": "u", "ђ": "dj", "ј": "j", "љ": "lj", "њ": "nj",
        "ћ": "c", "џ": "dz", "ә": "a", "ғ": "g", "қ": "q", "ң": "n", "ө": "o", "ұ": "u", "ү": "u", "һ": "h"}
_GRK = {"α": "a", "β": "v", "γ": "g", "δ": "d", "ε": "e", "ζ": "z", "η": "i", "θ": "th", "ι": "i", "κ": "k", "λ": "l",
        "μ": "m", "ν": "n", "ξ": "x", "ο": "o", "π": "p", "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "y", "φ": "f",
        "χ": "ch", "ψ": "ps", "ω": "o"}
_K_FIRST = ["g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h"]
_K_VOWEL = ["a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu",
            "eu", "ui", "i"]
_K_LAST = ["", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "l", "l", "l", "p", "l", "m", "p", "p", "t", "t", "ng",
           "t", "t", "k", "t", "p", "t"]


def _letters(run: str) -> str:
    import unicodedata
    out = []
    for ch in unicodedata.normalize("NFD", run):
        if unicodedata.combining(ch):
            continue
        low = ch.lower()
        r = _CYR.get(low, _GRK.get(low))
        if r is None:
            out.append(ch)
        else:
            out.append(r.capitalize() if ch != low and r else r)
    return "".join(out)


def _korean(run: str) -> str:
    out = []
    for ch in run:
        n = ord(ch) - 0xAC00
        out.append(_K_FIRST[n // 588] + _K_VOWEL[n % 588 // 28] + _K_LAST[n % 28] if 0 <= n < 11172 else ch)
    return "".join(out)


def _word(w: str) -> str:
    if w in _WORDS:
        return _WORDS[w]
    units, i = [], 0
    while i < len(w):
        ch = w[i]
        nxt = w[i + 1] if i + 1 < len(w) else ""
        if ch in _CONS:
            c = _CONS[ch]
            if nxt == _NUKTA_SIGN:
                c = _NUKTA.get(ch, c)
                i += 1
                nxt = w[i + 1] if i + 1 < len(w) else ""
            if nxt == _VIRAMA:
                units.append([c, None, True, False])
                i += 2
                continue
            if nxt in _SIGNS:
                units.append([c, _SIGNS[nxt], True, False])
                i += 2
                continue
            units.append([c, "a", True, True])
        elif ch in _VOWELS:
            units.append(["", _VOWELS[ch], False, False])
        elif ch in _NASAL:
            if units:
                units[-1][1] = (units[-1][1] or "") + "n"
                units[-1][3] = False
                units[-1].append("nasal")
            else:
                units.append(["n", None, True, False])
        elif ch in _OTHER:
            units.append([_OTHER[ch], None, False, False])
        else:
            units.append([ch, None, False, False])
        i += 1
    for k, u in enumerate(units):
        if u[3] and k > 0 and k + 1 < len(units) and not units[k + 1][3] and units[k + 1][2]:
            prev_vowel = units[k - 1][1]
            if prev_vowel and prev_vowel != "nasal" and not units[k - 1][2] == False and len(units) > k + 2:
                pass
    if len(units) > 1 and units[-1][3]:
        units[-1][1] = None
    out = []
    for k, u in enumerate(units):
        if k > 0 and u[3] and k + 1 < len(units) and units[k + 1][2] and units[k - 1][1] and len(u) < 5:
            if k + 2 < len(units) or units[k + 1][1] in ("aa", "ee", "oo", "o", "e", "ai", "au"):
                u[1] = None
        out.append(u[0] + (u[1] or ""))
    return "".join(out)


_URDU_WORDS = {
    "میں": "mein", "ہیں": "hain", "ہے": "hai", "نہیں": "nahi", "ہوں": "hoon", "کیا": "kya", "کیوں": "kyun",
    "یہ": "yeh", "وہ": "woh", "اور": "aur", "بھی": "bhi", "ہی": "hi", "کی": "ki", "کے": "ke", "کا": "ka",
    "کو": "ko", "سے": "se", "جی": "ji", "تو": "to", "ہاں": "haan", "یہاں": "yahan", "وہاں": "wahan",
    "کہاں": "kahan", "تھا": "tha", "تھی": "thi", "تھے": "the", "رہا": "raha", "رہی": "rahi", "کبھی": "kabhi",
    "ابھی": "abhi", "سبھی": "sabhi", "بھائی": "bhai", "مجھے": "mujhe", "تم": "tum", "ہم": "hum", "آپ": "aap",
    "بہت": "bahut", "اچھا": "accha", "ٹھیک": "theek", "لیے": "liye", "یار": "yaar", "ابے": "abe", "بس": "bas",
    "مگر": "magar", "لیکن": "lekin", "پھر": "phir", "کچھ": "kuch", "سب": "sab", "ایک": "ek", "دو": "do",
    "تین": "teen", "چار": "chaar", "پانچ": "paanch", "گیا": "gaya", "گئی": "gayi", "کر": "kar", "کرو": "karo",
    "ہو": "ho", "ہوگا": "hoga", "بات": "baat", "کام": "kaam", "لوگ": "log", "وقت": "waqt", "دن": "din",
    "رات": "raat", "دل": "dil", "جان": "jaan", "دوست": "dost", "صرف": "sirf", "بڑا": "bada", "چھوٹا": "chhota",
    "نیا": "naya", "پرانا": "purana", "والا": "wala", "والی": "wali", "والے": "wale", "ایسا": "aisa", "ویسا": "waisa",
    "کیسے": "kaise", "کون": "kaun", "جب": "jab", "تب": "tab", "اب": "ab", "اگر": "agar", "یا": "ya",
    "پر": "par", "تک": "tak", "ساتھ": "saath", "پاس": "paas", "اوپر": "oopar", "نیچے": "neeche", "آج": "aaj",
    "کل": "kal", "شکریہ": "shukriya", "پلیز": "please", "ویڈیو": "video", "گیم": "game", "لائک": "like", "شیئر": "share",
}
_URDU_LET = {
    "ا": "a", "آ": "aa", "ب": "b", "پ": "p", "ت": "t", "ٹ": "t", "ث": "s", "ج": "j", "چ": "ch", "ح": "h",
    "خ": "kh", "د": "d", "ڈ": "d", "ذ": "z", "ر": "r", "ڑ": "r", "ز": "z", "ژ": "zh", "س": "s", "ش": "sh",
    "ص": "s", "ض": "z", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh", "ف": "f", "ق": "q", "ک": "k", "گ": "g",
    "ل": "l", "م": "m", "ن": "n", "ں": "n", "و": "o", "ہ": "h", "ھ": "h", "ء": "", "ی": "i", "ے": "e", "ئ": "i", "ؤ": "o",
}
_URDU_DIG = {chr(0x0660 + i): str(i) for i in range(10)} | {chr(0x06F0 + i): str(i) for i in range(10)}
_URDU_VOW = {"\u064E": "a", "\u0650": "i", "\u064F": "u", "\u064B": "an"}
_URDU_RUN = re.compile(r"[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]+")


def _urdu_word(w: str) -> str:
    if w in _URDU_WORDS:
        return _URDU_WORDS[w]
    out = []
    for i, ch in enumerate(w):
        if ch in _URDU_DIG:
            out.append(_URDU_DIG[ch])
        elif ch in _URDU_VOW:
            out.append(_URDU_VOW[ch])
        elif ch == "و":
            out.append("w" if i == 0 else "o")
        elif ch == "ی":
            out.append("y" if i == 0 else "ee" if i == len(w) - 1 else "i")
        elif ch == "ہ" and i == len(w) - 1 and len(w) > 2:
            out.append("a")
        elif ch in _URDU_LET:
            out.append(_URDU_LET[ch])
    return "".join(out)


def to_roman(text: str) -> str:
    if not text:
        return text
    if DEVANAGARI.search(text):
        text = re.sub(r"[ऀ-ॿ]+", lambda m: _word(m.group(0)), text)
    if OTHER_SCRIPT.search(text):
        text = text.replace("،", ",").replace("؟", "?").replace("۔", ".")
        text = re.sub(_URDU_RUN, lambda m: _urdu_word(m.group(0)), text)
    if CYRILLIC.search(text):
        text = re.sub(r"[\u0400-\u04FF]+", lambda m: m.group(0) if _cyrillic_kept(m.group(0)) else _letters(m.group(0)),
                      text)
    if MORE_SCRIPTS.search(text):
        import unicodedata
        text = "".join(unicodedata.normalize("NFD", ch) if "\u0370" <= ch <= "\u03FF" or "\u1F00" <= ch <= "\u1FFF" else ch for ch in text)
        text = re.sub(r"[\uAC00-\uD7A3]+", lambda m: _korean(m.group(0)), text)
        text = unicodedata_nfc(re.sub(r"[\u0370-\u03FF\u0300-\u036F]+", lambda m: _letters(m.group(0)), text))
    return text


def unicodedata_nfc(s: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFC", s)


def words(word_list: list) -> list:
    return [dict(w, w=to_roman(w["w"])) if needs_roman(w.get("w", "")) else w for w in word_list]
