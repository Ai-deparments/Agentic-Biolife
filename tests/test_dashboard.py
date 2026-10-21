"""
Dashboard (W4): kirish, sessiya cookie, CSRF, kirish chegarasi, sahifalar, murojaat holati, XSS, CSV, ixtiyoriy
modullarsiz ishlash. FastAPI TestClient (tarmoqsiz, jarayon ichida), vaqtinchalik SQLite (jurnal.finish_call bilan
yozilgan haqiqiy calls qatorlari + shartnomadagi murojaatlar jadvali), kichik snapshot va soxta CatalogDB.
"""

import csv
import importlib
import io
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import time
import warnings
from datetime import timedelta

warnings.filterwarnings("ignore", message=".*httpx.*")      # starlette TestClient: "httpx2 o'rnating" ogohlantirishi

from fastapi.testclient import TestClient  # noqa: E402

from dashboard import auth  # noqa: E402
from dashboard import data as ddata  # noqa: E402
from dashboard.app import Sozlama, create_app  # noqa: E402
from dashboard.data import KatalogBaza, MavjudEmas, Murojaatlar, bugun, hozir, iso  # noqa: E402
from sunop import jurnal  # noqa: E402

logging.getLogger("dashboard").addHandler(logging.NullHandler())   # sinov chiqishida login ogohlantirishlari yo'q

PAROL = "sinov-parol-123"
HASH = auth.parol_hash(PAROL, n=2 ** 10)                   # sinovda tez (ishda standart 2**15, p=3)
TEL = "998901234567"
TEL2 = "998971112233"
XSS = "<script>alert('xss')</script>"

# QURILISH_REJASI.md §3 dagi sxema (W1 moduli bo'lmasa ham sinov shu jadval bilan)
MUROJAAT_SXEMA = """
CREATE TABLE IF NOT EXISTS murojaatlar (
  id INTEGER PRIMARY KEY,
  call_id TEXT, created_at TEXT NOT NULL, phone TEXT, lang TEXT,
  turi TEXT NOT NULL CHECK (turi IN ('shikoyat','qaytarish','b2b','savol','hr','rop')),
  holat TEXT NOT NULL DEFAULT 'yangi' CHECK (holat IN ('yangi','jarayonda','hal_qilindi','yopildi')),
  mazmun TEXT NOT NULL,
  izoh TEXT
);
"""


def _papka() -> str:
    return tempfile.mkdtemp(prefix="dash_", dir=os.environ.get("DATA_DIR") or None)


def _baza(papka: str, *, murojaat_jadvali: bool = True) -> str:
    db = os.path.join(papka, "kumush.db")
    t = hozir()
    calls = [
        {"id": "c-uz-1", "phone": TEL, "lang": "uz", "ended_by": "mijoz", "start": t - timedelta(seconds=1),
         "turns": [{"time": "10:00:01", "latency_ms": "820", "user_text": "Salom, sement bormi?",
                    "bot_text": "Assalomu alaykum! Ha, M400 sement bor."}]},
        {"id": "c-ru-1", "phone": TEL2, "lang": "ru", "ended_by": "bot", "start": t - timedelta(days=3),
         "turns": [{"time": "11:00:00", "latency_ms": "900", "user_text": f"Труба {XSS}", "bot_text": "Есть."}]},
        {"id": "c-jim-1", "phone": "", "lang": "uz", "ended_by": "jim", "start": t - timedelta(days=10),
         "turns": []},
        {"id": "c-xato-1", "phone": TEL, "lang": "uz", "ended_by": "qutqaruv", "start": t - timedelta(seconds=2),
         "turns": [{"time": "09:00:00", "latency_ms": "", "user_text": "", "bot_text": "Uzr, aloqa yomon."}],
         "system_failure": True},
    ]
    for c in calls:
        jurnal.start_call(c["id"], "in", c["phone"], None, "", "Gulnoza", path=db)
        jurnal.finish_call({"id": c["id"], "direction": "in", "duration_s": 75, "phone": c["phone"],
                            "persona": "Gulnoza", "turns": c["turns"], "ended_by": c["ended_by"], "lang": c["lang"],
                            "metrics": {"barge_ins": 1, "holds": 0}, "system_failure": c.get("system_failure")},
                           path=db)
    con = sqlite3.connect(db)
    for c in calls:
        con.execute("UPDATE calls SET started_at = ? WHERE id = ?", (iso(c["start"]), c["id"]))
    if murojaat_jadvali:
        con.executescript(MUROJAAT_SXEMA)
        rows = [
            (1, "c-uz-1", iso(t), TEL, "uz", "shikoyat", "yangi",
             {"xodim": "kassir", "filial": "hub", "nima_boldi": f"{XSS} qo'pol gapirdi"}),
            (2, "c-uz-1", iso(t), TEL, "uz", "rop", "yangi", {"sabab": "kattangni chaqir"}),
            (3, None, iso(t - timedelta(days=2)), "998935550000", "ru", "b2b", "jarayonda",
             {"kompaniya": '=HYPERLINK("http://example.com")', "kontakt_ismi": "Anvar",
              "mahsulotlar": ["sement M400", "armatura 12"], "hajm": "10 tonna"}),
            (4, "c-ru-1", iso(t - timedelta(days=3)), TEL2, "ru", "qaytarish", "hal_qilindi",
             {"tavsif": "linoleum", "sotilgan_usul": "meter", "chek_bor": True}),
            (5, None, iso(t - timedelta(days=10)), "998900000001", "uz", "savol", "yopildi", {"savol": "ish vaqti"}),
            (6, None, iso(t), "998900000002", "uz", "hr", "yangi", {"ism": "Bobur"}),
        ]
        for r in rows:
            con.execute("INSERT INTO murojaatlar (id, call_id, created_at, phone, lang, turi, holat, mazmun) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*r[:7], json.dumps(r[7], ensure_ascii=False)))
        con.execute("UPDATE murojaatlar SET izoh = ? WHERE id = 4", ("=2+3 tekshir", ))   # CSV formula sinovi
    con.commit()
    con.close()
    return db


def _snapshot(papka: str, *, qoshimcha: int = 0) -> str:
    products = [
        {"id": "ox:1", "sku": "A-100", "barcode": "4780000000001", "name": "Труба ПП 20мм белая",
         "name_uz": "PP quvur 20 mm oq", "name_ru": "Труба ПП 20 мм белая", "category": "Quvurlar", "brand": "Kalde",
         "manufacturer": "Kalde", "color": "oq", "size_text": "20 mm", "unit": "metr", "sold_by": "meter",
         "price": 12000, "price_wholesale": None, "currency": "UZS", "active": True,
         "stock": {"hub": 340, "spoke2": 25}, "aliases": ["polipropilen truba"],
         "specs": [{"field": "tarkib", "value_uz": "polipropilen PPR", "value_ru": "полипропилен PPR",
                    "source": "site", "url": "https://example.com/pp20", "fetched_at": "2026-10-15T02:00:00+05:00"}]},
        {"id": "ox:2", "sku": "S-400", "barcode": "", "name": "Цемент М400 50кг", "name_uz": "Sement M400 50 kg",
         "name_ru": "Цемент М400 50 кг", "category": "Sement", "brand": "Qizilqumsement", "color": "",
         "size_text": "50 kg", "unit": "qop", "sold_by": "pack", "price": 65000, "currency": "UZS", "active": True,
         "stock": {"hub": 0, "spoke2": 12}, "aliases": [], "specs": []},
        {"id": "ox:3", "sku": "K-1", "name": "Ketmon", "name_uz": "Ketmon <b>qo'lda</b>", "category": "Asboblar",
         "unit": "dona", "sold_by": "piece", "price": 45000, "currency": "UZS", "active": False,
         "stock": {"hub": 5}, "specs": [{"field": "material", "value_uz": "po'lat", "source": "manual",
                                         "url": "javascript:alert(1)"}]},
    ]
    for i in range(qoshimcha):
        products.append({"id": f"ox:{100 + i}", "name": f"Mix {i}", "name_uz": f"Mix {i}", "price": 1000,
                         "stock": {}, "specs": []})
    snap = {"version": 1, "generated_at": iso(hozir() - timedelta(minutes=10)), "source": "fixture",
            "locations": [{"code": "hub", "name_uz": "Markaziy omborxona", "name_ru": "Центральный склад",
                           "address_uz": "Cho'lpon 15A", "address_ru": "Чулпон 15А", "hours": "08:00-21:00"},
                          {"code": "spoke2", "name_uz": "2-do'kon", "name_ru": "Магазин 2",
                           "address_uz": "Ohangaron shoh 55/2", "address_ru": "Ахангарон шох 55/2",
                           "hours": "08:00-21:00"}],
            "products": products}
    path = os.path.join(papka, "katalog.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False)
    os.replace(tmp, path)
    return path


class SoxtaKatalogDB:
    """oxsync.db.CatalogDB o'rnida (Postgres'siz)."""

    def __init__(self):
        t = hozir()
        self.runs = [
            {"job": "sync_ox", "started_at": t - timedelta(minutes=31), "finished_at": t - timedelta(minutes=30),
             "ok": True, "rows_in": 5000, "rows_changed": 12, "error": None},
            {"job": "sync_ox", "started_at": t - timedelta(minutes=61), "finished_at": t - timedelta(minutes=60),
             "ok": False, "rows_in": 0, "rows_changed": 0, "error": "OX 502: <html>"},
        ]
        self.queue = [
            {"id": 7, "ox_id": "ox:2", "candidate_url": "https://example.com/sement",
             "extracted": {"tarkib": "portlandsement klinker"}, "confidence": 0.62, "status": "pending"},
            {"id": 8, "ox_id": "ox:9", "candidate_url": "javascript:alert(1)", "extracted": '{"material": "po\'lat"}',
             "confidence": 0.4, "status": "pending"},
        ]
        self.qarorlar = []

    def sync_runs(self, limit=50):
        return list(self.runs)[:limit]

    def review_queue(self, status="pending", limit=100):
        return [q for q in self.queue if q["status"] == status][:limit]

    def review_decide(self, review_id, status, reviewer=None, izoh=""):
        for q in self.queue:
            if q["id"] == review_id:
                q["status"] = status
                self.qarorlar.append((review_id, status, reviewer))
                return
        raise KeyError(review_id)


def _ilova(*, papka=None, db=None, snap=None, secure=False, parol_hash=HASH, katalog_db="soxta", w2=False,
           base_url="http://testserver", **kw):
    papka = papka or _papka()
    db = db or _baza(papka)
    snap = snap or _snapshot(papka)
    kdb = SoxtaKatalogDB() if katalog_db == "soxta" else katalog_db
    s = Sozlama(db_path=db, snapshot_path=snap, user="admin", parol_hash=parol_hash, cookie_secure=secure)
    app = create_app(s, katalog_db=kdb, katalog_db_avto=False, w2=w2, **kw)   # w2=False: zaxira qidiruv (aniq)
    return TestClient(app, base_url=base_url, follow_redirects=False), db, kdb


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, "sahifada csrf yo'q"
    return m.group(1)


def _kir(c: TestClient, user: str = "admin", parol: str = PAROL):
    r = c.get("/login")
    assert r.status_code == 200
    return c.post("/login", data={"user": user, "parol": parol, "csrf": _csrf(r.text)})


def _kirgan(**kw):
    c, db, kdb = _ilova(**kw)
    r = _kir(c)
    assert r.status_code == 303 and r.headers["location"] == "/", r.text[:300]
    return c, db, kdb


def _holat(db: str, mid: int) -> tuple:
    con = sqlite3.connect(db)
    try:
        return con.execute("SELECT holat, izoh FROM murojaatlar WHERE id = ?", (mid,)).fetchone()
    finally:
        con.close()


# ── parol hash ──
def test_parol_hash():
    h = auth.parol_hash("abc12345xyz", n=2 ** 10)
    assert h.startswith("scrypt:1024:8:3:") and "$" not in h
    assert auth.parol_tekshir("abc12345xyz", auth.parol_hash("abc12345xyz", n=2 ** 10, p=1))   # eski (p=1) hash
    assert auth.hash_formati_togri(h)
    assert auth.parol_tekshir("abc12345xyz", h)
    assert not auth.parol_tekshir("abc12345xy", h)
    assert not auth.parol_tekshir("", h) and not auth.parol_tekshir("abc12345xyz", "")
    assert h != auth.parol_hash("abc12345xyz", n=2 ** 10)                  # salt har safar yangi
    buzuq = h[:-2] + ("00" if h[-2:] != "00" else "11")
    assert not auth.parol_tekshir("abc12345xyz", buzuq)
    for yomon in ("scrypt:x", "scrypt:1024:8:1:zz:zz", "md5:abc", "scrypt:99999999:8:1:00:00", "pbkdf2_sha256:5:00:00"):
        assert not auth.parol_tekshir("abc12345xyz", yomon)
    p = auth.pbkdf2_hash("abc12345xyz", iteratsiya=1000)
    assert auth.parol_tekshir("abc12345xyz", p) and not auth.parol_tekshir("boshqa", p)
    assert not auth.parol_tekshir("x" * 2000, h)                             # juda uzun — tekshirilmaydi


# ── kirish talab qilinadi ──
def test_hamma_sahifa_kirish_talab_qiladi():
    c, db, kdb = _ilova()
    for yol in ("/", "/qongiroqlar", "/qongiroqlar/c-uz-1", "/murojaatlar", "/murojaatlar/1",
                "/murojaatlar/eksport.csv", f"/mijozlar?tel={TEL}", "/mijozlar", "/mahsulotlar?q=quvur", "/tarkib",
                "/sinxron"):
        r = c.get(yol)
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), yol
        assert TEL not in r.text and "sement" not in r.text, yol
    c.cookies.set("kn_sessiya", "soxta-token")
    assert c.get("/").status_code == 303
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "csrf": "x"}).status_code == 303
    assert _holat(db, 1)[0] == "yangi"
    assert c.post("/tarkib/7/qaror", data={"qaror": "tasdiq", "csrf": "x"}).status_code == 303
    assert kdb.qarorlar == []
    assert c.post("/chiqish", data={"csrf": "x"}).status_code == 303
    r = c.get("/login")
    assert r.status_code == 200 and TEL not in r.text
    assert c.get("/static/style.css").status_code == 200
    r = c.get("/healthz")
    assert r.status_code == 200 and r.text == "ok"
    assert c.get("/docs").status_code in (303, 404) and c.get("/openapi.json").status_code in (303, 404)


def test_kirish_cookie_chiqish_va_sarlavhalar():
    c, _, _ = _ilova()
    r = _kir(c)
    assert r.status_code == 303 and r.headers["location"] == "/"
    sc = r.headers["set-cookie"]
    assert "kn_sessiya=" in sc and "httponly" in sc.lower() and "samesite=lax" in sc.lower()
    assert "secure" not in sc.lower().replace("kn_sessiya", "")
    r = c.get("/")
    assert r.status_code == 200 and "Bosh sahifa" in r.text
    assert r.headers["cache-control"] == "no-store" and r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert not re.search(r'(?:src|href)\s*=\s*"(?:https?:)?//', r.text)      # tashqi resurs (CDN) yo'q
    assert re.findall(r'<link [^>]*href="([^"]+)"', r.text) == ["/static/style.css"] and "<script" not in r.text
    # chiqish: CSRF'siz — yo'q, bilan — sessiya o'chadi
    assert c.post("/chiqish", data={}).status_code == 403
    assert c.get("/").status_code == 200
    r = c.post("/chiqish", data={"csrf": _csrf(c.get("/").text)})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/").status_code == 303

    c2, _, _ = _ilova()
    r = _kir(c2, parol="noto'g'ri")
    assert r.status_code == 401 and "noto&#39;g&#39;ri" in r.text
    assert "kn_sessiya" not in r.headers.get("set-cookie", "")
    assert _kir(c2, user="boshqa").status_code == 401

    c3, _, _ = _ilova(secure=True, base_url="https://testserver")      # Secure cookie faqat HTTPS'da qaytadi
    r = _kir(c3)
    assert r.status_code == 303 and "secure" in r.headers["set-cookie"].lower()
    assert c3.get("/").status_code == 200

    # login'dan keyin qaytish: faqat shu sayt ichida
    c4, _, _ = _ilova()
    tok = _csrf(c4.get("/login?keyin=/murojaatlar").text)
    r = c4.post("/login", data={"user": "admin", "parol": PAROL, "csrf": tok, "keyin": "//example.com/x"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    c5, _, _ = _ilova()
    assert c5.get("/murojaatlar/1").headers["location"].startswith("/login?keyin=%2Fmurojaatlar%2F1")
    tok = _csrf(c5.get("/login?keyin=/murojaatlar/1").text)
    r = c5.post("/login", data={"user": "admin", "parol": PAROL, "csrf": tok, "keyin": "/murojaatlar/1"})
    assert r.headers["location"] == "/murojaatlar/1"


def test_login_csrf_va_cheklov():
    c, _, _ = _ilova()
    c.get("/login")
    r = c.post("/login", data={"user": "admin", "parol": PAROL})                 # CSRF yo'q
    assert r.status_code == 403 and "kn_sessiya" not in r.headers.get("set-cookie", "")
    r = c.post("/login", data={"user": "admin", "parol": PAROL, "csrf": "boshqa"})
    assert r.status_code == 403
    for _ in range(5):
        assert _kir(c, parol="xato-parol").status_code == 401
    r = _kir(c)                                                                  # to'g'ri parol ham — kutish
    assert r.status_code == 429 and "Juda ko" in r.text
    # sozlanmagan dashboard: kirish yopiq
    c2, _, _ = _ilova(parol_hash="")
    r = c2.get("/login")
    assert "sozlanmagan" in r.text
    assert c2.post("/login", data={"user": "admin", "parol": PAROL, "csrf": _csrf(r.text)}).status_code == 503
    # cheklov oynasi o'tgach yana ruxsat
    ch = auth.KirishCheklov(ip_max=2, umumiy_max=3, oyna_s=0.2)
    ch.xato("a")
    ch.xato("a")
    assert ch.kutish_s("a") > 0 and ch.kutish_s("b") == 0
    ch.xato("b")
    assert ch.kutish_s("c") > 0                                                  # umumiy chegara
    time.sleep(0.25)
    assert ch.kutish_s("a") == 0 and ch.kutish_s("c") == 0


def test_sessiya_muddati():
    ss = auth.Sessiyalar(bosh_turish_s=0.1, umumiy_s=10, max_soni=2)
    s1 = ss.yarat("admin")
    assert ss.ol(s1.token) is s1 and ss.ol("yoq") is None and ss.ol(None) is None
    time.sleep(0.15)
    assert ss.ol(s1.token) is None
    a, b, d = ss.yarat("admin"), ss.yarat("admin"), ss.yarat("admin")
    assert ss.ol(a.token) is None and ss.ol(b.token) and ss.ol(d.token)        # eng eskisi chiqdi
    assert a.csrf != b.csrf and len(a.token) >= 40


# ── sahifalar ──
def test_bosh_sahifa():
    c, _, _ = _kirgan()
    r = c.get("/")
    assert r.status_code == 200
    t = re.sub(r"\s+", " ", r.text)
    assert re.search(r"Qo'ng'iroqlar</h3> <p class=\"katta\">2 <small>bugun", t), t[:2000]
    assert re.search(r"7 kun: <b>3</b>", t)                                    # 10 kunlik kirmaydi
    assert re.search(r"Tizim xatolari \(24 soat\)</h3> <p class=\"katta\">1</p>", t)
    assert re.search(r"Ochiq shikoyatlar</h3> <p class=\"katta\">1</p>", t)
    assert re.search(r"B2B so'rovlar</h3> <p class=\"katta\">0 <small>bugun</small></p> <p>7 kun: <b>1</b>", t)
    assert re.search(r"ROP'ga ulanganlar</h3> <p class=\"katta\">1 <small>bugun", t)
    assert re.search(r"<p class=\"katta\">3 <small>mahsulot", t) and "ESKIRGAN" not in t
    assert "oxirgi muvaffaqiyatli sinxron: " in t and "30 daqiqa oldin" in t


def test_qongiroqlar_royxat_filtr_tafsilot():
    c, _, _ = _kirgan()
    ids = ("c-uz-1", "c-ru-1", "c-jim-1", "c-xato-1")

    def bor(r):
        assert r.status_code == 200
        return {i for i in ids if f'href="/qongiroqlar/{i}"' in r.text}
    assert bor(c.get("/qongiroqlar")) == set(ids)
    assert bor(c.get("/qongiroqlar?til=ru")) == {"c-ru-1"}
    assert bor(c.get("/qongiroqlar?holat=xato")) == {"c-xato-1"}
    assert bor(c.get("/qongiroqlar?holat=jim")) == {"c-jim-1"}
    kecha = (bugun() - timedelta(days=1)).isoformat()
    assert bor(c.get(f"/qongiroqlar?sana_dan={kecha}&sana_gacha={bugun().isoformat()}")) == {"c-uz-1", "c-xato-1"}
    assert bor(c.get(f"/qongiroqlar?sana_gacha={kecha}")) == {"c-ru-1", "c-jim-1"}
    assert bor(c.get("/qongiroqlar?tel=+998 90 123-45-67")) == {"c-uz-1", "c-xato-1"}
    assert bor(c.get("/qongiroqlar?til=<script>&holat=x&sahifa=abc&sana_dan=yoq")) == set(ids)   # yomon filtr
    r = c.get("/qongiroqlar/c-uz-1")
    assert r.status_code == 200
    for matn in ("Salom, sement bormi?", "Assalomu alaykum! Ha, M400 sement bor.", "1:15", TEL, "820 ms",
                 'href="/murojaatlar/1"', 'href="/murojaatlar/2"'):
        assert matn in r.text, matn
    assert "<td>mijoz</td>" in r.text
    r = c.get("/qongiroqlar/c-xato-1")
    assert "Xato (tizim)" in r.text and "qutqaruv" in r.text
    assert c.get("/qongiroqlar/yoq-id").status_code == 404
    assert c.get("/qongiroqlar/..%2F..%2Fetc").status_code == 404


def test_murojaatlar_tablar():
    c, _, _ = _kirgan()
    r = c.get("/murojaatlar")
    assert r.status_code == 200 and all(f'href="/murojaatlar/{i}"' in r.text for i in range(1, 7))
    r = c.get("/murojaatlar?turi=b2b")
    assert 'href="/murojaatlar/3"' in r.text and 'href="/murojaatlar/1"' not in r.text
    assert "Anvar" in r.text and "armatura 12" in r.text
    r = c.get("/murojaatlar?holat=ochiq")
    got = {i for i in range(1, 7) if f'href="/murojaatlar/{i}"' in r.text}
    assert got == {1, 2, 3, 6}
    r = c.get("/murojaatlar?turi=hr&holat=yopildi")
    assert "Murojaat yo'q." in r.text
    r = c.get("/murojaatlar/3")
    assert r.status_code == 200 and "10 tonna" in r.text and "sement M400, armatura 12" in r.text
    assert 'href="/murojaatlar/eksport.csv?turi=b2b"' in c.get("/murojaatlar?turi=b2b").text
    assert c.get("/murojaatlar/999").status_code == 404


def _holat_ozgartir_sinovi(**kw):
    c, db, _ = _kirgan(**kw)
    tok = _csrf(c.get("/murojaatlar/1").text)
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "izoh": "x"}).status_code == 403
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "csrf": "soxta"}).status_code == 403
    assert _holat(db, 1)[0] == "yangi"
    r = c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "izoh": "Kassir bilan gaplashildi", "csrf": tok})
    assert r.status_code == 303 and r.headers["location"] == "/murojaatlar/1?ok=1"
    holat, izoh = _holat(db, 1)
    assert holat == "jarayonda" and "Kassir bilan gaplashildi" in izoh
    r = c.get("/murojaatlar/1?ok=1")
    assert "Saqlandi." in r.text and "Kassir bilan gaplashildi" in r.text
    r = c.post("/murojaatlar/1/holat", data={"holat": "yangi", "csrf": tok})          # orqaga — mumkin emas
    assert r.status_code == 400 and _holat(db, 1)[0] == "jarayonda"
    assert c.post("/murojaatlar/1/holat", data={"holat": "boshqa", "csrf": tok}).status_code == 400
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "csrf": tok}).status_code == 400  # o'zgarishsiz
    for h in ("hal_qilindi", "yopildi"):
        assert c.post("/murojaatlar/1/holat", data={"holat": h, "csrf": tok}).status_code == 303
    assert c.post("/murojaatlar/1/holat", data={"holat": "yopildi", "izoh": "mijoz rozi", "csrf": tok}
                  ).status_code == 303
    holat, izoh = _holat(db, 1)
    assert holat == "yopildi" and "mijoz rozi" in izoh
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "izoh": "qayta ochildi", "csrf": tok}
                  ).status_code == 303                                                  # qayta ochish
    assert c.post("/murojaatlar/999/holat", data={"holat": "jarayonda", "csrf": tok}).status_code == 404
    assert c.post("/murojaatlar/1/holat", data={"holat": "yopildi", "izoh": "x" * 2001, "csrf": tok}
                  ).status_code == 400
    return db


def test_murojaat_holat_ozgarishi_saqlanadi():
    _holat_ozgartir_sinovi()                                 # W1 moduli bo'lsa — uning holat_ozgartir'i orqali
    db = _holat_ozgartir_sinovi(w1=False)                    # o'z SQL'i: tarix formati aniq
    _, izoh = _holat(db, 1)
    qatorlar = izoh.split("\n")
    assert len(qatorlar) == 5, qatorlar
    assert re.fullmatch(r"\[\d{4}-\d\d-\d\d \d\d:\d\d\] admin: yangi → jarayonda — Kassir bilan gaplashildi",
                        qatorlar[0])
    assert qatorlar[1].endswith("admin: jarayonda → hal_qilindi") and qatorlar[3].endswith("admin: izoh — mijoz rozi")
    assert qatorlar[4].endswith("yopildi → jarayonda — qayta ochildi")


def test_xss_ekranlanadi():
    c, _, _ = _kirgan()
    sahifalar = [c.get("/murojaatlar/1"), c.get("/murojaatlar"), c.get("/murojaatlar?turi=shikoyat"),
                 c.get("/qongiroqlar/c-ru-1"), c.get(f"/mijozlar?tel={TEL}")]
    for r in sahifalar:
        assert r.status_code == 200
        assert "<script>" not in r.text, r.url
    assert "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;" in sahifalar[0].text
    assert "Труба &lt;script&gt;" in sahifalar[3].text
    r = c.get("/mahsulotlar?q=ketmon")
    assert "Ketmon &lt;b&gt;qo&#39;lda&lt;/b&gt;" in r.text and 'href="javascript' not in r.text
    r = c.get("/tarkib")
    assert 'href="javascript' not in r.text and "javascript:alert(1)" in r.text
    r = c.get("/qongiroqlar?tel=<script>")                    # filtr qiymati ham
    assert "<script>" not in r.text


def test_csv_eksport():
    c, _, _ = _kirgan()
    r = c.get("/murojaatlar/eksport.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and "murojaatlar_hammasi_" in r.headers[
        "content-disposition"]
    matn = r.content.decode("utf-8")
    assert matn.startswith("\ufeff")
    rows = list(csv.reader(io.StringIO(matn[1:]), delimiter=";"))
    assert rows[0][:4] == ["id", "sana", "turi", "holat"] and len(rows) == 7
    b2b = next(x for x in rows if x[0] == "3")
    assert b2b[7].startswith("Kompaniya: =HYPERLINK") and b2b[2] == "b2b"
    assert all(not cell.startswith(("=", "+", "-", "@")) for row in rows for cell in row)   # formula yo'q
    assert next(x for x in rows if x[0] == "4")[9] == "'=2+3 tekshir"
    assert ddata._csv_xavfsiz("+998901234567") == "'+998901234567" and ddata._csv_xavfsiz("12") == "12"
    r = c.get("/murojaatlar/eksport.csv?turi=b2b&ajratgich=vergul")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:]), delimiter=","))
    assert len(rows) == 2 and rows[1][0] == "3" and rows[1][4] == "998935550000"
    assert json.loads(rows[1][8])["hajm"] == "10 tonna"
    r = c.get("/murojaatlar/eksport.csv?turi=shikoyat&holat=ochiq")
    assert len(list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:]), delimiter=";"))) == 2
    assert "murojaatlar_shikoyat_" in r.headers["content-disposition"]


def test_mijozlar():
    c, _, _ = _kirgan()
    r = c.get("/mijozlar")
    assert r.status_code == 200 and TEL in r.text and TEL2 in r.text
    r = c.get("/mijozlar?tel=%2B998 (90) 123-45-67")
    assert r.status_code == 200
    assert 'href="/qongiroqlar/c-uz-1"' in r.text and 'href="/qongiroqlar/c-xato-1"' in r.text
    assert 'href="/qongiroqlar/c-ru-1"' not in r.text
    assert 'href="/murojaatlar/1"' in r.text and 'href="/murojaatlar/2"' in r.text
    assert 'href="/murojaatlar/4"' not in r.text
    r = c.get("/mijozlar?tel=901234567")                      # 9 raqam ham o'sha mijoz
    assert 'href="/qongiroqlar/c-uz-1"' in r.text


def _mahsulot_sinovi(c):
    r = c.get("/mahsulotlar")
    assert r.status_code == 200 and "3 mahsulot" in r.text and "fixture" in r.text
    r = c.get("/mahsulotlar?q=quvur")
    assert r.status_code == 200
    for matn in ("PP quvur 20 mm oq", "12 000", "<b>340</b>", "<b>25</b>", "polipropilen PPR", "metraj",
                 'href="https://example.com/pp20"'):
        assert matn in r.text, matn
    r = c.get("/mahsulotlar?q=sement")
    assert "65 000" in r.text and "Sement M400 50 kg" in r.text and "mutaxassisimiz aytadi" in r.text
    assert "Sement M400 50 kg" in c.get("/mahsulotlar?q=ox:2").text           # ID bo'yicha
    assert "Topilmadi." in c.get("/mahsulotlar?q=qqqzzz").text
    r = c.get("/mahsulotlar?q=sement&filial=spoke2")
    assert r.status_code == 200 and 'value="spoke2" selected' in r.text
    assert 'value="yoq" selected' not in c.get("/mahsulotlar?q=sement&filial=yoq").text


def test_mahsulotlar_qidiruv():
    papka = _papka()
    snap = _snapshot(papka)
    c, _, _ = _kirgan(papka=papka, snap=snap, w2=False)                # zaxira qidiruv: natija aniq
    _mahsulot_sinovi(c)
    assert "PP quvur 20 mm oq" in c.get("/mahsulotlar?q=труба").text  # kirill so'rov ham topadi
    # snapshot almashsa — qayta yuklanadi
    _snapshot(papka, qoshimcha=2)
    st = os.stat(snap)
    os.utime(snap, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert "5 mahsulot" in c.get("/mahsulotlar").text
    # W2 indeksi (sunop.katalog_snapshot yoki sunop.katalog bo'lsa) bilan: shartnomadagi CatalogIndex.search
    c2, _, _ = _kirgan(w2=True)
    r = c2.get("/mahsulotlar?q=PP quvur 20 mm")
    assert r.status_code == 200 and "qidiruv xatosi" not in r.text
    if _modul("sunop.katalog_snapshot") or _modul("sunop.katalog"):
        assert "zaxira qidiruv" not in r.text and "PP quvur 20 mm oq" in r.text and "12 000" in r.text
        assert "Sement M400 50 kg" in c2.get("/mahsulotlar?q=sement").text
        assert "Sement M400 50 kg" in c2.get("/mahsulotlar?q=ox:2").text


def test_tarkib_tasdiqlash_va_sinxron():
    c, _, kdb = _kirgan()
    r = c.get("/tarkib")
    assert r.status_code == 200 and "portlandsement klinker" in r.text and "#7" in r.text
    assert "Sement M400 50 kg" in r.text                                      # nomzod snapshot'dagi mahsulot nomi bilan
    assert "po&#39;lat" in r.text                                             # JSON matn ham ochiladi
    tok = _csrf(r.text)
    assert c.post("/tarkib/7/qaror", data={"qaror": "tasdiq"}).status_code == 403
    assert kdb.qarorlar == []
    r = c.post("/tarkib/7/qaror", data={"qaror": "tasdiq", "csrf": tok})
    assert r.status_code == 303 and r.headers["location"] == "/tarkib?ok=tasdiq"
    assert kdb.qarorlar == [(7, "approved", "admin")]
    r = c.get("/tarkib?ok=tasdiq")
    assert "Tasdiqlandi." in r.text and "#7" not in r.text and "#8" in r.text
    assert c.post("/tarkib/8/qaror", data={"qaror": "rad", "csrf": tok}).status_code == 303
    assert kdb.qarorlar[-1] == (8, "rejected", "admin")
    assert c.post("/tarkib/8/qaror", data={"qaror": "boshqa", "csrf": tok}).status_code == 400
    assert c.post("/tarkib/999/qaror", data={"qaror": "rad", "csrf": tok}).status_code == 404   # navbatda yo'q
    assert c.post("/tarkib/7/qaror", data={"qaror": "rad", "csrf": tok}).status_code == 404     # allaqachon hal
    assert c.post("/tarkib/8/qaror", data={"qaror": "tasdiq", "mahsulot": "<x>", "csrf": tok}).status_code == 400
    r = c.get("/sinxron")
    assert r.status_code == 200
    for matn in ("sync_ox", "5000", "OX 502: &lt;html&gt;", "30 daqiqa oldin"):
        assert matn in r.text, matn
    assert "Katalog eskirdi" not in r.text


def test_ixtiyoriy_modullar_yoq():
    papka = _papka()
    db = os.path.join(papka, "yoq.db")
    c, _, _ = _kirgan(papka=papka, db=db, snap=os.path.join(papka, "yoq.json"), katalog_db=None)
    for yol in ("/", "/qongiroqlar", "/qongiroqlar?til=uz", "/murojaatlar", "/murojaatlar/eksport.csv", "/mijozlar",
                "/mijozlar?tel=901234567", "/mahsulotlar?q=sement", "/tarkib", "/sinxron"):
        r = c.get(yol)
        assert r.status_code == 200, yol
    assert "mavjud emas" in c.get("/").text
    assert "Katalog mavjud emas" in c.get("/mahsulotlar?q=sement").text
    assert "mavjud emas" in c.get("/tarkib").text and "mavjud emas" in c.get("/sinxron").text
    assert c.get("/murojaatlar/1").status_code == 404 and c.get("/qongiroqlar/c-uz-1").status_code == 404
    tok = _csrf(c.get("/").text)
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "csrf": tok}).status_code == 404
    assert c.post("/tarkib/7/qaror", data={"qaror": "tasdiq", "csrf": tok}).status_code == 503
    assert not os.path.exists(db)                                             # dashboard bo'sh baza yaratmaydi

    # jurnal bor, murojaatlar jadvali hali yo'q (bot hali murojaat yozmagan)
    papka2 = _papka()
    c2, db2, _ = _kirgan(papka=papka2, db=_baza(papka2, murojaat_jadvali=False))
    assert "hali yaratilmagan" in c2.get("/murojaatlar").text
    assert c2.get("/qongiroqlar/c-uz-1").status_code == 200 and c2.get("/").status_code == 200

    # W1/W2/W3 modullari import qilinmasa (sys.modules[...] = None → ImportError)
    eski = {k: sys.modules.get(k, "_yoq") for k in ("sunop.murojaat", "sunop.katalog_snapshot", "sunop.katalog",
                                                    "oxsync.db", "specs.store")}
    try:
        for k in eski:
            sys.modules[k] = None
        c3, db3, _ = _kirgan(w1=True, w2=True)
        tok = _csrf(c3.get("/").text)
        assert c3.post("/murojaatlar/2/holat", data={"holat": "jarayonda", "csrf": tok}).status_code == 303
        assert _holat(db3, 2)[0] == "jarayonda"
        r = c3.get("/mahsulotlar?q=quvur")
        assert "zaxira qidiruv" in r.text and "PP quvur 20 mm oq" in r.text
        kb = KatalogBaza.avto("postgresql://u:maxfiy@127.0.0.1/x")
        assert not kb.mavjud and "mavjud emas" in kb.sabab and "mavjud emas" in kb.navbat_sabab
        c5, _, _ = _kirgan(katalog_db=kb)
        assert "oxsync.db moduli mavjud emas" in c5.get("/sinxron").text
        assert "specs moduli mavjud emas" in c5.get("/tarkib").text
    finally:
        for k, v in eski.items():
            if v == "_yoq":
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    # CatalogDB metodlari yo'q yoki ulanish xatosi: aniq "mavjud emas", DSN (parol) xabarga chiqmaydi
    kb = KatalogBaza(object())
    for fn in (kb.sinxronlar, kb.navbat):
        try:
            fn()
            raise AssertionError("MavjudEmas kutilgan")
        except MavjudEmas as e:
            assert "metodi yo'q" in str(e)

    def yiqil():
        raise RuntimeError("connection to postgresql://u:maxfiy@127.0.0.1 failed")
    kb = KatalogBaza(factory=yiqil)
    try:
        kb.sinxronlar()
        raise AssertionError("MavjudEmas kutilgan")
    except MavjudEmas as e:
        assert "maxfiy" not in str(e) and "RuntimeError" in str(e)
    c4, _, _ = _kirgan(katalog_db=KatalogBaza(factory=yiqil))
    r = c4.get("/sinxron")
    assert r.status_code == 200 and "maxfiy" not in r.text and "ulanmadi" in r.text


def test_jurnal_faqat_oqish_rejimida():
    papka = _papka()
    db = _baza(papka)
    con = ddata._ro_ulanish(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 4
        try:
            con.execute("UPDATE calls SET status='x'")
            raise AssertionError("o'qish rejimida yozib bo'ldi")
        except sqlite3.OperationalError as e:
            assert "readonly" in str(e).lower()
    finally:
        con.close()
    j = ddata.Jurnal(os.path.join(papka, "yoq.db"))
    assert j.royxat() == ([], 0) and j.ol("x") is None and not os.path.exists(os.path.join(papka, "yoq.db"))
    # murojaatlar: o'qish ham ro, faqat holat_ozgartir yozadi
    m = Murojaatlar(db, w1=False)
    rows, jami, bor = m.royxat(turi="shikoyat")
    assert bor and jami == 1 and rows[0]["mazmun"]["xodim"] == "kassir" and "kassir" in rows[0]["qisqa"]
    assert m.hisob(bugun().isoformat()) == {"shikoyat": 1, "rop": 1, "hr": 1}
    assert m.ochiq_hisob() == {"shikoyat": 1, "rop": 1, "b2b": 1, "hr": 1}
    assert m.call_soni(["c-uz-1", "c-ru-1", "yoq"]) == {"c-uz-1": 2, "c-ru-1": 1}


def test_logda_raqam_yashirin():
    assert auth.raqam_yashir(f"GET /mijozlar?tel={TEL} 200") == "GET /mijozlar?tel=***4567 200"
    assert TEL not in auth.raqam_yashir(f"tel=%2B{TEL}") and "***4567" in auth.raqam_yashir(f"tel=%2B{TEL}")
    for ozgarmas in ("/qongiroqlar/c0ffee1234567abc", "sana_dan=2026-10-16", "/murojaatlar/12"):
        assert auth.raqam_yashir(ozgarmas) == ozgarmas
    yozuvlar = []

    class H(logging.Handler):
        def emit(self, record):
            yozuvlar.append(record.getMessage())
    h = H()
    lg = logging.getLogger("dashboard.kirish")
    lg.addHandler(h)
    eski = lg.level
    lg.setLevel(logging.INFO)
    try:
        c, _, _ = _kirgan()
        c.get(f"/mijozlar?tel={TEL}")
        c.get(f"/qongiroqlar?tel=%2B{TEL}")
    finally:
        lg.removeHandler(h)
        lg.setLevel(eski)
    assert any("/mijozlar?tel=***4567" in y for y in yozuvlar), yozuvlar
    assert not any(TEL in y or TEL[3:] in y for y in yozuvlar)
    assert not any(PAROL in y for y in yozuvlar)


def _modul(nom: str):
    try:
        return importlib.import_module(nom)
    except ImportError:
        return None


def test_w3_w5_bilan_integratsiya():
    """oxsync.db (W3) va specs.store (W5) bo'lsa — haqiqiy SqliteCatalogDB va JsonSpecStore bilan (Postgres'siz).
    Modul hali yo'q bo'lsa o'sha qism tekshirilmaydi (ixtiyoriy modul sinovi test_ixtiyoriy_modullar_yoq'da)."""
    oxdb, sstore = _modul("oxsync.db"), _modul("specs.store")
    papka = _papka()
    db_factory, store, qid = None, None, None
    if oxdb is not None:
        yol = os.path.join(papka, "katalog.db")
        d = oxdb.SqliteCatalogDB(yol)
        d.init_schema()
        rid = d.start_run("ox_sync", "fixture")
        d.finish_run(rid, "ox_sync", ok=True, source="fixture", rows_in=3, rows_changed=3, active_count=3)
        rid = d.start_run("ox_sync", "fixture")
        d.finish_run(rid, "ox_sync", ok=False, source="fixture", error="OX 401 <token xato>")
        d.close()

        def db_factory():                     # har so'rovda yangi ulanish (SQLite oqimga bog'langan)
            return oxdb.SqliteCatalogDB(yol)
    if sstore is not None:
        store = sstore.JsonSpecStore(os.path.join(papka, "specs"))
        qid, _ = store.queue_add({
            "source_id": "kalde", "url": "https://example.com/pp20", "product_id": "ox:1", "facts_hash": "h1",
            "confidence": 0.55, "extracted": {"fields": {"tarkib": {
                "value": "PP-R 100", "lang": "en", "label": "Tarkib", "value_uz": "polipropilen PP-R 100",
                "value_ru": "полипропилен PP-R 100"}}}})
        qid2, _ = store.queue_add({
            "source_id": "kalde", "url": "https://example.com/boshqa", "product_id": "", "facts_hash": "h2",
            "confidence": 0.3, "extracted": {"fields": {"material": {"value": "steel", "lang": "en"}}}})
    kb = KatalogBaza(factory=db_factory, store=store, sabab="" if db_factory else "oxsync.db moduli mavjud emas")
    c, _, _ = _kirgan(katalog_db=kb)
    r = c.get("/sinxron")
    assert r.status_code == 200
    if oxdb is not None:
        for matn in ("OX 401 &lt;token xato&gt;", "fixture", "faol mahsulotlar: 3", "hozirgina"):
            assert matn in r.text, matn
        assert "hozirgina" in c.get("/").text                                  # bosh sahifa: oxirgi sinxron
    r = c.get("/tarkib")
    assert r.status_code == 200
    if store is not None:
        assert "polipropilen PP-R 100" in r.text and qid in r.text and "PP quvur 20 mm oq" in r.text
        tok = _csrf(r.text)
        r = c.post(f"/tarkib/{qid}/qaror", data={"qaror": "tasdiq", "mahsulot": "ox:1", "csrf": tok})
        assert r.status_code == 303, r.text[:400]
        it = store.queue_get(qid)
        assert it["status"] == "approved" and it.get("decided_by") == "admin"
        assert c.post(f"/tarkib/{qid}/qaror", data={"qaror": "rad", "csrf": tok}).status_code == 404
        # bog'lanmagan nomzod: mahsulot ko'rsatilmasa W5 xato beradi (matni ko'rinadi), rad etish ishlaydi
        r = c.post(f"/tarkib/{qid2}/qaror", data={"qaror": "tasdiq", "mahsulot": "", "csrf": tok})
        assert r.status_code == 503 and "StoreError" in r.text
        r = c.post(f"/tarkib/{qid2}/qaror", data={"qaror": "rad", "izoh": "boshqa mahsulot", "csrf": tok})
        assert r.status_code == 303 and store.queue_get(qid2)["status"] == "rejected"
        assert "Navbat bo&#39;sh" in c.get("/tarkib").text or "Navbat bo'sh" in c.get("/tarkib").text
    # avto tanlov: DATABASE_URL yo'q va data/katalog.db yo'q — "hali yo'q", baza fayli yaratilmaydi
    if oxdb is not None and not os.getenv("DATABASE_URL"):
        kb2 = KatalogBaza.avto("")
        if not os.path.exists(oxdb.default_sqlite_path()):
            assert "hali yo" in kb2.sabab and not os.path.exists(oxdb.default_sqlite_path())


def test_parol_hash_cli_va_sozlama():
    import contextlib

    import dashboard_run
    javoblar = iter(["uzun-sinov-parol-1", "uzun-sinov-parol-1"])
    eski_gp = dashboard_run.getpass.getpass
    dashboard_run.getpass.getpass = lambda prompt="": next(javoblar)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            assert dashboard_run.parol_hash_cli() == 0
        qator = next(q for q in out.getvalue().splitlines() if q.startswith("DASHBOARD_PAROL_HASH="))
        h = qator.split("=", 1)[1]
        assert auth.parol_tekshir("uzun-sinov-parol-1", h) and "uzun-sinov-parol-1" not in out.getvalue()
        for p1, p2 in (("qisqa", "qisqa"), ("uzun-sinov-parol-1", "boshqa-parol-222")):     # qisqa / mos emas
            javoblar = iter([p1, p2])
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                assert dashboard_run.parol_hash_cli() == 1
    finally:
        dashboard_run.getpass.getpass = eski_gp
    # .env/muhitdan sozlama: DASHBOARD_* va DB yo'li sunop.config dan
    from sunop import config
    kalitlar = ("DASHBOARD_USER", "DASHBOARD_PAROL_HASH", "DASHBOARD_COOKIE_SECURE", "DASHBOARD_SESSIYA_SOAT")
    eski = {k: os.environ.get(k) for k in kalitlar}
    eski_cfg = {k: getattr(config, k, None) for k in ("DASHBOARD_USER", "DASHBOARD_PAROL_HASH")}
    try:
        for k in eski_cfg:
            if hasattr(config, k):
                setattr(config, k, "")
        os.environ.update(DASHBOARD_USER="boss", DASHBOARD_PAROL_HASH=f'"{HASH}"', DASHBOARD_COOKIE_SECURE="1",
                          DASHBOARD_SESSIYA_SOAT="abc")
        s = Sozlama.muhitdan()
        assert s.user == "boss" and s.parol_hash == HASH and s.sozlangan and s.cookie_secure
        assert s.sessiya_soat == 8.0 and s.db_path == config.DB_PATH and os.path.isabs(s.snapshot_path)
        os.environ["DASHBOARD_PAROL_HASH"] = "parol-ochiq-yozilgan"           # hash emas — kirish yopiq
        assert not Sozlama.muhitdan().sozlangan
    finally:
        for k, v in eski.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for k, v in eski_cfg.items():
            if v is not None:
                setattr(config, k, v)
