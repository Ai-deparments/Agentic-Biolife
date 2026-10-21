"""
Raqamlarning og'zaki shakli. Gemini Live ovozi raqamni ba'zan noto'g'ri o'qiydi, shuning uchun tool'lar
tayyor so'z bilan qaytaradi: 3160 -> "uch ming bir yuz oltmish". Adamari text_utils.number_to_uzbek asosida.
"""

import re

_ONES = ["", "bir", "ikki", "uch", "to'rt", "besh", "olti", "yetti", "sakkiz", "to'qqiz"]
_TENS = ["", "o'n", "yigirma", "o'ttiz", "qirq", "ellik", "oltmish", "yetmish", "sakson", "to'qson"]
_SCALES = [(10**12, "trillion"), (10**9, "milliard"), (10**6, "million"), (10**3, "ming")]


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
    n = int(n)
    if abs(n) >= 10**15:                     # telefonda bunday son bo'lmaydi — xato o'rniga raqamning o'zi
        return str(n)
    if n == 0:
        return "nol"
    if n < 0:
        return "minus " + number_to_uzbek(-n)
    words = []
    for value, name in _SCALES:
        q, n = divmod(n, value)
        if q:
            words += ([] if (q == 1 and name == "ming") else _below_thousand(q)) + [name]
    words += _below_thousand(n)
    return " ".join(words)


def decimal_spoken(x: float, digits: int = 1) -> str:
    """1.4 -> "bir butun o'ndan to'rt" emas, telefonda sodda: "bir yarim" (0.5) yoki "bir butun to'rt"."""
    x = round(float(x), digits)
    whole = int(x)
    frac = round(x - whole, digits)
    if frac == 0:
        return number_to_uzbek(whole)
    if abs(frac - 0.5) < 1e-9:
        return f"{number_to_uzbek(whole)} yarim" if whole else "yarim"
    return f"{number_to_uzbek(whole)} butun {number_to_uzbek(int(round(frac * 10 ** digits)))}"


def round_money(som: float) -> int:
    """Telefonda aytish uchun yaxlitlash: million va undan ko'p — 100 minggacha, kamroq — 1000 gacha."""
    som = float(som)
    step = 100_000 if abs(som) >= 1_000_000 else 1_000
    return int(round(som / step) * step)


def som_spoken(som: float, exact: bool = False) -> str:
    n = int(round(som)) if exact else round_money(som)
    return f"{number_to_uzbek(n)} so'm"


def kvt_spoken(kvt: float) -> str:
    return f"{decimal_spoken(kvt) if kvt != int(kvt) else number_to_uzbek(int(kvt))} kilovatt"


def kvtsoat_spoken(kvtsoat: float) -> str:
    return f"{number_to_uzbek(int(round(kvtsoat)))} kilovatt-soat"


def days_spoken(days: int) -> str:
    return f"{number_to_uzbek(int(days))} kun"


def phone_digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def local9(phone: str) -> str:
    """O'zbekiston raqamining oxirgi 9 raqami: '+998 90 123-45-67' -> '901234567'. Topilmasa ''."""
    d = phone_digits(phone)
    if len(d) == 12 and d.startswith("998"):
        return d[3:]
    if len(d) == 9:
        return d
    if len(d) == 10 and d.startswith("8"):          # eski yozuv: 8 90 123 45 67
        return d[1:]
    return ""


def phone_pretty(phone: str) -> str:
    """'901234567' -> '+998 90 123 45 67' (Odoo'ga yoziladigan ko'rinish)."""
    l9 = local9(phone)
    if not l9:
        return phone or ""
    return f"+998 {l9[:2]} {l9[2:5]} {l9[5:7]} {l9[7:]}"


def phone_spoken(phone: str) -> str:
    """'901234567' -> "to'qson, bir yuz yigirma uch, qirq besh, oltmish yetti" (operator kabi guruhlab)."""
    l9 = local9(phone) or phone_digits(phone)
    groups = [l9[:2], l9[2:5], l9[5:7], l9[7:]] if len(l9) == 9 else [l9]
    out = []
    for g in groups:
        if not g:
            continue
        lead = len(g) - len(g.lstrip("0"))
        rest = g.lstrip("0")
        words = ["nol"] * lead
        if rest:
            w = number_to_uzbek(int(rest))
            if len(rest) == 3 and rest[0] == "1":
                w = "bir " + w
            words.append(w)
        out.append(" ".join(words))
    return ", ".join(out)
