"""
LLM va TTS orasidagi himoya (POYDEVOR 4-oltin qoida, 4.9 guard'lar, 11.1 #8-#11, #19-#20): modelning har bir bo'lagi
telefonga ketishidan oldin shu yerdan o'tadi. Filler, va'da va raqamlar dvigatelga tegishli, LLM'ga emas.

  tts_guard(piece, lang)        — kod/markup/JSON (javobning qolgani "zaharlanadi"), aytib bo'lmaydigan belgilar
  number_guard(piece, allowed)  — noma'lum telefon raqami (≥7 raqam yoki raqam-so'zlar qatori) aytilmaydi
  SentenceBudget                — bitta javobda ko'pi bilan N gap (raqam/so'm/manzil bo'lsa +1), xayrlashuv har doim
  is_tail(piece)                — "Sizga yana qanday yordam bera olaman?" kabi umumiy dum
  greeting_only(text)           — "Alo" / "Salom" / "Eshityapsizmi?" — LLM'siz tayyor javob
  explicit_language(text)       — "по-русски", "in English", "o'zbekcha gapiring" — so'ralgan til
  full_sentence(text)           — til almashish uchun yetarli gapmi (yolg'iz "da/ok/yes" emas)
  promised(text)                — "yozib qo'ydim", "qo'ng'iroq qilamiz" — tool natijasisiz aytilgan va'da
  wants_tool(text)              — "hisoblab beraman", "bir soniya" — tool chaqirmasdan aytilgan filler (nudge)
"""

import re

from .nutq import APOSTROPHES, number_to_uzbek, phone_spoken

# Kod, markup, JSON, model fikrlashi — telefonda o'qilmaydi; topilsa bo'lak tashlanadi va javobning qolgani ham
CODE_RE = re.compile(r"//|/\*|\$\{|\{\"|\}\s*\}|```|=>|->|\bfunction\b|\bconst\b|\breturn\b|\bimport\b|\bdef\b|"
                     r"\"[a-z_]+\"\s*:|\[SYSTEM|\[CALL MEMORY|</?[a-z]+>|<\|", re.I)
# Telefonda aytiladigan belgilar: lotin, kirill, raqam, tinish. Qolgani (CJK, emoji, ◊…) o'chiriladi
ALLOWED_RE = re.compile(r"[^A-Za-z0-9À-ɏЀ-ӿ\s'’ʻ‘`.,!?;:()%\-–—«»\"/+]")
_WORD_RE = re.compile(r"[A-Za-zÀ-ɏЀ-ӿ]+")

GUARD_FALLBACK_TEXTS = {"uz": "Kechirasiz, buni mutaxassisimiz aniqlab beradi. Yana savolingiz bormi?",
                        "ru": "Извините, это уточнит наш специалист. Есть ещё вопросы?",
                        "en": "Sorry, our specialist will clarify that. Do you have any other questions?"}
NUMBER_GUARD_TEXTS = {"uz": "Raqamni hozir aniq ayta olmayman, menejerimiz bog'langanda aytadi.",
                      "ru": "Точный номер я сейчас назвать не могу, менеджер сообщит его при звонке.",
                      "en": "I can't give you that number right now; our manager will share it when they call."}
GREETING_REPLIES = {"uz": "Ha, eshitaman.", "ru": "Да, слушаю вас.", "en": "Yes, I can hear you."}
SALAAM_REPLIES = {"uz": "Va alaykum assalom, eshitaman.", "ru": "Здравствуйте, слушаю вас.",
                  "en": "Hello, I can hear you."}


def guard_phrases() -> list[str]:
    """Keshga yoziladigan guard matnlari (uch tilda)."""
    out = []
    for group in (GUARD_FALLBACK_TEXTS, NUMBER_GUARD_TEXTS, GREETING_REPLIES, SALAAM_REPLIES):
        out += list(group.values())
    return out


# ── tts_guard ──
def tts_guard(piece: str) -> tuple[str, bool]:
    """(tozalangan bo'lak, zaharlanganmi). Kod/markup — bo'lak bo'sh va zaharlangan (javobning qolgani tashlanadi).
    Aytib bo'lmaydigan belgilar olib tashlanadi; harflarning ko'pi yo'qolsa — bo'lak tashlanadi."""
    text = (piece or "").translate(APOSTROPHES)
    if CODE_RE.search(text):
        return "", True
    clean = ALLOWED_RE.sub(" ", text)
    clean = re.sub(r"\s+", " ", clean).strip()
    letters_before = len(_WORD_RE.findall(text))
    letters_after = len(_WORD_RE.findall(clean))
    if letters_before and letters_after < 0.6 * letters_before:
        return "", False
    return clean, False


# ── Noma'lum raqam ──
_NUM_WORDS = {
    "uz": {"nol", "bir", "ikki", "uch", "to'rt", "besh", "olti", "yetti", "sakkiz", "to'qqiz", "o'n", "yigirma",
           "o'ttiz", "qirq", "ellik", "oltmish", "yetmish", "sakson", "to'qson", "yuz", "ming"},
    "ru": {"ноль", "один", "одна", "два", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять",
           "десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать", "шестнадцать",
           "семнадцать", "восемнадцать", "девятнадцать", "двадцать", "тридцать", "сорок", "пятьдесят",
           "шестьдесят", "семьдесят", "восемьдесят", "девяносто", "сто", "двести", "триста", "четыреста",
           "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот", "тысяча", "тысячи", "тысяч"},
    "en": {"zero", "oh", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
           "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty",
           "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred", "thousand"},
}
_ALL_NUM_WORDS = set().union(*_NUM_WORDS.values())
_DIGITS_RE = re.compile(r"(?:\+?\d[\d\s\-().]{5,}\d)")
# KUMUSH: so'm/сум qo'shimchalari bilan ham ("сума", "so'mdan", "so'mga") — narx raqam deb bloklanmasin (G1)
_UNIT_AFTER = re.compile(r"^\s*(so'm\w*|сум\w*|som\w*|kilovatt|kvt|кило|kilo|million|миллион|ming|тысяч|yil|kun|oy|"
                         r"foiz|процент|percent|soat|minut|daqiqa|metr|kv|m)\b", re.I)


def digits_of(text: str) -> set[str]:
    """Matndagi ≥7 xonali raqam qatorlari (faqat raqamlar)."""
    out = set()
    for m in _DIGITS_RE.finditer(text or ""):
        d = re.sub(r"\D", "", m.group())
        if len(d) >= 7:
            out.add(d)
    return out


def spoken_forms(number: str) -> set[str]:
    """Raqamning aytilishi mumkin bo'lgan shakllari (o'zbekcha): oxirgi 9 raqam guruhlab va yaxlit."""
    d = re.sub(r"\D", "", number or "")
    if len(d) < 7:
        return set()
    forms = set()
    tail = d[-9:]
    for grouping in ((2, 3, 2, 2), (2, 7), (9,)):
        parts, i = [], 0
        for n in grouping:
            parts.append(tail[i:i + n])
            i += n
        if "".join(parts) == tail:
            forms.add(phone_spoken(" ".join(parts)).replace(",", " "))
    try:
        forms.add(number_to_uzbek(int(d)))
    except ValueError:
        pass
    return {re.sub(r"\s+", " ", f).strip().lower() for f in forms}


def _number_runs(text: str) -> list[str]:
    """Raqam-so'zlar qatorlari (≥7 so'z, vergul bilan ham) — telefon raqami aytilayotgan bo'lishi mumkin."""
    tokens = re.findall(r"[A-Za-zÀ-ɏЀ-ӿ']+|[,.;!?]", text.translate(APOSTROPHES).lower())
    runs, cur = [], []
    for i, t in enumerate(tokens):
        if t in _ALL_NUM_WORDS:
            cur.append(t)
        elif t == "," and cur:
            continue
        else:
            if len(cur) >= 7:
                nxt = tokens[i] if i < len(tokens) else ""
                if not _UNIT_AFTER.match(nxt):
                    runs.append(" ".join(cur))
            cur = []
    if len(cur) >= 7:
        runs.append(" ".join(cur))
    return runs


def number_guard(piece: str, allowed_digits: set[str], allowed_spoken: set[str]) -> bool:
    """True — bo'lakda ruxsat etilmagan telefon raqami bor (tool natijasida, biznes raqamlarida, mijoz raqamida yoki
    mijoz matnida bo'lmagan ≥7 xonali raqam yoki raqam-so'zlar qatori)."""
    for d in digits_of(piece):
        if not any(d.endswith(a[-9:]) or a.endswith(d[-9:]) for a in allowed_digits if len(a) >= 7):
            return True
    for run in _number_runs(piece):
        if not any(a and (a in run or run in a) for a in allowed_spoken):
            return True
    return False


# ── Gaplar byudjeti ──
_SENT_END = re.compile(r"[.!?]+(?=\s|$)")
_INFO_RE = re.compile(r"\d|so'm|сум|kilovatt|кило|million|миллион|ming|тысяч|manzil|адрес|address|soat|часов|o'clock|"
                      r"\b(" + "|".join(sorted(_ALL_NUM_WORDS - {"bir", "one", "один", "одна"}, key=len, reverse=True))
                      + r")\b", re.I)


class SentenceBudget:
    """Bitta javobda ko'pi bilan `limit` gap; raqam/so'm/manzil bo'lsa +1. Tool raundidan keyin qaytadan boshlanadi."""

    def __init__(self, limit: int = 3):
        self.limit = max(1, limit)
        self.sentences = 0
        self.extra = 0
        self.dropped = 0

    def reset(self):
        self.sentences = self.extra = 0

    def allow(self, piece: str, is_goodbye: bool = False) -> bool:
        if is_goodbye:
            return True
        if _INFO_RE.search(piece):
            self.extra = 1
        if self.sentences >= self.limit + self.extra:
            self.dropped += 1
            return False
        self.sentences += len(_SENT_END.findall(piece))
        return True


# ── Dum, salom, til, va'da ──
_TAIL_RE = re.compile(r"^(sizga\s+)?(yana|boshqa)\s+(qanday|biror|nima)\s+(yordam|xizmat)|^чем\s+(ещё|еще)\s+(я\s+)?(могу|можно)|"
                      r"^(how|what)\s+else\s+can\s+i\s+help|^anything\s+else\s+i\s+can", re.I)
_GREETING_RE = re.compile(r"^(?:(?:alo+|allo+|ало+|алло+|hello+|hi|hey|salom|assalomu\s+alaykum|assalomu\s+aleykum|"
                          r"ассалому\s+алайкум|здравствуйте|привет|добрый\s+день|eshityapsizmi|eshitasizmi|"
                          r"eshityapsiz|слышите|can\s+you\s+hear\s+me|meni\s+eshityapsizmi)[\s,!?.]*)+$", re.I)
_SALAAM_RE = re.compile(r"assalomu|ассалому", re.I)
_LANG_REQ = [
    (re.compile(r"по[\s-]?русски|на\s+русском|говорите\s+по|rus\s+tilida|ruscha\s+gapir|in\s+russian|speak\s+russian", re.I), "ru"),
    (re.compile(r"in\s+english|speak\s+english|по[\s-]?английски|на\s+английском|ingliz(cha)?\s+(tilida\s+)?gapir", re.I), "en"),
    (re.compile(r"o'zbekcha|o‘zbekcha|uzbek|по[\s-]?узбекски|на\s+узбекском|ўзбекча", re.I), "uz"),
]
_SHORT_WORDS = {"da", "ok", "okay", "yes", "no", "ha", "xa", "net", "нет", "да", "ладно", "хорошо", "alo", "allo",
                "алло", "hello", "hi", "yeah", "yep", "ага", "угу", "спасибо", "thanks", "thank", "you", "rahmat"}
_PROMISE_RE = re.compile(r"yozib\s+(qo'ydim|oldim|qo'ydik)|qo'ng'iroq\s+qil(adi|amiz|ib)|bog'lan(adi|amiz|ib)|"
                         r"записал[аи]?|перезвон(им|ит)|свяж(ется|емся)|noted|will\s+(call|contact)\s+you|"
                         r"get\s+back\s+to\s+you", re.I)
_WANTS_TOOL_RE = re.compile(r"hisoblab\s+bera(man|y)|yozib\s+qo'ya(man|y)|qarab\s+bera(man|y)|bir\s+soniya|bir\s+daqiqa|"
                            r"секунд|минут[ку]|сейчас\s+(посчитаю|посмотрю|запишу)|one\s+moment|let\s+me\s+(check|"
                            r"calculate|note)|i('ll| will)\s+(calculate|note|check)", re.I)


_PHONE_LEAD_RE = re.compile(r"\b(raqam\w*|telefon\w*|номер\w*|телефон\w*|number|phone)\b[^.!?]*[,:]\s*$", re.I)


def phone_lead(piece: str) -> bool:
    """"Menejer raqami to'qson bir," — telefon so'zidan keyin vergul/ikki nuqta bilan tugagan bo'lak: raqam davomi keyingi
    bo'lakda bo'lishi mumkin — ikkalasi birga tekshiriladi (POYDEVOR 4.9 telefon ushlash)."""
    t = (piece or "").translate(APOSTROPHES).strip()
    return bool(_PHONE_LEAD_RE.search(t)) or (t.endswith(",") and len(re.findall(r"\w+", t)) <= 8
                                             and bool(_number_runs(t + " nol nol nol nol nol")))


def is_tail(piece: str) -> bool:
    return bool(_TAIL_RE.search((piece or "").translate(APOSTROPHES).strip()))


def greeting_only(text: str) -> str:
    """"" — oddiy gap; "salom" — Assalomu alaykum; "alo" — alo/eshityapsizmi (tayyor javob, LLM'siz)."""
    t = (text or "").translate(APOSTROPHES).strip()
    if not t or len(t) > 80 or not _GREETING_RE.match(t):
        return ""
    return "salom" if _SALAAM_RE.search(t) else "alo"


def explicit_language(text: str) -> str:
    t = (text or "").translate(APOSTROPHES)
    for rx, lang in _LANG_REQ:
        if rx.search(t):
            return lang
    return ""


def full_sentence(text: str, min_words: int = 3) -> bool:
    """Til almashish uchun yetarli gap: kamida min_words so'z va faqat "da/ok/yes/alo" kabi so'zlardan iborat emas."""
    words = [w for w in re.findall(r"[A-Za-zÀ-ɏЀ-ӿ']+", (text or "").translate(APOSTROPHES).lower())]
    content = [w for w in words if w not in _SHORT_WORDS]
    return len(words) >= min_words and len(content) >= 2


def promised(text: str) -> bool:
    return bool(_PROMISE_RE.search((text or "").translate(APOSTROPHES)))


def wants_tool(text: str) -> bool:
    return bool(_WANTS_TOOL_RE.search((text or "").translate(APOSTROPHES)))
