"""OX sinxroni (oxsync/, sync_ox.py): soxta OX serveri (sahifalash, 429/503 keyin OK, 401/402/403 halokatli, buzilgan
sahifalash, to'liq emas ro'yxat), Excel (kirill sarlavhalar, uzun shakl, papkadagi eng yangi fayl), SqliteCatalogDB
(birinchi sinxron, faqat o'zgarganlar, faol emas qilish, kamayish himoyasi va uning takrori), snapshot §1 formati va
atomar yozish, CLI exit kodlari va alert. Postgres'ga ulanilmaydi: PgCatalogDB faqat SQL matni bo'yicha tekshiriladi."""

import asyncio
import contextlib
import importlib
import importlib.util
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import sync_ox
from oxsync import JOB
from oxsync import client as oxc
from oxsync import db as oxdb
from oxsync import excel as oxx
from oxsync import snapshot as oxs
from oxsync.locations import DEFAULT_LOCATIONS, LocationMatcher
from oxsync.models import Product, num, sold_by_of, unit_of

TOKEN = "ox_sinov_kalit_9f3a"            # soxta qiymat — haqiqiy OX tokeni emas
LOC_MAP = {"hub": "11", "spoke2": ["12"]}


# ── yordamchilar ──
class _Tmp:
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="oxsync_sinov_")

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        shutil.rmtree(self.dir, ignore_errors=True)


class _FakeOx:
    """Soxta OX: /variations (sahifali), /locations, /categories, /brands, /price-lists. Har so'rov log'ga yoziladi."""

    def __init__(self, items):
        self.items = items
        self.log = []                       # (path, query, Authorization)
        self.plan = {}                      # path -> [status, ...] (avval shular qaytadi)
        self.always = None                  # hamma so'rovga shu status
        self.ignore_page = False
        self.total = None                   # OX aytadigan "jami" (None — haqiqiy son)
        self.with_total = True
        self.html = False
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _raw(self, code, data, ctype, headers=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _json(self, code, obj, headers=None):
                self._raw(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json", headers)

            def do_GET(self):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                fake.log.append((u.path, q, self.headers.get("Authorization")))
                code = fake.always
                if code is None and fake.plan.get(u.path):
                    code = fake.plan[u.path].pop(0)
                if code is not None:
                    return self._json(code, {"error": "sinov"}, {"Retry-After": "0"})
                if fake.html and u.path == "/variations":
                    return self._raw(200, b"<html><body>Login</body></html>", "text/html")
                body = fake.route(u.path, q)
                if body is None:
                    return self._json(404, {"error": "topilmadi"})
                self._json(200, body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def route(self, path, q):
        if path == "/variations":
            page = 1 if self.ignore_page else int(q.get("page", 1))
            size = int(q.get("size", 200))
            rows = self.items[(page - 1) * size: page * size]
            if not self.with_total:
                return rows
            return {"items": rows, "total": len(self.items) if self.total is None else self.total}
        if path == "/locations":
            return [{"id": 11, "name": "Склад Чулпон 15А"}, {"id": 12, "name": "Магазин Ахангарон"},
                    {"id": 99, "name": "Брак"}]
        if path == "/categories":
            return {"data": [{"id": 5, "name": "Трубы"}]}
        if path == "/brands":
            return [{"id": 7, "name": "Kalde"}]
        if path == "/price-lists":
            return [{"id": 1, "name": "Розничная"}, {"id": 2, "name": "Оптовая"}]
        return None

    def count(self, path):
        return sum(1 for p, *_ in self.log if p == path)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _var(i: int) -> dict:
    return {
        "id": 1000 + i, "name": f"Труба ПП {20 + i}мм белая", "sku": f"A-{100 + i}", "barcode": f"47800000{i:05d}",
        "categoryId": 5, "brand": {"id": 7, "name": "Kalde"}, "unit": {"name": "шт"},
        "properties": [{"name": "Цвет", "value": "белый"}, {"name": "Размер", "value": f"{20 + i} мм"},
                       {"name": "Сорт", "value": "1"}],
        "prices": [{"priceListId": 1, "price": 12000 + i}, {"priceListId": 2, "price": 11000 + i}],
        "currency": {"code": "UZS"},
        "stocks": [{"locationId": 11, "quantity": 340}, {"locationId": 12, "quantity": 25.5},
                   {"locationId": 99, "quantity": 3}],
        "updatedAt": "2026-10-16T10:00:00Z", "supplyPrice": 9000, "noyob_maydon": "saqlansin",
    }


def _cfg(url, **kw):
    base = dict(base_url=url, token=TOKEN, location_map=LOC_MAP, page_size=3, backoff_base=0.001,
                backoff_max=0.01, max_retries=3, timeout=5)
    base.update(kw)
    return oxc.OxConfig(**base)


def _fetch(cfg):
    return asyncio.run(oxc.fetch_all(cfg))


def _raises(exc_type, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc_type as e:
        return e
    raise AssertionError(f"{exc_type.__name__} kutilgan edi")


def _prods(n, start=0):
    out = []
    for i in range(start, start + n):
        out.append(Product(ox_id=str(1000 + i), name=f"Truba PP {20 + i} mm", sku=f"A-{i}", unit="dona",
                           sold_by="piece", price=12000 + i, stock={"hub": 10 + i, "spoke2": i}).finish())
    return out


def _db(tmp):
    db = oxdb.SqliteCatalogDB(tmp.path("katalog.db"))
    db.init_schema()
    db.ensure_locations(DEFAULT_LOCATIONS)
    return db


def _xlsx(path, header, rows, title_rows=(("Отчёт по остаткам",), ())):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Остатки"
    for r in title_rows:
        ws.append(list(r))
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    wb.save(path)


_HEADER = ["№", "Наименование", "Артикул", "Штрихкод", "Категория", "Бренд", "Цвет", "Размер", "Ед. изм.",
           "Цена, сум", "Оптовая цена", "Цена (закупочная)", "Остаток Чулпон 15А", "Остаток (Ахангарон)",
           "Комментарий"]


def _excel_rows(n):
    rows = []
    for i in range(n):
        rows.append([i + 1, f"Труба ПП {20 + i}мм белая", f"A-{100 + i}", 4780000000000 + i, "Трубы", "Kalde",
                     "белый", f"{20 + i} мм", "шт", f"{12 + i} 000", 11000 + i, 9000, 340 + i, 25, "izoh"])
    return rows


# ── normallashtirish ──
def test_normallashtirish():
    assert num("12 000") == 12000 and num("8 500,50 сум") == 8500.5 and num("12,5") == 12.5
    assert num("1.200.000") == 1200000 and num(4780000000001.0) == 4780000000001 and num("abc") is None
    assert unit_of("шт") == "dona" and unit_of("м²") == "m2" and unit_of("кв.м") == "m2" and unit_of("мешок") == "qop"
    assert unit_of("упак") == "упак"                          # tanilmagan birlik o'ylab topilmaydi
    assert sold_by_of("metr") == "meter" and sold_by_of("kg") == "weight" and sold_by_of("m2") == "unknown"
    assert sold_by_of(unit_of("упаковка"), "упаковка") == "pack"
    p = Product(ox_id="1", name="x", price=12000.0, stock={"hub": 5.0}).finish()
    q = Product(ox_id="1", name="x", price=12000, stock={"hub": 5}).finish()
    assert p.row_hash() == q.row_hash()                      # 12000.0 == 12000
    q.stock["hub"] = 6
    assert p.row_hash() != q.row_hash()                      # qoldiq o'zgarsa — o'zgargan qator
    m = LocationMatcher({"hub": ["Склад Чулпон"]})
    assert m.match_text("Остаток Склад Чулпон") == "hub" and m.match_text("Ohangaron do'koni") == "spoke2"
    assert m.by_ox_id("Брак") is None                         # API: taxmin yo'q, faqat xarita


# ── OX API mijozi ──
def test_ox_sahifalash_va_maydonlar():
    fake = _FakeOx([_var(i) for i in range(7)])
    try:
        res = _fetch(_cfg(fake.url))
    finally:
        fake.close()
    assert len(res.products) == 7 and res.reported_total == 7
    assert fake.count("/variations") == 3                    # 3 + 3 + 1
    pages = [q.get("page") for p, q, _ in fake.log if p == "/variations"]
    assert pages == ["1", "2", "3"], pages
    assert all(q.get("alsoWithoutStock") == "true" for p, q, _ in fake.log if p == "/variations")
    assert all(a == f"Bearer {TOKEN}" for *_, a in fake.log)
    p = res.products[0]
    assert p.ox_id == "1000" and p.snapshot_id == "ox:1000" and p.sku == "A-100" and p.barcode == "4780000000000"
    assert p.name == "Труба ПП 20мм белая" and p.category == "Трубы" and p.brand == "Kalde"
    assert p.color == "белый" and p.size_text == "20 мм" and p.unit == "dona" and p.sold_by == "piece"
    assert p.price == 12000 and p.price_wholesale == 11000 and p.currency == "UZS"
    assert p.stock == {"hub": 340, "spoke2": 25.5}, p.stock     # 99 (Брак) xaritada yo'q
    assert p.raw["_unmapped_stock"] == {"99": 3} and p.raw["noyob_maydon"] == "saqlansin"
    assert "supplyPrice" not in p.raw and "supplyPrice" not in json.dumps(p.raw)    # tannarx saqlanmaydi
    assert p.raw["_properties"] == [{"name": "Сорт", "value": "1"}]
    assert p.ox_updated_at == datetime(2026, 10, 16, 10, 0, tzinfo=timezone.utc)
    assert any("xaritada yo'q" in w for w in res.warnings)


def test_ox_429_503_keyin_ok():
    fake = _FakeOx([_var(i) for i in range(5)])
    fake.plan["/variations"] = [429, 503]
    try:
        res = _fetch(_cfg(fake.url))
    finally:
        fake.close()
    assert len(res.products) == 5
    assert fake.count("/variations") == 4                    # 2 xato + 2 sahifa


def test_ox_qayta_urinish_tugadi():
    fake = _FakeOx([_var(i) for i in range(5)])
    fake.plan["/variations"] = [503] * 10
    try:
        e = _raises(oxc.OxError, _fetch, _cfg(fake.url, max_retries=2))
    finally:
        fake.close()
    assert "503" in str(e) and fake.count("/variations") == 3


def test_ox_401_402_403_halokatli():
    fake = _FakeOx([_var(i) for i in range(5)])
    try:
        for code in (401, 402, 403):
            fake.log.clear()
            fake.always = code
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                e = _raises(oxc.OxAuthError, _fetch, _cfg(fake.url))
            assert len(fake.log) == 1, (code, fake.log)       # qayta urinish bo'roni yo'q
            assert str(code) in str(e) and TOKEN not in str(e) and TOKEN not in out.getvalue()
    finally:
        fake.close()


def test_ox_buzilgan_javoblar():
    fake = _FakeOx([_var(i) for i in range(7)])
    try:
        fake.ignore_page, fake.with_total = True, False       # page parametri e'tiborsiz — cheksiz sikl bo'lmasin
        e = _raises(oxc.OxPartialError, _fetch, _cfg(fake.url))
        assert "takrorladi" in str(e)
        fake.ignore_page, fake.with_total, fake.total = False, True, 20     # OX "20 ta" dedi, 7 ta keldi
        _raises(oxc.OxPartialError, _fetch, _cfg(fake.url))
        fake.total, fake.html = None, True                    # HTML login sahifasi
        e = _raises(oxc.OxError, _fetch, _cfg(fake.url))
        assert "JSON" in str(e)
        fake.html = False
        fake.plan["/categories"] = [404]                      # yordamchi ro'yxat — halokatli emas
        res = _fetch(_cfg(fake.url))
        assert len(res.products) == 7 and res.products[0].category is None    # raqam nom deb aytilmaydi
        assert any("/categories" in w for w in res.warnings)
    finally:
        fake.close()


def test_ox_narx_royxati_va_boshqa_shakllar():
    cfg = _cfg("https://a.ox-sys.com")
    ctx = oxc._Ctx(cfg, {}, {}, {}, {"1": "Ulgurji sotuv narxi", "2": "Chakana"})
    assert (ctx.retail_id, ctx.wholesale_id) == ("2", "1")    # "Ulgurji sotuv" chakana narx deb olinmadi
    row = {"variationId": "v7", "product": {"name": "Kraska PF-115", "category": {"name": "Bo'yoqlar"}},
           "unit": "кг", "prices": [{"priceList": {"id": 1}, "value": "50 000"}, {"priceList": {"id": 2},
                                                                                  "value": "55 000"}],
           "stock": {"11": {"quantity": 4, "reserved": 1}, "12": "-2"}, "status": "active", "manufacturer": 42,
           "costPrice": 40000}
    p = oxc.product_from_ox(row, ctx)
    assert p.ox_id == "v7" and p.name == "Kraska PF-115" and p.category == "Bo'yoqlar"
    assert p.price == 55000 and p.price_wholesale == 50000 and p.unit == "kg" and p.sold_by == "weight"
    assert p.stock == {"hub": 4, "spoke2": -2} and p.reserved == {"hub": 1}    # manfiy — snapshot'da 0 bo'ladi
    assert p.manufacturer is None and p.active is True and "costPrice" not in p.raw
    assert oxc.product_from_ox({"id": 5}, ctx) is None                         # nomsiz — tashlanadi
    assert oxc.product_from_ox(dict(row, archived=True), ctx).active is False

    fake = _FakeOx([_var(i) for i in range(2)])
    try:
        res = _fetch(_cfg(fake.url, location_map={}))
    finally:
        fake.close()
    assert all(p.stock == {} for p in res.products)
    assert any("OX_LOCATION_MAP bo'sh" in w for w in res.warnings)


def test_ox_sozlama():
    _raises(oxc.OxConfigError, oxc.OxConfig(base_url="http://ox.example.uz", token="t").check)   # token ochiq kanalda
    _raises(oxc.OxConfigError, oxc.OxConfig(base_url="https://a.ox-sys.com", token="").check)
    oxc.OxConfig(base_url="https://a.ox-sys.com", token="t").check()
    cfg = oxc.OxConfig.from_env({"OX_BASE_URL": "https://a.ox-sys.com", "OX_API_TOKEN": TOKEN,
                                 "OX_LOCATION_MAP": '{"hub": 11, "spoke2": ["12", "13"]}', "OX_PAGE_SIZE": "500"})
    assert cfg.location_map == {"hub": ["11"], "spoke2": ["12", "13"]} and cfg.page_size == 500
    assert TOKEN not in repr(cfg)
    _raises(ValueError, oxc.OxConfig.from_env, {"OX_LOCATION_MAP": "{buzuq"})
    rows, total, last, pages = oxc.unwrap({"data": {"items": [1, 2], "meta": {"totalCount": 9}}, "hasNext": False})
    assert rows == [1, 2] and total == 9 and last is True
    assert oxc.unwrap({"content": [], "count": 2})[1] is None    # "count" jami deb olinmaydi


# ── Excel ──
def test_excel_kirill_sarlavhalar():
    with _Tmp() as t:
        path = t.path("ox_eksport.xlsx")
        rows = _excel_rows(3)
        rows.append([4, "Кабель ВВГ 3x2.5", "K-25", None, "Кабели", None, None, None, "м", 8500.5, None, 7000,
                     1200.5, 0, None])
        rows.append([None, None, None, None, None, None, None, None, None, None, None, None, None, None, None])
        rows.append([None, "Итого", None, None, None, None, None, None, None, None, None, None, 99999, 9, None])
        rows.append([5, "TOTAL bolgarka TG1061356", "T-1", None, "Elektr", "TOTAL", None, None, "шт", 450000, None,
                     None, 2, 0, None])
        _xlsx(path, _HEADER, rows)
        res = oxx.read_excel(path, location_map={})
    assert res.header_row == 3 and res.sheet == "Остатки"
    by = {p.ox_id: p for p in res.products}
    assert set(by) == {"sku:A-100", "sku:A-101", "sku:A-102", "sku:K-25", "sku:T-1"}, set(by)
    p = by["sku:A-100"]
    assert p.name == "Труба ПП 20мм белая" and p.barcode == "4780000000000" and p.category == "Трубы"
    assert p.price == 12000 and p.price_wholesale == 11000 and p.unit == "dona" and p.color == "белый"
    assert p.stock == {"hub": 340, "spoke2": 25} and p.raw.get("Комментарий") == "izoh"
    assert not any("закуп" in k for k in p.raw)              # tannarx narx deb ham, raw ga ham tushmadi
    k = by["sku:K-25"]
    assert k.unit == "metr" and k.sold_by == "meter" and k.price == 8500.5 and k.stock == {"hub": 1200.5, "spoke2": 0}
    assert by["sku:T-1"].brand == "TOTAL"                     # "TOTAL" brendi "Итого" qatori deb tashlanmadi


def test_excel_ozbekcha_uzun_shakl_va_csv():
    with _Tmp() as t:
        path = t.path("qoldiq.xlsx")
        _xlsx(path, ["ID", "Nomi", "SKU", "Narx", "Birlik", "Qoldiq", "Ombor", "Rang"],
              [[501, "Sement M400 50 kg", "S-400", 65000, "qop", 100, "Markaziy ombor", "kulrang"],
               [501, "Sement M400 50 kg", "S-400", 65000, "qop", 30, "2-do'kon", "kulrang"],
               [502, "Ketmon", None, "45 000", "dona", 5, "Noma'lum sklad", None]], title_rows=())
        res = oxx.read_excel(path, location_map={})
        by = {p.ox_id: p for p in res.products}
        assert by["501"].stock == {"hub": 100, "spoke2": 30} and by["501"].sold_by == "pack"
        assert by["502"].stock == {} and by["502"].price == 45000
        assert any("Noma'lum sklad" in w for w in res.warnings)

        path2 = t.path("umumiy.xlsx")                          # o'zbekcha kirill, bitta umumiy qoldiq ustuni
        _xlsx(path2, ["Номи", "Нарх", "Қолдиқ"], [["Мих 100 мм", 30000, 12]], title_rows=())
        res = oxx.read_excel(path2)
        assert res.products[0].stock == {} and res.products[0].raw["_stock_total"] == 12
        assert any("OX_EXCEL_LOCATION" in w for w in res.warnings)
        res = oxx.read_excel(path2, default_location="hub")
        assert res.products[0].stock == {"hub": 12}

        csv_path = t.path("sheets.csv")
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            f.write("Наименование;Артикул;Цена;Остаток hub\nКраска белая 5 л;P-5;\"150 000\";7\n")
        res = oxx.read_excel(csv_path)
        assert res.products[0].price == 150000 and res.products[0].stock == {"hub": 7}

        bad = t.path("bosh.xlsx")
        _xlsx(bad, ["Foo", "Bar"], [[1, 2]], title_rows=())
        _raises(oxx.ExcelError, oxx.read_excel, bad)
        _raises(oxx.ExcelError, oxx.read_excel, t.path("eski.xls"))


def test_excel_papkadagi_eng_yangisi():
    with _Tmp() as t:
        now = time.time()
        for name, age in (("a.xlsx", 7200), ("b.xlsx", 3600), ("~$b.xlsx", 10), ("c.txt", 5), ("yangi.xlsx", 5)):
            with open(t.path(name), "wb") as f:
                f.write(b"x")
            os.utime(t.path(name), (now - age, now - age))
        assert oxx.newest_excel(t.dir, min_age_secs=60, now=now) == t.path("b.xlsx")   # yozilayotgani olinmaydi
        assert oxx.newest_excel(t.dir, min_age_secs=0, now=now) == t.path("yangi.xlsx")
        assert oxx.newest_excel(t.path("yoq")) is None


# ── SqliteCatalogDB ──
def test_db_sinxron_faqat_ozgarganlar_va_faol_emas():
    with _Tmp() as t:
        db = _db(t)
        try:
            r = db.apply(_prods(10), source="ox_api")
            assert (r.inserted, r.updated, r.deactivated, r.changed) == (10, 0, 0, 10)
            assert db.active_count() == 10
            r = db.apply(_prods(10), source="ox_api")
            assert r.changed == 0 and r.unchanged == 10          # hech narsa qayta yozilmadi

            ps = _prods(10)
            ps[0].price = 99000
            ps[1].stock["hub"] = 1
            r = db.apply(ps, source="ox_api")
            assert (r.updated, r.unchanged) == (2, 8)
            cat = db.read_catalog()
            assert {p["ox_id"]: p["price"] for p in cat["products"]}["1000"] == 99000
            assert ("1001", "hub", 1) in cat["stock"]

            r = db.apply(ps[:9], source="ox_api")                 # 1009 yo'qoldi -> faol emas
            assert r.deactivated == 1 and db.active_count() == 9
            assert "1009" not in {p["ox_id"] for p in db.read_catalog()["products"]}
            r = db.apply(ps, source="ox_api")                     # qaytib keldi
            assert r.reactivated == 1 and db.active_count() == 10

            db._conn.execute("UPDATE products SET name_uz = 'PP quvur 20 mm' WHERE ox_id = '1000'")
            ps[0].price = 98000
            db.apply(ps, source="ox_api")                         # OX name_uz bermaydi — qo'lda yozilgani qoladi
            got = {p["ox_id"]: p for p in db.read_catalog()["products"]}["1000"]
            assert got["name_uz"] == "PP quvur 20 mm" and got["price"] == 98000

            r = db.apply(ps, source="ox_api", dry_run=True, force=True)
            assert r.dry_run and r.changed == 0
            ps[2].price = 1
            r = db.apply(ps, source="ox_api", dry_run=True)
            assert r.updated == 1
            assert {p["ox_id"]: p for p in db.read_catalog()["products"]}["1002"]["price"] == 12002   # yozilmadi

            r = db.apply(ps[:3], source="ox_api", full=False)      # --partial: faol emas qilinmaydi
            assert r.deactivated == 0 and db.active_count() == 10
        finally:
            db.close()


def test_db_kamayish_himoyasi():
    with _Tmp() as t:
        db = _db(t)
        try:
            db.apply(_prods(10), source="ox_api")
            small = _prods(5)
            for p in small:
                p.price = 1
            e = _raises(oxdb.ShrinkGuardError, db.apply, small, source="ox_api")
            assert (e.new_active, e.prev_active) == (5, 10)
            cat = db.read_catalog()                                # hech narsa yozilmadi
            assert len(cat["products"]) == 10 and all(p["price"] != 1 for p in cat["products"])
            _raises(oxdb.SyncError, db.apply, [], source="ox_api")     # bo'sh ro'yxat — har doim xato
            _raises(oxdb.SyncError, db.apply, [], source="ox_api", force=True)
            r = db.apply(_prods(6), source="ox_api")               # 60 % — chegara, o'tadi
            assert r.deactivated == 4 and db.active_count() == 6

            db.apply(_prods(10), source="ox_api")
            # Standart (KATALOG_ARXITEKTURA §4.3): takror bilan avto-qabul YO'Q — faqat --force
            assert oxdb.SHRINK_ACCEPT_REPEATS == 0
            for attempt in (1, 2, 3):
                _raises(oxdb.ShrinkGuardError, db.apply, _prods(3), source="ox_api")
                assert db.record_shrink(JOB, 3) == attempt
            assert db.active_count() == 10
            db._conn.execute("UPDATE sync_state SET shrink_streak = 0, shrink_count = NULL")
            # OX_SHRINK_TAKROR=3 (ixtiyoriy): xuddi shu kichik son 3 marta ketma-ket kelsa — qabul qilinadi
            for attempt in (1, 2):
                _raises(oxdb.ShrinkGuardError, db.apply, _prods(3), source="ox_api", accept_repeats=3)
                assert db.record_shrink(JOB, 3) == attempt
            r = db.apply(_prods(3), source="ox_api", accept_repeats=3)
            assert r.forced and r.deactivated == 7 and r.warnings
            run = db.start_run(JOB, "ox_api")
            db.finish_run(run, JOB, ok=True, source="ox_api", rows_in=3, active_count=3)
            assert db.state(JOB)["shrink_streak"] == 0
            db.apply(_prods(10), source="ox_api")
            r = db.apply(_prods(2), source="ox_api", force=True)   # --force
            assert r.forced and db.active_count() == 2
        finally:
            db.close()


def test_db_sync_runs_va_last_ok():
    with _Tmp() as t:
        db = _db(t)
        try:
            assert db.ensure_locations(DEFAULT_LOCATIONS) == 0      # takror — yangi joy yo'q
            db._conn.execute("UPDATE locations SET hours = '09:00-20:00' WHERE code = 'hub'")
            db.ensure_locations(DEFAULT_LOCATIONS)                  # bazadagi qiymat ustun (ustidan yozilmaydi)
            assert {loc["code"]: loc for loc in db.read_catalog()["locations"]}["hub"]["hours"] == "09:00-20:00"
            assert db.location_codes() == ["hub", "office", "spoke2"]

            r1 = db.start_run(JOB, "ox_api")
            db.finish_run(r1, JOB, ok=True, source="ox_api", rows_in=10, rows_changed=10, active_count=10)
            ok1 = db.state(JOB)["last_ok"]
            assert ok1 is not None and db.state(JOB)["last_error"] is None
            r2 = db.start_run(JOB, "ox_api")
            db.finish_run(r2, JOB, ok=False, source="ox_api", error="OxAuthError: HTTP 401")
            st = db.state(JOB)
            assert st["last_ok"] == ok1 and st["last_error"].startswith("OxAuthError")    # last_ok surilmadi
            runs = db.runs(JOB)
            assert [r["ok"] for r in runs] == [False, True] and runs[1]["rows_changed"] == 10
            assert runs[0]["error"] == "OxAuthError: HTTP 401" and runs[0]["finished_at"] is not None
        finally:
            db.close()


# ── snapshot ──
def test_snapshot_formati():
    with _Tmp() as t:
        db = _db(t)
        try:
            ps = _prods(3)
            ps[2].stock = {"hub": -4}                               # OX manfiy qoldiq — 0 deb yoziladi
            db.apply(ps, source="ox_api")
            c = db._conn
            c.execute("INSERT INTO product_aliases (ox_id, alias, lang, source) VALUES ('1000', 'пп труба', 'ru', "
                      "'manual'), ('1000', 'polipropilen truba', 'uz', 'translit')")
            c.execute("INSERT INTO product_specs (ox_id, field, value_uz, value_ru, source, url, fetched_at, approved,"
                      " stale, version) VALUES "
                      "('1000', 'tarkib', 'polipropilen', 'полипропилен', 'site', 'https://kalde.example/p', "
                      "'2026-10-15T08:00:00+00:00', 1, 0, 1),"
                      "('1000', 'tarkib', 'PP-R', 'PP-R', 'site', 'https://kalde.example/p', NULL, 1, 0, 2),"
                      "('1000', 'mamlakat', 'Turkiya', 'Турция', 'site', NULL, NULL, 0, 0, 1),"
                      "('1000', 'kafolat', '10 yil', '10 лет', 'site', NULL, NULL, 1, 1, 1),"
                      "('1001', 'material', 'temir', 'железо', 'site', NULL, NULL, 1, 0, 5),"
                      "('1001', 'material', 'po''lat', 'сталь', 'manual', NULL, NULL, 1, 0, 1)")
            snap = oxs.build_snapshot(db, source="ox_api", now=datetime(2026, 10, 16, 7, 0, tzinfo=timezone.utc))
        finally:
            db.close()
        assert oxs.validate_snapshot(snap) == [], oxs.validate_snapshot(snap)
        assert list(snap) == list(oxs.TOP_KEYS) and snap["version"] == 1 and snap["source"] == "ox_api"
        assert snap["generated_at"] == "2026-10-16T12:00:00+05:00"
        assert [loc["code"] for loc in snap["locations"]] == ["office", "hub", "spoke2"]
        assert set(snap["locations"][1]) == set(oxs.LOCATION_KEYS) and snap["locations"][1]["hours"] == "08:00-21:00"
        by = {p["id"]: p for p in snap["products"]}
        p = by["ox:1000"]
        assert list(p) == list(oxs.PRODUCT_KEYS)
        assert p["stock"] == {"hub": 10, "spoke2": 0} and p["price"] == 12000 and p["active"] is True
        assert p["aliases"] == ["пп труба", "polipropilen truba"]
        specs = {s["field"]: s for s in p["specs"]}
        assert set(specs) == {"tarkib"}                           # tasdiqlanmagan va eskirgan fakt yo'q
        assert specs["tarkib"]["value_uz"] == "PP-R" and set(specs["tarkib"]) == set(oxs.SPEC_KEYS)   # yangi versiya
        assert by["ox:1001"]["specs"][0]["value_uz"] == "po'lat"   # qo'lda yozilgani saytdagidan ustun
        assert by["ox:1002"]["stock"] == {"hub": 0}

        path = t.path("data", "katalog.json")
        size = oxs.write_snapshot(path, snap)
        assert size > 0 and oxs.read_snapshot(path) == json.loads(json.dumps(snap))
        assert not [f for f in os.listdir(t.path("data")) if f.endswith(".tmp")]
        if importlib.util.find_spec("sunop.katalog_snapshot") is not None:   # W2 moduli bo'lsa — u ham o'qisin
            katalog_snapshot = importlib.import_module("sunop.katalog_snapshot")
            assert katalog_snapshot.load(path) is not None


def test_snapshot_atomar_xatoda_eskisi_qoladi():
    with _Tmp() as t:
        db = _db(t)
        try:
            db.apply(_prods(3), source="ox_excel")
            snap = oxs.build_snapshot(db, source="ox_excel")
        finally:
            db.close()
        path = t.path("katalog.json")
        oxs.write_snapshot(path, snap)
        before = open(path, encoding="utf-8").read()
        orig = oxs.os.replace

        def boom(*a, **k):
            raise OSError(28, "No space left on device")
        oxs.os.replace = boom
        try:
            _raises(oxs.SnapshotError, oxs.write_snapshot, path, dict(snap, source="ox_api"))
        finally:
            oxs.os.replace = orig
        assert open(path, encoding="utf-8").read() == before
        assert not [f for f in os.listdir(t.dir) if f.endswith(".tmp")]
        for bad in (dict(snap, products=[]), dict(snap, source="boshqa"), dict(snap, version=2),
                    dict(snap, products=[dict(snap["products"][0], stock={"spoke9": 1})]),
                    dict(snap, products=[dict(snap["products"][0], price=-5)])):
            _raises(oxs.SnapshotError, oxs.write_snapshot, path, bad)
        assert open(path, encoding="utf-8").read() == before


# ── CLI ──
class _Alerts:
    def __init__(self):
        self.sent = []

    def __enter__(self):
        self.orig = sync_ox._alert
        sync_ox._alert = lambda key, text, level="warn": self.sent.append((key, level, text))
        return self

    def __exit__(self, *exc):
        sync_ox._alert = self.orig


def _run(argv, env=None):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = sync_ox.main(argv, env=env or {})
    return code, out.getvalue()


def test_cli_excel_kamayish_va_tiklanish():
    with _Tmp() as t, _Alerts() as al:
        db_arg, snap = f"sqlite:{t.path('k.db')}", t.path("katalog.json")
        full, small = t.path("full.xlsx"), t.path("small.xlsx")
        _xlsx(full, _HEADER, _excel_rows(10))
        _xlsx(small, _HEADER, _excel_rows(3))
        base = ["--source", "excel", "--db", db_arg, "--snapshot", snap]

        code, out = _run(base + ["--file", full, "--dry-run"])
        assert code == 0 and "dry-run" in out and not os.path.exists(snap)

        code, out = _run(base + ["--file", full])
        assert code == 0, out
        s = oxs.read_snapshot(snap)
        assert s["source"] == "ox_excel" and len(s["products"]) == 10 and not al.sent
        assert s["products"][0]["stock"] == {"hub": 340, "spoke2": 25}

        code, out = _run(base + ["--file", small])                # 3 / 10 — kamayish himoyasi
        assert code == 1 and "kamayish" in out
        assert len(oxs.read_snapshot(snap)["products"]) == 10      # eski snapshot joyida
        assert al.sent and al.sent[-1][0] == "ox_sync" and al.sent[-1][1] == "warn" and "kamayish" in al.sent[-1][2]
        db = oxdb.SqliteCatalogDB(t.path("k.db"))
        try:
            assert db.active_count() == 10 and db.runs(JOB)[0]["ok"] is False
            assert db.state(JOB)["last_error"] and db.state(JOB)["shrink_streak"] == 1
        finally:
            db.close()

        code, out = _run(base + ["--file", small, "--partial"])   # qisman eksport: faol emas qilinmaydi
        assert code == 0 and len(oxs.read_snapshot(snap)["products"]) == 10
        code, out = _run(base + ["--file", small])                # yana xato, keyin to'liq fayl bilan tiklanish
        assert code == 1
        al.sent.clear()
        code, out = _run(base + ["--file", full])
        assert code == 0 and any(k == "ox_sync_ok" and lvl == "ok" for k, lvl, _ in al.sent), al.sent

        code, out = _run(["--snapshot-only", "--db", db_arg, "--snapshot", snap])
        assert code == 0 and len(oxs.read_snapshot(snap)["products"]) == 10
        al.sent.clear()
        code, out = _run(base + ["--file", small, "--force"])
        assert code == 0 and len(oxs.read_snapshot(snap)["products"]) == 3
        # majburan qabul qilingan qisqarish — crit (odam tekshirsin)
        assert any(k == "ox_sync_shrink" and lvl == "crit" for k, lvl, _ in al.sent), al.sent


def test_cli_excel_papka_rejimi_va_xatolar():
    with _Tmp() as t, _Alerts() as al:
        os.makedirs(t.path("eksport"))
        f = t.path("eksport", "ox_2026-10-16.xlsx")
        _xlsx(f, _HEADER, _excel_rows(4))
        old = time.time() - 600
        os.utime(f, (old, old))
        env = {"OX_EXCEL_DIR": t.path("eksport"), "OX_STALE_SOAT": "2"}
        base = ["--source", "excel", "--db", f"sqlite:{t.path('k.db')}", "--snapshot", t.path("katalog.json")]
        code, out = _run(base, env)
        assert code == 0 and "ox_2026-10-16.xlsx" in out and not al.sent
        very_old = time.time() - 5 * 3600                           # eksport 5 soat oldin: ma'lumot eskirgan
        os.utime(f, (very_old, very_old))
        code, out = _run(base, env)
        assert code == 0 and any(k == "katalog_eskirdi" for k, *_ in al.sent), al.sent
        code, out = _run(base, {"OX_EXCEL_DIR": t.path("yoq_papka")})
        assert code == 1 and "eksport fayli yo'q" in out
        code, out = _run(["--source", "excel", "--db", "postgresql://u:parol123@127.0.0.1/x", "--snapshot",
                          t.path("k.json")])
        assert code == 1 and "parol123" not in out and all("parol123" not in a[2] for a in al.sent)


def test_cli_api_ok_va_401():
    fake = _FakeOx([_var(i) for i in range(5)])
    try:
        with _Tmp() as t, _Alerts() as al:
            env = {"OX_BASE_URL": fake.url, "OX_API_TOKEN": TOKEN, "OX_LOCATION_MAP": json.dumps(LOC_MAP),
                   "OX_PAGE_SIZE": "2"}
            base = ["--source", "api", "--db", f"sqlite:{t.path('k.db')}", "--snapshot", t.path("katalog.json")]
            code, out = _run(base, env)
            assert code == 0, out
            s = oxs.read_snapshot(t.path("katalog.json"))
            assert s["source"] == "ox_api" and len(s["products"]) == 5
            assert s["products"][0]["id"] == "ox:1000" and s["products"][0]["stock"] == {"hub": 340, "spoke2": 25.5}
            assert TOKEN not in out

            fake.always = 401
            code, out = _run(base, env)
            assert code == 1 and "401" in out and TOKEN not in out
            assert al.sent and al.sent[-1][0] == "ox_sync" and TOKEN not in al.sent[-1][2]
            assert len(oxs.read_snapshot(t.path("katalog.json"))["products"]) == 5
            db = oxdb.SqliteCatalogDB(t.path("k.db"))
            try:
                runs = db.runs(JOB)
                assert runs[0]["ok"] is False and "OxAuthError" in runs[0]["error"] and runs[1]["ok"] is True
            finally:
                db.close()
    finally:
        fake.close()


def test_cli_tekshir_lokatsiya_va_narx_royxati():
    """--tekshir: OX id'larini ko'rsatadi, hech narsa yozmaydi, token chiqmaydi; 401 -> exit 1."""
    fake = _FakeOx([_var(i) for i in range(5)])
    try:
        with _Tmp() as t:
            env = {"OX_BASE_URL": fake.url, "OX_API_TOKEN": TOKEN}
            code, out = _run(["--tekshir", "--db", f"sqlite:{t.path('k.db')}"], env)
            assert code == 0, out
            assert "11: Склад Чулпон 15А" in out and "12: Магазин Ахангарон" in out, out
            assert "1: Розничная" in out and "2: Оптовая" in out, out
            assert "Труба ПП 20мм белая" in out and "['11', '12', '99']" in out, out
            assert TOKEN not in out
            assert not os.path.exists(t.path("k.db"))          # baza ochilmaydi
            assert fake.count("/variations") == 1                # faqat bitta namuna sahifasi

            fake.always = 401
            code, out = _run(["--tekshir"], env)
            assert code == 1 and "401" in out and TOKEN not in out, out
    finally:
        fake.close()


def test_eskirish_xabari():
    now = datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc)
    st = {"last_ok": now - timedelta(minutes=30), "data_as_of": now - timedelta(minutes=30)}
    assert sync_ox.stale_message(st, snapshot_path="/yoq", max_age_h=2, now=now) is None
    st["last_ok"] = now - timedelta(hours=3)
    assert "eskirdi" in sync_ox.stale_message(st, snapshot_path="/yoq", max_age_h=2, now=now)
    st = {"last_ok": now, "data_as_of": now - timedelta(hours=5)}
    assert "eksport" in sync_ox.stale_message(st, snapshot_path="/yoq", max_age_h=2, now=now)
    assert "hech qachon" in sync_ox.stale_message(None, snapshot_path="/yoq", max_age_h=2, now=now)


# ── Postgres: faqat SQL matni (ulanilmaydi) ──
def _tables(sql: str) -> dict:
    out = {}
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", sql, re.S):
        cols = set()
        for line in m.group(2).splitlines():
            line = line.strip()
            if not line or line.startswith("--"):
                continue
            first = line.split()[0]
            if first.upper() not in ("PRIMARY", "UNIQUE", "CHECK", "FOREIGN", "CONSTRAINT"):
                cols.add(first)
        out[m.group(1)] = cols
    return out


def test_postgres_sql_matni():
    pg = oxdb.PgCatalogDB("postgresql://sinov:yashirin_parol@127.0.0.1:1/kumush")
    assert pg._conn is None and "yashirin_parol" not in repr(pg)
    sql = pg.schema_sql()
    for must in ("CREATE EXTENSION IF NOT EXISTS pg_trgm",
                 "ON products USING gin (name_raw gin_trgm_ops)", "ON product_aliases USING gin (alias gin_trgm_ops)",
                 "ON products (category)", "ON products (brand)", "ON stock (location_id)",
                 "INSERT INTO schema_migrations (version) VALUES ('001_katalog')"):
        assert must in sql, must
    body = "\n".join(ln for ln in sql.splitlines() if not ln.lstrip().startswith("--"))
    assert not re.search(r"(?im)^\s*(BEGIN|COMMIT|ROLLBACK)\s*;", body)   # W6 o'z tranzaksiyasiga o'raydi
    pg_t, lite_t = _tables(sql), _tables(oxdb.SQLITE_SCHEMA)
    want = {"locations", "products", "stock", "product_aliases", "spec_sources", "product_specs",
            "spec_review_queue", "sync_runs", "sync_state", "schema_migrations"}
    assert set(pg_t) == want, set(pg_t)
    assert pg_t == lite_t, {k: pg_t[k] ^ lite_t.get(k, set()) for k in pg_t if pg_t[k] != lite_t.get(k)}
    assert {"job", "started_at", "finished_at", "ok", "rows_in", "rows_changed", "error"} <= pg_t["sync_runs"]
    assert {"ox_id", "name_raw", "row_hash", "synced_at", "sold_by", "price_wholesale"} <= pg_t["products"]
    for name in oxdb.SQL:
        q = pg.q(name)
        assert "?" not in q and q.count("%s") == oxdb.SQL[name].count("?"), name
        assert "%" not in q.replace("%s", ""), name
    assert pg.q("existing") == oxdb.SQL["existing"]
    assert isinstance(oxdb.open_db("postgres", {"DATABASE_URL": "postgresql://a:b@127.0.0.1/x"}), oxdb.PgCatalogDB)
    _raises(oxdb.SyncError, oxdb.open_db, "postgres", {})
    _raises(oxdb.SyncError, oxdb.open_db, "postgresql://a:b@h/x", {})
    _raises(oxdb.SyncError, oxdb.open_db, "mysql:x", {})
    assert isinstance(oxdb.open_db(None, {"DATA_DIR": "x"}), oxdb.SqliteCatalogDB)
    red = oxdb.redact("connect postgresql://u:pw123@h:5432/db failed password=abc Bearer xyz.987", secrets=["zzzz"])
    assert "pw123" not in red and "abc" not in red and "xyz.987" not in red
