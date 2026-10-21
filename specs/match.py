"""
Saytdan olingan mahsulotni OX katalogidagi mahsulotga bog'lash (oflayn, qo'ng'iroqdan tashqarida).

  CatalogMatcher(products) / CatalogMatcher.from_snapshot(snap)   — data/katalog.json "products" ro'yxati
  .match(item, source_brands=()) -> MatchResult(best, candidates, ambiguous)
  score(item, product, source_brands=()) -> (0..1, sabablar)

Baho (KATALOG_ARXITEKTURA.md §6.2: brend + model/artikul + o'lcham):
  - brend ikkala tomonda ma'lum va mos emas                    -> 0 (boshqa ishlab chiqaruvchining moli)
  - GTIN/shtrix-kod = katalogdagi barcode                       -> 0.97 (+brend 0.99)
  - artikul/mpn/model katalog sku'siga yoki nomidagi kodga teng  -> 0.80 + brend 0.07 + o'lcham 0.05 + nom 0.03
  - faqat nom o'xshashligi (rapidfuzz) + brend + o'lcham          -> ko'pi bilan 0.80 (kodsiz avto-tasdiq yo'q)
  - o'lcham ziddiyati (20 mm va 25 mm, M400 va M500)           -> ko'pi bilan 0.50
  - brend noma'lum (GTIN mosligisiz)                            -> ko'pi bilan 0.84
  - ikki nomzod 0.03 dan yaqin                                  -> ambiguous (faqat odam hal qiladi)
AUTO_THRESHOLD = 0.85 — faqat manbada auto_approve yoqilgan bo'lsa (standart o'chiq) avto-tasdiq; qolgani navbatga.

Normallashtirish: sunop.katalog.normalize (W2) bo'lsa o'sha, bo'lmasa shu fayldagi basic_normalize.
O'lcham tokenlari har doim basic_normalize'dan (natija barqaror bo'lsin).
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache

from rapidfuzz import fuzz

from .extract import ExtractedItem

try:                                                    # W2 moduli (bo'lmasa — o'zimizniki)
    from sunop.katalog import normalize as _katalog_normalize
except Exception:                                       # ImportError yoki modul hali tayyor emas
    _katalog_normalize = None

AUTO_THRESHOLD = 0.85
AMBIGUOUS_GAP = 0.03
MAX_CANDIDATES = 400

_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z", "и": "i", "й": "y",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "ў": "o'", "қ": "q", "ғ": "g'", "ҳ": "h", "є": "e", "і": "i", "ї": "i",
}
_UNITS = {"mm": "mm", "millimetr": "mm", "millimetrli": "mm", "sm": "sm", "cm": "sm", "santimetr": "sm",
          "m": "m", "metr": "m", "metrli": "m", "kg": "kg", "kilogramm": "kg", "kilo": "kg", "gr": "g", "g": "g",
          "gramm": "g", "l": "l", "litr": "l", "litrli": "l", "ml": "ml", "m2": "m2", "m3": "m3", "mkm": "mkm",
          "bar": "bar", "mpa": "mpa", "vt": "w", "w": "w", "kvt": "kw", "kw": "kw", "v": "v", "dyuym": "dyuym",
          "t": "t", "tonna": "t"}
_UNIT_RX = "|".join(sorted(_UNITS, key=len, reverse=True))
_NUM = r"\d+(?:\.\d+)?"
_DIM_RE = re.compile(rf"(?<![\w.])({_NUM}(?:\s*[x\*]\s*{_NUM})+)\s*({_UNIT_RX})?(?![\w'])")
_QTY_RE = re.compile(rf"(?<![\w.])({_NUM})\s*({_UNIT_RX})(?![\w'])")
_GRADE_RE = re.compile(r"(?<![\w.])(m|pn|sdr|dn|sn|b|w|f)\s*-?\s*(\d{2,4})(?![\w.])")
_LEGAL = {"ooo", "mchj", "aj", "xk", "qk", "llc", "ltd", "jsc", "ojsc", "oao", "zao", "pao", "ao", "gmbh", "inc",
          "co", "corp", "plc", "sa", "spa", "ip", "chp", "xususiy", "korxona", "kompaniya", "kompaniyasi", "zavod",
          "zavodi", "group", "grupp", "company", "the"}


def basic_normalize(text: str) -> str:
    """Kichik harf, kirill -> lotin, apostroflar, o'nlik vergul -> nuqta, '20х3,4мм' -> '20x3.4 mm'."""
    t = (text or "").lower()
    for ch in "ʻʼ’‘`´ʹ′":
        t = t.replace(ch, "'")
    t = "".join(_CYR.get(c, c) for c in t)
    t = re.sub(r"(?<=\d),(?=\d)", ".", t)
    t = re.sub(r"(?<=\d)\s*[x×\*]\s*(?=\d)", "x", t)
    t = re.sub(r"(?<=\d)(?=[a-z])(?!x\d)", " ", t)          # '20mm' -> '20 mm'; 'pn20', 'm500', '20x3.4' qoladi
    t = re.sub(r"[^\w\s'.]", " ", t)
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)
    return re.sub(r"\s+", " ", t).strip()


@lru_cache(maxsize=200_000)
def normalize(text: str) -> str:
    if _katalog_normalize is not None:
        try:
            out = _katalog_normalize(text or "")
            if isinstance(out, str):
                return out
        except Exception:
            pass
    return basic_normalize(text)


def size_tokens(text: str) -> dict[str, set[str]]:
    """{'mm': {'20', '3.4'}, 'dim': {'20x3.4'}, 'g_m': {'500'} (marka), 'g_pn': {'20'}, 'kg': {'50'}}."""
    return {k: set(v) for k, v in _size_tokens(text or "")}


@lru_cache(maxsize=200_000)
def _size_tokens(text: str) -> tuple[tuple[str, frozenset], ...]:
    """Kesh uchun o'zgarmas shakl (bir mahsulot nomi minglab nomzod bilan solishtiriladi)."""
    t = basic_normalize(text)
    out: dict[str, set[str]] = {}

    def add(kind: str, val: str) -> None:
        val = val.rstrip("0").rstrip(".") if "." in val else val
        out.setdefault(kind, set()).add(val)

    for m in _DIM_RE.finditer(t):
        parts = re.split(r"\s*[x\*]\s*", m.group(1))
        add("dim", "x".join(p.rstrip("0").rstrip(".") if "." in p else p for p in parts))
        if m.group(2):
            for p in parts:
                add(_UNITS[m.group(2)], p)
    t2 = _DIM_RE.sub(" ", t)
    for m in _QTY_RE.finditer(t2):
        add(_UNITS[m.group(2)], m.group(1))
    for m in _GRADE_RE.finditer(t):
        add("g_" + m.group(1), m.group(2))
    return tuple(sorted((k, frozenset(v)) for k, v in out.items()))


def _size_cmp(a: dict[str, set[str]], b: dict[str, set[str]]) -> int:
    """1 — mos (umumiy tur bo'yicha kesishma bor, ziddiyat yo'q), -1 — ziddiyat, 0 — solishtirib bo'lmaydi."""
    common = set(a) & set(b)
    if not common:
        return 0
    if any(not (a[k] & b[k]) for k in common):
        return -1
    return 1


def _code(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", basic_normalize(text).upper())


def _gtin(text) -> str:
    d = re.sub(r"\D", "", str(text or ""))
    return d.zfill(14) if len(d) in (8, 12, 13, 14) else ""


@lru_cache(maxsize=50_000)
def _brand_key(text: str) -> str:
    toks = [w for w in re.findall(r"[\w']+", normalize(text).replace("'", "")) if w not in _LEGAL]
    return "".join(toks)


@lru_cache(maxsize=200_000)
def _name_joins(text: str, n: int = 3) -> frozenset[str]:
    """Nomdagi so'zlar va 2-3 qo'shni so'z birikmasi (yopishtirib) — brend/kod qidirish uchun."""
    toks = [re.sub(r"[^\w]", "", w).lower() for w in normalize(text).replace("'", "").split()]
    toks = [w for w in toks if w]
    out = set(toks)
    for k in range(2, n + 1):
        out |= {"".join(toks[i:i + k]) for i in range(len(toks) - k + 1)}
    return frozenset(out)


def _is_code(c: str) -> bool:
    """Artikulga o'xshash: raqam bor, 4+ belgi (faqat raqam bo'lsa 5+), o'lcham ('20X34') emas."""
    if len(c) < 4 or not re.search(r"\d", c) or re.fullmatch(r"\d+(X\d+)+", c):
        return False
    return not (c.isdigit() and len(c) < 5)


@lru_cache(maxsize=200_000)
def _codes_in_name(text: str) -> frozenset[str]:
    return frozenset(c for c in (_code(w) for w in re.split(r"[\s,;/()]+", text or "")) if _is_code(c))


@dataclass(frozen=True)
class Match:
    product_id: str
    score: float
    reasons: tuple[str, ...]
    name: str = ""

    def to_dict(self) -> dict:
        return {"product_id": self.product_id, "score": round(self.score, 3), "reasons": list(self.reasons),
                "name": self.name}


@dataclass
class MatchResult:
    best: Match | None
    candidates: list[Match] = field(default_factory=list)
    ambiguous: bool = False

    def auto_ok(self, threshold: float = AUTO_THRESHOLD) -> bool:
        return bool(self.best and self.best.score >= threshold and not self.ambiguous)


def _product_names(p: dict) -> list[str]:
    return [n for n in (p.get("name"), p.get("name_ru"), p.get("name_uz")) if n]


def item_codes(item: ExtractedItem) -> set[str]:
    return {c for c in (_code(x) for x in (item.sku, item.mpn, item.model) if x) if _is_code(c)}


def item_sizes(item: ExtractedItem) -> dict[str, set[str]]:
    olcham = item.fields.get("olcham")
    text = " ".join(x for x in (item.name, item.size_text, item.grade, olcham.value if olcham else "") if x)
    return size_tokens(text)


def score(item: ExtractedItem, product: dict, source_brands=()) -> tuple[float, tuple]:
    """Bitta juftlik bahosi (0..1) va sabablar (dashboard'da ko'rsatiladi)."""
    reasons: list[str] = []
    names = _product_names(product)
    p_name_all = " ".join(names)
    item_brands = {k for k in (_brand_key(x) for x in (item.brand, item.manufacturer, *source_brands) if x) if k}
    p_brands = {k for k in (_brand_key(product.get(x) or "") for x in ("brand", "manufacturer")) if k}
    joins = _name_joins(p_name_all)
    brand_ok: bool | None = None
    if item_brands:
        if p_brands & item_brands or any(b in joins for b in item_brands):
            brand_ok = True
        elif p_brands:
            brand_ok = False
    if brand_ok is False:
        return 0.0, ("brend_mos_emas",)
    if brand_ok:
        reasons.append("brend")
    g_item, g_prod = _gtin(item.gtin), _gtin(product.get("barcode"))
    codes = item_codes(item)
    p_codes = set(_codes_in_name(p_name_all))
    if product.get("sku"):
        c = _code(product["sku"])
        if c:
            p_codes.add(c)
    code_match = bool(codes & p_codes)
    sizes_a = item_sizes(item)
    sizes_b = size_tokens(" ".join([p_name_all, product.get("size_text") or ""]))
    size = _size_cmp(sizes_a, sizes_b)
    sim = 0.0
    if item.name and names:
        n_item = normalize(item.name)
        sim = max(fuzz.token_set_ratio(n_item, normalize(n)) for n in names) / 100.0
    if g_item and g_prod and g_item == g_prod:
        s = 0.99 if brand_ok else 0.97
        reasons.append("gtin")
    else:
        if code_match:
            s = 0.80 + (0.07 if brand_ok else 0) + (0.05 if size == 1 else 0) + (0.03 if sim >= 0.6 else 0)
            reasons.append("kod")
        else:
            s = min(0.80, 0.55 * sim + (0.15 if brand_ok else 0) + (0.10 if size == 1 else 0))
        if g_item and g_prod:
            s = min(s, 0.60)
            reasons.append("gtin_farq")
        if brand_ok is None:
            s = min(s, 0.84)
            reasons.append("brend_nomalum")
    if size == 1:
        reasons.append("olcham")
    elif size == -1:
        s = min(s, 0.50)
        reasons.append("olcham_ziddiyat")
    reasons.append(f"nom={sim:.2f}")
    return round(max(0.0, min(1.0, s)), 3), tuple(reasons)


class CatalogMatcher:
    def __init__(self, products: list[dict]):
        self.products = [p for p in products if isinstance(p, dict) and p.get("id")]
        self._by_id = {str(p["id"]): p for p in self.products}
        self._by_gtin: dict[str, list[str]] = {}
        self._by_code: dict[str, list[str]] = {}
        self._by_brand: dict[str, list[str]] = {}
        self._by_token: dict[str, list[str]] = {}
        for p in self.products:
            pid = str(p["id"])
            g = _gtin(p.get("barcode"))
            if g:
                self._by_gtin.setdefault(g, []).append(pid)
            codes = set(_codes_in_name(" ".join(_product_names(p))))
            if p.get("sku"):
                codes.add(_code(p["sku"]))
            for c in codes:
                if c:
                    self._by_code.setdefault(c, []).append(pid)
            for k in {_brand_key(p.get(x) or "") for x in ("brand", "manufacturer")}:
                if k:
                    self._by_brand.setdefault(k, []).append(pid)
            for w in set(basic_normalize(" ".join(_product_names(p))).split()):
                if len(w) >= 3 and not w[0].isdigit():
                    self._by_token.setdefault(w, []).append(pid)

    @classmethod
    def from_snapshot(cls, snap: dict | None) -> "CatalogMatcher":
        return cls(list((snap or {}).get("products") or []))

    def get(self, product_id: str) -> dict | None:
        return self._by_id.get(str(product_id))

    def resolve(self, ref: str) -> str | None:
        """Qo'lda CSV uchun: 'ox:123', '123', sku yoki shtrix-kod -> mahsulot id (bitta bo'lsa)."""
        ref = (ref or "").strip()
        if not ref:
            return None
        for cand in (ref, f"ox:{ref}" if not ref.startswith("ox:") else ref):
            if cand in self._by_id:
                return cand
        hits = {str(p["id"]) for p in self.products if p.get("sku") and str(p["sku"]).strip().lower() == ref.lower()}
        if not hits and _gtin(ref):
            hits = set(self._by_gtin.get(_gtin(ref), []))
        return hits.pop() if len(hits) == 1 else None

    def _candidates(self, item: ExtractedItem, source_brands=()) -> list[str]:
        ids: dict[str, None] = {}
        g = _gtin(item.gtin)
        for pid in self._by_gtin.get(g, []) if g else []:
            ids[pid] = None
        for c in item_codes(item):
            for pid in self._by_code.get(c, []):
                ids[pid] = None
        brand_hit = False
        for b in {_brand_key(x) for x in (item.brand, item.manufacturer, *source_brands) if x}:
            if b and b in self._by_brand:
                brand_hit = True
                for pid in self._by_brand[b]:
                    ids[pid] = None
            for pid in self._by_token.get(b, []) if b else []:     # brend maydoni bo'sh, lekin nomida bor
                brand_hit = True
                ids[pid] = None
        if not brand_hit:                               # brend katalogda yo'q — nomdagi so'zlar bo'yicha
            counts: dict[str, int] = {}
            for w in set(basic_normalize(item.name).split()):
                for pid in self._by_token.get(w, []):
                    counts[pid] = counts.get(pid, 0) + 1
            for pid, _n in sorted(counts.items(), key=lambda kv: -kv[1])[:MAX_CANDIDATES]:
                ids[pid] = None
        return list(ids)[: MAX_CANDIDATES * 2]

    def match(self, item: ExtractedItem, source_brands=(), limit: int = 5) -> MatchResult:
        scored: list[Match] = []
        for pid in self._candidates(item, source_brands):
            p = self._by_id[pid]
            s, why = score(item, p, source_brands)
            if s > 0:
                scored.append(Match(pid, s, why, str(p.get("name") or "")))
        scored.sort(key=lambda m: (-m.score, m.product_id))
        top = scored[:limit]
        if not top:
            return MatchResult(best=None, candidates=[], ambiguous=False)
        ambiguous = len(top) > 1 and top[1].score >= 0.5 and top[0].score - top[1].score < AMBIGUOUS_GAP
        return MatchResult(best=top[0], candidates=top, ambiguous=ambiguous)
