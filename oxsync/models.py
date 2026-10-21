"""
OX sinxroni: yagona mahsulot modeli (Product) va normallashtirish yordamchilari.

API (client.py) ham, Excel (excel.py) ham shu modelni qaytaradi; baza (db.py) va snapshot (snapshot.py) shuni o'qiydi.
Qoida: o'ylab topilmaydi. Noma'lum birlik o'zgarishsiz (kichik harf) qoladi, noma'lum sotilish usuli "unknown",
narx yo'q bo'lsa None (bot "aniq narxni menejer aytadi" deydi). Tannarx va yetkazib beruvchi maydonlari (tijorat siri,
POYDEVOR: supply_price saqlanmaydi) raw ga ham tushmaydi.
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

UNITS = ("dona", "metr", "kg", "qop", "m2", "m3", "rulon", "litr", "komplekt")      # §1 dagi birliklar
SOLD_BY = ("piece", "pack", "weight", "meter", "unknown")
DEFAULT_CURRENCY = "UZS"        # OX'da valyuta ko'rsatilmasa (Toshkent chakana savdosi) [?] egasi tasdiqlaydi

# ── Kalit: sarlavha/joy nomlarini solishtirish uchun (kirill -> lotin, apostrofsiz, tinish belgisiz) ──
_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "j", "з": "z", "и": "i", "й": "y",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "ў": "o", "қ": "q", "ғ": "g", "ҳ": "h", "і": "i", "ә": "a", "ө": "o", "ү": "u", "ң": "n",
}
_APOS = "'`ʻʼ’‘´ʹ"
_NON_ALNUM = re.compile(r"[^0-9a-z]+")


def key(text) -> str:
    """'Ед. изм.' -> 'ed izm', "O'lcham" -> 'olcham', 'Ўлчам' -> 'olcham', 'м²' -> 'm2'. Bo'sh -> ''."""
    if text is None:
        return ""
    s = str(text).lower().replace("²", "2").replace("³", "3")
    for a in _APOS:
        s = s.replace(a, "")
    s = "".join(_CYR.get(ch, ch) for ch in s)
    return _NON_ALNUM.sub(" ", s).strip()


def compact(text) -> str:
    """key() bo'shliqsiz: 'Штрих-код' == 'Shtrix kod' == 'shtrixkod'."""
    return key(text).replace(" ", "")


# ── Matn va son ──
_WS = re.compile(r"\s+")


def text(value, maxlen: int = 500) -> str | None:
    """Katak/JSON qiymati -> toza matn. 4780000000001.0 -> '4780000000001'. Bo'sh -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        if value.is_integer():
            value = int(value)
    if isinstance(value, (dict, list, tuple, set)):
        return None
    s = _WS.sub(" ", str(value)).strip()
    return s[:maxlen] or None


_NUM_JUNK = re.compile(r"[^\d,.\-]")


def num(value) -> int | float | None:
    """'12 000' -> 12000, '8 500,50 сум' -> 8500.5, '12,000' -> 12000, 12.0 -> 12. Son emas -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return tidy(value)
    s = str(value).strip().replace(" ", "").replace(" ", "").replace(" ", "")
    s = _NUM_JUNK.sub("", s)
    if not s or s in ("-", ".", ","):
        return None
    neg = s.startswith("-")
    s = s.replace("-", "")
    if "," in s and "." in s:                   # birinchisi minglik ajratgich: '12,000.50' / '12.000,50'
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts) == 2 and len(parts[1]) != 3:
            s = parts[0] + "." + parts[1]       # '12,5' — o'nlik (ru/uz)
        else:
            s = "".join(parts)                  # '12,000' / '1,200,000' — minglik
    elif s.count(".") > 1:
        s = s.replace(".", "")                  # '1.200.000'
    try:
        v = float(s)
    except ValueError:
        return None
    return tidy(-v if neg else v)


def tidy(v):
    """Butun float -> int (12000.0 -> 12000); qolganlari 6 xonagacha yaxlitlanadi."""
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    if f.is_integer():
        return int(f)
    return round(f, 6)


def parse_dt(value) -> datetime | None:
    """ISO matn ('2026-10-16T10:00:00Z') yoki epoch (s/ms) -> UTC datetime. Tushunarsiz -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e11:                           # millisekund
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        d = datetime.fromisoformat(s.replace(" ", "T", 1) if "T" not in s and " " in s else s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ── Birlik, sotilish usuli, valyuta ──
_UNIT_ALIASES = {
    "dona": ["шт", "штук", "штука", "штуки", "dona", "дона", "ta", "pcs", "pc", "piece", "pieces", "ед", "единица"],
    "metr": ["м", "метр", "метра", "метров", "пм", "погм", "погонныйметр", "m", "metr", "meter", "metre", "mtr",
             "pm"],
    "kg": ["кг", "kg", "килограмм", "kilogramm", "kilogram", "кило"],
    "qop": ["мешок", "мешка", "мешков", "меш", "qop", "қоп", "bag", "sack"],
    "m2": ["м2", "квм", "кв", "квметр", "m2", "kvm", "kvmetr", "sqm"],
    "m3": ["м3", "кубм", "куб", "кубометр", "m3", "kub", "kubm", "cbm"],
    "rulon": ["рулон", "рулона", "рул", "rulon", "roll"],
    "litr": ["л", "литр", "литра", "литров", "l", "litr", "liter", "litre", "lt"],
    "komplekt": ["компл", "комплект", "кт", "набор", "komplekt", "toplam", "set", "kit"],
}
_UNIT_INDEX = {}
for _u, _names in _UNIT_ALIASES.items():
    for _n in _names:
        _UNIT_INDEX[compact(_n)] = _u
_PACK_WORDS = {compact(w) for w in ("упак", "упаковка", "уп", "пачка", "пач", "коробка", "кор", "ящик", "pack",
                                     "package", "box", "qadoq", "quti", "korobka")}
_SOLD_BY_UNIT = {"dona": "piece", "komplekt": "piece", "metr": "meter", "kg": "weight", "litr": "weight",
                 "qop": "pack", "rulon": "pack"}      # m2/m3 — noma'lum (plitka qadoqda, linoleum metrajda) [?] K6


def unit_of(value) -> str | None:
    """OX birligi -> §1 birligi ('шт' -> 'dona', 'м²' -> 'm2'). Tanilmasa asl matn kichik harfda (o'ylab topilmaydi)."""
    t = text(value, 40)
    if t is None:
        return None
    return _UNIT_INDEX.get(compact(t), t.lower())


def sold_by_of(unit: str | None, raw_unit=None) -> str:
    """Qaytarish qoidasi uchun (KOMPANIYA.md §8): metraj -> meter, og'irlik -> weight. Bilinmasa 'unknown'."""
    if unit in _SOLD_BY_UNIT:
        return _SOLD_BY_UNIT[unit]
    if raw_unit is not None and compact(raw_unit) in _PACK_WORDS:
        return "pack"
    if unit and compact(unit) in _PACK_WORDS:
        return "pack"
    return "unknown"


_CURRENCY = {
    "UZS": ["uzs", "сум", "сўм", "som", "sum", "soum", "so'm", "сумм", "860", "uzb"],
    "USD": ["usd", "$", "доллар", "dollar", "у.е.", "уе", "840"],
    "RUB": ["rub", "руб", "рубль", "₽", "643"],
    "EUR": ["eur", "€", "евро", "euro", "978"],
}
_CURRENCY_INDEX = {}
for _c, _names in _CURRENCY.items():
    for _n in _names:
        _CURRENCY_INDEX[compact(_n) or _n] = _c


def currency_of(value) -> str:
    t = text(value, 20)
    if t is None:
        return DEFAULT_CURRENCY
    k = compact(t) or t.strip()
    return _CURRENCY_INDEX.get(k, t.upper()[:8])


# ── Tijorat siri: tannarx, ustama, yetkazib beruvchi — bazaga ham yozilmaydi ──
_SENSITIVE = re.compile(r"supply|cost|purchase|zakup|sebestoim|tannarx|margin|markup|natsenk|nacenk|supplier|"
                        r"postavsh|vendorprice|incomeprice|kirimnarx|profit|foyda")


def is_sensitive(name) -> bool:
    return bool(_SENSITIVE.search(compact(name)))


def clean_raw(raw: dict) -> dict:
    """Noma'lum maydonlar raw da saqlanadi, lekin maxfiylari olib tashlanadi; JSON'ga yaroqli bo'lsin."""
    out = {}
    for k, v in (raw or {}).items():
        if is_sensitive(k):
            continue
        if isinstance(v, dict):
            v = clean_raw(v)
        elif isinstance(v, list):
            v = [clean_raw(x) if isinstance(x, dict) else x for x in v]
        out[str(k)] = v
    return json.loads(json.dumps(out, ensure_ascii=False, default=str))


@dataclass
class Product:
    """Bitta OX variatsiyasi (rang/o'lcham bo'yicha alohida). stock kalitlari = locations[].code."""
    ox_id: str
    name: str
    sku: str | None = None
    barcode: str | None = None
    name_uz: str | None = None
    name_ru: str | None = None
    category: str | None = None
    brand: str | None = None
    manufacturer: str | None = None
    color: str | None = None
    size_text: str | None = None
    unit: str | None = None
    sold_by: str = "unknown"
    price: int | float | None = None
    price_wholesale: int | float | None = None
    currency: str = DEFAULT_CURRENCY
    active: bool = True
    stock: dict = field(default_factory=dict)          # {"hub": 340, "spoke2": 25}
    reserved: dict = field(default_factory=dict)       # bron qilingan (OX bersa)
    ox_updated_at: datetime | None = None
    raw: dict = field(default_factory=dict)            # noma'lum maydonlar (maxfiylarsiz)

    HASH_FIELDS = ("ox_id", "sku", "barcode", "name", "name_uz", "name_ru", "category", "brand", "manufacturer",
                   "color", "size_text", "unit", "sold_by", "price", "price_wholesale", "currency", "active")

    def row_hash(self) -> str:
        """Faqat ma'noli maydonlar + qoldiq (raw va ox_updated_at kirmaydi): o'zgarmagan qator qayta yozilmaydi."""
        body = [getattr(self, f) for f in self.HASH_FIELDS]
        body = [tidy(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in body]
        body.append(sorted((str(k), tidy(v)) for k, v in self.stock.items()))
        body.append(sorted((str(k), tidy(v)) for k, v in self.reserved.items()))
        blob = json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    @property
    def snapshot_id(self) -> str:
        return f"ox:{self.ox_id}"

    def finish(self) -> "Product":
        """Normallashtirishni yakunlash: sold_by, valyuta, sonlar, maxfiy raw."""
        if self.sold_by not in SOLD_BY:
            self.sold_by = "unknown"
        self.price = tidy(self.price)
        self.price_wholesale = tidy(self.price_wholesale)
        if self.price is not None and self.price < 0:
            self.price = None
        if self.price_wholesale is not None and self.price_wholesale < 0:
            self.price_wholesale = None
        self.stock = {str(k): tidy(v) for k, v in self.stock.items() if tidy(v) is not None}
        self.reserved = {str(k): tidy(v) for k, v in self.reserved.items() if tidy(v) is not None}
        self.raw = clean_raw(self.raw)
        return self
