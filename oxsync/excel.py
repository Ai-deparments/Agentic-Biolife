"""
OX eksporti (.xlsx / .xlsm, Google Sheets'dan .csv) -> Product ro'yxati (API bilan bir xil model).

API token kelguncha shu yo'l ishlaydi (QURILISH_REJASI.md, egasining qarori). Eksport ustunlari hali ko'rilmagan
(SAVOLLAR.md K2), shuning uchun:
  - sarlavha qatori o'zi topiladi (birinchi 30 qatordan, eng ko'p tanilgan ustunli qator; tepadagi sarlavha/sana
    qatorlari o'tkazib yuboriladi), varaqlardan eng mosi tanlanadi;
  - sarlavhalar ru/uz/en, kirill/lotin aralash bo'lsa ham taniladi: Наименование/Nomi/Номи/Name, Артикул/SKU,
    Штрихкод/Barcode, Категория, Бренд, Цвет/Rang, Размер/O'lcham, Ед. изм./Birlik, Цена/Narx, Оптовая цена,
    Остаток/Qoldiq, Склад/Ombor;
  - joy bo'yicha qoldiq: alohida ustunlar ('Остаток Чулпон 15А', 'Qoldiq (hub)', 'Магазин №2') yoki uzun shakl
    (har joy alohida qator + 'Склад' ustuni); bitta umumiy 'Остаток' — faqat OX_EXCEL_LOCATION berilsa joyga yoziladi;
  - ortiqcha ustunlar raw ga tushadi (tannarx kabi maxfiylari tashlanadi); 'Итого/Jami' qatorlari o'tkazib yuboriladi.

Papka rejimi: newest_excel(OX_EXCEL_DIR) — eng yangi fayl (vaqtinchalik '~$' fayllar va hali yozilayotganlari emas).
"""

import csv
import hashlib
import io
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .locations import LocationMatcher
from .models import Product, compact, currency_of, is_sensitive, key, num, sold_by_of, text, unit_of

EXTENSIONS = (".xlsx", ".xlsm", ".csv")
HEADER_SCAN_ROWS = 30

FIELD_ALIASES = {
    "ox_id": ["id", "ox id", "код", "код товара", "kod", "code", "variation id", "id товара", "ид", "id variatsiya"],
    "name": ["наименование", "наименование товара", "название", "название товара", "товар", "номенклатура", "nomi",
             "номи", "nomlanishi", "номланиши", "mahsulot", "маҳсулот", "mahsulot nomi", "tovar", "tovar nomi",
             "name", "product", "product name", "item"],
    "name_uz": ["nomi uz", "nomi (uz)", "nomi o'zbekcha", "название uz", "name uz", "name_uz"],
    "name_ru": ["nomi ru", "nomi (ru)", "nomi ruscha", "название ru", "наименование ru", "name ru", "name_ru"],
    "sku": ["артикул", "артикул товара", "sku", "artikul", "vendor code", "article"],
    "barcode": ["штрихкод", "штрих-код", "штрих код", "barcode", "bar code", "shtrix-kod", "shtrixkod", "ean",
                "ean13"],
    "category": ["категория", "категория товара", "kategoriya", "toifa", "тоифа", "category", "группа",
                 "группа товаров", "guruh"],
    "brand": ["бренд", "brend", "brand", "марка", "торговая марка"],
    "manufacturer": ["производитель", "изготовитель", "ishlab chiqaruvchi", "manufacturer", "producer"],
    "color": ["цвет", "rang", "ранг", "rangi", "color", "colour"],
    "size": ["размер", "o'lcham", "ўлчам", "razmer", "size", "o'lchami"],
    "unit": ["ед. изм.", "ед изм", "ед.изм", "единица измерения", "единица", "birlik", "бирлик", "o'lchov birligi",
             "ўлчов бирлиги", "unit", "uom", "measure"],
    "price": ["цена", "цена продажи", "розничная цена", "цена розница", "цена розничная", "narx", "нарх", "narxi",
              "sotuv narxi", "chakana narx", "chakana narxi", "price", "retail price", "sale price"],
    "price_wholesale": ["оптовая цена", "опт цена", "цена опт", "цена оптовая", "опт", "ulgurji narx",
                        "ulgurji narxi", "ulgurji", "wholesale price", "wholesale"],
    "currency": ["валюта", "valyuta", "currency"],
    "qty": ["остаток", "остатки", "остаток на складе", "количество", "кол-во", "кол во", "qoldiq", "қолдиқ",
            "miqdor", "miqdori", "soni", "stock", "qty", "quantity", "balance", "in stock"],
    "reserved": ["резерв", "в резерве", "бронь", "reserved", "bron"],
    "location": ["склад", "location", "ombor", "омбор", "lokatsiya", "локация", "магазин", "do'kon", "дўкон",
                 "филиал", "filial", "точка", "store", "warehouse", "joy"],
}
_ALIAS = {}
for _f, _names in FIELD_ALIASES.items():
    for _n in _names:
        _ALIAS.setdefault(compact(_n), _f)
_QTY_PREFIXES = sorted({key(n) for n in ("остаток", "остатки", "количество", "кол-во", "qoldiq", "қолдиқ", "miqdor",
                                         "soni", "stock", "qty", "quantity", "остаток на складе", "остаток склад")},
                       key=len, reverse=True)
_TOTAL_FIRST = ("itogo", "vsego", "jami", "umumiy")      # 'Итого:', 'Jami' — birinchi so'z
_TOTAL_EXACT = ("total", "grand total", "itog", "summary")  # 'TOTAL' brendi (asboblar) bor: faqat aniq teng bo'lsa
_HEAD_SPLIT = re.compile(r"[(\[,:;]")


class ExcelError(Exception):
    """Fayl o'qilmadi yoki tanib bo'lmadi (sinxron xato bilan tugaydi, eski ma'lumot saqlanadi)."""


@dataclass
class ExcelResult:
    products: list
    warnings: list = field(default_factory=list)
    path: str = ""
    sheet: str = ""
    header_row: int = 0                 # 1 dan boshlab
    rows_read: int = 0
    columns: dict = field(default_factory=dict)        # sarlavha -> nimaga tanildi (log uchun)
    file_mtime: datetime | None = None


def classify(header, matcher: LocationMatcher):
    """Sarlavha -> ("field", nom) | ("loc", kod) | ("extra", matn) | None."""
    h = text(header, 200)
    if not h:
        return None
    c = compact(h)
    if not c:
        return None
    if is_sensitive(h):                             # 'Цена (закупочная)', 'Себестоимость' — narx deb o'qilmasin
        return ("extra", h)                         # (raw ga ham tushmaydi: clean_raw tashlaydi)
    if c in _ALIAS:
        return ("field", _ALIAS[c])
    k = key(h)
    for pre in _QTY_PREFIXES:                       # 'Остаток Чулпон 15А', 'Qoldiq (hub)', 'Остаток: Магазин №2'
        if k.startswith(pre + " "):
            code = matcher.match_text(k[len(pre):].strip())
            if code:
                return ("loc", code)
    head = _HEAD_SPLIT.split(h, 1)[0]               # 'Цена, сум' / 'Цена (UZS)' -> 'Цена'
    ch = compact(head)
    if ch and ch != c and ch in _ALIAS:
        return ("field", _ALIAS[ch])
    code = matcher.match_text(h)                    # ustun nomining o'zi joy: 'Магазин №2', 'hub'
    if code:
        return ("loc", code)
    return ("extra", h)


def _rows_xlsx(path: str):
    try:
        from openpyxl import load_workbook
    except ImportError as e:                        # venv'da bor; bo'lmasa aniq xabar
        raise ExcelError(f"openpyxl o'rnatilmagan: {e}") from None
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 — buzilgan fayl, parol bilan himoyalangan, .xls ...
        raise ExcelError(f"Excel ochilmadi ({type(e).__name__}): {os.path.basename(path)}") from None
    try:
        sheets = []
        for ws in wb.worksheets:
            sheets.append((ws.title, [tuple(r) for r in ws.iter_rows(values_only=True)]))
        return sheets
    finally:
        wb.close()


def _rows_csv(path: str):
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise ExcelError(f"CSV o'qilmadi: {e.strerror}") from None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            data = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ExcelError("CSV kodlashi tanilmadi (UTF-8 yoki Windows-1251 kutiladi)")
    sample = data[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
    except csv.Error:
        dialect = csv.excel
    return [("csv", [tuple(r) for r in csv.reader(io.StringIO(data), dialect)])]


def _find_header(sheets, matcher):
    """Eng ko'p tanilgan ustunli (va nom ustuni bor) qator. Qaytaradi: (varaq, qatorlar, sarlavha indeksi, sxema)."""
    best = None
    for title, rows in sheets:
        for i, row in enumerate(rows[:HEADER_SCAN_ROWS]):
            cols = [classify(v, matcher) for v in row]
            fields = [c[1] for c in cols if c and c[0] == "field"]
            if "name" not in fields:
                continue
            score = len(set(fields)) + sum(1 for c in cols if c and c[0] == "loc")
            if score >= 2 and (best is None or score > best[0]):
                best = (score, title, rows, i, cols)
    if best is None:
        raise ExcelError("sarlavha qatori topilmadi (kamida nom va yana bitta ustun: narx, qoldiq, artikul ...)")
    _, title, rows, i, cols = best
    return title, rows, i, cols


def _is_total_row(name: str, rec: dict) -> bool:
    if any(text(rec.get(f)) for f in ("ox_id", "sku", "barcode")):
        return False
    k = key(name)
    return bool(k) and (k.split()[0] in _TOTAL_FIRST or k in _TOTAL_EXACT)


def _identity(rec: dict) -> str:
    return "|".join(compact(rec.get(f)) for f in ("name", "color", "size"))


def _base_key(rec: dict) -> str:
    oid = text(rec.get("ox_id"), 120)
    if oid:
        return oid
    sku = text(rec.get("sku"), 120)
    if sku:
        return f"sku:{sku}"
    bc = text(rec.get("barcode"), 64)
    if bc:
        return f"bc:{bc}"
    return "nm:" + hashlib.sha1(_identity(rec).encode("utf-8")).hexdigest()[:16]


def read_excel(path: str, *, location_map: dict | None = None, default_location: str | None = None) -> ExcelResult:
    """Faylni o'qib ExcelResult qaytaradi. Xato — ExcelError."""
    if not os.path.isfile(path):
        raise ExcelError(f"fayl topilmadi: {path}")
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xls":
        raise ExcelError("eski .xls format o'qilmaydi: OX'dan .xlsx sifatida yuklang")
    if ext not in EXTENSIONS:
        raise ExcelError(f"kutilmagan fayl turi: {ext} (.xlsx, .xlsm yoki .csv)")
    matcher = LocationMatcher(location_map or {})
    sheets = _rows_csv(path) if ext == ".csv" else _rows_xlsx(path)
    title, rows, hi, cols = _find_header(sheets, matcher)
    res = ExcelResult(products=[], path=path, sheet=title, header_row=hi + 1,
                      file_mtime=datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc))
    header = rows[hi]
    for h, c in zip(header, cols):
        if c:
            res.columns[str(h)] = f"{c[0]}:{c[1]}" if c[0] != "extra" else "raw"
    if default_location and default_location not in matcher.known:
        res.warnings.append(f"OX_EXCEL_LOCATION='{default_location}' joylar ro'yxatida yo'q — e'tiborsiz")
        default_location = None
    has_loc_col = any(c and c == ("field", "location") for c in cols)
    has_loc_qty = any(c and c[0] == "loc" for c in cols)
    has_qty = any(c and c == ("field", "qty") for c in cols)
    if has_qty and not has_loc_col and not has_loc_qty and not default_location:
        res.warnings.append("umumiy qoldiq ustuni joyga bog'lanmadi (OX_EXCEL_LOCATION yoki joy ustunlari kerak): "
                            "bot qoldiqni aytmaydi")

    by_key: dict[str, Product] = {}
    ident: dict[str, str] = {}
    unmatched_locs: dict[str, int] = {}
    dup = skipped = 0
    for row in rows[hi + 1:]:
        if not row or all(v is None or (isinstance(v, str) and not v.strip()) for v in row):
            continue
        rec: dict = {}
        loc_qty: dict[str, float] = {}
        extras: dict = {}
        for v, c in zip(row, cols):
            if c is None:
                continue
            kind, name = c
            if kind == "field":
                if rec.get(name) in (None, ""):
                    rec[name] = v
            elif kind == "loc":
                q = num(v)
                if q is not None:
                    loc_qty[name] = (loc_qty.get(name) or 0) + q
            elif v not in (None, ""):
                extras[name] = v
        res.rows_read += 1
        name = text(rec.get("name"))
        if not name or _is_total_row(name, rec):
            skipped += 1
            continue
        k = _base_key(rec)
        idt = _identity(rec)
        if k in ident and ident[k] != idt:            # bir xil artikul, boshqa mahsulot (rang/o'lcham)
            k = f"{k}#{hashlib.sha1(idt.encode('utf-8')).hexdigest()[:8]}"
        qty = num(rec.get("qty"))
        reserved = num(rec.get("reserved"))
        loc_code = None
        if has_loc_col:
            loc_label = text(rec.get("location"))
            loc_code = matcher.match_text(loc_label) if loc_label else None
            if loc_label and not loc_code:
                unmatched_locs[loc_label] = unmatched_locs.get(loc_label, 0) + 1
        elif default_location and not has_loc_qty:
            loc_code = default_location

        p = by_key.get(k)
        if p is None:
            raw_unit = rec.get("unit")
            p = Product(ox_id=k, name=name)
            p.sku = text(rec.get("sku"), 120)
            p.barcode = text(rec.get("barcode"), 64)
            p.name_uz = text(rec.get("name_uz"))
            p.name_ru = text(rec.get("name_ru"))
            p.category = text(rec.get("category"))
            p.brand = text(rec.get("brand"))
            p.manufacturer = text(rec.get("manufacturer"))
            p.color = text(rec.get("color"))
            p.size_text = text(rec.get("size"))
            p.unit = unit_of(raw_unit)
            p.sold_by = sold_by_of(p.unit, raw_unit)
            p.price = num(rec.get("price"))
            p.price_wholesale = num(rec.get("price_wholesale"))
            p.currency = currency_of(rec.get("currency"))
            p.raw = {str(h): v for h, v in extras.items()}
            by_key[k] = p
            ident[k] = idt
        elif not has_loc_col:
            dup += 1                                    # uzun shakl emas — takror qator (birinchisi qoladi)
            continue
        for code, q in loc_qty.items():
            p.stock[code] = (p.stock.get(code) or 0) + q
        if qty is not None:
            if loc_code:
                p.stock[loc_code] = (p.stock.get(loc_code) or 0) + qty
                if reserved is not None:
                    p.reserved[loc_code] = (p.reserved.get(loc_code) or 0) + reserved
            elif not loc_qty:
                p.raw["_stock_total"] = (p.raw.get("_stock_total") or 0) + qty
    res.products = [p.finish() for p in by_key.values()]
    if dup:
        res.warnings.append(f"{dup} ta takror qator (bir xil id/artikul) — birinchisi olindi")
    if skipped:
        res.warnings.append(f"{skipped} ta qator nomsiz yoki 'Итого' — o'tkazib yuborildi")
    if unmatched_locs:
        names = ", ".join(f"{n} ({c})" for n, c in sorted(unmatched_locs.items())[:10])
        res.warnings.append(f"joyi tanilmagan qatorlar (qoldig'i yozilmadi; OX_LOCATION_MAP ga nomini qo'shing): "
                            f"{names}")
    if not res.products:
        raise ExcelError(f"{os.path.basename(path)}: birorta ham mahsulot o'qilmadi")
    return res


def newest_excel(directory: str, *, min_age_secs: float = 0, now: float | None = None) -> str | None:
    """Papkadagi eng yangi eksport fayli. '~$' (ochiq Excel), yashirin va min_age_secs dan yangi fayllar
    (hali nusxalanayotgan bo'lishi mumkin) olinmaydi. Topilmasa None."""
    if not directory or not os.path.isdir(directory):
        return None
    now = now if now is not None else datetime.now().timestamp()
    best = None
    for name in os.listdir(directory):
        if name.startswith(("~$", ".")) or os.path.splitext(name)[1].lower() not in EXTENSIONS:
            continue
        path = os.path.join(directory, name)
        try:
            if not os.path.isfile(path):
                continue
            mt = os.path.getmtime(path)
        except OSError:
            continue
        if now - mt < min_age_secs:
            continue
        if best is None or mt > best[0]:
            best = (mt, path)
    return best[1] if best else None
