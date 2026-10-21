"""
Sahifadan mahsulot tarkibi va identifikatorlarini ajratish (faqat stdlib: html.parser, json; yangi kutubxona yo'q).

  extract(html, url, parser="jsonld", lang_hint="") -> Page
      1) schema.org Product JSON-LD (@graph, ItemPage.mainEntity, ProductGroup.hasVariant ham): name, brand,
         manufacturer, sku/mpn/gtin*, model, description, material, countryOfOrigin, weight/width/height/depth,
         size, color, additionalProperty (name/value);
      2) bo'lmasa microdata (itemtype=schema.org/Product, itemprop=...);
      3) bo'lmasa OpenGraph/meta (og:title, product:brand ...) + <h1>;
      4) "nom: qiymat" jadvallar (<table> 2 ustunli qatorlar, <dl>, "Состав: ..." qatorlari) — bitta mahsulotli
         sahifada asosiy elementga qo'shiladi.
  sitemap_urls(xml) -> (sahifalar, ichki sitemaplar) — regex bilan (XML parser kerak emas, XXE xavfi yo'q).

Maydonlar bir xil nomga keltiriladi (specs.FIELDS): tarkib, material, ishlab_chiqaruvchi, mamlakat, standart,
qollanilishi, kafolat, ogirlik, olcham. Matn ASL tilida saqlanadi (value); value_uz/value_ru — qaysi til ma'lum
bo'lsa o'sha (son+birlik kabi neytral qiymat — ikkalasiga). Tarjima keyin, oflayn; qo'ng'iroq paytida hech qachon.
NARX, QOLDIQ, AKSIYA (offers, price, availability) ataylab OLINMAYDI: bot narxni faqat OX katalogidan aytadi.
"""

import hashlib
import html as htmlmod
import json
import re
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

from . import FIELDS

MAX_VALUE_CHARS = 400
MAX_DESC_CHARS = 1000
MAX_ROWS = 3000
MAX_LINES = 6000
MAX_EXTRA = 40
MAX_LINKS = 5000
APOSTROPHES = "ʻʼ’‘`´ʹ′"
_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "iframe", "object"}
_BLOCK_TAGS = {"p", "div", "li", "br", "tr", "td", "th", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6", "section",
               "article", "ul", "ol", "table", "dl", "header", "footer", "aside", "main", "nav", "form", "hr"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_PRODUCT_TYPES = {"product", "productmodel", "individualproduct", "productgroup"}
_GENERIC_SIZE_LABELS = {"o'lcham", "o'lchami", "olcham", "olchami", "размер", "размеры", "size", "dimensions"}

# ── Maydon nomlari (o'zbek lotin/kirill, rus, ingliz). Kalit — normallashtirilgan nom (_label_key) ──────────────────
_FIELD_LABELS = {
    "tarkib": ["tarkib", "tarkibi", "mahsulot tarkibi", "таркиб", "таркиби", "состав", "состав смеси",
               "состав материала", "composition", "ingredients"],
    "material": ["material", "materiali", "xomashyo", "xom ashyo", "материал", "материал изготовления",
                 "материал корпуса", "материал трубы", "сырье", "сырьё", "материали", "хомашё"],
    "ishlab_chiqaruvchi": ["ishlab chiqaruvchi", "ishlab chiqaruvchisi", "ishlab chiqaruvchi korxona",
                           "производитель", "изготовитель", "компания производитель", "завод изготовитель",
                           "manufacturer", "ишлаб чиқарувчи", "ишлаб чиқарувчиси"],
    "mamlakat": ["mamlakat", "ishlab chiqarilgan mamlakat", "ishlab chiqaruvchi mamlakat", "ishlab chiqarilgan joyi",
                 "kelib chiqish mamlakati", "мамлакат", "ишлаб чиқарилган мамлакат", "ишлаб чиқарувчи мамлакат",
                 "страна", "страна производства", "страна производитель", "страна изготовитель",
                 "страна происхождения", "страна изготовления", "country", "country of origin", "made in",
                 "countryoforigin"],
    "standart": ["standart", "standarti", "стандарт", "гост", "ту", "нормативный документ", "соответствие стандарту",
                 "соответствует", "standard", "iso", "стандарти"],
    "qollanilishi": ["qo'llanilishi", "qo'llanish sohasi", "qo'llash sohasi", "qo'llanilish sohasi", "ishlatilishi",
                     "vazifasi", "foydalanish sohasi", "қўлланилиши", "қўлланиш соҳаси", "ишлатилиши", "применение",
                     "область применения", "сфера применения", "назначение", "application", "usage", "use"],
    "kafolat": ["kafolat", "kafolat muddati", "кафолат", "кафолат муддати", "гарантия", "гарантийный срок",
                "срок гарантии", "гарантия производителя", "warranty"],
    "ogirlik": ["og'irlik", "og'irligi", "vazn", "vazni", "massa", "massasi", "оғирлик", "оғирлиги", "вес", "масса",
                "вес нетто", "вес брутто", "масса нетто", "масса брутто", "weight", "net weight", "вазни"],
    "olcham": ["o'lcham", "o'lchami", "o'lchamlari", "uzunlik", "uzunligi", "kenglik", "kengligi", "balandlik",
               "balandligi", "qalinlik", "qalinligi", "diametr", "diametri", "ўлчам", "ўлчами", "размер", "размеры",
               "габариты", "габаритные размеры", "диаметр", "наружный диаметр", "внутренний диаметр",
               "номинальный диаметр", "длина", "ширина", "высота", "глубина", "толщина", "толщина стенки",
               "dimensions", "size", "diameter", "length", "width", "height", "thickness"],
}
# Identifikatorlar (fakt emas, bog'lash uchun)
_ID_LABELS = {
    "sku": ["artikul", "artikuli", "mahsulot kodi", "kod", "артикул", "код товара", "код", "sku", "article",
            "артикули"],
    "model": ["model", "modeli", "модель", "модели", "model number"],
    "gtin": ["shtrix kod", "shtrixkod", "shtrix kodi", "штрихкод", "штрих код", "ean", "ean 13", "ean13", "gtin",
             "barcode", "штрих коди"],
    "brand": ["brend", "brendi", "savdo belgisi", "бренд", "торговая марка", "brand", "trademark"],
    "color": ["rang", "rangi", "ранг", "ранги", "цвет", "color", "colour"],
    "grade": ["marka", "markasi", "марка", "марка цемента", "марка прочности", "класс прочности", "markasi"],
}
_UNIT_CODES = {"KGM": "kg", "GRM": "g", "TNE": "t", "MMT": "mm", "CMT": "cm", "MTR": "m", "LTR": "l", "MLT": "ml",
               "MTK": "m2", "MTQ": "m3", "H87": "dona"}
_COUNTRIES = {
    "UZ": ("O'zbekiston", "Узбекистан"), "RU": ("Rossiya", "Россия"), "KZ": ("Qozog'iston", "Казахстан"),
    "TR": ("Turkiya", "Турция"), "CN": ("Xitoy", "Китай"), "DE": ("Germaniya", "Германия"),
    "IT": ("Italiya", "Италия"), "BY": ("Belarus", "Беларусь"), "PL": ("Polsha", "Польша"), "IR": ("Eron", "Иран"),
    "KR": ("Janubiy Koreya", "Южная Корея"), "AE": ("BAA", "ОАЭ"), "IN": ("Hindiston", "Индия"),
    "UA": ("Ukraina", "Украина"), "CZ": ("Chexiya", "Чехия"), "ES": ("Ispaniya", "Испания"),
    "FR": ("Fransiya", "Франция"), "JP": ("Yaponiya", "Япония"), "US": ("AQSH", "США"),
}
_NEUTRAL_WORDS = {
    "mm", "sm", "cm", "m", "km", "kg", "g", "gr", "t", "l", "ml", "m2", "m3", "mkm", "mpa", "bar", "w", "kw", "v",
    "a", "hz", "pn", "sdr", "x", "dn", "m²", "m³", "°c", "c",
    "мм", "см", "м", "км", "кг", "г", "гр", "т", "л", "мл", "м2", "м3", "мкм", "мпа", "бар", "вт", "квт", "в",
    "гц", "х", "шт", "дона",
}
_UZ_WORDS = re.compile(r"\b(va|uchun|bilan|qilingan|ishlab|chiqarilgan|mahsulot|sifatli|yoki|emas|bo'yicha|"
                       r"ва|учун|билан|ишлаб|маҳсулот)\b", re.I)
_EN_WORDS = re.compile(r"\b(the|and|for|with|made|of|is|from|resistant|used)\b", re.I)
_PHONE_RE = re.compile(r"\+?\d{3}[\s\-]?\(?\d{2}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}|\d{7,}")
_URL_RE = re.compile(r"https?://|www\.|@[A-Za-z0-9-]+\.[A-Za-z]{2,}", re.I)
_LINE_RE = re.compile(r"^\s*([^:：]{2,60}?)\s*[:：]\s*(\S.{0,%d})$" % (MAX_VALUE_CHARS * 2), re.S)
# Narx, qoldiq, aksiya — hech qayerga (extra'ga ham) yozilmaydi: bot narxni faqat OX katalogidan aytadi
_DROP_LABELS = re.compile(r"narx|цен|стоимост|price|nalichi|наличи|mavjud|qoldiq|остат|склад|ombor|skidka|скидк|"
                          r"chegirma|aksiya|акци|bonus|бонус|availability|stock|telefon|телефон|phone|email|почта",
                          re.I)
_PDF_HINTS = re.compile(r"паспорт|сертификат|техническ|инструкц|datasheet|tds|pasport|sertifikat|texnik|"
                        r"ko'rsatma|yo'riqnoma|каталог|catalog", re.I)


def _apos(text: str) -> str:
    for ch in APOSTROPHES:
        text = text.replace(ch, "'")
    return text


def _label_key(label: str) -> str:
    t = _apos(label).lower().replace("ё", "е")
    t = re.sub(r"[\-_/]+", " ", t)
    t = re.sub(r"[^\w\s']", " ", t)
    return re.sub(r"\s+", " ", t).strip(" '")


def _build_index(groups: dict[str, list[str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, syns in groups.items():
        for s in syns:
            k = _label_key(s)
            out.setdefault(k, name)
            if "'" in k:
                out.setdefault(k.replace("'", ""), name)        # "ogirligi", "qollanilishi" (apostrofsiz yozuv)
    return out


_FIELD_INDEX = _build_index(_FIELD_LABELS)
_ID_INDEX = _build_index(_ID_LABELS)


def classify_label(label: str) -> tuple[str, str]:
    """('field'|'id'|'', nom). Avval to'liq moslik, keyin eng uzun prefiks ("материал изготовления трубы")."""
    k = _label_key(label)
    if not k:
        return "", ""
    if k in _FIELD_INDEX:
        return "field", _FIELD_INDEX[k]
    if k in _ID_INDEX:
        return "id", _ID_INDEX[k]
    best = ("", "", 0)
    for idx, kind in ((_FIELD_INDEX, "field"), (_ID_INDEX, "id")):
        for syn, name in idx.items():
            if len(syn) > best[2] and len(syn) >= 3 and (k.startswith(syn + " ") or k.endswith(" " + syn)):
                best = (kind, name, len(syn))
    return best[0], best[1]


def clean_text(value, limit: int = MAX_VALUE_CHARS) -> str:
    """HTML teglari, entity, ortiqcha bo'shliq olib tashlanadi; uzun matn qisqartiriladi."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = f"{value:g}" if isinstance(value, float) else str(value)
    if not isinstance(value, str):
        return ""
    t = re.sub(r"<[^>]{0,500}>", " ", value)
    t = htmlmod.unescape(t).replace("\xa0", " ")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > limit:
        cut = t[:limit]
        t = cut[:cut.rfind(" ")] if " " in cut[limit // 2:] else cut
        t = t.rstrip(",.;: ") + " ..."
    return t


def detect_lang(text: str, hint: str = "") -> str:
    """'uz' | 'ru' | 'en' | 'neutral' (son + birlik: '20 мм', 'PN20') | 'unknown'."""
    words = re.findall(r"[^\W\d_]+[²³]?", text.lower())
    if not words or all(w in _NEUTRAL_WORDS for w in words):
        return "neutral"
    letters = [c for c in text if c.isalpha()]
    cyr = sum(1 for c in letters if "Ѐ" <= c <= "ӿ")
    if cyr * 2 > len(letters):
        if re.search(r"[ўқғҳЎҚҒҲ]", text):
            return "uz"
        if hint == "uz" and _UZ_WORDS.search(text):
            return "uz"
        return "ru"
    if re.search(r"[oOgG]['ʻʼ’‘`]", text) or _UZ_WORDS.search(_apos(text)):
        return "uz"
    if _EN_WORDS.search(text):
        return "en"
    return hint if hint in ("uz", "ru", "en") else "unknown"


def risky_value(text: str) -> bool:
    """Telefon raqami, sayt yoki email bor — bot ovoz chiqarib aytmasin: avto-tasdiqlanmaydi (POYDEVOR 11.1 #11)."""
    return bool(_PHONE_RE.search(text) or _URL_RE.search(text))


@dataclass
class FieldValue:
    field: str
    value: str
    lang: str
    label: str = ""
    value_uz: str | None = None
    value_ru: str | None = None

    @classmethod
    def make(cls, fname: str, value: str, label: str = "", hint: str = "", uz: str | None = None,
             ru: str | None = None) -> "FieldValue":
        if fname == "ishlab_chiqaruvchi" or (uz is not None and ru is not None):
            lang = "neutral"                             # kompaniya nomi / mamlakat kodi (UZ) — ikkala tilda bir xil
        else:
            lang = detect_lang(value, hint)
        if uz is None and lang in ("uz", "neutral"):
            uz = _apos(value)
        if ru is None and lang in ("ru", "neutral"):
            ru = value
        return cls(field=fname, value=value, lang=lang, label=label, value_uz=uz, value_ru=ru)


@dataclass
class ExtractedItem:
    url: str
    method: str                                   # jsonld | microdata | meta
    name: str = ""
    brand: str = ""
    manufacturer: str = ""
    sku: str = ""
    mpn: str = ""
    gtin: str = ""
    model: str = ""
    color: str = ""
    size_text: str = ""
    grade: str = ""
    category: str = ""
    description: str = ""
    lang: str = ""
    fields: dict[str, FieldValue] = field(default_factory=dict)
    extra: dict[str, str] = field(default_factory=dict)
    datasheets: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["fields"] = {k: asdict(v) for k, v in self.fields.items()}
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "ExtractedItem":
        d = dict(d)
        fields = {k: FieldValue(**v) for k, v in (d.pop("fields", None) or {}).items()}
        known = {f for f in cls.__dataclass_fields__}
        item = cls(**{k: v for k, v in d.items() if k in known})
        item.fields = fields
        return item

    def facts_hash(self) -> str:
        """Faktlar o'zgardimi (navbatda takrorlanmasin, o'zgargani qayta ko'rib chiqilsin)."""
        payload = json.dumps({k: [v.value, v.value_uz, v.value_ru] for k, v in sorted(self.fields.items())},
                             ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def set_field(self, fname: str, value: str, label: str = "", hint: str = "", uz=None, ru=None) -> None:
        """Fakt qo'shish; bir maydonga bir necha qiymat kelsa '; ' bilan (o'lchamda saytdagi nomi bilan)."""
        value = clean_text(value)
        if not value or fname not in FIELDS:
            return
        generic = not label or _label_key(label) in _GENERIC_SIZE_LABELS
        piece = f"{label}: {value}" if fname == "olcham" and not generic else value
        old = self.fields.get(fname)
        if old is None:
            self.fields[fname] = FieldValue.make(fname, piece, label, hint, uz, ru)
            return
        parts = old.value.split("; ")
        if piece in parts or value in parts or len(parts) >= (6 if fname == "olcham" else 3):
            return
        self.fields[fname] = FieldValue.make(fname, clean_text(f"{old.value}; {piece}"), old.label or label, hint)


@dataclass
class Page:
    url: str
    items: list[ExtractedItem]
    links: list[str]
    datasheets: list[str]
    lang: str = ""
    title: str = ""
    jsonld_errors: int = 0

    @property
    def product_page(self) -> bool:
        return bool(self.items)


# ══ HTML parser ══════════════════════════════════════════════════════════════════════════════════════════════════
class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.jsonld: list[str] = []
        self.meta: dict[str, str] = {}
        self.title = ""
        self.h1 = ""
        self.lang = ""
        self.base = ""
        self.links: list[tuple[str, str]] = []
        self.rows: list[list[str]] = []
        self.pairs: list[tuple[str, str]] = []           # <dl> va 2 ustunli jadval qatorlari
        self.lines: list[str] = []
        self.itemprops: list[tuple[str, str]] = []
        self.microdata_product = False
        self._skip = 0
        self._jsonld_buf: list[str] | None = None
        self._title_buf: list[str] | None = None
        self._h1_buf: list[str] | None = None
        self._line: list[str] = []
        self._tables: list[dict] = []                    # ichma-ich jadvallar steki
        self._dt: list[str] | None = None
        self._dd: list[str] | None = None
        self._last_dt = ""
        self._a: list | None = None                      # [href, matn bo'laklari]
        self._props: list[list] = []                     # [teg, itemprop, matn, chuqurlik]

    # ── yordamchilar ──
    def _flush_line(self) -> None:
        if self._line:
            t = clean_text("".join(self._line), MAX_VALUE_CHARS * 2)
            if t and len(self.lines) < MAX_LINES:
                self.lines.append(t)
            self._line = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "script":
            if "ld+json" in a.get("type", "").lower():
                self._jsonld_buf = []
            self._skip += 1
            return
        if tag in _SKIP_TAGS:
            self._skip += 1
            return
        if tag == "html":
            self.lang = a.get("lang", "").split("-")[0].lower()
        elif tag == "base" and a.get("href") and not self.base:
            self.base = a["href"]
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key and "content" in a and key not in self.meta:
                self.meta[key] = a["content"]
        elif tag == "title":
            self._title_buf = []
        elif tag == "h1" and not self.h1:
            self._h1_buf = []
        elif tag == "a" and a.get("href") and len(self.links) < MAX_LINKS:
            self._a = [a["href"], []]
        if "itemtype" in a and "schema.org/product" in a["itemtype"].lower():
            self.microdata_product = True
        if "itemprop" in a:
            prop = a["itemprop"].strip().lower()
            val = a.get("content") or (a.get("href") if tag in ("link", "a") and prop == "url" else "")
            if val:
                self.itemprops.append((prop, val))
            elif tag not in _VOID_TAGS and "itemscope" not in a:
                self._props.append([tag, prop, [], 0])
        for p in self._props:
            if p[0] == tag:
                p[3] += 1
        if tag in _BLOCK_TAGS:
            self._flush_line()
        if tag == "table":
            self._tables.append({"row": None, "cell": None})
        elif tag == "tr" and self._tables:
            self._tables[-1]["row"] = []
        elif tag in ("td", "th") and self._tables:
            t = self._tables[-1]
            if t["row"] is None:
                t["row"] = []
            t["cell"] = []
        elif tag == "dt":
            self._dt, self._dd = [], None
        elif tag == "dd":
            self._dd = []

    def handle_endtag(self, tag):
        if tag == "script":
            if self._jsonld_buf is not None:
                self.jsonld.append("".join(self._jsonld_buf))
                self._jsonld_buf = None
            self._skip = max(0, self._skip - 1)
            return
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if tag == "title" and self._title_buf is not None:
            self.title = clean_text("".join(self._title_buf), 300)
            self._title_buf = None
        elif tag == "h1" and self._h1_buf is not None:
            self.h1 = clean_text("".join(self._h1_buf), 300)
            self._h1_buf = None
        elif tag == "a" and self._a is not None:
            self.links.append((self._a[0], clean_text("".join(self._a[1]), 200)))
            self._a = None
        for p in list(self._props):
            if p[0] == tag:
                if p[3] <= 1:
                    self._props.remove(p)
                    v = clean_text("".join(p[2]))
                    if v:
                        self.itemprops.append((p[1], v))
                else:
                    p[3] -= 1
        if tag in ("td", "th") and self._tables:
            t = self._tables[-1]
            if t["cell"] is not None and t["row"] is not None:
                t["row"].append(clean_text("".join(t["cell"])))
            t["cell"] = None
        elif tag == "tr" and self._tables:
            self._end_row()
        elif tag == "table" and self._tables:
            self._end_row()
            self._tables.pop()
        elif tag == "dt" and self._dt is not None:
            self._last_dt = clean_text("".join(self._dt), 120)
            self._dt = None
        elif tag == "dd" and self._dd is not None:
            if self._last_dt:
                self.pairs.append((self._last_dt, clean_text("".join(self._dd))))
            self._dd = None
        if tag in _BLOCK_TAGS:
            self._flush_line()

    def _end_row(self) -> None:
        t = self._tables[-1]
        if t["cell"] is not None and t["row"] is not None:
            t["row"].append(clean_text("".join(t["cell"])))
            t["cell"] = None
        row = t["row"]
        t["row"] = None
        if row and len(self.rows) < MAX_ROWS:
            self.rows.append(row)
            if len(row) == 2 and row[0] and row[1]:
                self.pairs.append((row[0].rstrip(":： "), row[1]))

    def handle_data(self, data):
        if self._jsonld_buf is not None:
            self._jsonld_buf.append(data)
            return
        if self._title_buf is not None:
            self._title_buf.append(data)
        if self._skip:
            return
        if self._h1_buf is not None:
            self._h1_buf.append(data)
        if self._a is not None:
            self._a[1].append(data)
        for p in self._props:
            if len(p[2]) < 200:                          # yopilmagan teg butun sahifani yig'ib olmasin
                p[2].append(data)
        if self._tables and self._tables[-1]["cell"] is not None:
            self._tables[-1]["cell"].append(data)
        if self._dt is not None:
            self._dt.append(data)
        if self._dd is not None:
            self._dd.append(data)
        self._line.append(data)

    def close(self):
        super().close()
        while self._tables:
            self._end_row()
            self._tables.pop()
        self._flush_line()


# ══ JSON-LD ══════════════════════════════════════════════════════════════════════════════════════════════════════
def _loads_lenient(text: str):
    text = text.strip()
    if not text:
        return None
    for attempt in range(3):
        try:
            return json.loads(text, strict=False)
        except ValueError:
            if attempt == 0:
                text = re.sub(r"^\s*(<!--|//\s*<!\[CDATA\[|<!\[CDATA\[)", "", text)
                text = re.sub(r"(-->|//\s*\]\]>|\]\]>)\s*$", "", text).strip()
            else:
                text = re.sub(r",\s*([}\]])", r"\1", text)         # ortiqcha vergul (ko'p CMS xatosi)
    raise ValueError("JSON-LD o'qilmadi")


def _types(obj: dict) -> set[str]:
    t = obj.get("@type", "")
    vals = t if isinstance(t, list) else [t]
    return {str(v).rsplit("/", 1)[-1].lower() for v in vals if v}


def _walk(obj, depth: int = 0):
    if depth > 8:
        return
    if isinstance(obj, list):
        for x in obj:
            yield from _walk(x, depth + 1)
    elif isinstance(obj, dict):
        yield obj
        for key in ("@graph", "mainEntity", "mainEntityOfPage", "hasVariant", "itemListElement", "item",
                    "isVariantOf"):
            if key in obj and isinstance(obj[key], (list, dict)):
                yield from _walk(obj[key], depth + 1)


def _name_of(v) -> str:
    if isinstance(v, list):
        v = next((x for x in v if x), "")
    if isinstance(v, dict):
        v = v.get("name") or v.get("@id") or ""
    return clean_text(v, 200)


def _qv(v) -> tuple[str, str]:
    """QuantitativeValue -> (qiymat, birlik)."""
    if isinstance(v, dict):
        val = clean_text(v.get("value", ""), 60)
        unit = clean_text(v.get("unitText", ""), 20) or _UNIT_CODES.get(str(v.get("unitCode", "")).upper(), "")
        return val, unit
    return clean_text(v, 60), ""


def _country(v) -> tuple[str, str | None, str | None]:
    name = _name_of(v)
    code = name.strip().upper()
    if len(code) == 2 and code in _COUNTRIES:
        uz, ru = _COUNTRIES[code]
        return name, uz, ru
    return name, None, None


def _item_from_jsonld(obj: dict, url: str, hint: str) -> ExtractedItem:
    it = ExtractedItem(url=clean_text(obj.get("url", ""), 500) or url, method="jsonld", lang=hint)
    if it.url and not it.url.startswith(("http://", "https://")):
        it.url = urljoin(url, it.url)
    if urlsplit(it.url).hostname != urlsplit(url).hostname:
        it.url = url                                   # boshqa saytga ko'rsatgan "url" ga ishonmaymiz
    it.name = clean_text(obj.get("name", ""), 300)
    it.brand = _name_of(obj.get("brand"))
    it.manufacturer = _name_of(obj.get("manufacturer"))
    it.sku = clean_text(obj.get("sku", ""), 80)
    it.mpn = clean_text(obj.get("mpn", ""), 80)
    for k in ("gtin14", "gtin13", "gtin12", "gtin8", "gtin"):
        g = re.sub(r"\D", "", clean_text(obj.get(k, ""), 40))
        if len(g) in (8, 12, 13, 14):
            it.gtin = g
            break
    it.model = _name_of(obj.get("model"))
    it.color = clean_text(obj.get("color", ""), 60)
    it.category = _name_of(obj.get("category"))
    it.description = clean_text(obj.get("description", ""), MAX_DESC_CHARS)
    size = obj.get("size")
    it.size_text = _name_of(size) if isinstance(size, (dict, list)) else clean_text(size or "", 80)
    if it.size_text:
        it.set_field("olcham", it.size_text, "size", hint)
    if obj.get("material"):
        it.set_field("material", _name_of(obj["material"]), "material", hint)
    if obj.get("countryOfOrigin") or obj.get("countryOfAssembly"):
        name, uz, ru = _country(obj.get("countryOfOrigin") or obj.get("countryOfAssembly"))
        it.set_field("mamlakat", name, "countryOfOrigin", hint, uz, ru)
    if it.manufacturer:
        it.set_field("ishlab_chiqaruvchi", it.manufacturer, "manufacturer", hint)
    w, unit = _qv(obj.get("weight"))
    if w:
        it.set_field("ogirlik", f"{w} {unit}".strip(), "weight", hint)
    dims = [(k, *_qv(obj.get(k))) for k in ("width", "height", "depth")]
    dims = [(k, v, u) for k, v, u in dims if v]
    if dims:
        units = {u for _k, _v, u in dims}
        txt = (" x ".join(v for _k, v, _u in dims) + (f" {units.pop()}" if len(units) == 1 else "")) \
            if len(units) <= 1 else "; ".join(f"{k} {v} {u}".strip() for k, v, u in dims)
        it.set_field("olcham", txt.strip(), "dimensions", hint)
    props = obj.get("additionalProperty") or []
    for p in (props if isinstance(props, list) else [props]):
        if not isinstance(p, dict):
            continue
        label = clean_text(p.get("name", ""), 120)
        val = p.get("value")
        if isinstance(val, dict):
            val = val.get("name") or val.get("value")
        val = clean_text(val if val is not None else "")
        unit = clean_text(p.get("unitText", ""), 20) or _UNIT_CODES.get(str(p.get("unitCode", "")).upper(), "")
        if unit and re.fullmatch(r"[\d.,\s\-–x×]+", val or ""):
            val = f"{val} {unit}"
        _apply_pair(it, label, val, hint)
    return it


# ══ Jadval / qator ═══════════════════════════════════════════════════════════════════════════════════════════════
def _split_unit(label: str) -> tuple[str, str]:
    """'Вес, кг' -> ('Вес', 'кг'); 'Diametr (mm)' -> ('Diametr', 'mm')."""
    m = re.match(r"^(.*?)\s*(?:,\s*|\(\s*)([^\s,()]{1,8})\s*\)?\s*$", label)
    if m and m.group(1).strip() and detect_lang(m.group(2)) == "neutral":
        return m.group(1).strip(), m.group(2)
    return label.strip(), ""


def _apply_pair(it: ExtractedItem, label: str, value: str, hint: str, extra: bool = True) -> bool:
    """Bitta "nom: qiymat" juftligi -> fakt / identifikator / extra. Fakt yoki id bo'lsa True."""
    label, value = clean_text(label, 120), clean_text(value)
    if not label or not value or len(label) > 60:
        return False
    base, unit = _split_unit(label)
    if unit and re.fullmatch(r"[\d.,\s\-–x×]+", value):
        value = f"{value} {unit}"
    kind, name = classify_label(base)
    if kind == "field":
        it.set_field(name, value, base, hint)
        return True
    if kind == "id":
        if name == "gtin":
            g = re.sub(r"\D", "", value)
            if len(g) in (8, 12, 13, 14) and not it.gtin:
                it.gtin = g
        elif name == "brand" and not it.brand:
            it.brand = clean_text(value, 80)
        elif name == "sku" and not it.sku:
            it.sku = clean_text(value, 80)
        elif name == "model" and not it.model:
            it.model = clean_text(value, 80)
        elif name == "color" and not it.color:
            it.color = clean_text(value, 60)
        elif name == "grade" and not it.grade:
            it.grade = clean_text(value, 40)
        return True
    if extra and len(it.extra) < MAX_EXTRA and base not in it.extra and not _DROP_LABELS.search(base):
        it.extra[base] = value
    return False


def _abs_url(base: str, href: str) -> str:
    href = (href or "").strip()
    if not href or href.startswith(("javascript:", "mailto:", "tel:", "data:", "#")):
        return ""
    try:
        u = urljoin(base, href)
        p = urlsplit(u)
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.hostname:
        return ""
    return urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))


def sitemap_urls(xml: str, limit: int = 50_000) -> tuple[list[str], list[str]]:
    """(sahifalar, ichki sitemaplar). <sitemapindex> bo'lsa <loc> lar — sitemaplar."""
    locs = [htmlmod.unescape(m.strip()) for m in re.findall(r"<loc>\s*(.*?)\s*</loc>", xml, re.I | re.S)][:limit]
    locs = [u for u in locs if u.startswith(("http://", "https://"))]
    if re.search(r"<sitemapindex[\s>]", xml, re.I):
        return [], locs
    return locs, []


# ══ Asosiy ═══════════════════════════════════════════════════════════════════════════════════════════════════════
def extract(html: str, url: str, parser: str = "jsonld", lang_hint: str = "") -> Page:
    pp = _PageParser()
    try:
        pp.feed(html or "")
        pp.close()
    except Exception:                                   # buzilgan HTML — nima yig'ilgan bo'lsa shu
        pass
    base = _abs_url(url, pp.base) or url if pp.base else url
    hint = pp.lang if pp.lang in ("uz", "ru", "en") else lang_hint
    links: list[str] = []
    datasheets: list[str] = []
    seen: set[str] = set()
    for href, text in pp.links:
        u = _abs_url(base, href)
        if not u or u in seen:
            continue
        seen.add(u)
        if urlsplit(u).path.lower().endswith(".pdf"):
            if _PDF_HINTS.search(text) or _PDF_HINTS.search(u) or parser == "pdf-link":
                datasheets.append(u)
        else:
            links.append(u)
    page = Page(url=url, items=[], links=links, datasheets=datasheets[:20], lang=hint, title=pp.title)

    # 1) JSON-LD
    items: list[ExtractedItem] = []
    for block in pp.jsonld:
        try:
            data = _loads_lenient(block)
        except ValueError:
            page.jsonld_errors += 1
            continue
        for obj in _walk(data):
            types = _types(obj)
            if not types & _PRODUCT_TYPES:
                continue
            if "productgroup" in types and obj.get("hasVariant"):
                continue                                 # variantlarning o'zi alohida Product sifatida keladi
            it = _item_from_jsonld(obj, url, hint)
            if it.name or it.sku or it.gtin:
                items.append(it)
    # 2) microdata
    if not items and pp.microdata_product and pp.itemprops:
        it = ExtractedItem(url=url, method="microdata", lang=hint)
        for prop, val in pp.itemprops:
            val = clean_text(val)
            if prop == "name" and not it.name:
                it.name = clean_text(val, 300)
            elif prop == "brand" and not it.brand:
                it.brand = clean_text(val, 80)
            elif prop in ("sku", "mpn", "model", "color") and not getattr(it, prop):
                setattr(it, prop, clean_text(val, 80))
            elif prop.startswith("gtin") and not it.gtin:
                g = re.sub(r"\D", "", val)
                it.gtin = g if len(g) in (8, 12, 13, 14) else ""
            elif prop == "description" and not it.description:
                it.description = clean_text(val, MAX_DESC_CHARS)
            elif prop == "material":
                it.set_field("material", val, "material", hint)
            elif prop == "countryoforigin":
                name, uz, ru = _country(val)
                it.set_field("mamlakat", name, "countryOfOrigin", hint, uz, ru)
            elif prop == "manufacturer":
                it.manufacturer = it.manufacturer or clean_text(val, 120)
                it.set_field("ishlab_chiqaruvchi", val, "manufacturer", hint)
            elif prop == "weight":
                it.set_field("ogirlik", val, "weight", hint)
        if it.name:
            items.append(it)
    # 3) jadval, <dl>, "nom: qiymat" qatorlari — faqat bitta mahsulotli sahifada
    pairs = list(pp.pairs)
    for line in pp.lines:
        m = _LINE_RE.match(line)
        if m and classify_label(_split_unit(m.group(1))[0])[0]:
            pairs.append((m.group(1), m.group(2)))
    if not items:
        meta = pp.meta
        it = ExtractedItem(url=url, method="meta", lang=hint)
        it.name = clean_text(meta.get("og:title") or pp.h1 or pp.title, 300)
        it.brand = clean_text(meta.get("product:brand") or meta.get("og:brand") or "", 80)
        it.sku = clean_text(meta.get("product:retailer_item_id") or meta.get("product:sku") or "", 80)
        g = re.sub(r"\D", "", meta.get("product:gtin") or meta.get("product:ean") or "")
        it.gtin = g if len(g) in (8, 12, 13, 14) else ""
        it.description = clean_text(meta.get("og:description") or meta.get("description") or "", MAX_DESC_CHARS)
        if pp.h1 and len(pp.h1) < len(it.name) and pp.h1 in it.name:
            it.name = pp.h1                                # og:title ichida sayt nomi ham bo'ladi
        probe = ExtractedItem(url=url, method="meta")
        for label, value in pairs:
            _apply_pair(probe, label, value, hint, extra=False)
        signal = ("product" in meta.get("og:type", "").lower() or any(k.startswith("product:") for k in meta)
                  or len(probe.fields) >= 2 or (parser == "pdf-link" and bool(datasheets)))
        if it.name and signal:
            items.append(it)
    if len(items) == 1:
        it = items[0]
        for label, value in pairs:
            _apply_pair(it, label, value, hint)
        if not it.fields.get("ishlab_chiqaruvchi") and it.manufacturer:
            it.set_field("ishlab_chiqaruvchi", it.manufacturer, "manufacturer", hint)
        it.datasheets = list(datasheets[:20])
    if parser == "table":
        items = [i for i in items if i.fields]
    elif parser == "pdf-link":
        items = [i for i in items if i.fields or i.datasheets]
    page.items = items
    return page
