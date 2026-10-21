"""
Uch til (o'zbek / rus / ingliz) uchun TTS matn tayyorlash — sof funksiyalar (faqat stdlib + nutq).

  - is_mostly_cyrillic / uz_cyr_to_latin: STT yoki LLM o'zbekcha gapni kirillda bersa, VoiceLab o'zbekcha ovozi
    lotinda to'g'ri o'qiydi ("Хайр" → "Xayr", "соғ бўлинг" → "sog' bo'ling");
  - number_to_russian / number_to_english: raqamlar so'z bilan (TTS raqamni noto'g'ri o'qiydi);
  - normalize_time: 15:30 → "пятнадцать тридцать" / "three thirty p m" / o'zbekcha — nutq;
  - normalize_for_tts(text, lang): tilga qarab hammasi birga;
  - text_language_hint: nutq.detect_language (chaqiruvchilar bitta joydan olsin).
"""

import re

from . import nutq
from .nutq import APOSTROPHES, detect_language

# ══ Alifbo ══════════════════════════════════════════════════════════════════════════════════════════════════════
def _is_cyr(c: str) -> bool:
    return "Ѐ" <= c <= "ӿ"


def is_mostly_cyrillic(text: str) -> bool:
    """Harflarning yarmidan ko'pi kirillchami."""
    letters = [c for c in text or "" if c.isalpha()]
    if not letters:
        return False
    return sum(1 for c in letters if _is_cyr(c)) * 2 > len(letters)


_VOWELS_CYR = set("аеёиоуўэюяыАЕЁИОУЎЭЮЯЫ")
# Kichik harflar bo'yicha (bosh harf alohida ishlanadi). е, ъ, ь — kontekstga qarab (pastda)
_CYR_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ё": "yo", "ж": "j", "з": "z", "и": "i", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x",
    "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ы": "i", "э": "e", "ю": "yu", "я": "ya", "ў": "o'", "қ": "q",
    "ғ": "g'", "ҳ": "h",
}


def _case(lat: str, upper: bool, word_upper: bool) -> str:
    if not upper:
        return lat
    if word_upper:                                   # "ШАХАР" → "SHAHAR"
        return lat.upper()
    return lat[:1].upper() + lat[1:]                 # "Шахар" → "Shahar", "Ўзбек" → "O'zbek"


def uz_cyr_to_latin(text: str) -> str:
    """O'zbek kirill → lotin. Lotin harflar, raqamlar, tinish belgilari o'zgarmaydi.
    Xato yozuvlar: "оь"/"уь" (ў o'rniga, STT shunday beradi: "тоьрт") → o', "ёь" → yo'."""
    s = text or ""
    out = []
    n = len(s)
    i = 0
    while i < n:
        c = s[i]
        if not _is_cyr(c):
            out.append(c)
            i += 1
            continue
        low = c.lower()
        upper = c != low
        # so'z butunlay bosh harfdami (2+ harf) — bosh harf qoidasi uchun
        j = i
        while j > 0 and s[j - 1].isalpha():
            j -= 1
        k = i
        while k < n and s[k].isalpha():
            k += 1
        word = s[j:k]
        word_upper = len(word) > 1 and word.isupper()
        nxt = s[i + 1] if i + 1 < n else ""
        prev = s[i - 1] if i > 0 else ""
        if low in ("о", "у", "ё") and nxt.lower() == "ь":           # тоьрт → to'rt, уьн → o'n, Ёьк → Yo'q
            lat = "yo'" if low == "ё" else "o'"
            out.append(_case(lat, upper, word_upper))
            i += 2
            continue
        if low == "е":
            # so'z boshida yoki unli / ъ / ь dan keyin — "ye" (ертага → yertaga, объект → obyekt)
            start = not prev.isalpha()
            lat = "ye" if (start or prev in _VOWELS_CYR or prev.lower() in ("ъ", "ь")) else "e"
        elif low == "ъ":
            lat = "" if nxt.lower() in ("е", "ё", "ю", "я") else "'"   # маъно → ma'no, объект → obyekt
        elif low == "ь":
            lat = ""                                                    # ноябрь → noyabr
        else:
            lat = _CYR_LAT.get(low, c)
        out.append(_case(lat, upper, word_upper))
        i += 1
    return "".join(out)


# ══ Raqamlar: rus ═══════════════════════════════════════════════════════════════════════════════════════════════
_RU_ONES_M = ["", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_RU_ONES_F = ["", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"]
_RU_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать",
             "семнадцать", "восемнадцать", "девятнадцать"]
_RU_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят",
            "девяносто"]
_RU_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот",
                "девятьсот"]
# (qiymat, rod: f — ayol, m — erkak, (1, 2–4, 5+ shakllari))
_RU_SCALES = [(10**12, "m", ("триллион", "триллиона", "триллионов")),
              (10**9, "m", ("миллиард", "миллиарда", "миллиардов")),
              (10**6, "m", ("миллион", "миллиона", "миллионов")),
              (10**3, "f", ("тысяча", "тысячи", "тысяч"))]


def _ru_plural(n: int, forms: tuple[str, str, str]) -> str:
    if 11 <= n % 100 <= 14:
        return forms[2]
    return forms[0] if n % 10 == 1 else forms[1] if 2 <= n % 10 <= 4 else forms[2]


def _ru_below_thousand(n: int, fem: bool = False) -> list[str]:
    h, rest = divmod(n, 100)
    words = [_RU_HUNDREDS[h]] if h else []
    if 10 <= rest <= 19:
        words.append(_RU_TEENS[rest - 10])
    else:
        t, o = divmod(rest, 10)
        if t:
            words.append(_RU_TENS[t])
        if o:
            words.append((_RU_ONES_F if fem else _RU_ONES_M)[o])
    return words


def number_to_russian(n: int) -> str:
    """0..10^12 (va undan katta): 1000 → "одна тысяча", 2 000 000 → "два миллиона", 5000 → "пять тысяч"."""
    n = int(n)
    if n == 0:
        return "ноль"
    if n < 0:
        return "минус " + number_to_russian(-n)
    words = []
    for value, gender, forms in _RU_SCALES:
        q, n = divmod(n, value)
        if q:
            words += (_ru_below_thousand(q, gender == "f") if q < 1000 else [number_to_russian(q)])
            words.append(_ru_plural(q, forms))
    words += _ru_below_thousand(n)
    return " ".join(words)


# ══ Raqamlar: ingliz ═══════════════════════════════════════════════════════════════════════════════════════════
_EN_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
            "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_EN_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_EN_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (10**3, "thousand")]


def _en_below_thousand(n: int) -> list[str]:
    h, rest = divmod(n, 100)
    words = [_EN_ONES[h], "hundred"] if h else []
    if rest < 20:
        if rest:
            words.append(_EN_ONES[rest])
    else:
        t, o = divmod(rest, 10)
        words.append(_EN_TENS[t] + (f"-{_EN_ONES[o]}" if o else ""))
    return words


def number_to_english(n: int) -> str:
    """0..10^12: 15000000 → "fifteen million", 1234 → "one thousand two hundred thirty-four"."""
    n = int(n)
    if n == 0:
        return "zero"
    if n < 0:
        return "minus " + number_to_english(-n)
    words = []
    for value, name in _EN_SCALES:
        q, n = divmod(n, value)
        if q:
            words += (_en_below_thousand(q) if q < 1000 else [number_to_english(q)]) + [name]
    words += _en_below_thousand(n)
    return " ".join(words)


# ══ Vaqt ════════════════════════════════════════════════════════════════════════════════════════════════════════
_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?!\d)")


def _ru_time(m: re.Match) -> str:
    h, mm = int(m.group(1)), int(m.group(2))
    if mm == 0:
        tail = "ноль-ноль"
    elif mm < 10:
        tail = "ноль " + number_to_russian(mm)
    else:
        tail = number_to_russian(mm)
    return f"{number_to_russian(h)} {tail}"


def _en_time(m: re.Match) -> str:
    h, mm = int(m.group(1)), int(m.group(2))
    ampm = "a m" if h < 12 else "p m"
    words = number_to_english(h % 12 or 12)
    if mm:
        words += (" oh " if mm < 10 else " ") + number_to_english(mm)
    return f"{words} {ampm}"


def normalize_time(text: str, lang: str) -> str:
    """HH:MM → so'z: ru "15:00" → "пятнадцать ноль-ноль", "15:30" → "пятнадцать тридцать"; en "15:00" → "three p m",
    "15:30" → "three thirty p m"; uz — nutq ("8:00 dan" → "sakkizdan")."""
    if lang == "ru":
        return _TIME_RE.sub(_ru_time, text)
    if lang == "en":
        return _TIME_RE.sub(_en_time, text)
    return nutq._TIME_RE.sub(nutq._time_words, text)


# ══ TTS uchun matn ══════════════════════════════════════════════════════════════════════════════════════════════
_NUMBER_RE = re.compile(r"\d{1,3}(?:[  ,]\d{3})+(?!\d)|\d+")
_DECIMAL_RE = re.compile(r"\b(\d+)[.,](\d{1,2})\b(?!\d)")
_MARKUP_RE = re.compile(r"[*_#`~\[\]{}<>|]")


def _phone(m: re.Match, to_words, zero: str) -> str:
    out = []
    for group in m.groups():
        lead = len(group) - len(group.lstrip("0"))
        rest = group.lstrip("0")
        out.append(" ".join([zero] * lead + ([to_words(int(rest))] if rest else [])))
    return ", ".join(out)


def _numbers(text: str, to_words, zero: str, point: str) -> str:
    text = nutq._PHONE_RE.sub(lambda m: _phone(m, to_words, zero), text)        # telefon — guruhlab
    text = _DECIMAL_RE.sub(lambda m: f"{to_words(int(m.group(1)))} {point} {to_words(int(m.group(2)))}", text)
    return _NUMBER_RE.sub(lambda m: to_words(int(re.sub(r"\D", "", m.group()))), text)


def normalize_for_tts(text: str, lang: str = "uz") -> str:
    """Tilga qarab: uz — kirill bo'lsa lotinga, keyin nutq.normalize_for_tts; ru/en — vaqt, raqamlar (minglik
    ajratgich bilan ham: "15 000 000", "15,000,000"), foiz so'z bilan; hammasida belgilash (markdown) olib tashlanadi."""
    text = (text or "").translate(APOSTROPHES)
    if lang == "ru":
        text = normalize_time(text, "ru")
        text = text.replace("%", " процентов").replace("№", "номер ").replace("&", " и ").replace("+", " ")
        text = _numbers(text, number_to_russian, "ноль", "запятая")
    elif lang == "en":
        text = normalize_time(text, "en")
        text = text.replace("%", " percent").replace("№", "number ").replace("&", " and ").replace("+", " ")
        text = _numbers(text, number_to_english, "zero", "point")
    else:
        if is_mostly_cyrillic(text):
            text = uz_cyr_to_latin(text)
        return nutq.normalize_for_tts(text)
    text = _MARKUP_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def text_language_hint(text: str, default: str = "uz") -> str:
    """'uz' | 'ru' | 'en' — nutq.detect_language (aniq bo'lmasa — default, ya'ni suhbat tili)."""
    return detect_language(text, default if default in ("uz", "ru", "en") else "uz")
