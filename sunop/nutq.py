"""
Adamari text_utils.py dan (TTS uchun matnni tayyorlash, jumlalarga bo'lish).

Adamari operatori: matn yordamchilari (Pro Max dan).

- SentenceAggregator: LLM tokenlarini jumlalarga bo'lib, darhol TTS'ga beradi.
  Birinchi bo'lak vergulda ham kesiladi — birinchi ovoz tezroq chiqadi.
- normalize_for_tts: raqamlarni o'zbekcha so'zga aylantiradi (TTS raqam o'qiy olmaydi).
"""

import re

_ONES = ["", "bir", "ikki", "uch", "to'rt", "besh", "olti", "yetti", "sakkiz", "to'qqiz"]
_TENS = ["", "o'n", "yigirma", "o'ttiz", "qirq", "ellik", "oltmish", "yetmish", "sakson", "to'qson"]
_SCALES = [(10**9, "milliard"), (10**6, "million"), (10**3, "ming")]


def _below_thousand(n: int) -> list[str]:
    h, rest = divmod(n, 100)
    t, o = divmod(rest, 10)
    words = []
    if h:
        words += ["yuz"] if h == 1 else [_ONES[h], "yuz"]
    if t:
        words.append(_TENS[t])
    if o:
        words.append(_ONES[o])
    return words


def number_to_uzbek(n: int) -> str:
    if n == 0:
        return "nol"
    words = []
    for value, name in _SCALES:
        q, n = divmod(n, value)
        if q:
            words += ([] if (q == 1 and name == "ming") else _below_thousand(q)) + [name]
    words += _below_thousand(n)
    return " ".join(words)


_NUMBER_RE = re.compile(r"\d{1,3}(?:[ \u00a0,]\d{3})+(?!\d)|\d+")
_ORDINAL_RE = re.compile(r"\b(\d+)-(?=\s*[^\W\d])")          # 12-mavze → o'n ikkinchi mavze
_DECIMAL_RE = re.compile(r"\b(\d+)[.,](\d{1,2})\b(?!\d)")   # 0.5 → nol butun besh
_LITR_RE = re.compile(r"(\d)\s*[lL]\b")
# Telefon raqami: +998 90 123 45 67, (90) 123-45-67, 901234567 → guruhlab, operatordek
_PHONE_RE = re.compile(r"(?<![\d+])(?:\+?\s?998[\s-]?)?\(?(\d{2})\)?[\s-]?(\d{3})[\s-]?(\d{2})[\s-]?(\d{2})(?!\d)")
# Vaqt: 8:00 → sakkiz, 20:30 → yigirma o'ttiz; qo'shimcha yopishadi: "8:00 dan" → "sakkizdan"
_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?!\d)(?:\s*-?\s*(dan|gacha|da|ga|ni|ning)\b)?")
# O'zbekcha tutuq belgisi va o', g' uchun har xil apostroflar → bitta "'"
APOSTROPHES = str.maketrans({"\u02bb": "'", "\u02bc": "'", "\u2018": "'", "\u2019": "'", "`": "'",
                             "\u00b4": "'", "\u2032": "'"})


def _ordinal(n: int) -> str:
    w = number_to_uzbek(n)
    return w + ("nchi" if w[-1] in "aeiou" else "inchi")


def phone_spoken(phone: str) -> str:
    """'97 709 06 66' -> "to'qson yetti, yetti yuz to'qqiz, nol olti, oltmish olti" (guruhlab, operatordek)."""
    out = []
    for group in phone.split():
        lead = len(group) - len(group.lstrip("0"))
        rest = group.lstrip("0")
        words = ["nol"] * lead
        if rest:
            w = number_to_uzbek(int(rest))
            if len(rest) == 3 and rest[0] == "1":
                w = "bir " + w                  # 108 -> "bir yuz sakkiz" (telefonda aniqroq)
            words.append(w)
        out.append(" ".join(words))
    return ", ".join(out)


def _time_words(m: re.Match) -> str:
    h, mm, suffix = int(m.group(1)), int(m.group(2)), m.group(3) or ""
    words = number_to_uzbek(h) if h else "o'n ikki"
    if mm:
        words += " " + number_to_uzbek(mm)
    return words + suffix


def normalize_for_tts(text: str) -> str:
    text = text.translate(APOSTROPHES)
    text = _PHONE_RE.sub(lambda m: phone_spoken(" ".join(m.groups())), text)
    text = _TIME_RE.sub(_time_words, text)
    text = _LITR_RE.sub(r"\1 litr", text)
    text = _ORDINAL_RE.sub(lambda m: _ordinal(int(m.group(1))) + " ", text)
    text = _DECIMAL_RE.sub(lambda m: f"{number_to_uzbek(int(m.group(1)))} butun {number_to_uzbek(int(m.group(2)))}", text)
    text = _NUMBER_RE.sub(lambda m: number_to_uzbek(int(re.sub(r"\D", "", m.group()))), text)
    text = text.replace("%", " foiz").replace("№", "raqam ").replace("+", " ").replace("&", " va ")
    text = re.sub(r"[*_#`~\[\]{}<>|]", "", text)
    return re.sub(r"\s+", " ", text).strip()


class SentenceAggregator:
    SENTENCE_END = re.compile(r"[.!?;:]+(?=\s|$)")
    CLAUSE_END = re.compile(r",(?=\s)")

    def __init__(self, first_chunk_min_words: int = 3, max_words: int = 15, openers: list[str] | None = None):
        self._buf = ""
        self._first = True
        self._first_min = first_chunk_min_words
        self._max_words = max_words
        # "Albatta, ..." → "Albatta," alohida bo'lak (TTS keshidan darhol chaladi)
        ordered = sorted(openers or [], key=len, reverse=True)
        self._opener_re = (re.compile(r"^\s*(" + "|".join(re.escape(w) for w in ordered) + r")[,.!]\s", re.I)
                           if ordered else None)
        self._openers = {w.lower(): w for w in openers or []}
        self._opener_done = False

    def add(self, token: str) -> list[str]:
        """Token qo'shadi va tayyor bo'lgan barcha bo'laklarni qaytaradi."""
        self._buf += token
        out = []
        while True:
            piece = self._cut()
            if piece is None:
                return out
            out.append(piece)

    def _cut(self) -> str | None:
        if self._first and self._opener_re and not self._opener_done:
            self._buf = self._buf.translate(APOSTROPHES)
            o = self._opener_re.match(self._buf)
            if o:
                self._buf = self._buf[o.end():]
                self._opener_done = True          # keyingi bo'lak ham "birinchi" qoidasi bilan (vergulda) kesiladi
                return self._openers[o.group(1).lower()] + ","    # kesh kaliti bir xil bo'lsin
        m = self.SENTENCE_END.search(self._buf)
        if self._first:
            # Birinchi bo'lak: yetarlicha so'z bo'lsa vergulda ham kesamiz. Gap oxiridan OLDINGI eng birinchi
            # mos vergul olinadi — LLM oqimi qanday bo'laklarda kelmasin, kesish bir xil (kesh kaliti mos keladi).
            for c in self.CLAUSE_END.finditer(self._buf):
                if m and c.start() > m.start():
                    break
                if len(self._buf[:c.end()].split()) >= self._first_min:
                    m = c
                    break
        if m:
            return self._take(m.end())
        words = self._buf.split()
        if len(words) >= self._max_words and self._buf[-1:].isspace():
            return self._take(len(self._buf))
        return None

    def _take(self, end: int) -> str | None:
        piece, self._buf = self._buf[:end].strip(), self._buf[end:]
        if not piece:
            return None
        self._first = False
        return piece

    def flush(self) -> str | None:
        piece, self._buf = self._buf.strip(), ""
        self._first = True
        self._opener_done = False
        return piece or None


# ══ Til aniqlash: o'zbek / rus / ingliz (VoiceLab operatori, 2026-10-13) ═══════════════════════════════════════════
# STT ba'zan tilni "boshqa alifboda" beradi: "ru" rejimida o'zbekcha gap kirillda ("тоьрт", "керак"), "uz" rejimida
# ruscha gap lotinda ("Net, spasibo") — shuning uchun alifbo emas, so'zlar hisoblanadi.
_UZ_CYR = re.compile(r"[ўқғҳЎҚҒҲ]|оь|уь|\b(керак|кереги|емас|эмас|канча|қанча|рахмат|раҳмат|ха|хоп|йўқ|йук|йок|бор|менга|"
                     r"сизга|уйим|уйга|ассалому|алайкум|яхши|тўлайман|ойига|нарх|нархи|болади|бўлади|мумкин|ҳам|учун|"
                     r"билан|қачон|качон|эртага|ертага|бугун|мен|биз|сиз)\b", re.I)
_EN_WORDS = {
    "the", "a", "an", "is", "are", "am", "was", "i", "i'm", "you", "we", "they", "my", "your", "our", "how", "what",
    "when", "where", "why", "much", "many", "want", "need", "please", "hello", "hi", "yes", "yeah", "no", "not", "thank",
    "thanks", "do", "does", "don't", "can", "could", "would", "will", "about", "from", "to", "of", "for", "and", "it",
    "this", "that", "price", "cost", "house", "home", "solar", "panel", "panels", "install", "speak", "english", "bye",
    "goodbye", "good", "morning", "afternoon", "evening", "sure", "okay", "pay", "month", "per", "have", "has", "with",
    "in", "on", "at", "me", "us", "be", "there", "here", "who", "which", "tomorrow", "today", "call", "later", "name",
    "sorry", "understand", "station", "power", "electricity", "bill", "company",
}
_UZ_WORDS = {
    "ha", "xa", "yo'q", "yoq", "kerak", "emas", "rahmat", "raxmat", "qancha", "necha", "bor", "men", "siz", "biz", "uy",
    "uyim", "uyga", "uyimga", "assalomu", "alaykum", "yaxshi", "oyiga", "narxi", "narx", "nima", "qayerda", "qachon",
    "ertaga", "bugun", "va", "bilan", "uchun", "mumkin", "ham", "edi", "deb", "xop", "xo'p", "mayli", "albatta",
    "tushunarli", "salom", "kim", "ismim", "viloyat", "tuman", "tok", "svet", "panel", "stansiya", "qo'ymoqchiman",
    "kerakmi", "bormi", "qilib", "bering", "ayting", "gapiring", "o'zbekcha", "endi", "hozir", "keyin", "ko'p", "oz",
}
_RU_LATIN = {
    "net", "da", "spasibo", "zdravstvuyte", "zdravstvuite", "privet", "khorosho", "horosho", "mne", "nado", "skolko",
    "stoit", "ya", "vy", "dom", "pozhaluysta", "pojaluysta", "dobryy", "den", "govorite", "russki", "po-russki", "chto",
    "kak", "gde", "kogda", "ne", "eto", "u", "menya", "mozhno", "khochu", "hochu", "ustanovit", "solnechnye", "paneli",
}
_UZ_SUFFIX = re.compile(r"(man|miz|siz|lar|larni|ning|dagi|dan|ga|gan|yapman|moqchi|moqchiman|chi|lik|ni|da|di|mi)$")


def detect_language(text: str, default: str = "uz") -> str:
    """'uz' | 'ru' | 'en'. Aniq bo'lmasa — default (suhbat tili)."""
    t = (text or "").translate(APOSTROPHES)
    letters = [c for c in t if c.isalpha()]
    if not letters:
        return default
    cyr = sum(1 for c in letters if "Ѐ" <= c <= "ӿ")
    if cyr * 2 > len(letters):
        return "uz" if _UZ_CYR.search(t) else "ru"
    words = re.findall(r"[a-z']+", t.lower())
    if not words:
        return default
    en = sum(1 for w in words if w in _EN_WORDS)
    ru = sum(1 for w in words if w in _RU_LATIN)
    uz = sum(1 for w in words if w in _UZ_WORDS or ("'" in w and w not in _EN_WORDS) or
             (len(w) > 4 and w not in _EN_WORDS and _UZ_SUFFIX.search(w)))
    best = max(("uz", uz), ("en", en), ("ru", ru), key=lambda x: x[1])
    if best[1] == 0 or sorted((uz, en, ru))[-2] == best[1]:
        return default                                  # hech biri yoki teng — suhbat tili qoladi
    return best[0]
