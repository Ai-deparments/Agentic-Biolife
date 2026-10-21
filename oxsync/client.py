"""
OX-system API (rasmiy kompaniya tokeni bilan, faqat o'qish): mahsulot variatsiyalari, lokatsiya bo'yicha qoldiq, narx.

Kirish: Sozlamalar -> "API token" -> .env dagi OX_API_TOKEN; so'rov sarlavhasi "Authorization: Bearer <token>",
manzil OX_BASE_URL (https://<subdomen>.ox-sys.com). Login-parol bilan kirish YO'Q (oferta 7.1.3). Mahsulot
endpoint'lari OX bilan hali tasdiqlanmagan (TEXNIK_TOPILMALAR.md §2), shuning uchun yo'llar, sahifa parametrlari va
javob shakli sozlanadi va himoyaviy o'qiladi.

  cfg = OxConfig.from_env()
  res = await fetch_all(cfg)        # FetchResult(products, warnings, reported_total, requests)

Xatolar: 401/402/403 -> OxAuthError (qayta urinilmaydi: token bloklanmasin); 429/5xx va tarmoq -> backoff bilan
qayta urinish (Retry-After hisobga olinadi); boshqa 4xx, JSON emas, yo'naltirish (login sahifasi) -> OxError;
sahifalash buzilgan yoki OX aytgan jamidan kam kelgan -> OxPartialError. Token hech qachon logga yozilmaydi.
"""

import asyncio
import os
import random
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from .locations import LocationMatcher, parse_location_map
from .models import Product, compact, currency_of, num, parse_dt, sold_by_of, text, unit_of

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class OxError(Exception):
    """OX bilan ishlashdagi xato: sinxron xato bilan tugaydi, eski ma'lumot saqlanadi."""


class OxAuthError(OxError):
    """401/402/403: token noto'g'ri, muddati o'tgan, obuna to'lanmagan yoki ruxsat yo'q."""


class OxConfigError(OxError):
    """Sozlama yetishmaydi yoki xavfli (masalan token http:// orqali tashqi serverga)."""


class OxPartialError(OxError):
    """Ro'yxat to'liq kelmadi (sahifalash buzilgan yoki OX aytgan jamidan kam)."""


def _env(env, name, default=""):
    return str(env.get(name, default) or default).strip().strip('"').strip("'")


def _int(env, name, default):
    try:
        return int(_env(env, name, str(default)))
    except ValueError:
        return default


def _float(env, name, default):
    try:
        return float(_env(env, name, str(default)).replace(",", "."))
    except ValueError:
        return default


@dataclass(frozen=True)
class OxConfig:
    base_url: str
    token: str = field(repr=False)
    location_map: dict = field(default_factory=dict)
    variations_path: str = "/variations"
    locations_path: str = "/locations"
    price_lists_path: str = "/price-lists"
    categories_path: str = "/categories"
    brands_path: str = "/brands"
    page_param: str = "page"
    size_param: str = "size"
    page_start: int = 1                 # OX sahifasi 0 dan yoki 1 dan [?] OX bilan tasdiqlanadi
    page_size: int = 200
    also_without_stock: bool = True     # qoldig'i 0 mahsulot ham kelsin (aks holda "sotmaymiz" bo'lib qoladi)
    timeout: float = 30.0
    max_retries: int = 4
    backoff_base: float = 1.0
    backoff_max: float = 30.0
    max_pages: int = 2000               # cheksiz sikldan himoya (200 x 2000 = 400 000 qator)
    min_total_ratio: float = 0.9        # OX "jami N" desa va N*0.9 dan kam kelsa — to'liq emas
    retail_price_list: str = ""         # narx ro'yxati id (bo'sh — nomidan: розница/chakana/retail)
    wholesale_price_list: str = ""      # (bo'sh — nomidan: опт/ulgurji/wholesale)

    @classmethod
    def from_env(cls, env=None) -> "OxConfig":
        env = os.environ if env is None else env
        return cls(
            base_url=_env(env, "OX_BASE_URL"),
            token=_env(env, "OX_API_TOKEN"),
            location_map=parse_location_map(_env(env, "OX_LOCATION_MAP")),
            variations_path=_env(env, "OX_PATH_VARIATIONS", "/variations"),
            locations_path=_env(env, "OX_PATH_LOCATIONS", "/locations"),
            price_lists_path=_env(env, "OX_PATH_PRICE_LISTS", "/price-lists"),
            categories_path=_env(env, "OX_PATH_CATEGORIES", "/categories"),
            brands_path=_env(env, "OX_PATH_BRANDS", "/brands"),
            page_start=_int(env, "OX_PAGE_START", 1),
            page_size=max(1, _int(env, "OX_PAGE_SIZE", 200)),
            timeout=_float(env, "OX_TIMEOUT", 30.0),
            max_retries=max(0, _int(env, "OX_MAX_RETRIES", 4)),
            retail_price_list=_env(env, "OX_PRICE_LIST_RETAIL"),
            wholesale_price_list=_env(env, "OX_PRICE_LIST_WHOLESALE"),
        )

    def check(self) -> None:
        if not self.base_url:
            raise OxConfigError("OX_BASE_URL bo'sh (https://<subdomen>.ox-sys.com)")
        if not self.token:
            raise OxConfigError("OX_API_TOKEN bo'sh (OX: Sozlamalar -> API token)")
        u = urlsplit(self.base_url)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise OxConfigError("OX_BASE_URL noto'g'ri (https://<subdomen>.ox-sys.com kutiladi)")
        if u.scheme != "https" and u.hostname not in LOCAL_HOSTS:
            raise OxConfigError("OX_BASE_URL https bo'lishi kerak: token ochiq kanalda yuborilmaydi")


@dataclass
class FetchResult:
    products: list
    warnings: list = field(default_factory=list)
    reported_total: int | None = None
    requests: int = 0
    ox_locations: dict = field(default_factory=dict)       # OX lokatsiya id -> nomi (log uchun)


# ── Javob shaklini himoyaviy o'qish ──
_ROW_KEYS = ("data", "items", "content", "results", "rows", "list", "variations", "records")
_TOTAL_KEYS = ("total", "totalCount", "total_count", "totalElements", "total_elements", "totalItems", "total_items")
_PAGES_KEYS = ("totalPages", "total_pages", "pageCount", "page_count", "lastPage", "last_page")
_META_KEYS = ("meta", "pagination", "page", "paging", "pageable")
_ID_KEYS = ("id", "variationId", "variation_id", "variantId")


def row_id(row: dict):
    for k in _ID_KEYS:
        v = row.get(k)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return None


def _as_int(v):
    n = num(v)
    return int(n) if n is not None and n >= 0 else None


def _find_rows(d: dict):
    """(qatorlar, ular turgan obyekt): {"items": [...]} yoki {"data": {"items": [...]}}."""
    for k in _ROW_KEYS:
        v = d.get(k)
        if isinstance(v, list):
            return v, d
    for k in _ROW_KEYS:
        v = d.get(k)
        if isinstance(v, dict):
            rows, holder = _find_rows(v)
            if rows is not None:
                return rows, holder
    return None, None


def unwrap(data):
    """Sahifa javobi -> (qatorlar, jami, oxirgi_sahifami, sahifalar_soni). Ro'yxat yoki {"items": [...], ...}.
    "count" ataylab o'qilmaydi: ko'p API'da bu shu sahifadagi son, jami emas (to'liq emas ro'yxat o'tib ketmasin)."""
    if isinstance(data, list):
        return data, None, None, None
    if not isinstance(data, dict):
        raise OxError("javob shakli tanilmadi (ro'yxat ham, obyekt ham emas)")
    rows, holder = _find_rows(data)
    if rows is None:
        raise OxError("javobda mahsulotlar ro'yxati topilmadi (items/data/content)")
    scopes = []
    for s in ((holder, data) if holder is not data else (data,)):
        scopes.append(s)
        scopes += [s[m] for m in _META_KEYS if isinstance(s.get(m), dict)]
    total = pages = last = None
    for s in scopes:
        for k in _TOTAL_KEYS:
            if total is None and k in s:
                total = _as_int(s[k])
        for k in _PAGES_KEYS:
            if pages is None and k in s and not isinstance(s[k], bool):
                pages = _as_int(s[k])
        if last is None:
            for k in ("last", "isLast", "is_last", "lastPage"):
                if isinstance(s.get(k), bool):
                    last = s[k]
                    break
        if last is None:
            for k in ("hasNext", "has_next", "hasMore", "has_more"):
                if isinstance(s.get(k), bool):
                    last = not s[k]
                    break
    return rows, total, last, pages


def _pick(d: dict, used: set, *keys):
    """Birinchi bo'sh bo'lmagan qiymat; ishlatilgan kalit raw ga tushmaydi."""
    for k in keys:
        if k in d:
            used.add(k)
            v = d[k]
            if v is not None and v != "" and v != [] and v != {}:
                return v
    return None


def _named(v, lookup: dict | None = None):
    """{"id": 5, "name": "Трубы"} / "Трубы" / 5 (+ /categories) -> 'Трубы'."""
    if isinstance(v, dict):
        n = text(v.get("name") or v.get("title") or v.get("nameRu") or v.get("name_ru") or v.get("value"))
        if n:
            return n
        v = v.get("id")
    if v is None:
        return None
    if lookup is not None and str(v) in lookup:
        return lookup[str(v)]
    t = text(v)
    if lookup is not None and t is not None and t.isdigit():
        return None                 # id bor, lekin nomi topilmadi — raqamni nom deb aytmaymiz
    return t


_COLOR_KEYS = {"tsvet", "rang", "color", "colour", "rangi"}
_SIZE_KEYS = {"razmer", "olcham", "size", "diametr", "diameter", "dlina", "uzunlik", "tolshina", "qalinlik"}
_RETAIL_WORDS = ("rozn", "chakana", "retail", "osnov", "asosiy", "sotuv", "prodaj")
_WHOLESALE_WORDS = ("opt", "ulgurji", "wholesale", "diler", "dealer")


def _props(v):
    """properties: [{"name": "Цвет", "value": "белый"}] yoki {"Цвет": "белый"} -> [(nom, qiymat)]."""
    out = []
    if isinstance(v, dict):
        for k, val in v.items():
            out.append((k, val))
    elif isinstance(v, list):
        for p in v:
            if isinstance(p, dict):
                name = p.get("name") or p.get("key") or p.get("attribute") or p.get("title") or p.get("property")
                if isinstance(name, dict):
                    name = name.get("name")
                val = p.get("value") if "value" in p else p.get("val", p.get("option"))
                if isinstance(val, dict):
                    val = val.get("name") or val.get("value")
                if name is not None:
                    out.append((name, val))
    return out


class _Ctx:
    def __init__(self, cfg: OxConfig, ox_locations, categories, brands, price_lists):
        self.cfg = cfg
        self.matcher = LocationMatcher(cfg.location_map, use_defaults=False)
        self.ox_locations = ox_locations
        self.categories = categories
        self.brands = brands
        self.wholesale_id = cfg.wholesale_price_list or self._find_list(price_lists, _WHOLESALE_WORDS)
        # chakana ro'yxat nomida ulgurji so'zi bo'lmasin ("Ulgurji sotuv" chakana narx deb aytilmasin)
        self.retail_id = cfg.retail_price_list or self._find_list(price_lists, _RETAIL_WORDS, _WHOLESALE_WORDS)
        self.unmapped: dict[str, float] = {}

    @staticmethod
    def _find_list(price_lists: dict, words, exclude=()) -> str:
        for pid, name in price_lists.items():
            k = compact(name)
            if any(w in k for w in words) and not any(w in k for w in exclude):
                return pid
        return ""

    def location_code(self, loc_id, loc_name=None) -> str | None:
        name = loc_name
        if not name and loc_id is not None:
            name = self.ox_locations.get(str(loc_id))
        return self.matcher.by_ox_id(loc_id, name)


def _stock_entries(v):
    """stocks: [{"locationId": 1, "quantity": 5}] yoki {"1": 5} -> [(loc_id, loc_name, qty, reserved)]."""
    out = []
    if isinstance(v, dict):
        for k, val in v.items():
            if isinstance(val, dict):
                out.append((k, None, num(val.get("quantity", val.get("qty"))), num(val.get("reserved"))))
            else:
                out.append((k, None, num(val), None))
    elif isinstance(v, list):
        for s in v:
            if not isinstance(s, dict):
                continue
            loc = s.get("locationId", s.get("location_id", s.get("warehouseId", s.get("storeId", s.get("location")))))
            name = None
            if isinstance(loc, dict):
                name = text(loc.get("name") or loc.get("title"))
                loc = loc.get("id")
            name = name or text(s.get("locationName") or s.get("location_name"))
            qty = None
            for k in ("quantity", "qty", "available", "balance", "remain", "count"):   # "amount" — ko'pincha pul
                if k in s:
                    qty = num(s[k])
                    break
            res = None
            for k in ("reserved", "reserve", "reservedQuantity", "reserved_quantity"):
                if k in s:
                    res = num(s[k])
                    break
            out.append((loc, name, qty, res))
    return out


def product_from_ox(row: dict, ctx: _Ctx) -> Product | None:
    """Bitta variatsiya (OX JSON) -> Product. id yoki nom bo'lmasa None."""
    used: set = set()
    ox_id = text(_pick(row, used, *_ID_KEYS), 120)
    product = row.get("product") if isinstance(row.get("product"), dict) else {}
    if product:
        used.add("product")
    name = text(_pick(row, used, "name", "fullName", "full_name", "title", "productName", "product_name"))
    name = name or text(product.get("name") or product.get("title"))
    if not ox_id or not name:
        return None
    p = Product(ox_id=ox_id, name=name)
    p.sku = text(_pick(row, used, "sku", "article", "artikul", "vendorCode", "vendor_code", "code"), 120)
    bc = _pick(row, used, "barcode", "barCode", "bar_code", "ean", "barcodes")
    if isinstance(bc, list):
        bc = next((b for b in bc if text(b)), None)
        if isinstance(bc, dict):
            bc = bc.get("barcode") or bc.get("value")
    p.barcode = text(bc, 64)
    p.name_uz = text(_pick(row, used, "nameUz", "name_uz"))
    p.name_ru = text(_pick(row, used, "nameRu", "name_ru"))
    cat = _pick(row, used, "category", "categoryName", "category_name", "categoryId", "category_id")
    p.category = _named(cat if cat is not None else product.get("category", product.get("categoryId")),
                        ctx.categories)
    br = _pick(row, used, "brand", "brandName", "brand_name", "brandId", "brand_id")
    p.brand = _named(br if br is not None else product.get("brand", product.get("brandId")), ctx.brands)
    p.manufacturer = _named(_pick(row, used, "manufacturer", "producer", "manufacturerName", "manufacturer_name"), {})
    raw_unit = _pick(row, used, "unit", "unitName", "unit_name", "measureUnit", "measure_unit", "measurement", "uom")
    if raw_unit is None:
        raw_unit = product.get("unit")
    if isinstance(raw_unit, dict):
        raw_unit = raw_unit.get("shortName") or raw_unit.get("short_name") or raw_unit.get("name")
    p.unit = unit_of(raw_unit)
    p.sold_by = sold_by_of(p.unit, raw_unit)
    if _pick(row, used, "isWeight", "weighted", "byWeight", "is_weight") is True:
        p.sold_by = "weight"

    # Rang va o'lcham: to'g'ridan maydon yoki properties
    p.color = text(_pick(row, used, "color", "colour"))
    sizes = []
    direct_size = text(_pick(row, used, "size", "sizeText", "size_text"))
    if direct_size:
        sizes.append(direct_size)
    other_props = []
    for pname, pval in _props(_pick(row, used, "properties", "attributes", "options", "characteristics")):
        k = compact(pname)
        val = text(pval)
        if not val:
            continue
        if k in _COLOR_KEYS and not p.color:
            p.color = val
        elif k in _SIZE_KEYS:
            if val not in sizes:
                sizes.append(val)
        else:
            other_props.append({"name": text(pname), "value": val})
    p.size_text = ", ".join(sizes) if sizes else None

    # Narx: to'g'ridan, {"amount": ..} yoki narx ro'yxatlari bo'yicha
    cur = _pick(row, used, "currency", "currencyCode", "currency_code", "currencyName")
    price = _pick(row, used, "price", "retailPrice", "retail_price", "salePrice", "sale_price", "sellPrice")
    if isinstance(price, dict):
        cur = cur or price.get("currency") or price.get("currencyCode")
        price = price.get("amount", price.get("value", price.get("price")))
    p.price = num(price)
    p.price_wholesale = num(_pick(row, used, "wholesalePrice", "wholesale_price", "priceWholesale", "optPrice"))
    plist = _pick(row, used, "prices", "priceList", "price_list", "priceLists")
    if isinstance(plist, list):
        entries = []
        for e in plist:
            if not isinstance(e, dict):
                continue
            pid = e.get("priceListId", e.get("price_list_id", e.get("priceList", e.get("id"))))
            if isinstance(pid, dict):
                pid = pid.get("id")
            val = num(e.get("price", e.get("value", e.get("amount"))))
            entries.append((str(pid) if pid is not None else "", val, e.get("currency")))
        if p.price is None:
            hit = next((e for e in entries if ctx.retail_id and e[0] == ctx.retail_id), None)
            if hit is None and len(entries) == 1:
                hit = entries[0]
            if hit is not None:
                p.price = hit[1]
                cur = cur or hit[2]
        if p.price_wholesale is None and ctx.wholesale_id:
            hit = next((e for e in entries if e[0] == ctx.wholesale_id), None)
            if hit is not None:
                p.price_wholesale = hit[1]
    if isinstance(cur, dict):
        cur = cur.get("code") or cur.get("name") or cur.get("symbol")
    p.currency = currency_of(cur)

    # Faolmi: OX arxivlagan yoki o'chirgan bo'lsa — faol emas
    active = _pick(row, used, "active", "isActive", "is_active", "enabled")
    archived = _pick(row, used, "archived", "isArchived", "is_archived", "deleted", "isDeleted", "is_deleted")
    status = text(_pick(row, used, "status"), 40)
    p.active = not (active is False or archived is True
                    or (status or "").lower() in ("archived", "deleted", "inactive", "disabled"))

    # Qoldiq: OX lokatsiya id -> bizning kod (faqat OX_LOCATION_MAP bo'yicha)
    unmapped = {}
    for loc_id, loc_name, qty, res in _stock_entries(_pick(row, used, "stocks", "stock", "quantities", "balances",
                                                           "remains", "stockByLocation")):
        if qty is None:
            continue
        code = ctx.location_code(loc_id, loc_name)
        if code is None:
            k = str(loc_id if loc_id is not None else loc_name)
            unmapped[k] = (unmapped.get(k) or 0) + qty
            ctx.unmapped[k] = (ctx.unmapped.get(k) or 0) + 1
            continue
        p.stock[code] = (p.stock.get(code) or 0) + qty
        if res is not None:
            p.reserved[code] = (p.reserved.get(code) or 0) + res
    p.ox_updated_at = parse_dt(_pick(row, used, "updatedAt", "updated_at", "modifiedAt", "lastUpdated", "updated"))

    raw = {k: v for k, v in row.items() if k not in used}
    if other_props:
        raw["_properties"] = other_props
    if unmapped:
        raw["_unmapped_stock"] = unmapped
    if product:
        raw["_product"] = {k: v for k, v in product.items() if k not in ("name", "title")}
    p.raw = raw
    return p.finish()


class _Api:
    def __init__(self, http: httpx.AsyncClient, cfg: OxConfig, sleep):
        self.http, self.cfg, self.sleep = http, cfg, sleep
        self.requests = 0

    async def _wait(self, attempt: int, retry_after) -> None:
        delay = None
        if retry_after is not None:
            try:
                delay = max(0.0, float(str(retry_after).strip()))
            except ValueError:
                delay = None
        if delay is None:
            delay = self.cfg.backoff_base * (2 ** attempt) * (0.5 + random.random() / 2)
        await self.sleep(min(self.cfg.backoff_max, delay))

    async def get(self, path: str, params: dict | None = None):
        attempt = 0
        while True:
            self.requests += 1
            try:
                r = await self.http.get(path, params=params)
            except httpx.HTTPError as e:              # timeout, ulanish, protokol
                if attempt >= self.cfg.max_retries:
                    raise OxError(f"{path}: tarmoq xatosi ({type(e).__name__}), {attempt + 1} urinish") from None
                await self._wait(attempt, None)
                attempt += 1
                continue
            code = r.status_code
            if code in (401, 403):
                raise OxAuthError(f"{path}: HTTP {code} — API token noto'g'ri, muddati o'tgan yoki ruxsat yo'q "
                                  "(OX: Sozlamalar -> API token)")
            if code == 402:
                raise OxAuthError(f"{path}: HTTP 402 — OX obunasi to'lanmagan yoki API ruxsati yo'q")
            if code == 429 or code >= 500:
                if attempt >= self.cfg.max_retries:
                    raise OxError(f"{path}: HTTP {code}, {attempt + 1} urinishdan keyin ham")
                await self._wait(attempt, r.headers.get("Retry-After"))
                attempt += 1
                continue
            if 300 <= code < 400:
                raise OxError(f"{path}: HTTP {code} yo'naltirish (login sahifasi? token yoki manzil noto'g'ri)")
            if code != 200:
                raise OxError(f"{path}: HTTP {code} (endpoint yoki parametr noto'g'ri)")
            try:
                return r.json()
            except ValueError:
                raise OxError(f"{path}: javob JSON emas (HTML login sahifasi bo'lishi mumkin)") from None

    async def lookup(self, path: str, warnings: list) -> dict[str, str]:
        """/locations, /categories ... -> {id: nom}. Auth xatosi — halokatli, boshqasi — ogohlantirish."""
        if not path:
            return {}
        try:
            data = await self.get(path, params={self.cfg.size_param: 1000})
            rows, *_ = unwrap(data)
        except OxAuthError:
            raise
        except OxError as e:
            warnings.append(f"{path} o'qilmadi: {e}")
            return {}
        out = {}
        for r in rows:
            if isinstance(r, dict) and r.get("id") is not None:
                n = text(r.get("name") or r.get("title") or r.get("nameRu"))
                if n:
                    out[str(r["id"])] = n
        return out

    async def paged(self, path: str, warnings: list):
        cfg = self.cfg
        seen: set[str] = set()
        items: list[dict] = []
        total = None
        no_id = 0
        page = cfg.page_start
        for _ in range(cfg.max_pages):
            params = {cfg.page_param: page, cfg.size_param: cfg.page_size}
            if cfg.also_without_stock:
                params["alsoWithoutStock"] = "true"
            rows, t, last, pages = unwrap(await self.get(path, params=params))
            if t is not None:
                total = t
            if not rows:
                break
            new = with_id = 0
            for row in rows:
                if not isinstance(row, dict):
                    no_id += 1
                    continue
                rid = row_id(row)
                if rid is None:
                    no_id += 1                        # id'siz qatorni bazaga bog'lab bo'lmaydi
                    continue
                with_id += 1
                if str(rid) in seen:
                    continue
                seen.add(str(rid))
                items.append(row)
                new += 1
            if with_id and not new:
                raise OxPartialError(f"{path}: sahifalash ishlamayapti ({page}-sahifa oldingisini takrorladi; "
                                     f"OX_PAGE_START={cfg.page_start} to'g'rimi?)")
            if last is True:
                break
            if pages is not None and page - cfg.page_start + 1 >= pages:
                break
            if total is not None and len(seen) >= total:
                break
            if len(rows) < cfg.page_size:
                break
            page += 1
        else:
            raise OxPartialError(f"{path}: {cfg.max_pages} sahifadan oshdi (sahifalash to'xtamadi)")
        if no_id:
            warnings.append(f"{no_id} ta qator id'siz keldi va tashlab yuborildi")
        if total and len(seen) < total * cfg.min_total_ratio:
            raise OxPartialError(f"{path}: OX jami {total} dedi, {len(seen)} ta keldi — ro'yxat to'liq emas")
        return items, total


async def fetch_all(cfg: OxConfig, *, sleep=asyncio.sleep, transport: httpx.AsyncBaseTransport | None = None
                    ) -> FetchResult:
    """Hamma variatsiyalarni o'qib Product ro'yxatiga aylantiradi. Xato — OxError (eski ma'lumot tegilmaydi)."""
    cfg.check()
    warnings: list[str] = []
    headers = {"Authorization": f"Bearer {cfg.token}", "Accept": "application/json",
               "User-Agent": "kumush-nur-sync/1"}
    timeout = httpx.Timeout(cfg.timeout, connect=min(10.0, cfg.timeout))
    async with httpx.AsyncClient(base_url=cfg.base_url, headers=headers, timeout=timeout, transport=transport,
                                 follow_redirects=False, trust_env=False) as http:
        api = _Api(http, cfg, sleep)
        ox_locations = await api.lookup(cfg.locations_path, warnings)
        categories = await api.lookup(cfg.categories_path, warnings)
        brands = await api.lookup(cfg.brands_path, warnings)
        price_lists = await api.lookup(cfg.price_lists_path, warnings)
        rows, total = await api.paged(cfg.variations_path, warnings)
    ctx = _Ctx(cfg, ox_locations, categories, brands, price_lists)
    if not cfg.location_map:
        warnings.append("OX_LOCATION_MAP bo'sh: qoldiq joylarga bog'lanmadi (bot qoldiqni aytmaydi)")
    for code in ctx.matcher.unknown_codes():
        warnings.append(f"OX_LOCATION_MAP dagi '{code}' kodi joylar ro'yxatida yo'q (office/hub/spoke2)")
    for code, ids in cfg.location_map.items():
        for i in ids:
            if ox_locations and i not in ox_locations and i not in ox_locations.values():
                warnings.append(f"OX_LOCATION_MAP: '{code}' -> '{i}' OX lokatsiyalari orasida topilmadi")
    products, skipped = [], 0
    for row in rows:
        p = product_from_ox(row, ctx) if isinstance(row, dict) else None
        if p is None:
            skipped += 1
        else:
            products.append(p)
    if skipped:
        warnings.append(f"{skipped} ta variatsiya id yoki nomsiz — tashlab yuborildi")
    if ctx.unmapped:
        names = ", ".join(f"{k} ({ox_locations.get(k, '?')}): {n} qator" for k, n in sorted(ctx.unmapped.items()))
        warnings.append(f"xaritada yo'q OX lokatsiyalari (qoldig'i snapshot'ga kirmadi): {names[:400]}")
    return FetchResult(products=products, warnings=warnings, reported_total=total, requests=api.requests,
                       ox_locations=ox_locations)


async def probe(cfg: OxConfig, *, sample: int = 3, sleep=asyncio.sleep,
                transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Token bilan ulanishni tekshiradi, hech narsa yozmaydi: lokatsiyalar va narx ro'yxatlari (id -> nom),
    kategoriya/brend soni, birinchi sahifadagi variatsiyalar soni, OX aytgan jami va bir nechta namuna.

    OX_LOCATION_MAP va OX_PRICE_LIST_RETAIL ni to'ldirish uchun kerak (TEXNIK_TOPILMALAR.md §2). Auth xatosi —
    OxAuthError, boshqa xato — OxError."""
    cfg.check()
    warnings: list[str] = []
    headers = {"Authorization": f"Bearer {cfg.token}", "Accept": "application/json",
               "User-Agent": "kumush-nur-sync/1"}
    timeout = httpx.Timeout(cfg.timeout, connect=min(10.0, cfg.timeout))
    async with httpx.AsyncClient(base_url=cfg.base_url, headers=headers, timeout=timeout, transport=transport,
                                 follow_redirects=False, trust_env=False) as http:
        api = _Api(http, cfg, sleep)
        ox_locations = await api.lookup(cfg.locations_path, warnings)
        price_lists = await api.lookup(cfg.price_lists_path, warnings)
        categories = await api.lookup(cfg.categories_path, warnings)
        brands = await api.lookup(cfg.brands_path, warnings)
        params = {cfg.page_param: cfg.page_start, cfg.size_param: max(1, sample)}
        if cfg.also_without_stock:
            params["alsoWithoutStock"] = "true"
        rows, total, *_ = unwrap(await api.get(cfg.variations_path, params=params))
    ctx = _Ctx(cfg, ox_locations, categories, brands, price_lists)
    samples = []
    for row in rows[:max(0, sample)]:
        if not isinstance(row, dict):
            continue
        p = product_from_ox(row, ctx)
        samples.append({
            "keys": sorted(str(k) for k in row.keys())[:60],
            "name": p.name if p else None, "sku": p.sku if p else None, "unit": p.unit if p else None,
            "price": p.price if p else None, "currency": p.currency if p else None,
            "stock": dict(p.stock) if p else {},
            "stock_ox_ids": sorted({str(e[0]) for e in _stock_entries(_pick(row, set(), "stocks", "stock", "quantities",
                                                                             "balances", "remains", "stockByLocation"))
                                    if e[0] is not None}),
        })
    return {"ox_locations": ox_locations, "price_lists": price_lists, "categories": len(categories),
            "brands": len(brands), "first_page": len(rows), "reported_total": total, "samples": samples,
            "warnings": warnings, "requests": api.requests}
