"""specs/: manbalar, odobli yig'uvchi (soxta transport — tarmoqsiz), JSON-LD/jadval ajratish, katalogga bog'lash,
tasdiqlash navbati, qo'lda CSV, CLI dry-run va katalog bazasi (oxsync SqliteCatalogDB) bilan birga ishlash."""

import asyncio
import gzip
import http.server
import io
import json
import os
import shutil
import tempfile
import threading
from contextlib import redirect_stdout

import httpx

from specs import manbalar as M
from specs.crawl import SourceReport, crawl_source, process_item
from specs.extract import ExtractedItem, FieldValue, classify_label, detect_lang, extract, risky_value, sitemap_urls
from specs.fetch import BOT_NAME, Fetcher, decode_html, ip_public
from specs.manual import import_csv
from specs.match import CatalogMatcher, score, size_tokens
from specs.store import JsonSpecStore, StoreError, build_snapshot_specs

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "specs")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLIC_IP = "93.184.216.34"
DNS = {"testplast.example": [PUBLIC_IP], "www.testplast.example": [PUBLIC_IP], "boshqa.example": ["93.184.216.35"],
       "ichki.example": ["127.0.0.1"], "aralash.example": [PUBLIC_IP, "10.1.2.3"], "sement.example": [PUBLIC_IP],
       "testplast-sinov.uz": [PUBLIC_IP], "www.testplast-sinov.uz": [PUBLIC_IP]}
CATALOG = [
    {"id": "ox:1", "sku": "A-100", "barcode": "4780000123456", "name": "Труба ППР 20х3,4 PN20 белая",
     "name_uz": "PPR quvur 20x3,4 oq", "brand": "TestPlast", "color": "oq"},
    {"id": "ox:2", "sku": "A-101", "name": "Труба ППР 25х4,2 PN20 белая", "brand": "TestPlast"},
    {"id": "ox:3", "sku": "B-1", "name": "Труба ППР 20 мм", "brand": "BoshqaBrend"},
    {"id": "ox:4", "sku": "TP-PPR-2034", "name": "PPR quvur 20 mm kulrang", "brand": "TestPlast"},
    {"id": "ox:5", "sku": "S-500", "name": "Sement M500 50 kg", "brand": "NamunaSement"},
    {"id": "ox:6", "sku": "S-400", "name": "Sement M400 50 kg", "brand": "NamunaSement"},
    {"id": "ox:7", "sku": "K-1", "name": "Ketmon 2 kg"},
]


def _fix(name: str) -> str:
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def _run(coro):
    return asyncio.run(coro)


class Clock:
    """Soxta soat: sleep vaqtni suradi (sinov sekin bo'lmasin), kutishlar ro'yxatda."""

    def __init__(self):
        self.t = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, d: float) -> None:
        self.sleeps.append(round(d, 3))
        self.t += d


async def fake_resolve(host: str, port: int) -> list[str]:
    if host in DNS:
        return DNS[host]
    raise OSError(f"soxta DNS: {host} yo'q")


class Site:
    """httpx.MockTransport ishlovchisi: 'host/yo'l' -> (status, headers, body) yoki funksiya(request)."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.seen: list[httpx.Request] = []

    def paths(self) -> list[str]:
        return [f"{r.url.host}{r.url.raw_path.decode()}" for r in self.seen]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        r = self.routes.get(f"{request.url.host}{request.url.raw_path.decode()}")
        if callable(r):
            return r(request)
        if r is None:
            return httpx.Response(404, text="topilmadi")
        return _resp(*r)


def _resp(status: int, headers: dict, body) -> httpx.Response:
    """Haqiqiy transport kabi oqim (stream=): javob tanasi o'qilmagan holda keladi."""
    raw = body.encode("utf-8") if isinstance(body, str) else body
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(raw))


HTML = {"content-type": "text/html; charset=utf-8"}
ROBOTS = (200, {"content-type": "text/plain"}, "User-agent: *\nDisallow: /private\n")


def _fetcher(site: Site, clock: Clock | None = None, **kw) -> Fetcher:
    clock = clock or Clock()
    return Fetcher(kontakt="sinov@kumush.example", transport=httpx.MockTransport(site), resolver=fake_resolve,
                   sleep=clock.sleep, clock=clock, **kw)


def _source(**kw) -> M.Source:
    base = dict(id="testplast", manufacturer="ООО «ТестПласт»", base_url="https://testplast.example/",
                brands=("TestPlast",), start_urls=("https://testplast.example/catalog/",), parser="jsonld",
                delay_secs=1.0, url_include=(r"/catalog/[^/]+/$",), lang="ru")
    base.update(kw)
    return M.Source(**base)


def _ru_item() -> ExtractedItem:
    page = extract(_fix("ru_jsonld_quvur.html"), "https://testplast.example/catalog/truba-ppr-pn20-20/", "jsonld")
    assert len(page.items) == 1
    return page.items[0]


# ══ manbalar ═════════════════════════════════════════════════════════════════════════════════════════════════════
def test_manbalar_namuna_fayli_xavfsiz():
    cfg = M.load(M.DEFAULT_PATH)
    assert len(cfg.sources) >= 3
    assert not cfg.kontakt_ok                                    # namuna kontakt — haqiqiy yig'ish ishlamaydi
    for s in cfg.sources:
        assert s.placeholder and not s.enabled and not s.auto_approve, s.id
        assert s.delay_secs >= 1 and 1 <= s.refresh_days <= 3
        assert s.parser in M.PARSERS


def test_manbalar_tekshiruv_va_due():
    ok = {"id": "zavod-1", "manufacturer": "Zavod", "base_url": "https://zavod.uz/",
          "start_urls": ["https://www.zavod.uz/catalog/"], "parser": "table", "refresh_days": 9, "delay_secs": 0.2,
          "enabled": True}
    cfg = M.parse({"umumiy": {"kontakt": "info@kumushnur.uz"}, "manba": [ok]})
    s = cfg.sources[0]
    assert cfg.kontakt_ok and s.enabled and not s.placeholder and not s.auto_approve
    assert s.refresh_days == 3 and s.delay_secs == M.MIN_DELAY_SECS and len(s.warnings) == 2
    assert s.url_allowed("https://zavod.uz/x") and not s.url_allowed("https://boshqa.uz/x")
    assert not s.url_allowed("ftp://zavod.uz/x")
    bad = [
        dict(ok, id="a", parser="css"),
        dict(ok, id="b", base_url="ftp://zavod.uz/"),
        dict(ok, id="c", start_urls=["https://boshqa.uz/catalog/"]),
        dict(ok, id="d", base_url="https://user:pw@zavod.uz/"),
        dict(ok, id="e", base_url="https://zavod.uz:8443/"),
        dict(ok, id="Katta Harf"),
        dict(ok, id="f", base_url="https://zavod.example/", start_urls=["https://zavod.example/c"], auto_approve=True),
        dict(ok, id="g", start_urls=[], sitemap=""),
        dict(ok, id="h", url_include=["(buzuq"]),
    ]
    for b in bad:
        try:
            M.parse({"manba": [b]})
        except M.ManbaError:
            continue
        raise AssertionError(f"xato kutilgan edi: {b['id']}")
    try:
        M.parse({"manba": [ok, ok]})
        raise AssertionError("takror id")
    except M.ManbaError as e:
        assert "takror" in str(e)
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 10, 16, 2, 30, tzinfo=timezone.utc)
    s2 = M.parse({"manba": [dict(ok, refresh_days=2)]}).sources[0]
    assert M.due(s2, None, now)
    assert not M.due(s2, (now - timedelta(days=1)).isoformat(), now)
    assert M.due(s2, (now - timedelta(days=2, hours=-1)).isoformat(), now)      # taymer 1 soat erta — baribir


# ══ fetch: SSRF, robots, hajm, ETag, kechikish ═══════════════════════════════════════════════════════════════════
def test_ip_public():
    for ip in ("8.8.8.8", PUBLIC_IP, "2606:4700:4700::1111"):
        assert ip_public(ip), ip
    for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
               "::1", "fc00::1", "fe80::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::7f00:1",
               "2002:7f00:1::1", "224.0.0.1", "255.255.255.255", "buzuq"):
        assert not ip_public(ip), ip


def test_fetch_manzil_himoyasi():
    site = Site({"testplast.example/robots.txt": ROBOTS})

    async def go():
        async with _fetcher(site) as f:
            out = {}
            for u in ("http://127.0.0.1/", "http://localhost/", "http://[::1]/", "http://10.0.0.5/x",
                      "ftp://testplast.example/", "file:///etc/passwd", "https://a:b@testplast.example/",
                      "https://testplast.example:8080/", "https://yoq.example/", "https://ichki.example/",
                      "https://aralash.example/", "http://2130706433/"):
                out[u] = (await f.fetch(u)).error
            other = await f.fetch("https://boshqa.example/", allowed_hosts={"testplast.example"})
            return out, other.error
    out, other = _run(go())
    assert out["http://127.0.0.1/"] == "ssrf" and out["http://localhost/"] == "ssrf"
    assert out["http://[::1]/"] == "ssrf" and out["http://10.0.0.5/x"] == "ssrf"
    assert out["ftp://testplast.example/"] == "sxema" and out["file:///etc/passwd"] == "sxema"
    assert out["https://a:b@testplast.example/"] == "sxema"
    assert out["https://testplast.example:8080/"] == "port"
    assert out["https://yoq.example/"] == "dns" and out["http://2130706433/"] == "dns"
    assert out["https://ichki.example/"] == "ssrf" and out["https://aralash.example/"] == "ssrf"
    assert other == "host"
    assert site.seen == []                                       # birorta so'rov chiqmadi


def test_fetch_robots_taqiqlaydi():
    site = Site({
        "testplast.example/robots.txt": (200, {}, "User-agent: *\nDisallow: /private\n\n"
                                                  f"User-agent: {BOT_NAME}\nDisallow: /yopiq\nCrawl-delay: 5\n"),
        "testplast.example/catalog/": (200, HTML, "<h1>ok</h1>"),
        "testplast.example/yopiq/a": (200, HTML, "maxfiy"),
        "testplast.example/private/a": (200, HTML, "maxfiy"),
    })
    clock = Clock()

    async def go():
        async with _fetcher(site, clock) as f:
            return [await f.fetch(u, delay=1.0) for u in ("https://testplast.example/yopiq/a",
                                                         "https://testplast.example/catalog/",
                                                         "https://testplast.example/catalog/")]
    blocked, ok1, ok2 = _run(go())
    assert blocked.error == "robots" and blocked.status == 0
    assert ok1.ok and ok2.ok
    assert "testplast.example/yopiq/a" not in site.paths()
    assert site.paths().count("testplast.example/robots.txt") == 1          # robots bir marta olinadi
    assert max(clock.sleeps) >= 5.0                                         # Crawl-delay hurmat qilindi
    assert all(BOT_NAME in r.headers["user-agent"] and "sinov@kumush.example" in r.headers["user-agent"]
               for r in site.seen)

    # robots.txt 5xx — ehtiyot: hammasi taqiq; 404 — cheklov yo'q
    for status, expect in ((503, "robots"), (403, "robots"), (404, "")):
        s2 = Site({"testplast.example/robots.txt": (status, {}, "x"), "testplast.example/a": (200, HTML, "<p>a</p>")})

        async def one():
            async with _fetcher(s2) as f:
                return await f.fetch("https://testplast.example/a")
        assert _run(one()).error == expect, status


def test_fetch_redirect_xususiy_ipga_bloklanadi():
    site = Site({
        "testplast.example/robots.txt": ROBOTS,
        "testplast.example/a": (302, {"location": "http://10.0.0.5/admin"}, ""),
        "testplast.example/b": (301, {"location": "https://ichki.example/"}, ""),
        "testplast.example/c": (302, {"location": "https://boshqa.example/x"}, ""),
        "testplast.example/d": (302, {"location": "/catalog/"}, ""),
        "testplast.example/catalog/": (200, HTML, "<h1>ok</h1>"),
        "testplast.example/loop": (302, {"location": "/loop"}, ""),
    })
    hosts = {"testplast.example", "www.testplast.example"}

    async def go():
        async with _fetcher(site, max_redirects=3) as f:
            out = {k: await f.fetch(f"https://testplast.example/{k}", allowed_hosts=hosts)
                   for k in ("a", "b", "c", "d", "loop")}
            out["b_ochiq"] = await f.fetch("https://testplast.example/b")          # host cheklovisiz ham — ssrf
            return out
    r = _run(go())
    assert r["a"].error == "ssrf" and r["b"].error == "host" and r["c"].error == "host"
    assert r["b_ochiq"].error == "ssrf" and "127.0.0.1" in r["b_ochiq"].detail
    assert r["d"].ok and r["d"].final_url == "https://testplast.example/catalog/"
    assert r["loop"].error == "redirect"
    assert not any(h in p for p in site.paths() for h in ("10.0.0.5", "ichki.example", "boshqa.example"))


def test_fetch_dns_rebinding_haqiqiy_ulanish():
    """DNS tekshiruvda ommaviy IP, ulanishda esa 127.0.0.1 (rebinding): server manzili ulangandan keyin
    tekshiriladi va javob tashlanadi. Haqiqiy soket — faqat localhost (sinov tarmoq bloki ruxsat beradi)."""
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<h1>ichki xizmat</h1>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    class Rebind(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            request.url = request.url.copy_with(scheme="http", host="127.0.0.1", port=port)
            return await super().handle_async_request(request)

    async def go():
        async with Fetcher(kontakt="sinov@kumush.example", transport=Rebind(), resolver=fake_resolve,
                           respect_robots=False) as f:
            return await f.fetch("http://testplast.example/ichki")
    try:
        r = _run(go())
    finally:
        srv.shutdown()
        srv.server_close()
    assert r.error == "ssrf" and "127.0.0.1" in r.detail and r.content == b"" and r.status == 200


def test_fetch_hajm_chegarasi_va_turi():
    big = b"<p>" + b"x" * 300_000 + b"</p>"

    async def stream():
        for _ in range(10):
            yield b"y" * 50_000

    bomb = gzip.compress(b"0" * 5_000_000)
    site = Site({
        "testplast.example/robots.txt": ROBOTS,
        "testplast.example/katta": (200, {**HTML, "content-length": str(len(big))}, big),
        "testplast.example/oqim": lambda req: httpx.Response(200, headers=HTML, content=stream()),
        "testplast.example/bomba": (200, {**HTML, "content-encoding": "gzip"}, bomb),
        "testplast.example/gzip": (200, {**HTML, "content-encoding": "gzip"}, gzip.compress(b"<h1>salom</h1>")),
        "testplast.example/pdf": (200, {"content-type": "application/pdf"}, b"%PDF-1.4"),
    })

    async def go():
        async with _fetcher(site, max_bytes=100_000) as f:
            return {k: await f.fetch(f"https://testplast.example/{k}") for k in ("katta", "oqim", "bomba", "gzip",
                                                                                "pdf")}
    r = _run(go())
    assert r["katta"].error == "hajm" and "Content-Length" in r["katta"].detail
    assert r["oqim"].error == "hajm" and r["oqim"].content == b""
    assert r["bomba"].error == "hajm" and len(bomb) < 100_000                 # siqilgani kichik, ochilgani katta
    assert r["gzip"].ok and r["gzip"].text == "<h1>salom</h1>"
    assert r["pdf"].error == "turi"


def test_fetch_etag_304_va_kechikish():
    def page(req: httpx.Request) -> httpx.Response:
        if req.headers.get("if-none-match") == '"v1"':
            return _resp(304, {"etag": '"v1"'}, b"")
        return _resp(200, {**HTML, "etag": '"v1"', "last-modified": "Wed, 14 Oct 2026 10:00:00 GMT"},
                     _fix("ru_jsonld_quvur.html"))
    site = Site({"testplast.example/robots.txt": ROBOTS, "testplast.example/catalog/p/": page})
    clock = Clock()

    async def go():
        async with _fetcher(site, clock) as f:
            first = await f.fetch("https://testplast.example/catalog/p/", delay=2.0)
            second = await f.fetch("https://testplast.example/catalog/p/", delay=2.0, etag=first.etag,
                                   last_modified=first.last_modified)
            return first, second
    first, second = _run(go())
    assert first.ok and not first.not_modified and len(first.sha256) == 64 and "Труба" in first.text
    assert second.ok and second.not_modified and second.etag == '"v1"' and second.content == b""
    assert site.seen[-1].headers["if-modified-since"] == "Wed, 14 Oct 2026 10:00:00 GMT"
    assert clock.sleeps and min(clock.sleeps) >= 1.0 and 2.0 in clock.sleeps   # bitta hostga >= delay


def test_decode_cp1251_va_meta():
    text = _fix("pdf_boyoq.html")
    assert decode_html(text.encode("cp1251"), "text/html") == text            # <meta charset=windows-1251>
    assert decode_html(text.encode("cp1251"), "text/html; charset=windows-1251") == text
    assert decode_html("Состав: цемент".encode("utf-8")) == "Состав: цемент"


# ══ extract ══════════════════════════════════════════════════════════════════════════════════════════════════════
def test_jsonld_ruscha_quvur():
    it = _ru_item()
    assert it.method == "jsonld" and it.brand == "TestPlast" and it.manufacturer == "ООО «ТестПласт»"
    assert it.sku == "TP-PPR-2034" and it.mpn == "PPR-20-PN20" and it.gtin == "4780000123456"
    f = it.fields
    assert f["material"].value.startswith("Полипропилен") and f["material"].lang == "ru"
    assert f["material"].value_ru == f["material"].value and f["material"].value_uz is None   # tarjima keyin, oflayn
    assert f["mamlakat"].value_uz == "O'zbekiston" and f["mamlakat"].value_ru == "Узбекистан"
    assert f["standart"].value == "ГОСТ 32415-2013"
    assert f["kafolat"].value == "50 лет" and "водоснабжения" in f["qollanilishi"].value
    assert "Наружный диаметр: 20 мм" in f["olcham"].value and "Длина: 4 м" in f["olcham"].value
    assert f["ogirlik"].value == "0.172 kg" and f["ogirlik"].lang == "neutral"
    assert f["ishlab_chiqaruvchi"].value_uz == f["ishlab_chiqaruvchi"].value_ru == "ООО «ТестПласт»"
    dump = json.dumps(it.to_dict(), ensure_ascii=False)
    assert "9900" not in dump and "9 900" not in dump and "InStock" not in dump      # narx/qoldiq olinmaydi
    assert "Наличие" not in it.extra and "Рабочее давление" in it.extra
    assert "+998" not in dump                                               # sahifadagi telefon faktga tushmadi
    assert it.datasheets == ["https://testplast.example/upload/docs/sertifikat-ppr.pdf"]
    assert ExtractedItem.from_dict(it.to_dict()).facts_hash() == it.facts_hash()


def test_jadval_ozbekcha_sement():
    page = extract(_fix("uz_jadval_sement.html"), "https://sement.example/uz/mahsulot/m500/", "table")
    assert len(page.items) == 1 and page.lang == "uz"
    it = page.items[0]
    assert it.method == "meta" and it.name == "Portlandsement M500 D0, 50 kg" and it.brand == "NamunaSement"
    assert it.gtin == "4780000654321" and it.grade == "M500"
    f = it.fields
    assert f["tarkib"].lang == "uz" and "klinkeri 95 %" in f["tarkib"].value_uz and f["tarkib"].value_ru is None
    assert f["ogirlik"].value == "50 kg" and f["ogirlik"].value_uz == f["ogirlik"].value_ru == "50 kg"
    assert f["standart"].value == "GOST 31108-2016"
    assert f["mamlakat"].value_uz == "O'zbekiston"                           # apostrof ASCII ga keltirildi
    assert "Poydevor" in f["qollanilishi"].value_uz and "Namuna Sement" in f["ishlab_chiqaruvchi"].value
    assert "Narxi" not in it.extra and "Saqlash muddati" in it.extra
    assert "+998" not in json.dumps(it.to_dict(), ensure_ascii=False)


def test_kirill_ozbekcha_meta():
    page = extract(_fix("uz_kirill_meta.html"), "https://ketmon.example/k/1", "jsonld")
    it = page.items[0]
    assert it.name == "Кетмон пўлат, 2 кг"
    for k in ("material", "mamlakat", "qollanilishi"):
        assert it.fields[k].lang == "uz" and it.fields[k].value_uz, k
    assert it.fields["ogirlik"].value == "2 кг" and it.fields["ogirlik"].lang == "neutral"
    assert "Телефон" not in it.extra and "+998" not in json.dumps(it.to_dict(), ensure_ascii=False)


def test_pdf_link_va_royxat_sahifasi():
    page = extract(_fix("pdf_boyoq.html"), "https://testcolor.example/p/fasad", "pdf-link")
    assert len(page.items) == 1 and not page.items[0].fields
    assert page.items[0].datasheets == ["https://testcolor.example/files/testcolor-fasad-tds.pdf",
                                        "https://testcolor.example/files/fasad-sertifikat.pdf"]
    lst = extract(_fix("katalog_royxat.html"), "https://testplast.example/catalog/", "jsonld")
    assert lst.items == []                                                   # bitta "Применение:" — mahsulot emas
    assert "https://testplast.example/catalog/truba-ppr-pn20-20/" in lst.links
    assert not any(u.startswith("mailto:") for u in lst.links)


def test_yordamchi_funksiyalar():
    assert classify_label("Материал изготовления") == ("field", "material")
    assert classify_label("Ishlab chiqarilgan mamlakat") == ("field", "mamlakat")
    assert classify_label("Страна-производитель") == ("field", "mamlakat")
    assert classify_label("Qollanilishi") == ("field", "qollanilishi")             # apostrofsiz
    assert classify_label("Артикул") == ("id", "sku") and classify_label("Цвет") == ("id", "color")
    assert classify_label("Рабочее давление") == ("", "")
    assert detect_lang("20 мм") == "neutral" and detect_lang("PN20") == "neutral"
    assert detect_lang("белый цвет") == "ru" and detect_lang("оқ ранг") == "uz" and detect_lang("oq rang va") == "uz"
    assert risky_value("Тел: +998 71 200 00 00") and risky_value("www.zavod.uz") and not risky_value("ГОСТ 32415-2013")
    pages, nested = sitemap_urls("<urlset><url><loc>https://a.uz/p?x=1&amp;y=2</loc></url></urlset>")
    assert pages == ["https://a.uz/p?x=1&y=2"] and nested == []
    pages, nested = sitemap_urls("<sitemapindex><sitemap><loc>https://a.uz/s1.xml</loc></sitemap></sitemapindex>")
    assert pages == [] and nested == ["https://a.uz/s1.xml"]
    assert size_tokens("Труба ППР PN20 20х3,4 мм") == {"dim": {"20x3.4"}, "mm": {"20", "3.4"}, "g_pn": {"20"}}
    assert size_tokens("Sement M500 50kg") == {"kg": {"50"}, "g_m": {"500"}}


# ══ match ════════════════════════════════════════════════════════════════════════════════════════════════════════
def test_moslash_baholari():
    it = _ru_item()
    by = {p["id"]: p for p in CATALOG}
    s1, why1 = score(it, by["ox:1"])
    assert s1 >= 0.97 and "gtin" in why1 and "brend" in why1
    assert score(it, by["ox:3"]) == (0.0, ("brend_mos_emas",))              # boshqa brend — hech qachon
    s2, why2 = score(it, by["ox:2"])
    assert s2 <= 0.5 and "olcham_ziddiyat" in why2                         # 25 mm != 20 mm
    s4, why4 = score(it, by["ox:4"])
    assert s4 >= 0.85 and "kod" in why4                                    # artikul + brend + o'lcham
    m = CatalogMatcher(CATALOG).match(it)
    assert m.best.product_id == "ox:1" and not m.ambiguous and m.auto_ok()

    cem = extract(_fix("uz_jadval_sement.html"), "https://sement.example/uz/mahsulot/m500/", "table").items[0]
    s5, why5 = score(cem, by["ox:5"])
    assert 0.6 <= s5 < 0.85 and "kod" not in why5                          # faqat nom — avto-tasdiq yo'q
    assert score(cem, by["ox:6"])[0] <= 0.5                                # M400 != M500
    assert CatalogMatcher(CATALOG).match(cem).best.product_id == "ox:5"

    # brendsiz — 0.84 dan oshmaydi; ikki rangli bir xil nom — noaniq
    ketmon = extract(_fix("uz_kirill_meta.html"), "https://ketmon.example/k/1", "jsonld").items[0]
    sk, whyk = score(ketmon, by["ox:7"])
    assert sk <= 0.84 and "brend_nomalum" in whyk
    twins = [{"id": "ox:10", "name": "Kabel VVG 3x2.5 oq", "brand": "TestPlast"},
             {"id": "ox:11", "name": "Kabel VVG 3x2.5 qora", "brand": "TestPlast"}]
    cab = ExtractedItem(url="https://testplast.example/catalog/k/", method="meta", name="Kabel VVG 3x2.5",
                        brand="TestPlast")
    mt = CatalogMatcher(twins).match(cab)
    assert mt.ambiguous and not mt.auto_ok()
    assert CatalogMatcher(CATALOG).resolve("A-100") == "ox:1" and CatalogMatcher(CATALOG).resolve("5") == "ox:5"
    assert CatalogMatcher(CATALOG).resolve("4780000123456") == "ox:1"
    assert CatalogMatcher(CATALOG).resolve("yo'q") is None


# ══ navbat, tasdiqlash, eskirgan ═════════════════════════════════════════════════════════════════════════════════
def test_navbat_avto_tasdiq_va_eskirgan():
    tmp = tempfile.mkdtemp(prefix="specs_")
    try:
        store = JsonSpecStore(tmp)
        matcher = CatalogMatcher(CATALOG)
        src = _source()
        rep = SourceReport(source_id=src.id)
        it = _ru_item()
        assert _run(process_item(it, src, store, matcher, rep)) == "navbat"        # auto_approve o'chiq
        assert _run(process_item(it, src, store, matcher, rep)) == "takror"
        q = store.queue_list()
        assert len(q) == 1 and q[0]["product_id"] == "ox:1" and "avto_ochiq" in q[0]["reasons"]
        assert store.snapshot_specs() == {}                                        # odam tasdiqlamaguncha botda yo'q
        with open(os.path.join(tmp, "specs_queue.json"), encoding="utf-8") as f:
            assert json.load(f)["items"][0]["status"] == "pending"

        n = store.approve(q[0]["id"], by="Sherzod")
        assert n == len(it.fields)
        snap = store.snapshot_specs()["ox:1"]
        assert {e["field"] for e in snap} == set(it.fields)
        assert all(set(e) == {"field", "value_uz", "value_ru", "source", "url", "fetched_at"} for e in snap)
        try:
            store.approve(q[0]["id"], by="Sherzod")
            raise AssertionError("ikki marta tasdiq")
        except StoreError:
            pass
        # o'zgarmagan sahifa — navbatga tushmaydi
        assert _run(process_item(it, src, store, matcher, rep)) == "ozgarmagan"
        # kafolat o'zgardi, olcham yo'qoldi -> yangi nomzod; eski kafolat tasdiqlangan qoladi; olcham stale
        it2 = ExtractedItem.from_dict(it.to_dict())
        it2.fields["kafolat"] = FieldValue.make("kafolat", "25 лет", "Гарантийный срок", "ru")
        del it2.fields["olcham"]
        assert _run(process_item(it2, src, store, matcher, rep)) == "navbat"
        pend = store.queue_list()
        assert len(pend) == 1 and pend[0]["changed_fields"] == ["kafolat"]
        snap = {e["field"]: e for e in store.snapshot_specs()["ox:1"]}
        assert snap["kafolat"]["value_ru"] == "50 лет" and "olcham" not in snap   # stale botga chiqmaydi
        assert any(f["stale"] for f in store.facts_for("ox:1") if f["field"] == "olcham")
        assert store.reject(pend[0]["id"], by="Sherzod", note="tekshiriladi")
        assert store.queue_list(status="rejected")[0]["note"] == "tekshiriladi"
        # o'lcham sahifaga qaytdi — yana botga chiqadi (snapshot qayta quriladi)
        rep_back = SourceReport(source_id=src.id)
        assert _run(process_item(it, src, store, matcher, rep_back)) == "ozgarmagan"
        assert rep_back.restored_facts == 1 and rep_back.snapshot_changed
        assert "olcham" in {e["field"] for e in store.snapshot_specs()["ox:1"]}

        # auto_approve yoqilgan manba: ishonch yuqori -> avto; xavfli qiymat (telefon) -> navbat
        tmp2 = tempfile.mkdtemp(prefix="specs_")
        try:
            st2 = JsonSpecStore(tmp2)
            src2 = _source(auto_approve=True)
            r2 = SourceReport(source_id=src2.id)
            assert _run(process_item(_ru_item(), src2, st2, matcher, r2)) == "avto"
            assert r2.auto_approved == 1 and st2.queue_list(status="approved")[0]["decided_by"] == "avto:testplast"
            risky = _ru_item()
            risky.url = "https://testplast.example/catalog/boshqa/"
            risky.fields["qollanilishi"] = FieldValue.make("qollanilishi", "Звоните +998 71 200 00 00", "Применение",
                                                           "ru")
            assert _run(process_item(risky, src2, st2, matcher, r2)) == "navbat"
            assert "xavfli_qiymat" in st2.queue_list()[0]["reasons"]
            # katalogda yo'q mahsulot navbatga tushmaydi
            alien = ExtractedItem(url="https://testplast.example/catalog/z/", method="meta", name="Унитаз керамический",
                                  brand="TestPlast")
            alien.set_field("material", "керамика")
            assert _run(process_item(alien, src2, st2, matcher, r2)) == "boglanmadi"
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_snapshot_specs_qolda_ustun():
    rows = [
        {"product_id": "ox:1", "field": "tarkib", "value_uz": "sayt", "value_ru": None, "source": "site",
         "approved": True, "stale": False, "url": "https://a", "fetched_at": "t"},
        {"product_id": "ox:1", "field": "tarkib", "value_uz": "qo'lda", "value_ru": None, "source": "manual",
         "approved": True, "stale": False, "url": "", "fetched_at": "t"},
        {"product_id": "ox:1", "field": "material", "value_uz": None, "value_ru": None, "source": "site",
         "approved": True, "stale": False},                                     # faqat inglizcha — chiqmaydi
        {"product_id": "ox:2", "field": "tarkib", "value_uz": "x", "source": "site", "approved": False},
    ]
    out = build_snapshot_specs(rows)
    assert out == {"ox:1": [{"field": "tarkib", "value_uz": "qo'lda", "value_ru": None, "source": "manual",
                             "url": "", "fetched_at": "t"}]}


# ══ qo'lda CSV ═══════════════════════════════════════════════════════════════════════════════════════════════════
def test_qolda_csv_import():
    tmp = tempfile.mkdtemp(prefix="specs_")
    try:
        store = JsonSpecStore(tmp)
        matcher = CatalogMatcher(CATALOG)
        good = ("ox_id;sku;field;value_uz;value_ru;source\n"
                "7;;material;po'lat, dastasi yog'och;сталь, черенок деревянный;manual\n"
                ";K-1;Ishlab chiqarilgan mamlakat;O'zbekiston;Узбекистан;\n"
                "ox:7;;qollanilishi;bog' va tomorqa ishlari uchun;;manual\n")
        bad = good + "ox:7;;narx;10000;;manual\n" + "999;;tarkib;x;;manual\n" + "ox:7;;tarkib;<namuna>;;manual\n"
        p_bad = os.path.join(tmp, "bad.csv")
        with open(p_bad, "w", encoding="utf-8-sig") as f:                     # Excel BOM bilan
            f.write(bad)
        rep = import_csv(p_bad, store, matcher, by="Sherzod")
        assert not rep.ok and rep.written == 0 and len(rep.errors) == 3
        assert any("narx" in e for e in rep.errors) and any("999" in e for e in rep.errors)
        assert store.facts_for("ox:7") == []                                    # yarim import yo'q
        p_good = os.path.join(tmp, "good.csv")
        with open(p_good, "w", encoding="cp1251") as f:                      # eski Excel: cp1251 va TAB
            f.write(good.replace(";", "\t"))
        dry = import_csv(p_good, store, matcher, dry_run=True)
        assert dry.ok and dry.written == 0 and len(dry.facts) == 3 and store.facts_for("ox:7") == []
        rep = import_csv(p_good, store, matcher, by="Sherzod")
        assert rep.ok and rep.written == 3, rep.errors
        facts = {f["field"]: f for f in store.facts_for("ox:7")}
        assert facts["mamlakat"]["value_ru"] == "Узбекистан" and facts["material"]["approved"]
        assert facts["material"]["source"] == "manual" and facts["material"]["approved_by"] == "qolda:Sherzod"
        snap = {e["field"] for e in store.snapshot_specs()["ox:7"]}
        assert snap == {"material", "mamlakat", "qollanilishi"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══ to'liq yig'ish (soxta sayt) ══════════════════════════════════════════════════════════════════════════════════
def _crawl_site() -> Site:
    page1 = _fix("ru_jsonld_quvur.html")

    def product(req: httpx.Request) -> httpx.Response:
        if req.headers.get("if-none-match") == '"p1"':
            return _resp(304, {"etag": '"p1"'}, b"")
        return _resp(200, {**HTML, "etag": '"p1"'}, page1)
    sitemap = ("<?xml version='1.0'?><urlset>"
               "<url><loc>https://testplast-sinov.uz/catalog/truba-ppr-pn20-20/</loc></url>"
               "<url><loc>https://testplast-sinov.uz/private/x/</loc></url>"
               "<url><loc>https://boshqa.example/catalog/y/</loc></url></urlset>")
    return Site({
        "testplast-sinov.uz/robots.txt": ROBOTS,
        "testplast-sinov.uz/sitemap.xml": (200, {"content-type": "application/xml"}, sitemap),
        "testplast-sinov.uz/catalog/": (200, HTML, _fix("katalog_royxat.html")),
        "testplast-sinov.uz/catalog/truba-ppr-pn20-20/": product,
        "testplast-sinov.uz/catalog/truba-ppr-pn20-25/": (200, HTML, "<html><h1>Труба 25</h1></html>"),
        "testplast-sinov.uz/private/admin/": (200, HTML, "maxfiy"),
    })


def test_crawl_toliq_va_qayta_304():
    tmp = tempfile.mkdtemp(prefix="specs_")
    try:
        store = JsonSpecStore(tmp)
        matcher = CatalogMatcher(CATALOG)
        src = _source(base_url="https://testplast-sinov.uz/", start_urls=("https://testplast-sinov.uz/catalog/",),
                      sitemaps=("https://testplast-sinov.uz/sitemap.xml",))
        site = _crawl_site()

        async def go():
            async with _fetcher(site) as f:
                return await crawl_source(src, store, matcher, f)
        rep = _run(go())
        assert rep.ok, rep.to_dict()
        assert rep.robots_ok is True and rep.product_pages == 1 and rep.queued == 1 and rep.auto_approved == 0
        paths = site.paths()
        assert not any("/private" in p for p in paths) and not any("boshqa.example" in p for p in paths)
        assert paths.count("testplast-sinov.uz/catalog/truba-ppr-pn20-20/") == 1      # sitemap + havola: bir marta
        st = store.source_get("testplast")
        assert st["last_ok"] and st["last_error"] == "" and st["last_report"]["queued"] == 1
        pg = store.page_get("https://testplast-sinov.uz/catalog/truba-ppr-pn20-20/")
        assert pg["kind"] == "product" and pg["etag"] == '"p1"' and len(pg["sha256"]) == 64

        site2 = _crawl_site()

        async def again():
            async with _fetcher(site2) as f:
                return await crawl_source(src, store, matcher, f)
        rep2 = _run(again())
        assert rep2.ok and rep2.not_modified == 1 and rep2.queued == 0
        req = [r for r in site2.seen if r.url.path == "/catalog/truba-ppr-pn20-20/"][0]
        assert req.headers["if-none-match"] == '"p1"'
        assert len(store.queue_list()) == 1

        # robots hammasini taqiqlasa — manba muvaffaqiyatsiz, last_ok surilmaydi
        site3 = Site({"testplast-sinov.uz/robots.txt": (200, {}, "User-agent: *\nDisallow: /\n")})
        src3 = _source(id="yopiq", base_url="https://testplast-sinov.uz/",
                       start_urls=("https://testplast-sinov.uz/catalog/",))

        async def closed():
            async with _fetcher(site3) as f:
                return await crawl_source(src3, store, matcher, f)
        rep3 = _run(closed())
        assert not rep3.ok and "robots" in rep3.error
        assert not store.source_get("yopiq").get("last_ok") and store.source_get("yopiq")["last_error"]
        assert [p for p in site3.paths() if not p.endswith("robots.txt")] == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ══ CLI ══════════════════════════════════════════════════════════════════════════════════════════════════════════
def _cli(argv: list[str]) -> tuple[int, str]:
    import specs_run
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = specs_run.main(argv)
    return code, buf.getvalue()


def _listing(path: str) -> list[str]:
    out = []
    for root, _dirs, files in os.walk(path):
        out += [os.path.join(root, f) for f in files]
    return sorted(out)


def test_cli_dry_run_tarmoqsiz_va_yozmaydi():
    data = os.environ["DATA_DIR"]
    os.makedirs(data, exist_ok=True)
    before = _listing(data)
    code, out = _cli(["yigish", "--dry-run"])
    assert code == 0 and "DRY-RUN" in out and "namuna-quvur" in out and "yig'ilmaydi" in out
    tmp = tempfile.mkdtemp(prefix="specs_")
    try:
        toml = os.path.join(tmp, "m.toml")
        with open(toml, "w", encoding="utf-8") as f:
            f.write('[umumiy]\nkontakt = "info@kumushnur.uz"\n[[manba]]\nid = "zavod"\nmanufacturer = "Zavod"\n'
                    'base_url = "https://zavod.uz/"\nstart_urls = ["https://zavod.uz/c/"]\nenabled = true\n')
        code, out = _cli(["--manbalar", toml, "yigish", "--dry-run"])
        assert code == 0 and '"holat": "yig\'iladi"' in out
        code, out = _cli(["--manbalar", toml, "manbalar"])
        assert code == 0 and "zavod" in out
        with open(toml, "a", encoding="utf-8") as f:
            f.write('[[manba]]\nid = "zavod"\nmanufacturer = "Z"\nbase_url = "ftp://x/"\nstart_urls = ["ftp://x/"]\n')
        code, out = _cli(["--manbalar", toml, "yigish", "--dry-run"])
        assert code == 1 and "❌" in out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    code, out = _cli(["yigish"])                                    # namuna kontakt — haqiqiy yig'ish rad etiladi
    assert code == 1 and "kontakt" in out
    code, out = _cli(["ajrat", os.path.join(FIX, "uz_jadval_sement.html"), "--url", "https://sement.example/uz/m/",
                      "--parser", "table"])
    assert code == 0 and "Portlandsement" in out and "tarkib" in out
    assert _listing(data) == before                                 # hech narsa yozilmadi


def test_cli_qolda_navbat_holat_json():
    tmp = tempfile.mkdtemp(prefix="specs_cli_")
    old = {k: os.environ.get(k) for k in ("DATA_DIR", "SPECS_STORE", "KATALOG_SNAPSHOT")}
    os.environ.update(DATA_DIR=tmp, SPECS_STORE="json", KATALOG_SNAPSHOT=os.path.join(tmp, "katalog.json"))
    try:
        with open(os.path.join(tmp, "katalog.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "generated_at": "2026-10-16T12:00:00+05:00", "source": "fixture",
                       "locations": [], "products": CATALOG}, f, ensure_ascii=False)
        csv_path = os.path.join(tmp, "q.csv")
        with open(csv_path, "w", encoding="utf-8") as f:
            f.write("sku;field;value_uz;value_ru\nK-1;material;po'lat;сталь\n")
        code, out = _cli(["qolda", csv_path, "--dry-run"])
        assert code == 0 and "DRY-RUN" in out and not os.path.exists(os.path.join(tmp, "specs_facts.json"))
        code, out = _cli(["qolda", csv_path, "--kim", "Sherzod"])
        assert code == 0 and "yozildi: 1" in out and "JSON ombor" in out      # JSON: snapshot bazadan quriladi
        with open(os.path.join(tmp, "specs_facts.json"), encoding="utf-8") as f:
            assert json.load(f)["facts"][0]["approved_by"] == "qolda:Sherzod"
        with open(csv_path, "a", encoding="utf-8") as f:
            f.write("K-1;narx;100;\n")
        code, out = _cli(["qolda", csv_path])
        assert code == 1 and "hech narsa yozilmadi" in out
        code, out = _cli(["navbat"])
        assert code == 0 and "navbat (pending): 0" in out
        code, out = _cli(["holat"])
        assert code == 0 and '"qolda": 1' in out
        code, out = _cli(["tasdiqla", "q-yoq", "--kim", "Sherzod"])
        assert code == 1 and "navbatda yo'q" in out
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


# ══ katalog bazasi (W3 oxsync.db, SQLite) ════════════════════════════════════════════════════════════════════════
def test_db_ombor_sqlite_va_snapshot():
    try:
        from oxsync import db as oxdb
        from oxsync import snapshot as oxsnap
    except ImportError as e:
        raise AssertionError(f"oxsync (W3) import qilinmadi: {e}") from None
    from specs.store_db import DbSpecStore
    tmp = tempfile.mkdtemp(prefix="specs_db_")
    db = oxdb.SqliteCatalogDB(os.path.join(tmp, "katalog.db"))
    store = None
    snap_path = os.path.join(tmp, "katalog.json")                  # umumiy sinov snapshot'iga tegmaymiz
    old_snap = os.environ.get("KATALOG_SNAPSHOT")
    os.environ["KATALOG_SNAPSHOT"] = snap_path
    try:
        db.init_schema()
        with db._tx() as cur:
            cur.execute("INSERT INTO locations (code, name_uz) VALUES (?, ?)", ("hub", "Markaziy omborxona"))
            for oid, name in (("1", "Труба ППР 20х3,4 PN20 белая"), ("7", "Ketmon 2 kg")):
                cur.execute("INSERT INTO products (ox_id, name_raw, row_hash, synced_at, active) "
                            "VALUES (?, ?, ?, ?, ?)", (oid, name, "h", "2026-10-16T00:00:00+00:00", 1))
        store = DbSpecStore(db, state_dir=tmp)
        src = _source()
        assert store.register_source(src) == store.register_source(src)          # takror qator yo'q
        rep = SourceReport(source_id=src.id)
        it = _ru_item()
        assert _run(process_item(it, src, store, CatalogMatcher(CATALOG), rep)) == "navbat"
        assert _run(process_item(it, src, store, CatalogMatcher(CATALOG), rep)) == "takror"
        q = store.queue_list()
        assert len(q) == 1 and q[0]["product_id"] == "ox:1" and q[0]["extracted"]["gtin"] == "4780000123456"
        n = store.approve(q[0]["id"], by="Sherzod")      # snapshot hali yo'q — qurilmaydi (sync_ox yaratadi)
        assert n == len(it.fields) and not os.path.exists(snap_path)
        with open(snap_path, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "products": []}, f)
        snap = store.run(oxsnap.build_snapshot, db, source="fixture")          # bazaning o'z oqimida
        p1 = next(p for p in snap["products"] if p["id"] == "ox:1")
        fields = {s["field"]: s for s in p1["specs"]}
        assert fields["mamlakat"]["value_uz"] == "O'zbekiston" and fields["kafolat"]["value_ru"] == "50 лет"
        assert store.snapshot_specs()["ox:1"]
        # dashboard 'approved' qilgan (fakt yozilmagan) nomzod -> promote_approved
        it2 = ExtractedItem(url="https://testplast.example/catalog/k/", method="meta", name="Ketmon")
        it2.set_field("material", "po'lat")
        qid, created = store.queue_add({"source_id": src.id, "url": it2.url, "product_id": "ox:7",
                                        "confidence": 0.6, "extracted": it2.to_dict(),
                                        "facts_hash": it2.facts_hash()})
        assert created
        def dashboard_approves():
            with db._tx() as cur:
                cur.execute("UPDATE spec_review_queue SET status = ?, reviewed_by = ? WHERE id = ?",
                            ("approved", "dashboard:rop", int(qid)))
        store.run(dashboard_approves)
        assert store.promote_approved() == 1 and store.promote_approved() == 0
        # tasdiq (publish=True) snapshot faylini bazadan qayta quradi: bot darhol ko'radi
        it3 = ExtractedItem(url="https://testplast.example/catalog/k2/", method="meta", name="Ketmon")
        it3.set_field("mamlakat", "O'zbekiston")
        qid3, _ = store.queue_add({"source_id": src.id, "url": it3.url, "product_id": "ox:7", "confidence": 0.7,
                                   "extracted": it3.to_dict(), "facts_hash": it3.facts_hash()})
        store.approve(qid3, by="Sherzod")
        with open(snap_path, encoding="utf-8") as f:
            published = json.load(f)
        p7 = next(p for p in published["products"] if p["id"] == "ox:7")
        assert {s["field"] for s in p7["specs"]} == {"material", "mamlakat"}
        try:
            store.approve(qid3, by="Sherzod")
            raise AssertionError("ikki marta tasdiq")
        except StoreError:
            pass
        assert {f["field"]: f["value_uz"] for f in store.facts_for("ox:7")} == {"material": "po'lat",
                                                                          "mamlakat": "O'zbekiston"}
        # sahifadan yo'qolgan maydon -> stale, snapshot'dan chiqadi
        page_now = {k: {"value": v.value, "value_uz": v.value_uz, "value_ru": v.value_ru}
                    for k, v in it.fields.items() if k != "kafolat"}
        res = store.refresh_from_page(it.url, ["ox:1"], page_now)
        assert res["stale"] == ["kafolat"] and not res["changed"]
        snap = store.run(oxsnap.build_snapshot, db, source="fixture")
        p1 = next(p for p in snap["products"] if p["id"] == "ox:1")
        assert "kafolat" not in {s["field"] for s in p1["specs"]}
        assert store.stats()["eskirgan"] == 1
        # to'liq yig'ish bazali omborda: sync_runs / sync_state (job = specs:<id>) va spec_sources.last_ok
        src_c = _source(id="sinov-db", base_url="https://testplast-sinov.uz/",
                        start_urls=("https://testplast-sinov.uz/catalog/",),
                        sitemaps=("https://testplast-sinov.uz/sitemap.xml",))

        async def crawl():
            async with _fetcher(_crawl_site()) as f:
                return await crawl_source(src_c, store, CatalogMatcher(CATALOG), f)
        rep_c = _run(crawl())
        assert rep_c.ok, rep_c.to_dict()
        st = store.run(db.state, "specs:sinov-db")
        assert st and st["last_ok"] and not st["last_error"]
        runs = store.run(db.runs, "specs:sinov-db")
        assert len(runs) == 1 and runs[0]["ok"] is True and runs[0]["rows_in"] == rep_c.pages

        def last_ok_row():
            with db._tx(write=False) as cur:
                cur.execute("SELECT last_ok, approved FROM spec_sources WHERE base_url = ?",
                            ("https://testplast-sinov.uz/",))
                return cur.fetchone()
        row = store.run(last_ok_row)
        assert row and row[0] and not row[1]                      # enabled = false manba — approved emas
    finally:
        if old_snap is None:
            os.environ.pop("KATALOG_SNAPSHOT", None)
        else:
            os.environ["KATALOG_SNAPSHOT"] = old_snap
        if store is not None:
            store.close()
        else:
            db.close()
        shutil.rmtree(tmp, ignore_errors=True)
