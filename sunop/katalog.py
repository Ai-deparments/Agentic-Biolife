"""
Katalog qidiruvi (QURILISH_REJASI.md §2): sof modul, I/O yo'q. Bot katalogni RAM'da qidiradi, qo'ng'iroq paytida
bazaga so'rov yo'q.

  normalize(text)              kichik harf; o'zbek va rus kirill -> lotin; apostroflar (ʻ ʼ ‘ ’ ` ´) -> ';
                               tinish belgilari yo'q; so'z bilan aytilgan son -> raqam ("o'n ikki" -> 12,
                               "двадцать пять" -> 25, "bir yarim" / "полтора" -> 1.5, "uchga ikki yarim" -> 3x2.5);
                               birliklar bir xil (mm, cm, m, kg, l, m2, m3, inch, qop, rulon, dona ...)
  extract_attrs(text, brands)  {"size", "sizes", "color", "brand", "location"}: o'lcham (20 mm, 1/2 inch, 20x20,
                               M500, 3x2.5), rang (uz/ru), brend (katalog brendlaridan), filial (hub / spoke2)
  CatalogIndex.from_snapshot(snap) -> .search(), .get(), .locations(), .stats(), .extract_attrs()

Qidiruv ikki bosqichli:
  1) so'zlar teskari indeksi (kanonik token -> mahsulotlar, numpy) + sinonimlar (uz/ru/so'zlashuv/STT xatolari)
     + rapidfuzz (xato eshitilgan so'z -> lug'atdagi eng yaqin so'z) + o'lcham/rang/brend/qoldiq bonuslari;
  2) eng yaxshi ~64 nomzod: qamrov (so'rov so'zlarining idf og'irligi), rapidfuzz WRatio (process.extract),
     aniqlik (mahsulot nomidagi ortiqcha so'zlar) va atribut ko'paytuvchilari -> baho 0..1.
Natija deterministik: bir xil katalog va so'rov — har doim bir xil tartib (teng baholarda mahsulot id bo'yicha).
Indeks qurilgandan keyin o'zgarmaydi: bir nechta oqimdan bir vaqtda o'qish xavfsiz (keshlar ham oqimga chidamli).

Atributlar qat'iy filtr emas, ko'paytuvchi: so'ralgan o'lcham/rang bor bo'lsa mos kelmaganlari nisbiy chegaradan
(eng yaxshining 72 %) o'tmaydi va natijada qolmaydi; umuman bo'lmasa — eng yaqinlari qaytadi va Hit.matched da
"size"/"color" bo'lmaydi (bot "12 mm yo'q, 10 va 14 bor" deyishi uchun). Filial: o'sha joyda qoldig'i borlar
oldinda; u yerda tugagan mahsulot o'chirilmaydi (bot "u yerda tugagan, Cho'lpondagi omborda bor" deydi).

Sinonimlar lug'ati: SINONIMLAR (kanonik -> variantlar) va SINONIM_ZAIF (so'rovdagi so'z -> kuchsiz moslik).
Kengaytirish: sinonim_qosh("quvur", "trubochka") — keyin qurilgan indekslarga ta'sir qiladi; snapshot'da ixtiyoriy
"synonyms" ({kanonik: [variantlar]}) va har mahsulotning "aliases" ro'yxati ham indeksga kiradi.
"""

import bisect
import math
import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from rapidfuzz import fuzz, process

# ══ Alifbo: kirill -> lotin ═════════════════════════════════════════════════════════════════════════════════════
_CYR_LAT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z", "и": "i", "й": "y",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "ў": "o'", "қ": "q", "ғ": "g'", "ҳ": "h", "і": "i", "ә": "a", "ө": "o'", "ү": "u", "ң": "ng",
    # eski o'zbek lotini va turkcha harflar (STT/klaviatura): ş ç ğ ö ü ı
    "ş": "sh", "ç": "ch", "ğ": "g'", "ö": "o'", "ü": "u", "ı": "i", "ñ": "ng",
    "²": "2", "³": "3", "×": "x", "ø": " d", "⌀": " d",
}
APOSTROFLAR = "ʻʼ‘’`´"          # ʻ ʼ ‘ ’ ` ´ -> ASCII '
_TR = str.maketrans({**_CYR_LAT, **{c: "'" for c in APOSTROFLAR}})
_HAS_CYR = re.compile(r"[Ѐ-ӿ]")
_OB_RE = re.compile(r"[оуё]ь")                           # STT: "тоьрт" (ў o'rniga) -> to'rt, "ёьқ" -> yo'q
# е: so'z boshida, unli yoki ъ/ь dan keyin — "ye" (елим -> yelim, поезд -> poyezd, объект -> obyekt)
_YE_RE = re.compile(r"(?:(?<![Ѐ-ӿa-z'])|(?<=[аеёиоуўэюяыъь]))е")


def _translit(s: str) -> str:
    """Kichik harfli matn: kirill -> lotin, apostroflar -> ', ² -> 2. Lotin harf va raqamlar o'zgarmaydi."""
    if _HAS_CYR.search(s):
        s = _OB_RE.sub(lambda m: "yo'" if m.group(0)[0] == "ё" else "o'", s)
        s = _YE_RE.sub("ye", s)
    return s.translate(_TR)


def _tr(word: str) -> str:
    return _translit(word.lower())


# ══ Sonlar: so'z -> raqam ════════════════════════════════════════════════════════════════════════════════════════
# tur: one (1-9), teen (11-19), ten (10, 20 ... 90), hund (ruscha 100-900), yuz (o'zbekcha 100, ko'paytiruvchi),
# ming (1000), frac (1.5). Qo'shimcha: "ta" (dona soni), "ga" (ko'paytma: uchga ikki -> 3x2), "ord" (tartib)
_NUM: dict[str, tuple[float, str, str | None]] = {}


def _num_add(word: str, val: float, kind: str, suf: str | None = None) -> None:
    w = _tr(word)
    for key in {w, w.replace("'", "")}:
        if key and key not in _NUM:
            _NUM[key] = (val, kind, suf)


_UZ_SON = {"bir": 1, "ikki": 2, "uch": 3, "to'rt": 4, "besh": 5, "olti": 6, "yetti": 7, "etti": 7, "sakkiz": 8,
           "to'qqiz": 9, "o'n": 10, "yigirma": 20, "o'ttiz": 30, "qirq": 40, "ellik": 50, "elik": 50, "oltmish": 60,
           "yetmish": 70, "sakson": 80, "to'qson": 90, "yuz": 100, "ming": 1000}
_UZ_QOSH = {"": None, "ta": "ta", "tasi": "ta", "tadan": "ta", "talik": "ta", "lik": "end", "li": "end", "ga": "ga",
            "inchi": "ord", "nchi": "ord", "lab": "end", "ni": "end", "dan": "end"}
for _w, _v in _UZ_SON.items():
    _k = "ming" if _v == 1000 else "yuz" if _v == 100 else "ten" if _v >= 10 else "one"
    for _s, _suf in _UZ_QOSH.items():
        _num_add(_w + _s, _v, _k, _suf)

_RU_ONE = {"один": 1, "одна": 1, "одно": 1, "одну": 1, "одного": 1, "два": 2, "две": 2, "двух": 2, "три": 3,
           "трёх": 3, "трех": 3, "четыре": 4, "четырёх": 4, "четырех": 4, "пять": 5, "пяти": 5, "шесть": 6,
           "шести": 6, "семь": 7, "семи": 7, "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9}
_RU_ORD = {"первый": 1, "первая": 1, "первое": 1, "первого": 1, "первом": 1, "первую": 1, "первой": 1,
           "второй": 2, "вторая": 2, "второе": 2, "второго": 2, "втором": 2, "вторую": 2,
           "третий": 3, "третья": 3, "третье": 3, "третьего": 3, "третьем": 3, "третью": 3,
           "четвертый": 4, "четвёртый": 4, "четвертая": 4, "четвёртая": 4, "пятый": 5, "пятая": 5,
           "шестой": 6, "шестая": 6, "седьмой": 7, "седьмая": 7, "восьмой": 8, "восьмая": 8,
           "девятый": 9, "девятая": 9}
_RU_TEEN = {"одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15,
            "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19}
_RU_TEN = {"десять": 10, "двадцать": 20, "тридцать": 30, "сорок": 40, "сорока": 40, "пятьдесят": 50,
           "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "девяноста": 90}
_RU_HUND = {"сто": 100, "ста": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
            "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900}
# -ть bilan tugaganlar: двадцатый, двадцатая, двадцатку (STT: "двадцатка труба"), двенадцатой ...
_RU_T_END = ("ь", "и", "ый", "ая", "ое", "ого", "ую", "ой", "ом", "ка", "ку", "ки", "ке", "кой")
for _w, _v in _RU_ONE.items():
    _num_add(_w, _v, "one")
for _w, _v in _RU_ORD.items():
    _num_add(_w, _v, "one", "ord")
for _src, _kind in ((_RU_TEEN, "teen"), (_RU_TEN, "ten")):
    for _w, _v in _src.items():
        _num_add(_w, _v, _kind)
        if _w.endswith("ть"):
            for _e in _RU_T_END:
                _num_add(_w[:-1] + _e, _v, _kind, "ord" if _e not in ("ь", "и") else None)
for _w, _v in _RU_HUND.items():
    _num_add(_w, _v, "hund")
# so'zlashuv: "пятисотка" / "пятисотый цемент" (M500), "четырёхсотка" (M400)
for _w, _v in {"двухсот": 200, "трехсот": 300, "трёхсот": 300, "четырехсот": 400, "четырёхсот": 400, "пятисот": 500,
               "шестисот": 600}.items():
    for _e in ("ый", "ая", "ое", "ого", "ую", "ой", "ка", "ку", "ки", "ке", "кой"):
        _num_add(_w + _e, _v, "hund", "ord")
for _w in ("тысяча", "тысячи", "тысяч", "тысячу"):
    _num_add(_w, 1000, "ming")
for _w in ("полтора", "полторы", "poltora", "poltori"):
    _num_add(_w, 1.5, "frac")
_NUM.pop("on", None)                 # "on" (o'n, apostrofsiz) — faqat birlikdan oldin son (pastda)
_NUMWORDS = frozenset(_NUM) | {"on", "yarim"}
_HALF = {"yarim", "yarimta"}

# qaysi tur qaysidan keyin kela oladi ("o'n ikki": ten + one; "besh yuz": one + yuz; "ikki ming besh yuz")
_NEXT = {None: {"one", "teen", "ten", "hund", "yuz", "ming", "frac"}, "one": {"yuz", "ming"}, "teen": {"ming"},
         "ten": {"one", "ming"}, "hund": {"one", "teen", "ten", "ming"}, "yuz": {"one", "teen", "ten", "ming"},
         "ming": {"one", "teen", "ten", "hund", "yuz"}, "frac": {"ming"}}


def _fmt(v: float) -> str:
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return f"{v:.4f}".rstrip("0").rstrip(".")


def _cnum(t: str) -> str:
    """'2.50' -> '2.5', '3x2.50' -> '3x2.5'."""
    if "." not in t:
        return t
    return "x".join((p.rstrip("0").rstrip(".") if "." in p and "/" not in p else p) for p in t.split("x"))


# ══ Birliklar ══════════════════════════════════════════════════════════════════════════════════════════════════
_UNIT_SRC = {
    "mm": ["mm", "millimetr", "milimetr", "millimetrli", "millimetrlik", "millimetrga", "millimetra", "millimetrov",
           "мм", "миллиметр", "миллиметра", "миллиметров", "миллиметровый", "миллиметровая"],
    "cm": ["cm", "sm", "santimetr", "santimetrli", "santimetrlik", "santimetra", "santimetrov", "см", "сантиметр",
           "сантиметра", "сантиметров"],
    "m": ["m", "metr", "metrli", "metrlik", "metrga", "metrdan", "metri", "metrlab", "metra", "metrov", "м", "метр",
          "метра", "метров", "метре", "метрах", "pm"],
    "kg": ["kg", "kilogramm", "kilogram", "kilo", "kilolik", "kiloli", "kilogrammli", "kilogrammlik", "kilogramli",
           "kilogramlik", "kgli", "kglik", "кг", "килограмм", "килограмма", "килограммов", "кило", "килограммовый"],
    "g": ["gramm", "gram", "gr", "grammli", "грамм", "грамма", "граммов", "гр"],
    "t": ["tonna", "tonnali", "tn", "тонна", "тонны", "тонн", "тонну"],
    "l": ["l", "litr", "litrli", "litrlik", "litrga", "lt", "litra", "litrov", "л", "литр", "литра", "литров",
          "литровый", "литровая"],
    "ml": ["ml", "millilitr", "мл", "миллилитр", "миллилитров", "миллилитра"],
    "m2": ["m2", "kvm", "квм", "м2", "kvadratmetr", "квадратметр"],
    "m3": ["m3", "kubometr", "kubometra", "kubometrov", "кубометр", "кубометра", "кубометров", "м3"],
    "inch": ["dyuym", "dyuymli", "dyuymlik", "dyuyma", "dyuymov", "duym", "duymli", "дюйм", "дюйма", "дюймов",
             "дюймовый", "дюймовая", "inch", "dyum"],
    "qop": ["qop", "qopli", "qoplik", "qopda", "qopdagi", "qoplar", "qopi", "meshok", "мешок", "мешка", "мешков",
            "мешке", "мешку"],
    "rulon": ["rulon", "rulonli", "rulonda", "rulonlar", "rulonlik", "рулон", "рулона", "рулонов", "рулоне"],
    "dona": ["dona", "donasi", "donadan", "sht", "шт", "штук", "штука", "штуки", "штуку"],
    "w": ["vt", "vatt", "w", "вт", "ватт"],
    "kw": ["kvt", "kw", "квт", "kilovatt", "киловатт"],
}
_UNIT = {_tr(w): u for u, ws in _UNIT_SRC.items() for w in ws}
_UNIT_VALUES = frozenset(_UNIT_SRC)
_SIZE_UNITS = frozenset({"mm", "cm", "m", "inch", "kg", "g", "t", "l", "ml", "m2", "m3", "w", "kw"})
_QTY_UNITS = frozenset({"dona", "qop", "rulon"})
_DIM_UNITS = frozenset({"mm", "cm", "m"})
_KVADRAT = frozenset({"kvadrat", "kv", "kvadratniy", "kvadratnix", "kvadratnogo", "kvadratnyy"})
_KUB = frozenset({"kub", "kubik", "kubicheskiy", "kubicheskix", "kubometr"})
_GRADE_PREFIX = {"m": {100, 150, 200, 250, 300, 350, 400, 450, 500, 550, 600}, "pn": {6, 10, 16, 20, 25},
                 "dn": None, "pts": None, "pc": None}
# STT harfni so'z bilan yozadi: "sement em besh yuz" (o'zbekcha) / "цемент эм пятьсот" -> m500, "pe en" -> pn
_GRADE_ALIAS = {"m": "m", "em": "m", "pn": "pn", "dn": "dn", "pts": "pts", "pc": "pc"}

# ══ Normallashtirish ═══════════════════════════════════════════════════════════════════════════════════════════
_INCH_RE = re.compile(r"(\d)\s?(?:\"|”|″|'')")      # 1/2" -> 1/2 inch
_DEC_RE = re.compile(r"(\d),(\d)")                           # 2,5 -> 2.5
_MUL_RE = re.compile(r"(\d)\s*\*\s*(\d)")                    # 3*2.5 -> 3x2.5
_TOK_RE = re.compile(r"\d+(?:\.\d+)?(?:/\d+)?(?:x\d+(?:\.\d+)?(?:/\d+)?)*|[a-z0-9]+(?:'[a-z0-9]+)*")
_INT_RE = re.compile(r"\d+$")
_NUMTOK_RE = re.compile(r"\d+(?:\.\d+)?$")
_FRAC_RE = re.compile(r"(\d+)/(\d+)$")
_DIM_RE = re.compile(r"\d+(?:\.\d+)?(?:x\d+(?:\.\d+)?)+$")
_GRADE_RE = re.compile(r"(m|pn|dn|pts|pc|d)(\d+(?:\.\d+)?)$")


def _is_number_word_start(toks: list[str], i: int) -> bool:
    t = toks[i]
    if t == "on":                     # apostrofsiz "o'n": faqat birlikdan oldin ("on ikki" -> 12)
        return i + 1 < len(toks) and _NUM.get(toks[i + 1], (0, ""))[1] == "one"
    return t in _NUM


def _numbers(toks: list[str]) -> list[str]:
    out: list[str] = []
    i, n = 0, len(toks)
    while i < n:
        t = toks[i]
        if not _is_number_word_start(toks, i):
            if _NUMTOK_RE.match(t) and i + 1 < n and toks[i + 1] in _HALF:      # "2 yarim" -> 2.5
                out.append(_fmt(float(t) + 0.5))
                i += 2
                continue
            out.append(t)
            i += 1
            continue
        total = cur = 0.0
        last = None
        j = i
        used = 0
        suf = None
        first_kind = None
        while j < n:
            if toks[j] == "on" and used == 0 and _is_number_word_start(toks, j):
                val, kind, s = 10.0, "ten", None
            else:
                w = _NUM.get(toks[j])
                if w is None:
                    break
                val, kind, s = w
            if kind not in _NEXT[last]:
                break
            if kind == "yuz":
                cur = (cur or 1.0) * 100
            elif kind == "ming":
                total += (cur or 1.0) * 1000
                cur = 0.0
            else:
                cur += val
            first_kind = first_kind or kind
            last = kind
            used += 1
            j += 1
            if s:
                suf = s
                break
        value = total + cur
        if suf is None and j < n and toks[j] in _HALF:                         # "bir yarim" -> 1.5
            value += 0.5
            j += 1
        elif suf is None and j + 1 < n and toks[j] in ("s", "so") and toks[j + 1].startswith("polovin"):
            value += 0.5                                                        # "два с половиной" -> 2.5
            j += 2
        # yakka "bir" / "один" / "birga" — son emas, so'z ("bir narsa", "birga"); "bir metr", "birinchi" — son
        if (used == 1 and value == 1 and first_kind == "one" and suf not in ("ta", "ord")
                and not (j < n and (toks[j] in _UNIT or _NUMTOK_RE.match(toks[j])))):
            out.append(t)
            i += 1
            continue
        out.append(_fmt(value))
        if suf == "ta":
            out.append("dona")
        elif suf == "ga":
            out.append("ga")
        i = j
    return out


def _postprocess(toks: list[str]) -> list[str]:
    """M 500 -> m500, PN 20 -> pn20; birliklar; 20 x 20 / 20 na 20 / 3 ga 2.5 -> 20x20; yarim dyuym -> 1/2 inch."""
    out: list[str] = []
    n = len(toks)
    i = 0
    while i < n:
        t = toks[i]
        nxt = toks[i + 1] if i + 1 < n else ""
        if t in _GRADE_ALIAS and _INT_RE.match(nxt) and not (out and _NUMTOK_RE.match(out[-1])):
            g = _GRADE_ALIAS[t]
            allowed = _GRADE_PREFIX[g]
            if allowed is None or int(nxt) in allowed:
                out.append(g + nxt)
                i += 2
                continue
        if t in _KVADRAT and (nxt in ("m", "metr") or (out and _NUMTOK_RE.match(out[-1]))):
            out.append("m2")
            i += 2 if nxt in ("m", "metr") else 1
            continue
        if t in _KUB and (nxt in ("m", "metr") or (out and _NUMTOK_RE.match(out[-1]))):
            out.append("m3")
            i += 2 if nxt in ("m", "metr") else 1
            continue
        if t == "pog" and nxt in ("m", "metr"):
            out.append("m")
            i += 2
            continue
        if t in ("poldyuyma", "poldyuym", "polduyma"):
            out += ["1/2", "inch"]
            i += 1
            continue
        u = _UNIT.get(t)
        if u is not None:
            if u == "inch" and out and out[-1] in _HALF | {"pol"}:              # "yarim dyuym", "пол дюйма" -> 1/2
                out[-1] = "1/2"
            elif u == "inch" and len(out) >= 2 and out[-1] in ("chetverti", "chorak") and out[-2] == "3":
                out[-2:] = ["3/4"]                                               # "три четверти дюйма" -> 3/4
            out.append(u)
            i += 1
            continue
        out.append(t)
        i += 1
    # o'lchamlarni birlashtirish: 20 x 20, 20 na 20, 3 ga 2.5
    if len(out) >= 3:
        res: list[str] = []
        for t in out:
            if (len(res) >= 2 and res[-1] in ("x", "na", "ga", "ha") and _NUMTOK_RE.match(t)
                    and (_NUMTOK_RE.match(res[-2]) or _DIM_RE.match(res[-2]))):
                res.pop()
                res[-1] = f"{res[-1]}x{t}"
            else:
                res.append(t)
        out = res
    return out


@lru_cache(maxsize=1 << 16)
def _norm_tokens(text: str) -> tuple[str, ...]:
    s = _translit(text.lower())
    if '"' in s or "”" in s or "″" in s or "''" in s:
        s = _INCH_RE.sub(r"\1 inch ", s)
    if "," in s:
        s = _DEC_RE.sub(r"\1.\2", s)
    if "*" in s:
        s = _MUL_RE.sub(r"\1x\2", s)
    toks = _TOK_RE.findall(s)
    if not toks:
        return ()
    if "." in s:
        toks = [_cnum(t) if t[0].isdigit() else t for t in toks]
    if not _NUMWORDS.isdisjoint(toks):
        toks = _numbers(toks)
    return tuple(_postprocess(toks))


def normalize(text: str) -> str:
    """Kichik harf, kirill -> lotin, apostroflar bir xil, tinish belgilari yo'q, son so'zlari -> raqam, birliklar
    bir xil: "Труба ПП 20мм белая" -> "truba pp 20 mm belaya", "armatura o'n ikki" -> "armatura 12"."""
    if not text or not isinstance(text, str):
        return ""
    return " ".join(_norm_tokens(text[:1000]))


def _k(tok: str) -> str:
    """Indeks kaliti: apostrofsiz (STT ko'pincha tashlab yuboradi: "gisht" = "g'isht")."""
    return tok.replace("'", "") if "'" in tok else tok


def _ktoks(text) -> tuple[str, ...]:
    if not text or not isinstance(text, str):
        return ()
    return tuple(_k(t) for t in _norm_tokens(text[:1000]))


# ══ So'z negizi (qo'shimchalarni olib tashlash) ═══════════════════════════════════════════════════════════════
_UZ_SUF = ("lardagi", "laridan", "larining", "larini", "larni", "larga", "larda", "lardan", "lari", "lar",
           "ingizdagi", "ingizda", "ingizga", "ingiz", "imizda", "imiz", "dagi", "ning", "dan", "ga", "ka", "qa",
           "da", "ni", "si", "mi", "chi", "li", "lik", "i")
_UZ_SUF2 = ("lar", "ingiz", "imiz", "si", "i")
_RU_ADJ = ("yaya", "yuyu", "aya", "iye", "oye", "uyu", "ogo", "ego", "omu", "iy", "yy", "oy", "oe", "ie", "im",
           "ix", "ym")
_RU_ADJ2 = ("ichesk", "ov", "ev", "nn", "n", "sk")
_RU_SUF = ("yami", "ami", "yax", "ax", "ah", "yam", "am", "om", "em", "ov", "ev", "oy", "ey", "ya", "yu", "a",
           "u", "i", "y", "e", "o")


@lru_cache(maxsize=1 << 15)
def _stems(t: str) -> tuple[str, ...]:
    """O'zbek va rus qo'shimchalari olingan nomzodlar (tartib bilan): quvurlar -> quvur, trubu -> trub/truba,
    polipropilenovaya -> polipropilen, cho'lpondagi -> cholpon."""
    out: list[str] = []
    n = len(t)
    for s in _UZ_SUF:
        if t.endswith(s) and n - len(s) >= 3:
            b = t[: n - len(s)]
            out.append(b)
            for s2 in _UZ_SUF2:
                if b.endswith(s2) and len(b) - len(s2) >= 3:
                    out.append(b[: len(b) - len(s2)])
    for s in _RU_ADJ:
        if t.endswith(s) and n - len(s) >= 3:
            b = t[: n - len(s)]
            out += [b, b + "a"]
            for s2 in _RU_ADJ2:
                if b.endswith(s2) and len(b) - len(s2) >= 3:
                    out.append(b[: len(b) - len(s2)])
    for s in _RU_SUF:
        if t.endswith(s) and n - len(s) >= 3:
            b = t[: n - len(s)]
            out += [b, b + "a"]
    seen: set[str] = set()
    return tuple(x for x in out if x != t and not (x in seen or seen.add(x)))


def _eq(tok: str, target: str) -> bool:
    return tok == target or (len(tok) > len(target) and tok.startswith(target[:3]) and target in _stems(tok))


# ══ To'xtash so'zlari (qidiruvga ta'sir qilmaydi) ═══════════════════════════════════════════════════════════════
_STOP_SRC = """
bor bormi bormikan bormidi bormidi borakan yo'q yo'qmi kerak kerakmi kerakli kerakdi kerakdir menga mana bizga sizda
sizlarda sizlar sizning bizning sizdagi men biz siz u bu shu ushbu o'sha anavi qancha qanchadan qanaqa qanday qaysi
qayerda qayerdan qayer narxi narx narxlari narxini narxlar necha nechpul nechi pul so'm sum turadi turibdi beraman
bering bera olsam olmoqchi olaman olmoqchiman olsak sotib sotasizmi sotiladi sotasizlarmi edi ekan ham va yoki bilan
uchun haqida endi hozir iltimos rahmat salom assalomu alaykum xo'p mayli ha ok okey aka opa uka xola yaxshi zo'r
arzon qimmat sifatli qilib qiling ayting aytib aytingchi bilmoqchi edim edik bitta do'kon do'koningiz magazin filial
joy joyda kompaniya kumush nur stroy market mahsulot mahsulotlar tovar tovarlar narsa narsalar xil turi turdagi
xildagi qurilish elektr material materiallar savol bilasizmi kelsa keladi kelyapti qachon yana biroz ozgina ko'p kam
bo'ladimi bo'ladi bormikin yarim rang rangli rangda rangdagi bir birga birinchi o'zi juda kerakmidi deb dedim
ассалому алейкум ga ha
у вас нас мне нам есть ли нужен нужна нужно нужны надо какой какая какие какое сколько стоит стоят цена цены цену
почем почём хочу хотел хотела хотим купить куплю продаете продаёте продаётся продается имеется имеются в во на с со
из для по от до и или а но это этот эта эти вот там тут здесь пожалуйста спасибо здравствуйте добрый день алло ало
да нет не тоже очень магазин магазине филиал филиале товар товары как когда где можно будет был была мой моя мы я
вы они он она наличии наличие скажите подскажите интересует ещё еще тогда сейчас примерно пару несколько какую
какого хороший дешевый дешёвый дорогой качественный строительный строительная строительные строительное
электрический электрическая электрические электро цвет цвета цвете тип типа штучно один одна одно
"""
_STOP = frozenset(_k(t) for w in _STOP_SRC.split() for t in _norm_tokens(w) if not t[0].isdigit())

# ══ Ranglar ════════════════════════════════════════════════════════════════════════════════════════════════════
_RU_HARD = ("ый", "ая", "ое", "ые", "ую", "ого", "ой", "ым", "ых", "ою")
_RU_SOFT = ("ий", "яя", "ее", "ие", "юю", "его", "ей", "им", "их")
_RU_OY = ("ой", "ая", "ое", "ые", "ую", "ого", "ым", "ых")
RANGLAR: dict[str, list[str]] = {
    "oq": ["oq", "oppoq", "oqish", "white", "бел:h"],
    "qora": ["qora", "black", "черн:h", "чёрн:h"],
    "qizil": ["qizil", "red", "красн:h"],
    "kok": ["ko'k", "blue", "син:s"],
    "havorang": ["havorang", "havo rang", "голуб:o"],
    "yashil": ["yashil", "green", "зелен:h", "зелён:h"],
    "sariq": ["sariq", "yellow", "желт:h", "жёлт:h"],
    "kulrang": ["kulrang", "kul rang", "grey", "gray", "сер:h"],
    "jigarrang": ["jigarrang", "jigar rang", "brown", "коричнев:h"],
    "apelsinrang": ["apelsinrang", "to'q sariq", "orange", "оранжев:h"],
    "pushti": ["pushti", "pink", "розов:h"],
    "binafsha": ["binafsha", "binafsharang", "фиолетов:h"],
    "bej": ["bej", "bejrang", "бежев:h"],
    "kumushrang": ["kumushrang", "silver", "серебрист:h"],
    "oltinrang": ["oltinrang", "zarrang", "золотист:h", "золот:o"],
    "shaffof": ["shaffof", "rangsiz", "прозрачн:h", "бесцветн:h"],
}


def _color_maps():
    single: dict[str, str] = {}
    phrase: dict[tuple[str, ...], str] = {}
    for canon, words in RANGLAR.items():
        for w in [canon, *words]:
            forms = [w]
            if ":" in w:
                stem, kind = w.split(":")
                forms = [stem + e for e in {"h": _RU_HARD, "s": _RU_SOFT, "o": _RU_OY}[kind]]
            for f in forms:
                toks = _ktoks(f)
                if len(toks) == 1:
                    single.setdefault(toks[0], canon)
                elif toks:
                    phrase.setdefault(toks, canon)
    return single, phrase


_COLOR, _COLOR_PH = _color_maps()


def _color_of(value) -> str | None:
    """Mahsulotning "color" maydoni (har qanday tilda) -> kanonik rang ("белый" -> "oq"); noma'lum — o'zi."""
    toks = _ktoks(value) if isinstance(value, str) else ()
    if not toks:
        return None
    if toks in _COLOR_PH:
        return _COLOR_PH[toks]
    for t in toks:
        if t in _COLOR:
            return _COLOR[t]
    return " ".join(toks)


# ══ Filiallar (KOMPANIYA.md §2): hub — Cho'lpon 15A (omborxona + 1-do'kon), spoke2 — Ohangaron shoh 55/2 ══
FILIAL_SOZLARI: dict[str, list[str]] = {
    "hub": ["cho'lpon", "chulpon", "cholpon", "чулпон", "чўлпон", "omborxona", "ombor", "sklad", "склад", "hub",
            "markaziy", "markaziy ombor", "1 do'kon", "1 dokon", "1 filial", "1 magazin", "1 shoxobcha",
            "do'kon 1", "первый магазин"],
    "spoke2": ["ohangaron*", "oxangaron*", "axangaron*", "axangaran*", "ахангарон*", "ахангаран*", "amir temur",
               "амир темур", "2 do'kon", "2 dokon", "2 filial", "2 magazin", "2 shoxobcha", "do'kon 2", "spoke2",
               "spoke 2", "второй магазин"],
    "office": ["ofis", "офис", "office"],
}
# "*" — so'z mahsulot nomida ham uchraydi (Ахангаранцемент): faqat kontekst bilan ("Ohangarondagi", "Ohangaron
# do'koni", "Ohangaron ko'chasi") yoki katalogda shunday so'z bo'lmasa filial hisoblanadi
_LOC_CTX = frozenset({"dokon", "dokoni", "dokonda", "dokonga", "dokondagi", "filial", "filiali", "filialda", "magazin",
                      "magazine", "kocha", "kochasi", "kochadagi", "kochasidagi", "shoh", "shox", "ulitsa", "ulitse",
                      "shoxobcha", "shoxobchasi", "tomonda", "tarafda", "tarafdagi", "tomondagi"})


def _loc_rules():
    rules = []
    for code, words in FILIAL_SOZLARI.items():
        for w in words:
            ctx = w.endswith("*")
            toks = _ktoks(w.rstrip("*"))
            if toks:
                rules.append((toks, code, ctx))
    rules.sort(key=lambda r: -len(r[0]))
    return rules


_LOC_RULES = _loc_rules()


def _find_location(toks: tuple[str, ...], vocab=None) -> tuple[str | None, set[int]]:
    n = len(toks)
    for i in range(n):
        for ptoks, code, ctx in _LOC_RULES:
            L = len(ptoks)
            if i + L > n or not all(_eq(toks[i + j], ptoks[j]) for j in range(L)):
                continue
            if ctx:
                tok = toks[i]
                nxt = toks[i + L] if i + L < n else ""
                ok = (tok != ptoks[0] or nxt in _LOC_CTX or any(_eq(nxt, c) for c in ("dokon", "kocha", "filial"))
                      or (vocab is not None and tok not in vocab))
                if vocab is None:
                    ok = True
                if not ok:
                    continue
            used = set(range(i, i + L))
            if i + L < n and toks[i + L] in _LOC_CTX:
                used.add(i + L)
            return code, used
    return None, set()


# ══ Sinonimlar (uz / ru / so'zlashuv / STT xato eshitgan shakllar) ═══════════════════════════════════════════════
# kanonik -> variantlar. Bir xil guruhdagi so'zlar indeksda bitta tokenga aylanadi: "truba" = "quvur" = "труба".
SINONIMLAR: dict[str, list[str]] = {
    # quvurlar va santexnika
    "quvur": ["truba", "труба", "трубка", "trubka", "kuvur", "qubur", "quvurcha", "trubochka", "трубы"],
    "pp": ["ppr", "pp r", "ппр", "полипропилен", "полипропиленовый", "полипропиленовая", "полипропиленовые",
           "polipropilen", "palipropilen", "propilen", "пропилен", "pe pe", "pepe", "пэ пэ", "пэпэ", "pe pe er"],
    "pvx": ["пвх", "pvc", "pvh", "pe ve xa", "пэ вэ ха", "pevexa", "pe ve ha", "pvxli"],
    "pe": ["пэ", "пнд", "pnd", "polietilen", "полиэтилен", "полиэтиленовый", "полиэтиленовая"],
    "metalloplastik": ["металлопластик", "металлопластиковая", "металлопластиковый", "metaloplastik",
                       "metalloplast", "metalaplastik", "metall plastik"],
    "kanalizatsiya": ["канализация", "канализационная", "канализационный", "канализационные", "kanalizatsion",
                      "kanalizatsiyа", "kanalizatsiya quvuri"],
    "fiting": ["фитинг", "фитинги", "fitting", "fitinglar"],
    "tirsak": ["отвод", "otvod", "колено", "koleno", "угольник", "ugolnik", "tirsakcha", "burilish"],
    "troynik": ["тройник", "uchlik", "troynikcha"],
    "mufta": ["муфта", "muftacha"],
    "kran": ["кран", "jo'mrak", "jumrak", "smesitel", "смеситель", "aralashtirgich", "вентиль", "ventil",
             "krancha", "smesital"],
    "unitaz": ["унитаз", "unitas", "hojatxona tovogi"],
    "rakovina": ["раковина", "умывальник", "umivalnik", "qo'l yuvgich", "moyka", "мойка"],
    "vanna": ["ванна", "vannа"],
    "dush": ["душ", "душевая", "dush kabina"],
    "shlang": ["шланг", "podvodka", "подводка", "gibkiy shlang"],
    "radiator": ["радиатор", "batareya", "батарея", "isitish batareyasi", "radiyator"],
    "nasos": ["насос", "nasoz"],
    "schetchik": ["счетчик", "счётчик", "hisoblagich", "shetchik"],
    "sifon": ["сифон"],
    # qurilish materiallari
    "sement": ["цемент", "tsement", "semen", "sment", "semment", "portlandsement", "портландцемент", "sementi",
               "семент", "tsement", "simint"],
    "gisht": ["g'isht", "кирпич", "kirpich", "kirpic", "kirpish", "g'ishit", "гишт", "ғишт"],
    "blok": ["блок", "shlakoblok", "шлакоблок", "bloklar"],
    "gazoblok": ["газоблок", "газобетон", "gazobeton", "gaz blok", "пеноблок", "penoblok", "пенобетон", "penobeton",
                 "газоблоки"],
    "qum": ["песок", "pesok", "kum", "qumi"],
    "shagal": ["shag'al", "щебень", "sheben", "shebyon", "щебенка", "щебёнка", "shebyonka", "гравий", "graviy",
               "chaqiq tosh"],
    "beton": ["бетон", "betonu"],
    "armatura": ["арматура", "armatur", "armaturka", "арматурка", "armatira", "armatyra"],
    "setka": ["сетка", "kladochnaya setka", "кладочная сетка", "setkа"],
    "rabitsa": ["рабица", "setka rabitsa", "сетка рабица"],
    "provoloka": ["проволока", "vyazalnaya provoloka", "вязальная проволока", "bog'lash simi", "boglash simi"],
    "profil": ["профиль", "profilь", "profillar"],
    "profnastil": ["профнастил", "профлист", "proflist", "profnastel"],
    "gipsokarton": ["гипсокартон", "gkl", "гкл", "gips karton", "gipsakarton", "ge ka el", "drywall",
                    "гипсокартонный", "gipskarton"],
    "gips": ["гипс", "алебастр", "alebastr", "gipsli"],
    "shpaklyovka": ["шпаклевка", "шпаклёвка", "шпатлевка", "шпатлёвка", "shpaklevka", "shpatlyovka", "shpatlevka",
                    "shpaklovka", "shpaklyovkа", "shpakl", "shpatlyovkа", "shpakleyovka", "shpaklyofka"],
    "shtukaturka": ["штукатурка", "suvoq", "suvoq aralashmasi", "shtukatirka"],
    "grunt": ["грунтовка", "gruntovka", "грунт", "praymer", "primer", "gruntovkа"],
    "plitka": ["плитка", "kafel", "кафель", "kafil", "kafelь", "plitkа", "kafel plitka"],
    "keramogranit": ["керамогранит", "keramagranit"],
    "laminat": ["ламинат", "laminad"],
    "linoleum": ["линолеум", "linolium", "linolyum", "linoliyum"],
    "oboi": ["обои", "gulqog'oz", "devor qog'ozi", "oboy"],
    "fanera": ["фанера", "faner", "fanyera"],
    "dsp": ["дсп", "лдсп", "ldsp", "de es pe"],
    "osb": ["осб", "osp"],
    "mdf": ["мдф"],
    "dvp": ["двп", "оргалит", "orgalit"],
    "taxta": ["доска", "doska", "yog'och taxta", "tаxta"],
    "brus": ["брус"],
    "shifer": ["шифер"],
    "cherepitsa": ["черепица", "металлочерепица", "metallocherepitsa", "cherepitса"],
    "penoplast": ["пенопласт", "penaplast", "пенополистирол", "penopolistirol", "polistirol", "полистирол"],
    "penopleks": ["пеноплекс", "penopleks", "penoplex", "xps"],
    "uteplitel": ["утеплитель", "utepl", "issiqlik izolyatsiyasi", "теплоизоляция", "teploizolyatsiya"],
    "minvata": ["минвата", "mineral vata", "минеральная вата", "bazalt vata", "базальтовая вата", "стекловата",
                "steklovata", "minvatа"],
    "gidroizolyatsiya": ["гидроизоляция", "suv izolyatsiyasi", "gidroizalyatsiya"],
    "ruberoid": ["рубероид", "ruberoyd"],
    "kley": ["клей", "yelim", "елим", "kleyi", "klei"],
    "germetik": ["герметик", "germatik", "силикон", "silikon", "silikon germetik", "sealant"],
    "montajkopik": ["montaj ko'pigi", "montaj kopigi", "монтажная пена", "montajnaya pena", "pena", "пена",
                    "montaj penasi", "ko'pik", "kopik", "пенка", "penka"],
    "boyoq": ["bo'yoq", "kraska", "краска", "эмаль", "emal", "водоэмульсионка", "vodoemulsionka", "boyoqlar",
              "kraskа", "bo'yog'i"],
    "lak": ["лак"],
    "olifa": ["олифа"],
    "erituvchi": ["растворитель", "rastvoritel", "uayt spirit", "уайт спирит", "uaytspirit"],
    "atseton": ["ацетон", "aseton"],
    "valik": ["валик", "roller"],
    "chotka": ["cho'tka", "кисть", "kist", "кисточка", "kistochka", "mo'yqalam"],
    "shpatel": ["шпатель", "shpatelь"],
    "kelma": ["кельма", "мастерок", "masterok"],
    # mahkamlagichlar
    "mix": ["гвоздь", "gvozd", "гвозди", "gvozdi", "mih", "gvozt", "mixlar"],
    "shurup": ["шуруп", "саморез", "samorez", "samores", "samaraz", "shurip", "samorezlar"],
    "bolt": ["болт"],
    "gayka": ["гайка"],
    "shayba": ["шайба"],
    "dyubel": ["дюбель", "dubel", "dyubelь"],
    "anker": ["анкер", "ankor"],
    "elektrod": ["электрод", "elektrot", "svarka elektrodi", "payvand elektrodi", "elektrodlar"],
    # elektr
    "kabel": ["кабель", "kabil", "provod", "провод", "sim", "elektr sim", "elektr simi", "simlar", "kabelь",
              "провода"],
    "rozetka": ["розетка", "razetka", "rozetkа"],
    "viklyuchatel": ["выключатель", "vyklyuchatel", "o'chirgich", "yoqgich", "vklyuchatel", "viklyuchatel"],
    "avtomat": ["автомат", "avtomatik o'chirgich"],
    "lampa": ["лампа", "лампочка", "lampochka", "chiroq"],
    "svetilnik": ["светильник"],
    "udlinitel": ["удлинитель", "uzaytirgich"],
    "izolenta": ["изолента", "izolyatsion lenta", "izalenta"],
    # asboblar
    "ketmon": ["кетмень", "ketmen", "кетмон"],
    "belkurak": ["лопата", "lopata", "kurak", "bel kurak"],
    "bolga": ["bolg'a", "молоток", "molotok"],
    "kuvalda": ["кувалда", "кувалдa"],
    "arra": ["пила", "pila", "ножовка", "nojovka"],
    "drel": ["дрель"],
    "shurupovert": ["шуруповерт", "шуруповёрт", "shurupavert"],
    "perforator": ["перфоратор", "perfarator", "pirforator"],
    "bolgarka": ["болгарка", "ушм", "ushm", "burchak silliqlash"],
    "disk": ["диск", "otreznoy disk", "kesish diski"],
    "sverlo": ["сверло", "parma", "бур"],
    "ruletka": ["рулетка", "o'lchov lentasi"],
    "uroven": ["уровень", "ватерпас", "vaterpas"],
    "qulf": ["замок", "zamok"],
    "eshik": ["дверь", "dver"],
    "deraza": ["окно", "okno"],
    "petlya": ["петля", "oshiq moshiq", "oshiqmoshiq"],
    "tutqich": ["ручка", "ruchka", "dastak"],
    "qolqop": ["qo'lqop", "перчатки", "perchatki", "перчатка"],
    "skotch": ["скотч"],
    "chelak": ["ведро", "vedro"],
    "tachka": ["тачка", "aravacha"],
    "narvon": ["лестница", "lestnitsa", "стремянка", "stremyanka", "zinapoya"],
    "ohak": ["известь", "izvest", "известка", "известка", "izvestka"],
    "aralashma": ["смесь", "smes", "quruq aralashma", "сухая смесь"],
    "plintus": ["плинтус"],
    "polikarbonat": ["поликарбонат"],
    "plyonka": ["плёнка", "пленка", "plenka"],
    "ugolok": ["уголок", "burchak temir"],
    "shveller": ["швеллер", "shveler"],
    "betonomeshalka": ["бетономешалка", "beton aralashtirgich"],
    "payvand": ["сварка", "svarka", "сварочный аппарат", "svarochniy apparat", "payvandlash apparati"],
    # brendlar (kirill / so'zlashuv yozuvi)
    "knauf": ["кнауф", "knaf"],
    "ceresit": ["церезит", "tserezit", "seresit"],
    "dulux": ["дюлакс", "dulaks", "dyulaks"],
    "tikkurila": ["тиккурила", "tikurila"],
    "grohe": ["грое", "grone", "groe"],
    "legrand": ["легран", "legran"],
    "schneider": ["шнайдер", "shnayder", "shneyder"],
    "soudal": ["судал", "sudal"],
    "makroflex": ["макрофлекс", "makrofleks"],
    "rockwool": ["роквул", "rokvul", "rokvol"],
    "kalde": ["калде"],
    "akfa": ["акфа"],
}
# kuchsiz moslik (faqat so'rov tomonida): "temir" ko'pincha armatura, lekin "temir eshik" ham bor
SINONIM_ZAIF: dict[str, list[tuple[str, float]]] = {
    "temir": [("armatura", 0.6), ("profil", 0.5)],
    "plastik": [("pvx", 0.6), ("pp", 0.6)],
    "plastmassa": [("pvx", 0.5), ("pp", 0.5)],
    "kafelchi": [("plitka", 0.6)],
    "yelimlash": [("kley", 0.6)],
    "izolyatsiya": [("uteplitel", 0.6), ("izolenta", 0.5), ("gidroizolyatsiya", 0.5)],
}


class _Syn:
    """Kompilyatsiya qilingan sinonimlar: bitta so'z -> kanonik, ibora -> kanonik, kuchsiz moslik."""

    def __init__(self, groups: dict[str, list[str]], weak: dict[str, list[tuple[str, float]]]):
        self.single: dict[str, str] = {}
        self.phrase: dict[str, list[tuple[tuple[str, ...], str]]] = {}
        self.weak: dict[str, tuple[tuple[str, float], ...]] = {}
        self.conflicts: list[tuple[str, str, str]] = []
        self._cache: dict[str, str | None] = {}
        self._lock = threading.Lock()
        for canon, variants in groups.items():
            self.add(canon, variants)
        for w, links in weak.items():
            toks = _ktoks(w)
            if len(toks) == 1:
                self.weak[toks[0]] = tuple((self._ckey(c), float(x)) for c, x in links)

    @staticmethod
    def _ckey(canon: str) -> str:
        return "".join(_ktoks(canon)) or canon

    def add(self, canon: str, variants) -> None:
        ck = self._ckey(canon)
        with self._lock:
            for v in [canon, *variants]:
                toks = _ktoks(v) if isinstance(v, str) else ()
                if not toks:
                    continue
                if len(toks) == 1:
                    old = self.single.get(toks[0])
                    if old is None:
                        self.single[toks[0]] = ck
                    elif old != ck:
                        self.conflicts.append((toks[0], old, ck))
                else:
                    lst = self.phrase.setdefault(toks[0], [])
                    if all(p != toks for p, _ in lst):
                        lst.append((toks, ck))
                        lst.sort(key=lambda x: -len(x[0]))
            self._cache = {}

    def copy(self) -> "_Syn":
        new = _Syn.__new__(_Syn)
        new.single, new.weak, new.conflicts = dict(self.single), dict(self.weak), list(self.conflicts)
        new.phrase = {k: list(v) for k, v in self.phrase.items()}
        new._cache, new._lock = {}, threading.Lock()
        return new

    def kanon(self, tok: str) -> str | None:
        c = self.single.get(tok)
        if c is not None:
            return c
        cache = self._cache
        if tok in cache:
            return cache[tok]
        r = None
        if len(tok) >= 4 and tok.isalpha():
            for st in _stems(tok):
                r = self.single.get(st)
                if r is not None:
                    break
        if len(cache) > 200_000:
            self._cache = cache = {}
        cache[tok] = r
        return r


_SYN = _Syn(SINONIMLAR, SINONIM_ZAIF)


def sinonim_qosh(kanonik: str, *variantlar: str) -> None:
    """Umumiy lug'atga sinonim qo'shish (dashboard / W3): keyin qurilgan indekslarga ta'sir qiladi."""
    SINONIMLAR.setdefault(kanonik, []).extend(v for v in variantlar if v not in SINONIMLAR.get(kanonik, ()))
    _SYN.add(kanonik, variantlar)


def sinonimlar(soz: str) -> tuple[str, ...]:
    """So'z qaysi guruhda bo'lsa — o'sha guruhning hamma variantlari (kanonik birinchi). Yo'q bo'lsa — ()."""
    toks = _ktoks(soz)
    if not toks:
        return ()
    key = "".join(toks) if len(toks) > 1 else toks[0]
    canon = _SYN.single.get(key) or (_SYN.kanon(key) if len(toks) == 1 else None)
    if canon is None:
        for lst in _SYN.phrase.values():
            for p, c in lst:
                if p == toks:
                    canon = c
    if canon is None:
        return ()
    for name, variants in SINONIMLAR.items():
        if _Syn._ckey(name) == canon:
            return (name, *variants)
    return (canon,)


def sinonim_soni() -> int:
    """Lug'atdagi yozuvlar soni (variantlar, kanoniklar bilan birga)."""
    return sum(1 + len(v) for v in SINONIMLAR.values())


# ══ So'rov va mahsulot matnini tahlil qilish ═══════════════════════════════════════════════════════════════════
def _is_word(t: str) -> bool:
    return (len(t) >= 2 and not t[0].isdigit() and t not in _STOP and t not in _UNIT_VALUES
            and t not in _COLOR and not _GRADE_RE.match(t))


_MOD_BEFORE = frozenset({"dlya", "po", "pod", "k"})       # "клей для плитки", "саморез по дереву" — plitka/derevo aniqlovchi
_MOD_AFTER = frozenset({"uchun", "uchn"})                 # "yog'och uchun shurup" — yog'och aniqlovchi
_MOD_W = 0.5


def _content(toks: tuple[str, ...], syn: _Syn, skip: set[int] | None = None) -> list[str]:
    """Kanonik so'zlar: to'xtash so'zlari, son/o'lcham, birlik va ranglarsiz; iboralar va sinonimlar almashtirilgan."""
    return [w for w, _ in _content_w(toks, syn, skip)]


def _content_w(toks: tuple[str, ...], syn: _Syn, skip: set[int] | None = None) -> list[tuple[str, float]]:
    """_content + og'irlik: asosiy so'z 1.0, aniqlovchi ("для X", "по X", "X uchun") 0.5 — "kafel" so'ralsa plitka
    o'zi "plitka yelimi" dan oldin chiqadi."""
    out: list[tuple[str, float]] = []
    n = len(toks)
    i = 0
    while i < n:
        if skip and i in skip:
            i += 1
            continue
        t = toks[i]
        ph = syn.phrase.get(t)
        if ph:
            hit = None
            for ptoks, canon in ph:
                L = len(ptoks)
                if i + L <= n and all(_eq(toks[i + j], ptoks[j]) for j in range(1, L)) and \
                        not (skip and any((i + j) in skip for j in range(L))):
                    hit = (L, canon)
                    break
            if hit:
                out.append((hit[1], _mod_w(toks, i, i + hit[0], syn)))
                i += hit[0]
                continue
        if (i + 1 < n and (t, toks[i + 1]) in _COLOR_PH) or not _is_word(t):
            i += 2 if (i + 1 < n and (t, toks[i + 1]) in _COLOR_PH) else 1
            continue
        out.append((syn.kanon(t) or t, _mod_w(toks, i, i + 1, syn)))
        i += 1
    return out


def _mod_w(toks: tuple[str, ...], start: int, end: int, syn: "_Syn") -> float:
    if (start > 0 and toks[start - 1] in _MOD_BEFORE) or (end < len(toks) and toks[end] in _MOD_AFTER):
        return _MOD_W
    if end < len(toks):                  # o'zbekcha izofa: "plitka yelimi", "pol plitkasi" — asosiy so'z -i/-si bilan
        nxt = toks[end]
        if len(nxt) >= 4 and nxt[-1] == "i" and not nxt[0].isdigit():
            c = syn.kanon(nxt)
            if c is not None and c != nxt:
                return _MOD_W
    return 1.0


def _find_color(toks: tuple[str, ...], skip: set[int] | None = None) -> str | None:
    n = len(toks)
    for i, t in enumerate(toks):
        if skip and i in skip:
            continue
        if i + 1 < n and (t, toks[i + 1]) in _COLOR_PH:
            return _COLOR_PH[(t, toks[i + 1])]
        c = _COLOR.get(t)
        if c is not None:
            return c
    return None


def _frac_val(t: str) -> str:
    m = _FRAC_RE.match(t)
    if m and int(m.group(2)):
        return _fmt(int(m.group(1)) / int(m.group(2)))
    return t


_INCH_SHOW = {"0.5": "1/2", "0.75": "3/4", "0.25": "1/4", "0.375": "3/8", "1.25": "1 1/4", "1.5": "1 1/2"}


def _size_show(v: str, u: str) -> str:
    if u == "grade":
        return v.upper()
    if u == "inch":
        return f"{_INCH_SHOW.get(v, v)} inch"
    return f"{v} {u}" if u else v


def _sizes(toks: tuple[str, ...], skip: set[int] | None = None) -> list[tuple[str, str]]:
    """O'lchamlar: [(qiymat, birlik)]. birlik: "" (yalang son), mm, cm, m, inch, kg, l ... yoki "grade" (M500,
    PN20). Soni (o'nta, 5 qop, 3 rulon) o'lcham emas. Kasrlar o'nlikka: 1/2 -> 0.5, 1 1/4 -> 1.25."""
    out: list[tuple[str, str]] = []
    n = len(toks)
    i = 0
    while i < n:
        t = toks[i]
        if skip and i in skip:
            i += 1
            continue
        if t[0].isdigit():
            nxt = toks[i + 1] if i + 1 < n else ""
            if "x" in t:
                out.append((t, nxt if nxt in _DIM_UNITS else ""))
                i += 1
                continue
            v = _frac_val(t)
            if _INT_RE.match(t) and "/" in nxt and i + 2 < n and toks[i + 2] == "inch":   # 1 1/4"
                out.append((_fmt(int(t) + float(_frac_val(nxt))), "inch"))
                i += 3
                continue
            if nxt in _QTY_UNITS:
                i += 2
                continue
            out.append((v, nxt if nxt in _SIZE_UNITS else ""))
            i += 2 if nxt in _SIZE_UNITS else 1
            continue
        if _GRADE_RE.match(t):
            out.append((t, "grade"))
        i += 1
    seen: set[tuple[str, str]] = set()
    return [s for s in out if not (s in seen or seen.add(s))]


_SIZE_PRIORITY = {"grade": 1, "mm": 2, "cm": 2, "inch": 2, "": 3, "kg": 4, "l": 4, "ml": 4, "g": 4, "t": 4, "w": 4,
                  "kw": 4, "m2": 5, "m3": 5, "m": 6}


def _primary_size(sizes: list[tuple[str, str]]) -> tuple[str, str] | None:
    if not sizes:
        return None
    return min(sizes, key=lambda s: (0 if "x" in s[0] else _SIZE_PRIORITY.get(s[1], 7)))


def _num_of(v: str) -> float | None:
    m = re.search(r"\d+(?:\.\d+)?", v)
    return float(m.group(0)) if m else None


def _brand_key(brand, syn: _Syn) -> str | None:
    if not isinstance(brand, str) or not brand.strip():
        return None
    toks = _ktoks(brand)
    return " ".join(_content(toks, syn)) or " ".join(toks) or None


def _find_brand(words: list[str], brands: dict | None) -> str | None:
    if not brands:
        return None
    n = len(words)
    for L in (3, 2, 1):
        for i in range(n - L + 1):
            key = " ".join(words[i:i + L])
            if key in brands:
                return key
    return None


def extract_attrs(text: str, brands=None) -> dict:
    """So'rovdan atributlar: {"size": "20 mm" | None, "sizes": [...], "color": "oq" | None, "brand": ... | None,
    "location": "hub" | "spoke2" | "office" | None}. brands — katalog brendlari (ro'yxat yoki {kalit: nom});
    CatalogIndex.extract_attrs() o'z brendlari bilan chaqiradi."""
    return _extract(_ktoks(text), _brand_map(brands), _SYN, None)


def _brand_map(brands) -> dict[str, str]:
    if not brands:
        return {}
    if isinstance(brands, dict):
        items = brands.items()
    else:
        items = ((b, b) for b in brands)
    out = {}
    for k, v in items:
        key = _brand_key(k, _SYN)
        if key:
            out.setdefault(key, v if isinstance(v, str) else k)
    return out


def _extract(toks, brands: dict, syn: _Syn, vocab) -> dict:
    loc, used = _find_location(toks, vocab)
    sizes = _sizes(toks, used)
    prim = _primary_size(sizes)
    words = _content(toks, syn, used)
    bk = _find_brand(words, brands)
    return {"size": _size_show(*prim) if prim else None, "sizes": [_size_show(*s) for s in sizes],
            "color": _find_color(toks, used), "brand": brands.get(bk) if bk else None, "location": loc}


# ══ Indeks ═════════════════════════════════════════════════════════════════════════════════════════════════════
@dataclass(frozen=True)
class Hit:
    product: dict          # snapshot'dagi mahsulot (o'zgartirmang — indeks bilan umumiy)
    score: float           # 0..1
    matched: tuple[str, ...]   # mos kelgan kanonik so'zlar + "size" / "color" / "brand" / "location" / "sku"


_W_COV, _W_FZ, _W_PREC = 0.6, 0.25, 0.15
MIN_SCORE = 0.30          # bundan past — natija emas
MIN_COV = 0.30            # so'rov so'zlari og'irligining kamida 30 % i mos kelishi kerak
REL_CUT = 0.72            # eng yaxshining 72 % idan pasti tashlanadi (o'lcham/rang mos kelmaganlar)
_STAGE1 = 64              # 2-bosqichga nechta nomzod
_MAX_LIMIT = 50


def _qty(v) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else 0.0
    except (TypeError, ValueError):
        return 0.0


class CatalogIndex:
    """Snapshot (§1) ustidagi o'zgarmas qidiruv indeksi. from_snapshot() bilan quriladi."""

    def __init__(self):
        raise TypeError("CatalogIndex.from_snapshot(snap) dan foydalaning")

    # ── qurish ──
    @classmethod
    def from_snapshot(cls, snap: dict) -> "CatalogIndex":
        t0 = time.perf_counter()
        self = cls.__new__(cls)
        snap = snap if isinstance(snap, dict) else {}
        syn = _SYN
        extra = snap.get("synonyms")
        if isinstance(extra, dict) and extra:
            syn = _SYN.copy()
            for canon, variants in extra.items():
                if isinstance(canon, str) and isinstance(variants, (list, tuple)):
                    syn.add(canon, [v for v in variants if isinstance(v, str)])
        self._syn = syn
        self._meta = {"version": snap.get("version"), "generated_at": snap.get("generated_at"),
                      "source": snap.get("source")}
        raw = snap.get("products")
        raw = raw if isinstance(raw, list) else []
        by_id: dict[str, dict] = {}
        active: list[tuple[str, dict]] = []
        skipped = dup = 0
        for p in raw:
            if not isinstance(p, dict):
                skipped += 1
                continue
            pid = p.get("id")
            if pid is None or isinstance(pid, (dict, list)) or not str(pid).strip():
                skipped += 1
                continue
            pid = str(pid)
            if pid in by_id:
                dup += 1
                continue
            names = [p.get(k) for k in ("name", "name_uz", "name_ru")]
            if not any(isinstance(x, str) and x.strip() for x in names):
                skipped += 1
                continue
            by_id[pid] = p
            if p.get("active", True) is not False:
                active.append((pid, p))
        active.sort(key=lambda e: e[0])
        self._by_id = by_id
        self._skipped, self._dup = skipped, dup

        locs = snap.get("locations")
        self._locs = [dict(x) for x in locs if isinstance(x, dict) and x.get("code")] if isinstance(locs, list) else []
        codes = [str(x["code"]) for x in self._locs]

        n = len(active)
        self._n = n
        self._prods = [p for _, p in active]
        tok_id: dict[str, int] = {}
        tokens: list[str] = []
        post_ix: list[list[int]] = []
        post_wt: list[list[float]] = []
        ptok: list[dict[int, float]] = []
        pname: list[tuple[int, ...]] = []          # tuple/dict (atomar qiymatli) — GC kuzatmaydi, pauza qisqa
        psize: list[dict[str, tuple[str, ...]]] = []
        pcolor: list[str | None] = []
        pbrand: list[str | None] = []
        ptext: list[str] = []
        pstock: list[dict[str, float]] = []
        size_post: dict[str, list[int]] = {}
        color_post: dict[str, list[int]] = {}
        brand_post: dict[str, list[int]] = {}
        brands: dict[str, str] = {}
        sku: dict[str, int] = {}
        nlen = np.zeros(n, dtype=np.float32)
        instock_any = np.zeros(n, dtype=np.float32)
        loc_vec: dict[str, np.ndarray] = {}

        def tid_of(t: str) -> int:
            x = tok_id.get(t)
            if x is None:
                x = tok_id[t] = len(tokens)
                tokens.append(t)
                post_ix.append([])
                post_wt.append([])
            return x

        for idx, p in enumerate(self._prods):
            weights: dict[int, float] = {}
            name_ids: set[int] = set()
            name_toks = [_ktoks(p.get(k)) for k in ("name", "name_uz", "name_ru")]
            al = p.get("aliases")
            alias_toks = [_ktoks(a) for a in al if isinstance(a, str)] if isinstance(al, list) else []
            bkey = _brand_key(p.get("brand"), syn) or _brand_key(p.get("manufacturer"), syn)
            brand_words = set(bkey.split()) if bkey else set()
            text_words: list[str] = []
            for toks in name_toks + alias_toks:
                for w, wt in _content_w(toks, syn):
                    x = tid_of(w)
                    if weights.get(x, 0.0) < wt:
                        weights[x] = wt
                    text_words.append(w)
            for x, wt in weights.items():
                if wt >= 1.0 and tokens[x] not in brand_words:
                    name_ids.add(x)
            for field, wt in (("brand", 1.0), ("manufacturer", 0.5), ("category", 0.5)):
                for w in _content(_ktoks(p.get(field)), syn):
                    x = tid_of(w)
                    if weights.get(x, 0.0) < wt:
                        weights[x] = wt
            for x, wt in weights.items():
                post_ix[x].append(idx)
                post_wt[x].append(wt)
            ptok.append(weights)
            pname.append(tuple(sorted(name_ids)))
            nlen[idx] = max(1, len(name_ids))
            # o'lchamlar: nomlar + size_text
            smap: dict[str, set[str]] = {}
            for toks in name_toks + [_ktoks(p.get("size_text"))]:
                for v, u in _sizes(toks):
                    smap.setdefault(v, set()).add(u)
                    if u == "grade":
                        m = _GRADE_RE.match(v)
                        if m and m.group(1) != "pn":           # M500 -> 500, d110 -> 110 (PN20 — bosim, emas)
                            smap.setdefault(m.group(2), set()).add("grade")
                    if "x" in v:
                        for part in v.split("x"):
                            smap.setdefault(part, set()).add("part")
            psize.append({v: tuple(sorted(u)) for v, u in smap.items()})
            for v in smap:
                size_post.setdefault(v, []).append(idx)
            # rang
            col = _color_of(p.get("color"))
            if col is None:
                for toks in name_toks:
                    col = _find_color(toks)
                    if col:
                        break
            pcolor.append(col)
            if col:
                color_post.setdefault(col, []).append(idx)
            pbrand.append(bkey)
            if bkey:
                brand_post.setdefault(bkey, []).append(idx)
                b = p.get("brand") if isinstance(p.get("brand"), str) and p.get("brand").strip() else p.get(
                    "manufacturer")
                brands.setdefault(bkey, str(b).strip())
            ptext.append(" ".join(dict.fromkeys(text_words + [v for v, us in smap.items() if us != {"part"}])))
            # qoldiq
            st = p.get("stock")
            stock: dict[str, float] = {}
            if isinstance(st, dict):
                for c, q in st.items():
                    stock[str(c)] = _qty(q)
            pstock.append(stock)
            if stock:
                if any(q > 0 for q in stock.values()):
                    instock_any[idx] = 1.0
                for c, q in stock.items():
                    if q > 0:
                        vec = loc_vec.get(c)
                        if vec is None:
                            vec = loc_vec[c] = np.zeros(n, dtype=np.float32)
                        vec[idx] = 1.0
            # artikul / shtrix-kod
            for f in ("sku", "barcode"):
                v = p.get(f)
                if isinstance(v, (str, int)) and not isinstance(v, bool):
                    key = "".join(_ktoks(str(v)))
                    if len(key) >= 3 and any(ch.isdigit() for ch in key):
                        sku.setdefault(key, idx)

        for c in sorted(loc_vec):
            if c not in codes:
                codes.append(c)
                self._locs.append({"code": c})
        self._loc_codes = tuple(codes)
        self._tok_id, self._tokens = tok_id, tokens
        self._post = [(np.asarray(ix, dtype=np.int32), np.asarray(wt, dtype=np.float32))
                      for ix, wt in zip(post_ix, post_wt)]
        df = np.asarray([len(ix) for ix in post_ix], dtype=np.float64)
        self._idf = np.log1p(max(n, 1) / np.maximum(df, 1.0)) if len(df) else np.zeros(0)
        self._ptok, self._pname, self._psize = ptok, pname, psize
        self._pcolor, self._pbrand, self._ptext, self._pstock = pcolor, pbrand, ptext, pstock
        self._size_post = {v: np.asarray(ix, dtype=np.int32) for v, ix in size_post.items()}
        self._color_post = {v: np.asarray(ix, dtype=np.int32) for v, ix in color_post.items()}
        self._brand_post = {v: np.asarray(ix, dtype=np.int32) for v, ix in brand_post.items()}
        self._brands, self._sku = brands, sku
        # 1-bosqich bazasi: omborda bor (+), qisqa nom (+), teng bo'lsa — kichik indeks (id tartibi)
        tie = -np.arange(n, dtype=np.float64) * 1e-9
        short = 0.02 / np.maximum(nlen.astype(np.float64), 1.0)
        self._base = 0.04 * instock_any + short + tie
        self._base_loc = {c: 0.06 * v + 0.02 * instock_any + short + tie for c, v in loc_vec.items()}
        self._instock_any = instock_any
        # so'rov so'zlarini topish uchun lug'at: indeks tokenlari + sinonim variantlari
        surface: dict[str, int] = {}
        for t, x in tok_id.items():
            if t.isalpha() and len(t) >= 3:
                surface[t] = x
        for v, c in syn.single.items():
            x = tok_id.get(c)
            if x is not None and v.isalpha() and len(v) >= 3:
                surface.setdefault(v, x)
        self._surface = surface
        self._sorted_surface = sorted(surface)
        fz: dict[int, list[str]] = {}
        for s in self._sorted_surface:
            if len(s) >= 4:
                fz.setdefault(len(s), []).append(s)
        self._fz = fz
        self._vocab = frozenset(surface)
        self._rcache: dict[str, tuple[tuple[int, float], ...]] = {}   # lru_cache(bound method) emas: sikl bo'lmasin,
        # eski indeks almashtirilganda refcount bilan darhol bo'shaydi (GC kutmaydi)
        self._build_ms = round((time.perf_counter() - t0) * 1000, 1)
        return self

    # ── so'zni lug'atdan topish (aniq / qo'shimchasiz / boshi / xato eshitilgan) ──
    def _resolve_word(self, w: str) -> tuple[tuple[int, float], ...]:
        tid, syn, surface = self._tok_id, self._syn, self._surface
        out: dict[int, float] = {}
        c = syn.kanon(w)
        if c is not None and c in tid:
            out[tid[c]] = 1.0
        elif w in tid:
            out[tid[w]] = 1.0
        elif w in surface:
            out[surface[w]] = 1.0
        alpha = w.isalpha()
        if not out and alpha and len(w) >= 4:
            for st in _stems(w):
                x = surface.get(st)
                if x is not None:
                    out[x] = 0.97
                    break
        if not out and alpha and len(w) >= 5:
            lst = self._sorted_surface
            j = bisect.bisect_left(lst, w)
            while j < len(lst) and lst[j].startswith(w) and len(out) < 3:
                if len(lst[j]) - len(w) <= 2:
                    out.setdefault(surface[lst[j]], 0.9)
                j += 1
        if not out and alpha and len(w) >= 4:
            L = len(w)
            cut = 85 if L <= 4 else 80 if L <= 6 else 77
            span = 1 if L <= 5 else 2
            found: list[tuple[float, str]] = []
            for ln in range(L - span, L + span + 1):
                bucket = self._fz.get(ln)
                if bucket:
                    for s, score, _ in process.extract(w, bucket, scorer=fuzz.ratio, score_cutoff=cut, limit=3):
                        found.append((score, s))
            if found:
                found.sort(key=lambda x: (-x[0], x[1]))
                best = found[0][0]
                for score, s in found[:3]:
                    if score >= best - 4:
                        out.setdefault(surface[s], round(0.95 * score / 100, 4))
        for canon, wt in syn.weak.get(w, ()):
            x = tid.get(canon)
            if x is not None and out.get(x, 0.0) < wt:
                out[x] = wt
        return tuple(sorted(out.items(), key=lambda kv: (-kv[1], kv[0]))[:4])

    def _resolve(self, w: str) -> tuple[tuple[int, float], ...]:
        r = self._rcache.get(w)
        if r is None:
            r = self._resolve_word(w)
            if len(self._rcache) >= 16384:
                self._rcache.clear()
            self._rcache[w] = r
        return r

    def _cache_clear(self) -> None:
        """Faqat benchmark uchun: so'z keshini tozalash (sovuq holatni o'lchash)."""
        self._rcache.clear()

    # ── qidiruv ──
    def search(self, query: str, *, lang: str = "uz", size: str | None = None, color: str | None = None,
               location: str | None = None, limit: int = 3) -> list[Hit]:
        """Eng mos mahsulotlar (score kamayish tartibida). lang — hozircha faqat ma'lumot uchun: normalize ikkala
        tilni ham tushunadi. size/color/location — LLM tool'i alohida bergan atributlar (so'rov matnidagilar
        bilan birlashadi; aniq berilgani ustun). Bo'sh yoki ma'nosiz so'rov — []."""
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 3
        if limit < 1 or self._n == 0 or not isinstance(query, str):
            return []
        limit = min(limit, _MAX_LIMIT)
        toks = _ktoks(query[:300])
        if not toks:
            return []
        # artikul / shtrix-kod
        if len(toks) <= 3:
            ix = self._sku.get("".join(toks))
            if ix is not None:
                return [Hit(self._prods[ix], 1.0, ("sku",))]
        loc, used = _find_location(toks, self._vocab)
        q_sizes = _sizes(toks, used)
        q_color = _find_color(toks, used)
        words = _content(toks, self._syn, used)
        q_brand = _find_brand(words, self._brands)
        if isinstance(size, (str, int, float)) and not isinstance(size, bool) and str(size).strip():
            for s in _sizes(_ktoks(str(size))):
                if s not in q_sizes:
                    q_sizes.insert(0, s)
        if isinstance(color, str) and color.strip():
            q_color = _color_of(color) or q_color
        if isinstance(location, str) and location.strip():
            lc = location.strip()
            if lc in self._loc_codes:
                loc = lc
            else:
                code, _ = _find_location(_ktoks(lc))
                loc = code or loc
        if not words:
            return []
        # so'zlar -> lug'at tokenlari
        resolved: list[tuple[str, tuple[tuple[int, float], ...], float]] = []
        unresolved = 0
        idf = self._idf
        seen_words: set[str] = set()
        for w in words:
            if w in seen_words:
                continue
            seen_words.add(w)
            alts = self._resolve(w)
            if alts:
                resolved.append((w, alts, float(idf[alts[0][0]])))
            else:
                unresolved += 1
        if not resolved:
            return []
        wsum = sum(r[2] for r in resolved)
        w_unk = 0.6 * wsum / len(resolved)
        w_total = wsum + unresolved * w_unk
        n = self._n
        # 1-bosqich: numpy
        ws = np.zeros(n, dtype=np.float32)
        for _w, alts, wq in resolved:
            if len(alts) == 1:
                x, sim = alts[0]
                ix, wt = self._post[x]
                ws[ix] += np.float32(wq * sim) * wt
            else:
                tmp = np.zeros(n, dtype=np.float32)
                for x, sim in alts:
                    ix, wt = self._post[x]
                    cur = tmp[ix]
                    np.maximum(cur, np.float32(sim) * wt, out=cur)
                    tmp[ix] = cur
                ws += np.float32(wq) * tmp
        cands = np.flatnonzero(ws)
        if not len(cands):
            return []
        total = ws[cands].astype(np.float64) / w_total
        base = self._base_loc.get(loc, self._base) if loc else self._base
        total += base[cands]
        for v, _u in q_sizes:
            sp = self._size_post.get(v)
            if sp is not None:
                total += 0.25 * np.isin(cands, sp, assume_unique=True)
        if q_color and q_color in self._color_post:
            total += 0.1 * np.isin(cands, self._color_post[q_color], assume_unique=True)
        if q_brand and q_brand in self._brand_post:
            total += 0.1 * np.isin(cands, self._brand_post[q_brand], assume_unique=True)
        m = max(_STAGE1, limit * 8)
        if len(cands) > m:
            part = np.argpartition(-total, m)[:m]
            top = cands[part]
            order = np.lexsort((top, -total[part]))
            top = top[order]
        else:
            order = np.lexsort((cands, -total))
            top = cands[order]
        top = [int(i) for i in top]
        # 2-bosqich: aniq baho
        qtext = " ".join([self._tokens[a[0][0]] for _, a, _ in resolved] + [v for v, _ in q_sizes])
        fz_scores = {top[i]: s for _c, s, i in process.extract(qtext, [self._ptext[i] for i in top],
                                                                scorer=fuzz.WRatio, limit=None)}
        hits: list[tuple[float, int, tuple[str, ...]]] = []
        for i in top:
            ptoks = self._ptok[i]
            got = 0.0
            mwords: list[str] = []
            matched_ids: set[int] = set()
            for w, alts, wq in resolved:
                best = 0.0
                bx = -1
                for x, sim in alts:
                    pw = ptoks.get(x)
                    if pw is not None and sim * pw > best:
                        best, bx = sim * pw, x
                if bx >= 0:
                    got += wq * best
                    mwords.append(self._tokens[bx])
                    matched_ids.add(bx)
            cov = got / w_total
            if cov < MIN_COV:
                continue
            pn = self._pname[i]
            prec = sum(1 for x in pn if x in matched_ids) / len(pn) if pn else 1.0
            base_s = _W_COV * cov + _W_FZ * fz_scores.get(i, 0.0) / 100.0 + _W_PREC * prec
            factor = 1.0
            tags: list[str] = []
            if q_sizes:
                pmap = self._psize[i]
                all_ok = True
                for v, u in q_sizes:
                    if _size_ok(v, u, pmap):
                        continue
                    factor *= _size_miss(v, u, pmap)
                    if u != "m" or len(q_sizes) == 1:      # "kabel 3x2.5 50 metr": 50 m — miqdor, belgiga ta'sir yo'q
                        all_ok = False
                if all_ok:
                    tags.append("size")
            if q_color:
                pc = self._pcolor[i]
                if pc == q_color:
                    tags.append("color")
                else:
                    factor *= 0.85 if pc is None else 0.6
            if q_brand:
                if self._pbrand[i] == q_brand:
                    tags.append("brand")
                else:
                    factor *= 0.8
            stock = self._pstock[i]
            if loc:
                if stock.get(loc, 0.0) > 0:
                    tags.append("location")
                else:
                    factor *= 0.85 if self._instock_any[i] else 0.8
            elif stock:
                if not self._instock_any[i]:
                    factor *= 0.9
            else:
                factor *= 0.95
            score = round(min(1.0, max(0.0, base_s * factor)), 4)
            if score >= MIN_SCORE:
                hits.append((score, i, tuple(dict.fromkeys(mwords)) + tuple(tags)))
        if not hits:
            return []
        hits.sort(key=lambda h: (-h[0], h[1]))
        cut = hits[0][0] * REL_CUT
        return [Hit(self._prods[i], s, mt) for s, i, mt in hits[:limit] if s >= cut]

    # ── qolganlari ──
    def get(self, product_id: str) -> dict | None:
        """id bo'yicha mahsulot (faol bo'lmagani ham). Yo'q — None."""
        if product_id is None:
            return None
        return self._by_id.get(str(product_id))

    def locations(self) -> list[dict]:
        """Snapshot'dagi joylar (nusxa); snapshot'da bo'lmasa — qoldiq kalitlaridan {"code": ...}."""
        return [dict(x) for x in self._locs]

    def stats(self) -> dict:
        """Mahsulotlar soni, faollari, generated_at, source, qurish vaqti, lug'at hajmi."""
        return {"products": len(self._by_id), "active": self._n, "generated_at": self._meta["generated_at"],
                "source": self._meta["source"], "version": self._meta["version"], "locations": list(self._loc_codes),
                "tokens": len(self._tokens), "brands": len(self._brands), "skipped": self._skipped,
                "duplicates": self._dup, "build_ms": self._build_ms}

    def extract_attrs(self, text: str) -> dict:
        """extract_attrs() — shu katalog brendlari va lug'ati bilan."""
        return _extract(_ktoks(text), self._brands, self._syn, self._vocab)

    def __len__(self) -> int:
        return self._n

    def _release_chunked(self, chunk: int = 500) -> None:
        """Faqat KatalogStore: almashtirilgan (va boshqa hech kim ushlamagan) eski indeksni fon oqimida bo'laklab
        bo'shatish. Bir martada 50 000 mahsulotni o'chirish GIL'ni ~50 ms ushlaydi (event loop to'xtaydi); bo'laklar
        orasida time.sleep(0) — GIL bo'shaydi. Keyin indeks bo'sh (search -> [])."""
        self._n = 0
        self._sku, self._brands = {}, {}
        d = self._by_id
        while d:
            for _ in range(min(chunk, len(d))):
                d.popitem()
            time.sleep(0)
        for name in ("_prods", "_ptok", "_pname", "_psize", "_pcolor", "_pbrand", "_ptext", "_pstock", "_post",
                     "_tokens", "_sorted_surface"):
            lst = getattr(self, name, None)
            while isinstance(lst, list) and lst:
                del lst[-chunk:]
                time.sleep(0)
        for name in ("_tok_id", "_surface", "_rcache", "_size_post", "_color_post", "_brand_post", "_fz"):
            dd = getattr(self, name, None)
            while isinstance(dd, dict) and dd:
                for _ in range(min(chunk * 4, len(dd))):
                    dd.popitem()
                time.sleep(0)


def _size_ok(v: str, u: str, pmap: dict[str, tuple[str, ...]]) -> bool:
    units = pmap.get(v)
    if units is None:
        return False
    if not u or u == "grade":
        return True
    return u in units or "" in units or "part" in units


def _size_miss(v: str, u: str, pmap: dict[str, tuple[str, ...]]) -> float:
    """O'lcham mos kelmasa ko'paytuvchi: metr (uzunlik/soni) — yumshoq; o'lchami yo'q mahsulot — 0.7; boshqa
    o'lcham — 0.5 + yaqinlik (13 so'ralsa 12 va 14 — 10 dan oldin)."""
    if u == "m":
        return 0.95
    if not pmap:
        return 0.7
    soft = u in ("kg", "l", "ml", "g", "t", "w", "kw", "m2", "m3")
    qv = _num_of(v)
    close = 0.0
    if qv:
        for pv, units in pmap.items():
            if "part" in units:
                continue
            x = _num_of(pv)
            if x:
                close = max(close, 1.0 - min(1.0, abs(x - qv) / max(x, qv)))
    return (0.6 if soft else 0.5) + 0.1 * close
