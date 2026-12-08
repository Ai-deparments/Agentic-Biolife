"""
Biolife dashboard: kirish, sessiya cookie, CSRF, kirish chegarasi, buyurtmalar (ro'yxat, filtr, tafsilot, holat, CSV),
murojaatlar, qo'ng'iroqlar (+yozuv), lidlar (qo'lda, CSV, /api/lid), XSS, o'qish rejimi. FastAPI TestClient (tarmoqsiz,
jarayon ichida); ma'lumot sunop API'lari bilan (jurnal, buyurtma, murojaat) vaqtinchalik SQLite'ga yoziladi.
"""

import contextlib
import csv
import html
import io
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
import warnings
from datetime import timedelta

warnings.filterwarnings("ignore", message=".*httpx.*")      # starlette TestClient: "httpx2 o'rnating" ogohlantirishi

from fastapi.testclient import TestClient  # noqa: E402

from dashboard import app as dapp  # noqa: E402
from dashboard import auth  # noqa: E402
from dashboard import data as ddata  # noqa: E402
from dashboard.app import Sozlama, create_app  # noqa: E402
from dashboard.data import Murojaatlar, bugun, hozir, iso  # noqa: E402
from sunop import buyurtma, config, jurnal, murojaat  # noqa: E402
from sunop.text_utils import phone_pretty  # noqa: E402

logging.getLogger("dashboard").addHandler(logging.NullHandler())   # sinov chiqishida login ogohlantirishlari yo'q

PAROL = "sinov-parol-123"
HASH = auth.parol_hash(PAROL, n=2 ** 10)                   # sinovda tez (ishda standart 2**15, p=3)
TEL = "998901234567"
TEL2 = "998971112233"
TEL3 = "998935550000"
XSS = "<script>alert('xss')</script>"
TOKEN = "sinov-lid-token-0123456789"
# qo'ng'iroq id'lari — hex (yozuv fayli nomi uchun qat'iy tekshiruvdan o'tadi)
C1, C2, C3, C4 = "a1b2c3d4-0001", "a1b2c3d4-0002", "a1b2c3d4-0003", "a1b2c3d4-0004"


@contextlib.contextmanager
def _cfg(**kw):
    """sunop.config qiymatini vaqtincha almashtiradi (dashboard har so'rovda o'qiydi)."""
    eski = {k: getattr(config, k, None) for k in kw}
    for k, v in kw.items():
        setattr(config, k, v)
    try:
        yield
    finally:
        for k, v in eski.items():
            setattr(config, k, v)


def _papka() -> str:
    return tempfile.mkdtemp(prefix="dash_", dir=os.environ.get("DATA_DIR") or None)


def _sql(db: str, sql: str, args: tuple = ()):
    con = sqlite3.connect(db)
    try:
        r = con.execute(sql, args).fetchall()
        con.commit()
        return r
    finally:
        con.close()


def _baza(papka: str, *, murojaat_jadvali: bool = True) -> str:
    db = os.path.join(papka, "biolife.db")
    t = hozir()
    calls = [
        {"id": C1, "phone": TEL, "lang": "uz", "ended_by": "mijoz", "start": t - timedelta(seconds=1),
         "turns": [{"time": "10:00:01", "latency_ms": "820", "user_text": "Salom, suv buyurtma qilmoqchiman",
                    "bot_text": "Assalomu alaykum! Albatta, nechta idish kerak?"}]},
        {"id": C2, "phone": TEL2, "lang": "ru", "ended_by": "bot", "start": t - timedelta(days=3),
         "turns": [{"time": "11:00:00", "latency_ms": "900", "user_text": f"Вода {XSS}", "bot_text": "Хорошо."}]},
        {"id": C3, "phone": "", "lang": "uz", "ended_by": "jim", "start": t - timedelta(days=10), "turns": []},
        {"id": C4, "phone": TEL, "lang": "uz", "ended_by": "qutqaruv", "start": t - timedelta(seconds=2),
         "turns": [{"time": "09:00:00", "latency_ms": "", "user_text": "", "bot_text": "Uzr, aloqa yomon."}],
         "system_failure": True},
    ]
    for c in calls:
        jurnal.start_call(c["id"], "in", c["phone"], None, "", "Madina", path=db)
        jurnal.finish_call({"id": c["id"], "direction": "in", "duration_s": 75, "phone": c["phone"],
                            "persona": "Madina", "turns": c["turns"], "ended_by": c["ended_by"], "lang": c["lang"],
                            "metrics": {"barge_ins": 1, "holds": 0}, "system_failure": c.get("system_failure")},
                           path=db)
    for c in calls:
        _sql(db, "UPDATE calls SET started_at = ? WHERE id = ?", (iso(c["start"]), c["id"]))

    def mahsulot(nom, soni, narx, birlik="dona"):
        return {"kod": "x", "nom": nom, "soni": soni, "birlik": birlik, "narx": narx, "summa": soni * narx}

    # buyurtmalar (id 1 — oddiy, 2 — ish vaqtidan tashqari + XSS, 3 — 3 kun oldingi yetkazilgan)
    b1 = buyurtma.saqla({"telefon": TEL, "ism": "Anvar", "manzil": "Bektemir, Husayn Boyqaro 92", "moljal": "soliq yonida",
                         "qavat": "3", "tolov": "naqd", "vaqt": "18:00 dan keyin", "kompaniya": "Ofis MChJ",
                         "mahsulotlar": [mahsulot("Biolife 18,9 l", 2, 22000)], "jami": 44000,
                         "bonus": [], "ish_vaqtida": True}, call_id=C1, phone=TEL, path=db)
    b2 = buyurtma.saqla({"telefon": TEL3, "ism": f"Bobur {XSS}", "manzil": "Chilonzor 5", "tolov": "click",
                         "mahsulotlar": [mahsulot("Biolife 18,9 l", 5, 22000), mahsulot("Zam-zam 0,33 l", 6, 25000,
                                                                                         "blok")],
                         "bonus": [{"kod": "zamzam", "nom": "Zam-zam 0,33 l", "soni": 1, "birlik": "blok",
                                    "sabab": "5 ta 18,9 l uchun"}],
                         "jami": 260000, "izoh": "domofon ishlamaydi", "ish_vaqtida": False},
                        call_id=C2, phone=TEL2, path=db)
    b3 = buyurtma.saqla({"telefon": TEL2, "manzil": "Yunusobod 7", "mahsulotlar": [mahsulot("Biolife 10 l", 5, 13000)],
                         "jami": 65000, "ish_vaqtida": True, "izoh": "=2+3"}, phone=TEL2, path=db)
    assert (b1, b2, b3) == (1, 2, 3)
    buyurtma.holat_ozgartir(b3, "yetkazildi", "yetkazib berildi", path=db)
    _sql(db, "UPDATE buyurtmalar SET created_at = ? WHERE id = 3", (iso(t - timedelta(days=3)),))
    buyurtma.belgila_telegram(b1, True, path=db)
    buyurtma.belgila_telegram(b2, False, path=db)

    if murojaat_jadvali:
        m = [("shikoyat", {"matn": f"{XSS} kuryer kech keldi", "sabab": "kechikish", "kuryer": "Aziz"}, C1, TEL),
             ("operator", {"sabab": "bosh operator so'radi", "jonli_ulandi": False, "telefon": "998977776655",
                           "oxirgi_gaplar": "mijoz: operator kerak"}, C1, TEL),
             ("savol", {"matn": '=HYPERLINK("http://example.com")', "mijoz_istagi": "idish narxi"}, "", TEL3),
             ("qaytarish", {"buyurtma": "#3", "sabab": "plomba buzilgan", "telegram_yuborildi": True}, C2, TEL2),
             ("qayta_qongiroq", {"qachon": "ertaga 10:00", "ism": "Bobur", "telegram_xato": True}, "",
              "998900000001")]
        for turi, mazmun, cid, tel in m:
            murojaat.saqla(turi, mazmun, call_id=cid, phone=tel, lang="uz", path=db)
        murojaat.holat_ozgartir(3, "jarayonda", None, path=db)
        murojaat.holat_ozgartir(4, "hal_qilindi", "=2+3 tekshir", path=db)
        murojaat.holat_ozgartir(5, "yopildi", None, path=db)
        _sql(db, "UPDATE murojaatlar SET created_at = ? WHERE id = 3", (iso(t - timedelta(days=2)),))
        _sql(db, "UPDATE murojaatlar SET created_at = ? WHERE id = 4", (iso(t - timedelta(days=3)),))
        _sql(db, "UPDATE murojaatlar SET created_at = ? WHERE id = 5", (iso(t - timedelta(days=10)),))
    return db


def _ilova(*, papka=None, db=None, secure=False, parol_hash=HASH, base_url="http://testserver", yozuv_dir=None,
           lid_token=None, **kw):
    papka = papka or _papka()
    db = db or _baza(papka)
    s = Sozlama(db_path=db, user="admin", parol_hash=parol_hash, cookie_secure=secure, yozuv_dir=yozuv_dir,
                lid_token=lid_token)
    return TestClient(create_app(s, **kw), base_url=base_url, follow_redirects=False), db


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, "sahifada csrf yo'q"
    return m.group(1)


def _kir(c: TestClient, user: str = "admin", parol: str = PAROL):
    r = c.get("/login")
    assert r.status_code == 200
    return c.post("/login", data={"user": user, "parol": parol, "csrf": _csrf(r.text)})


def _kirgan(**kw):
    c, db = _ilova(**kw)
    r = _kir(c)
    assert r.status_code == 303 and r.headers["location"] == "/", r.text[:300]
    return c, db


def _tok(c: TestClient) -> str:
    return _csrf(c.get("/").text)


def _mat(matn: str) -> str:
    """Bo'shliqlar yig'iladi va HTML-escape ochiladi (ko'rinadigan matn bo'yicha tekshirish uchun)."""
    return html.unescape(re.sub(r"\s+", " ", matn))


def _idlar(html: str, prefiks: str, n: int = 12) -> set[int]:
    return {i for i in range(1, n) if f'href="{prefiks}/{i}"' in html}


def _holat(db: str, mid: int) -> tuple:
    return _sql(db, "SELECT holat, izoh FROM murojaatlar WHERE id = ?", (mid,))[0]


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
    c, db = _ilova(yozuv_dir=_papka(), lid_token=TOKEN)
    for yol in ("/", "/buyurtmalar", "/buyurtmalar/1", "/buyurtmalar/eksport.csv", "/qongiroqlar", f"/qongiroqlar/{C1}",
                f"/qongiroqlar/{C1}/yozuv", "/murojaatlar", "/murojaatlar/1", "/murojaatlar/eksport.csv", "/lidlar",
                f"/mijozlar?tel={TEL}", "/mijozlar"):
        r = c.get(yol)
        assert r.status_code == 303 and r.headers["location"].startswith("/login"), yol
        assert TEL not in r.text and "Bektemir" not in r.text, yol
    c.cookies.set("bl_sessiya", "soxta-token")
    assert c.get("/").status_code == 303
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "csrf": "x"}).status_code == 303
    assert _holat(db, 1)[0] == "yangi"
    assert c.post("/buyurtmalar/1/holat", data={"holat": "bekor", "csrf": "x"}).status_code == 303
    assert buyurtma.olish(1, path=db)["holat"] == "yangi"
    assert c.post("/lidlar", data={"telefon": "935551111", "csrf": "x"}).status_code == 303
    assert c.post("/lidlar/csv", data={"csrf": "x"}, files={"fayl": ("a.csv", b"telefon\n935551111\n")}
                  ).status_code == 303
    assert _sql(db, "SELECT COUNT(*) FROM dial_jobs")[0][0] == 0
    assert c.post("/chiqish", data={"csrf": "x"}).status_code == 303
    r = c.get("/login")
    assert r.status_code == 200 and TEL not in r.text
    assert c.get("/static/style.css").status_code == 200
    r = c.get("/healthz")
    assert r.status_code == 200 and r.text == "ok"
    assert c.get("/docs").status_code in (303, 404) and c.get("/openapi.json").status_code in (303, 404)


def test_kirish_cookie_chiqish_va_sarlavhalar():
    c, _ = _ilova()
    r = _kir(c)
    assert r.status_code == 303 and r.headers["location"] == "/"
    sc = r.headers["set-cookie"]
    assert "bl_sessiya=" in sc and "httponly" in sc.lower() and "samesite=lax" in sc.lower()
    assert "kn_" not in sc and "secure" not in sc.lower().replace("bl_sessiya", "")
    r = c.get("/")
    assert r.status_code == 200 and "Bosh sahifa" in r.text
    assert r.headers["cache-control"] == "no-store" and r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert not re.search(r'(?:src|href)\s*=\s*"(?:https?:)?//', r.text)      # tashqi resurs (CDN) yo'q
    # 12-08 dizayn: logotip (favicon), uslub va bitta mahalliy skript (inline skript yo'q, CSP script-src 'self')
    havolalar = [h.split("?")[0] for h in re.findall(r'<link [^>]*href="([^"]+)"', r.text)]
    assert havolalar == ["/static/biolife-logo.png", "/static/style.css"]
    assert [x.split("?")[0] for x in re.findall(r'<script src="([^"]+)"', r.text)] == ["/static/app.js"]
    assert r.text.count("<script") == 1 and "script-src 'self'" in r.headers["content-security-policy"]
    assert " on" + "click=" not in r.text and "style=" not in r.text
    # chiqish: CSRF'siz — yo'q, bilan — sessiya o'chadi
    assert c.post("/chiqish", data={}).status_code == 403
    assert c.get("/").status_code == 200
    r = c.post("/chiqish", data={"csrf": _csrf(c.get("/").text)})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/").status_code == 303

    c2, _ = _ilova()
    r = _kir(c2, parol="noto'g'ri")
    assert r.status_code == 401 and "noto&#39;g&#39;ri" in r.text
    assert "bl_sessiya" not in r.headers.get("set-cookie", "")
    assert _kir(c2, user="boshqa").status_code == 401

    c3, _ = _ilova(secure=True, base_url="https://testserver")      # Secure cookie faqat HTTPS'da qaytadi
    r = _kir(c3)
    assert r.status_code == 303 and "secure" in r.headers["set-cookie"].lower()
    assert c3.get("/").status_code == 200

    # login'dan keyin qaytish: faqat shu sayt ichida
    c4, _ = _ilova()
    tok = _csrf(c4.get("/login?keyin=/murojaatlar").text)
    r = c4.post("/login", data={"user": "admin", "parol": PAROL, "csrf": tok, "keyin": "//example.com/x"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    c5, _ = _ilova()
    assert c5.get("/buyurtmalar/1").headers["location"].startswith("/login?keyin=%2Fbuyurtmalar%2F1")
    tok = _csrf(c5.get("/login?keyin=/buyurtmalar/1").text)
    r = c5.post("/login", data={"user": "admin", "parol": PAROL, "csrf": tok, "keyin": "/buyurtmalar/1"})
    assert r.headers["location"] == "/buyurtmalar/1"


def test_login_csrf_va_cheklov():
    c, _ = _ilova()
    c.get("/login")
    r = c.post("/login", data={"user": "admin", "parol": PAROL})                 # CSRF yo'q
    assert r.status_code == 403 and "bl_sessiya" not in r.headers.get("set-cookie", "")
    r = c.post("/login", data={"user": "admin", "parol": PAROL, "csrf": "boshqa"})
    assert r.status_code == 403
    for _ in range(5):
        assert _kir(c, parol="xato-parol").status_code == 401
    r = _kir(c)                                                                  # to'g'ri parol ham — kutish
    assert r.status_code == 429 and "Juda ko" in r.text
    # sozlanmagan dashboard: kirish yopiq
    c2, _ = _ilova(parol_hash="")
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


# ── brend, menyu, olib tashlangan sahifalar ──
def test_biolife_brend_va_menyu():
    c, _ = _ilova()
    r = c.get("/login")
    assert "Biolife — AI operator" in r.text and "KUMUSH" not in r.text.upper()
    assert "<title>Kirish · Biolife — AI operator</title>" in r.text
    assert "Biolife" in c.get("/static/style.css").text.splitlines()[0]
    c, _ = _kirgan()
    r = c.get("/")
    nav = re.findall(r'<nav>(.*?)</nav>', r.text, re.S)[0]
    yollar = re.findall(r'href="([^"]+)"', nav)
    assert yollar[0] == "/buyurtmalar" and "/lidlar" in yollar and "/mijozlar" in yollar
    assert not {"/mahsulotlar", "/tarkib", "/sinxron"} & set(yollar)
    assert "Katalog" not in r.text and "B2B" not in r.text and "ROP" not in r.text
    for yol in ("/mahsulotlar", "/tarkib", "/sinxron"):
        assert c.get(yol).status_code == 404, yol
    assert c.post("/tarkib/7/qaror", data={"qaror": "tasdiq", "csrf": _tok(c)}).status_code in (404, 405)
    for nom in ("OddiyIndeks", "Katalog", "KatalogBaza", "SOTILISH_NOMI", "KATALOG_ESKIRISH_DAQ"):
        assert not hasattr(ddata, nom) and not hasattr(dapp, nom), nom


# ── bosh sahifa ──
def test_bosh_sahifa():
    c, _ = _kirgan()
    t = _mat(c.get("/").text)
    assert re.search(r"Bugungi buyurtmalar</h3> <p class=\"katta\">2 <small>ta</small></p> <p>Summa: <b>304 000 so'm", t), t[:2500]
    assert re.search(r"Yangi buyurtmalar</h3> <p class=\"katta\">2</p>", t)
    assert re.search(r"Ertalab tasdiqlang</h3> <p class=\"katta\">1</p>", t)
    assert re.search(r"Qo'ng'iroqlar</h3> <p class=\"katta\">2 <small>bugun", t)
    assert re.search(r"7 kun: <b>3</b>", t)                                    # 10 kunlik kirmaydi
    assert re.search(r"Tizim xatolari \(24 soat\)</h3> <p class=\"katta\">1</p>", t)
    assert re.search(r"Ochiq shikoyatlar</h3> <p class=\"katta\">1</p>", t)
    assert re.search(r"Lidlar navbati</h3> <p class=\"katta\">0 <small>kutmoqda", t)
    assert "Bosh operator</a>" in t                                            # murojaat turlari jadvali
    with _cfg(DIALER_YOQIQ=True):
        assert "Chiquvchi qo'ng'iroq o'chiq" not in c.get("/").text
    with _cfg(DIALER_YOQIQ=False):
        assert "Chiquvchi qo'ng'iroq o'chiq" in c.get("/").text


# ── buyurtmalar ──
def test_buyurtmalar_royxat_va_filtr():
    c, db = _kirgan()
    r = c.get("/buyurtmalar")
    assert r.status_code == 200 and _idlar(r.text, "/buyurtmalar") == {1, 2, 3}
    t = _mat(r.text)
    assert "Filtrdagi buyurtmalar jami summasi: <b>369 000 so'm</b> <span class=\"xira\">(3 ta)</span>" in t
    assert re.search(r"Yangi <span class=\"xira\">\(2\)</span>", t) and re.search(r"Yetkazildi <span class=\"xira\">\(1\)", t)
    assert re.search(r"Tasdiqlandi <span class=\"xira\">\(0\)", t)
    assert t.count("ertalab tasdiqlang") >= 2                                     # banner + qator belgisi (#2)
    assert "yuborildi" in r.text and "XATO" in r.text                           # Telegram ustuni
    assert _idlar(c.get("/buyurtmalar?holat=yangi").text, "/buyurtmalar") == {1, 2}
    assert _idlar(c.get("/buyurtmalar?holat=yetkazildi").text, "/buyurtmalar") == {3}
    assert "Buyurtma yo'q." in c.get("/buyurtmalar?holat=bekor").text
    assert _idlar(c.get("/buyurtmalar?tel=+998 90 123-45-67").text, "/buyurtmalar") == {1}
    assert _idlar(c.get("/buyurtmalar?tel=971112233").text, "/buyurtmalar") == {2, 3}   # qo'ng'iroq raqami bo'yicha ham
    kecha = (bugun() - timedelta(days=1)).isoformat()
    assert _idlar(c.get(f"/buyurtmalar?sana_dan={kecha}").text, "/buyurtmalar") == {1, 2}
    assert _idlar(c.get(f"/buyurtmalar?sana_gacha={kecha}").text, "/buyurtmalar") == {3}
    assert _idlar(c.get(f"/buyurtmalar?sana_dan={bugun().isoformat()}&sana_gacha={bugun().isoformat()}&holat=yangi"
                        ).text, "/buyurtmalar") == {1, 2}
    t = _mat(c.get(f"/buyurtmalar?sana_dan={kecha}").text)
    assert "<b>304 000 so'm</b>" in t                                             # summa filtrga qarab
    assert _idlar(c.get("/buyurtmalar?holat=<script>&tel=abc&sahifa=x&sana_dan=yoq").text, "/buyurtmalar") == {1, 2, 3}
    # ish vaqtida qabul qilingan va tasdiqlangan buyurtma "ertalab tasdiqlang" bo'lmaydi
    buyurtma.holat_ozgartir(2, "tasdiqlandi", path=db)
    r = c.get("/buyurtmalar")
    assert "ertalab tasdiqlang" not in r.text and "Ertalab tasdiqlang" not in r.text
    assert "ertalab tasdiqlang" in c.get("/").text.lower() and re.search(
        r"Ertalab tasdiqlang</h3> <p class=\"katta\">0</p>", _mat(c.get("/").text))


def test_buyurtma_tafsilot():
    c, _ = _kirgan()
    r = c.get("/buyurtmalar/2")
    assert r.status_code == 200
    t = _mat(r.text)
    for matn in ("Biolife 18,9 l", "Zam-zam 0,33 l", "22 000", "110 000", "150 000", "260 000 so'm", "blok",
                 "5 ta 18,9 l uchun", "Chilonzor 5", "domofon ishlamaydi", "click", "kiruvchi",
                 "ertalab tasdiqlang", "yo'q (ish vaqtidan tashqari)", 'href="/qongiroqlar/' + C2 + '"'):
        assert matn in t, matn
    # raqam o'qishga qulay ko'rinishda (+998 .. ... .. ..), havola — xom raqam bilan
    assert f'<a href="/mijozlar?tel={TEL3}">{phone_pretty(TEL3)}</a> <span class="xira">· qo\'ng\'iroq qilgan raqam:'\
           f'</span> <a href="/mijozlar?tel={TEL2}">{phone_pretty(TEL2)}</a>' in t, t
    assert "<script>" not in r.text                                                # ism ekranlangan
    assert 'action="/buyurtmalar/2/holat"' in r.text and 'name="csrf"' in r.text
    r1 = c.get("/buyurtmalar/1")
    t1 = _mat(r1.text)
    assert "Ofis MChJ" in t1 and "soliq yonida" in t1 and "18:00 dan keyin" in t1 and "Telegram</th><td><span class=\"tg-ok\">yuborildi" in t1
    assert "qo'ng'iroq qilgan raqam" not in t1                                    # raqam bir xil
    assert "XATO" in t and "ertalab tasdiqlang" not in t1
    assert c.get("/buyurtmalar/999").status_code == 404
    assert c.get("/buyurtmalar/abc").status_code in (404, 422)


def test_buyurtma_holat_ozgarishi():
    c, db = _kirgan()
    tok = _csrf(c.get("/buyurtmalar/1").text)
    assert c.post("/buyurtmalar/1/holat", data={"holat": "tasdiqlandi", "izoh": "x"}).status_code == 403
    assert c.post("/buyurtmalar/1/holat", data={"holat": "tasdiqlandi", "csrf": "soxta"}).status_code == 403
    assert buyurtma.olish(1, path=db)["holat"] == "yangi"
    r = c.post("/buyurtmalar/1/holat", data={"holat": "tasdiqlandi", "izoh": "Mijoz bilan gaplashildi", "csrf": tok})
    assert r.status_code == 303 and r.headers["location"] == "/buyurtmalar/1?ok=1"
    b = buyurtma.olish(1, path=db)
    assert b["holat"] == "tasdiqlandi" and b["xodim_izoh"] == "Mijoz bilan gaplashildi"
    r = c.get("/buyurtmalar/1?ok=1")
    assert "Saqlandi." in r.text and "Mijoz bilan gaplashildi" in r.text
    for h in ("yetkazildi", "bekor", "yangi"):                                    # istalgan o'tish mumkin
        assert c.post("/buyurtmalar/1/holat", data={"holat": h, "izoh": "x", "csrf": tok}).status_code == 303
        assert buyurtma.olish(1, path=db)["holat"] == h
    assert c.post("/buyurtmalar/1/holat", data={"holat": "boshqa", "csrf": tok}).status_code == 400
    assert c.post("/buyurtmalar/1/holat", data={"holat": "bekor", "izoh": "x" * 2001, "csrf": tok}).status_code == 400
    assert buyurtma.olish(1, path=db)["holat"] == "yangi"
    assert c.post("/buyurtmalar/999/holat", data={"holat": "bekor", "csrf": tok}).status_code == 404
    assert c.post("/buyurtmalar/1/holat", data={"holat": "bekor", "izoh": "", "csrf": tok}).status_code == 303
    assert buyurtma.olish(1, path=db)["xodim_izoh"] == ""                         # izoh tozalanishi mumkin


def test_buyurtma_csv():
    c, _ = _kirgan()
    r = c.get("/buyurtmalar/eksport.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and "buyurtmalar_hammasi_" in r.headers[
        "content-disposition"]
    assert r.content.startswith("\ufeff".encode("utf-8"))                         # Excel uchun BOM
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:]), delimiter=";"))
    assert rows[0][:5] == ["id", "sana", "holat", "yonalish", "telefon"] and len(rows) == 4
    r2 = next(x for x in rows if x[0] == "2")
    assert r2[2] == "yangi" and r2[4] == TEL3 and r2[5] == TEL2 and r2[13] == "260000" and r2[17] == "yo'q"
    assert "Biolife 18,9 l x 5 dona; Zam-zam 0,33 l x 6 blok" == r2[11] and "Zam-zam 0,33 l x 1 blok" == r2[12]
    assert next(x for x in rows if x[0] == "3")[16] == "'=2+3"                    # formula in'ektsiyasidan himoya
    assert all(not cell.startswith(("=", "+", "-", "@")) for row in rows for cell in row)
    r = c.get("/buyurtmalar/eksport.csv?holat=yetkazildi&ajratgich=vergul")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:]), delimiter=","))
    assert len(rows) == 2 and rows[1][0] == "3" and "buyurtmalar_yetkazildi_" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(c.get("/buyurtmalar/eksport.csv?tel=901234567").content.decode()[1:]),
                           delimiter=";"))
    assert [x[0] for x in rows[1:]] == ["1"]


# ── qo'ng'iroqlar va yozuv ──
def test_qongiroqlar_royxat_filtr_tafsilot():
    c, _ = _kirgan()
    ids = (C1, C2, C3, C4)

    def bor(r):
        assert r.status_code == 200
        return {i for i in ids if f'href="/qongiroqlar/{i}"' in r.text}
    assert bor(c.get("/qongiroqlar")) == set(ids)
    assert bor(c.get("/qongiroqlar?til=ru")) == {C2}
    assert bor(c.get("/qongiroqlar?holat=xato")) == {C4}
    assert bor(c.get("/qongiroqlar?holat=jim")) == {C3}
    kecha = (bugun() - timedelta(days=1)).isoformat()
    assert bor(c.get(f"/qongiroqlar?sana_dan={kecha}&sana_gacha={bugun().isoformat()}")) == {C1, C4}
    assert bor(c.get(f"/qongiroqlar?sana_gacha={kecha}")) == {C2, C3}
    assert bor(c.get("/qongiroqlar?tel=+998 90 123-45-67")) == {C1, C4}
    assert bor(c.get("/qongiroqlar?til=<script>&holat=x&sahifa=abc&sana_dan=yoq")) == set(ids)   # yomon filtr
    r = c.get(f"/qongiroqlar/{C1}")
    assert r.status_code == 200
    for matn in ("Salom, suv buyurtma qilmoqchiman", "Albatta, nechta idish kerak?", "1:15", TEL, "820 ms",
                 'href="/murojaatlar/1"', 'href="/murojaatlar/2"', 'href="/buyurtmalar/1"', "Buyurtmalar",
                 "Bektemir, Husayn Boyqaro 92", "44 000"):
        assert matn in r.text, matn
    assert "<td>mijoz</td>" in r.text and "<audio" not in r.text                  # yozuv fayli yo'q
    r = c.get(f"/qongiroqlar/{C4}")
    assert "Xato (tizim)" in r.text and "qutqaruv" in r.text
    assert 'href="/buyurtmalar/' not in r.text
    assert c.get("/qongiroqlar/yoq-id").status_code == 404
    assert c.get("/qongiroqlar/..%2F..%2Fetc").status_code == 404


def test_yozuv_fayli():
    papka = _papka()
    yozuv = os.path.join(papka, "yozuv")
    os.makedirs(yozuv)
    wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 40
    with open(os.path.join(yozuv, f"{C1}.wav"), "wb") as f:
        f.write(wav)
    with open(os.path.join(papka, "maxfiy.wav"), "wb") as f:                   # papkadan tashqarida
        f.write(b"MAXFIY")
    c, db = _kirgan(papka=papka, yozuv_dir=yozuv)
    r = c.get(f"/qongiroqlar/{C1}/yozuv")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content == wav
    assert r.headers["cache-control"] == "no-store"
    r = c.get(f"/qongiroqlar/{C1}/yozuv", headers={"Range": "bytes=0-3"})
    assert r.status_code == 206 and r.content == b"RIFF"                          # brauzer plеyeri bo'lib-bo'lib oladi
    # tafsilot sahifasida player faqat fayl bor qo'ng'iroqda
    assert f'<audio controls preload="none" src="/qongiroqlar/{C1}/yozuv">' in c.get(f"/qongiroqlar/{C1}").text
    assert "<audio" not in c.get(f"/qongiroqlar/{C2}").text
    # yo'q fayl / noto'g'ri id / yo'l o'zgartirish urinishlari
    assert c.get(f"/qongiroqlar/{C2}/yozuv").status_code == 404
    for yomon in ("..", "..%2Fmaxfiy", "..%5Cmaxfiy", "%2e%2e%2fmaxfiy", "....//maxfiy", "maxfiy", "zz-01",
                  "a" * 65, "a1b2c3d4%00", "a1b2c3d4-0001.wav", "a1b2c3d4%2F..%2Fmaxfiy"):
        r = c.get(f"/qongiroqlar/{yomon}/yozuv")
        assert r.status_code == 404 and b"MAXFIY" not in r.content, yomon
    # data.yozuv_yol: to'g'ridan tekshiruv
    assert ddata.yozuv_yol(yozuv, C1) is not None and ddata.yozuv_yol(yozuv, C2) is None
    for yomon in ("", "..", "../maxfiy", "..\\maxfiy", "a/b", "maxfiy", "g" * 10, "a" * 65, "a1b2c3d4-0001\n", None):
        assert ddata.yozuv_yol(yozuv, yomon) is None, yomon
    assert ddata.yozuv_yol("", C1) is None and ddata.yozuv_yol(None, C1) is None
    try:                                                                          # papkadan tashqariga symlink
        os.symlink(os.path.join(papka, "maxfiy.wav"), os.path.join(yozuv, "bad00001.wav"))
    except (OSError, NotImplementedError, AttributeError):
        pass
    else:
        assert ddata.yozuv_yol(yozuv, "bad00001") is None
        assert c.get("/qongiroqlar/bad00001/yozuv").status_code == 404
    # YOZUV_DIR sunop.config dan (Sozlama bermasa)
    c2, _ = _kirgan(papka=papka, db=db)
    with _cfg(YOZUV_DIR=yozuv):
        assert c2.get(f"/qongiroqlar/{C1}/yozuv").status_code == 200
    with _cfg(YOZUV_DIR=os.path.join(papka, "yoq")):
        assert c2.get(f"/qongiroqlar/{C1}/yozuv").status_code == 404
    with _cfg(YOZUV_DIR=""):
        assert c2.get(f"/qongiroqlar/{C1}/yozuv").status_code == 404


# ── murojaatlar ──
def test_murojaat_turlari_va_nomlari():
    assert ddata.TURLAR == murojaat.TURLAR and dapp.TURLAR == murojaat.TURLAR
    assert dapp.TUR_NOMI == {"shikoyat": "Shikoyat", "savol": "Savol (javob kerak)",
                             "qayta_qongiroq": "Qayta qo'ng'iroq", "qaytarish": "Qaytarish",
                             "operator": "Bosh operator"}
    assert set(dapp.TUR_NOMI) == set(murojaat.TURLAR)
    assert set(ddata.HOLATLAR) == set(murojaat.HOLATLAR)
    for kalit, nom in (("matn", "Matn"), ("sabab", "Sabab"), ("ism", "Ism"), ("mahsulot", "Mahsulot"), ("vaqt", None),
                       ("qachon", "Qachon"), ("manzil", "Manzil"), ("kuryer", "Kuryer"), ("buyurtma", "Buyurtma"),
                       ("mijoz_istagi", "Mijoz istagi"), ("telefon", "Boshqa raqam"),
                       ("jonli_ulandi", "Jonli ulandimi"), ("oxirgi_gaplar", "Oxirgi gaplar"),
                       ("telegram_yuborildi", "Guruhga yuborildi"), ("telegram_xato", None)):
        assert kalit in ddata.MAZMUN_NOMLARI, kalit
        if nom:
            assert ddata.MAZMUN_NOMLARI[kalit] == nom
    assert "rop" not in ddata.MAZMUN_NOMLARI and "stir" not in ddata.MAZMUN_NOMLARI
    assert ddata.mazmun_qatorlari({"telefon": "998977776655", "jonli_ulandi": False}) == [
        ("Boshqa raqam", "998977776655"), ("Jonli ulandimi", "yo'q")]


def test_murojaatlar_tablar():
    c, _ = _kirgan()
    r = c.get("/murojaatlar")
    assert r.status_code == 200 and _idlar(r.text, "/murojaatlar") == {1, 2, 3, 4, 5}
    t = _mat(r.text)
    for nom in dapp.TUR_NOMI.values():
        assert nom in t.replace("&#39;", "'"), nom
    assert "Savol (javob kerak)" in t and "Bosh operator" in t and "Qayta qo'ng'iroq" in t.replace("&#39;", "'")
    korinadi = re.sub(r"<[^>]+>", " ", r.text)
    for eski in ("B2B", "ROP", "HR"):
        assert not re.search(rf"{eski}", korinadi), eski
    r = c.get("/murojaatlar?turi=savol")
    assert _idlar(r.text, "/murojaatlar") == {3}
    r = c.get("/murojaatlar?turi=operator")
    assert _idlar(r.text, "/murojaatlar") == {2}
    assert _idlar(c.get("/murojaatlar?holat=ochiq").text, "/murojaatlar") == {1, 2, 3}
    assert "Murojaat yo'q." in c.get("/murojaatlar?turi=qaytarish&holat=yangi").text
    assert _idlar(c.get("/murojaatlar?turi=hr").text, "/murojaatlar") == {1, 2, 3, 4, 5}   # noma'lum tur — filtr yo'q
    r = c.get("/murojaatlar/2")
    t = _mat(r.text)
    assert r.status_code == 200 and "Bosh operator" in t
    for matn in ("Boshqa raqam", "998977776655", "Jonli ulandimi", "yo'q", "Oxirgi gaplar", "mijoz: operator kerak",
                 "Sabab"):
        assert matn in t, matn
    t = _mat(c.get("/murojaatlar/4").text)
    assert "Qaytarish" in t and "Guruhga yuborildi" in t and "#3" in t and "plomba buzilgan" in t
    assert "Guruhga yuborilmadi (xato)" in _mat(c.get("/murojaatlar/5").text)
    assert c.get("/murojaatlar/999").status_code == 404
    assert 'href="/murojaatlar/eksport.csv?turi=savol"' in c.get("/murojaatlar?turi=savol").text


def _holat_ozgartir_sinovi(**kw):
    c, db = _kirgan(**kw)
    tok = _csrf(c.get("/murojaatlar/1").text)
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "izoh": "x"}).status_code == 403
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "csrf": "soxta"}).status_code == 403
    assert _holat(db, 1)[0] == "yangi"
    r = c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "izoh": "Kuryer bilan gaplashildi", "csrf": tok})
    assert r.status_code == 303 and r.headers["location"] == "/murojaatlar/1?ok=1"
    holat, izoh = _holat(db, 1)
    assert holat == "jarayonda" and "Kuryer bilan gaplashildi" in izoh
    r = c.get("/murojaatlar/1?ok=1")
    assert "Saqlandi." in r.text and "Kuryer bilan gaplashildi" in r.text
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
    _holat_ozgartir_sinovi()                                 # sunop.murojaat.holat_ozgartir orqali
    db = _holat_ozgartir_sinovi(w1=False)                    # o'z SQL'i: tarix formati aniq
    _, izoh = _holat(db, 1)
    qatorlar = izoh.split("\n")
    assert len(qatorlar) == 5, qatorlar
    assert re.fullmatch(r"\[\d{4}-\d\d-\d\d \d\d:\d\d\] admin: yangi → jarayonda — Kuryer bilan gaplashildi",
                        qatorlar[0])
    assert qatorlar[1].endswith("admin: jarayonda → hal_qilindi") and qatorlar[3].endswith("admin: izoh — mijoz rozi")
    assert qatorlar[4].endswith("yopildi → jarayonda — qayta ochildi")


def test_xss_ekranlanadi():
    c, _ = _kirgan()
    sahifalar = [c.get("/murojaatlar/1"), c.get("/murojaatlar"), c.get("/murojaatlar?turi=shikoyat"),
                 c.get(f"/qongiroqlar/{C2}"), c.get(f"/mijozlar?tel={TEL}"), c.get("/buyurtmalar"),
                 c.get("/buyurtmalar/2"), c.get(f"/mijozlar?tel={TEL3}"), c.get("/lidlar")]
    for r in sahifalar:
        assert r.status_code == 200
        assert "<script>" not in r.text, r.url
    assert "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;" in sahifalar[0].text
    assert "Вода &lt;script&gt;" in sahifalar[3].text
    assert "Bobur &lt;script&gt;" in sahifalar[5].text and "Bobur &lt;script&gt;" in sahifalar[6].text
    for yol in ("/qongiroqlar?tel=<script>", "/buyurtmalar?tel=<script>&holat=<script>", "/lidlar?holat=<script>"):
        assert "<script>" not in c.get(yol).text, yol
    # lid ma'lumotlari ham ekranlanadi
    tok = _tok(c)
    c.post("/lidlar", data={"telefon": "935550101", "ism": XSS, "sorov": XSS, "izoh": XSS, "csrf": tok})
    r = c.get("/lidlar")
    assert "<script>" not in r.text and "&lt;script&gt;" in r.text


def test_murojaat_csv():
    c, _ = _kirgan()
    r = c.get("/murojaatlar/eksport.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and "murojaatlar_hammasi_" in r.headers[
        "content-disposition"]
    matn = r.content.decode("utf-8")
    assert matn.startswith("\ufeff")
    rows = list(csv.reader(io.StringIO(matn[1:]), delimiter=";"))
    assert rows[0][:4] == ["id", "sana", "turi", "holat"] and len(rows) == 6
    savol = next(x for x in rows if x[0] == "3")
    assert savol[7].startswith("Matn: =HYPERLINK") and savol[2] == "savol"
    assert all(not cell.startswith(("=", "+", "-", "@")) for row in rows for cell in row)   # formula yo'q
    assert "=2+3 tekshir" in next(x for x in rows if x[0] == "4")[9]
    assert ddata._csv_xavfsiz("+998901234567") == "'+998901234567" and ddata._csv_xavfsiz("12") == "12"
    r = c.get("/murojaatlar/eksport.csv?turi=savol&ajratgich=vergul")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:]), delimiter=","))
    assert len(rows) == 2 and rows[1][0] == "3" and rows[1][4] == TEL3
    assert json.loads(rows[1][8])["mijoz_istagi"] == "idish narxi"
    r = c.get("/murojaatlar/eksport.csv?turi=shikoyat&holat=ochiq")
    assert len(list(csv.reader(io.StringIO(r.content.decode("utf-8")[1:]), delimiter=";"))) == 2
    assert "murojaatlar_shikoyat_" in r.headers["content-disposition"]


def test_mijozlar():
    c, _ = _kirgan()
    r = c.get("/mijozlar")
    assert r.status_code == 200 and TEL in r.text and TEL2 in r.text
    r = c.get("/mijozlar?tel=%2B998 (90) 123-45-67")
    assert r.status_code == 200
    assert f'href="/qongiroqlar/{C1}"' in r.text and f'href="/qongiroqlar/{C4}"' in r.text
    assert f'href="/qongiroqlar/{C2}"' not in r.text
    assert 'href="/murojaatlar/1"' in r.text and 'href="/murojaatlar/2"' in r.text
    assert 'href="/murojaatlar/4"' not in r.text
    assert 'href="/buyurtmalar/1"' in r.text and 'href="/buyurtmalar/3"' not in r.text
    r = c.get("/mijozlar?tel=901234567")                      # 9 raqam ham o'sha mijoz
    assert f'href="/qongiroqlar/{C1}"' in r.text
    assert 'href="/buyurtmalar/2"' in c.get(f"/mijozlar?tel={TEL3}").text


# ── lidlar ──
def _lidlar_qatorlari(db: str) -> list[dict]:
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM dial_jobs ORDER BY created_at, rowid")]
    finally:
        con.close()


def test_lidlar_royxat_va_ogohlantirish():
    c, db = _kirgan()
    j1 = jurnal.add_job("935550001", "Sardor Aliyev", None, {"ism": "Sardor", "manba": "instagram", "sorov": "suv kerak"},
                        path=db)
    j2 = jurnal.add_job("935550002", "Dilnoza", None, {"manba": "sayt"}, path=db)
    jurnal.update_job(j2, status="javobsiz", attempts=3, last_result="javob bermadi", path=db)
    with _cfg(DIALER_YOQIQ=False):
        r = c.get("/lidlar")
        assert r.status_code == 200
        assert "Chiquvchi qo'ng'iroq o'chiq — lidlar navbatda kutadi" in r.text
        assert 'class="ogoh qizil"' in r.text
    with _cfg(DIALER_YOQIQ=True):
        r = c.get("/lidlar")
        assert "o'chiq" not in r.text.split("<h1>")[1].split("<nav")[0]
    t = _mat(r.text)
    for matn in ("Sardor Aliyev", "935550001", "instagram", "suv kerak", "Navbatda", "Javobsiz", "javob bermadi", "Dilnoza"):
        assert matn in t, matn
    assert t.index("Dilnoza") < t.index("Sardor Aliyev") or t.index("Sardor Aliyev") < t.index("Dilnoza")
    r = c.get("/lidlar?holat=javobsiz")
    assert "Dilnoza" in r.text and "Sardor" not in r.text
    assert "Lid yo'q." in c.get("/lidlar?holat=xato").text
    assert "Sardor" in c.get("/lidlar?holat=hammasi").text                          # noma'lum filtr — hammasi
    assert 'name="telefon"' in r.text and 'enctype="multipart/form-data"' in r.text
    for m in ("sayt", "instagram", "telegram", "boshqa"):
        assert f'<option value="{m}">' in r.text


def test_lid_qoshish_va_takror():
    c, db = _kirgan()
    tok = _tok(c)
    assert c.post("/lidlar", data={"telefon": "935551111"}).status_code == 403
    assert c.post("/lidlar", data={"telefon": "935551111", "csrf": "soxta"}).status_code == 403
    assert _lidlar_qatorlari(db) == []
    r = c.post("/lidlar", data={"telefon": "+998 93 555-11-11", "ism": "Jasur Karimov  Valiyevich", "manba": "telegram",
                                "sorov": "18,9 litr kerak", "izoh": "kechqurun qo'ng'iroq", "csrf": tok})
    assert r.status_code == 200 and "Lid navbatga qo'shildi." in _mat(r.text)
    q = _lidlar_qatorlari(db)
    assert len(q) == 1 and q[0]["phone"] == "935551111" and q[0]["name"] == "Jasur Karimov Valiyevich"
    assert q[0]["status"] == "navbatda" and q[0]["lead_id"] is None
    ctx = json.loads(q[0]["context"])
    assert ctx == {"ism": "Jasur", "manba": "telegram", "sorov": "18,9 litr kerak", "izoh": "kechqurun qo'ng'iroq",
                   "sana": bugun().isoformat()}
    assert "Jasur Karimov" in r.text and "telegram" in r.text
    # takror: navbatda bor
    r = c.post("/lidlar", data={"telefon": "935551111", "csrf": tok})
    assert r.status_code == 200 and "qo'shilmadi" in _mat(r.text) and len(_lidlar_qatorlari(db)) == 1
    # takror: oxirgi 30 kunda o'zi qo'ng'iroq qilgan mijoz (TEL — C1 qo'ng'irog'i)
    r = c.post("/lidlar", data={"telefon": TEL, "csrf": tok})
    assert "qo'shilmadi" in _mat(r.text) and len(_lidlar_qatorlari(db)) == 1
    # noto'g'ri raqamlar
    for yomon in ("", "123", "99890123", "abc", "+7 999 123 45 67", "9012345678901", "<script>"):
        r = c.post("/lidlar", data={"telefon": yomon, "csrf": tok})
        assert r.status_code == 400 and "Telefon raqami noto'g'ri" in _mat(r.text), yomon
    assert len(_lidlar_qatorlari(db)) == 1
    # manba noma'lum — "boshqa"; ism bo'sh — ism kaliti bo'sh
    r = c.post("/lidlar", data={"telefon": "8 93 555 22 22", "manba": "facebook", "csrf": tok})
    assert r.status_code == 200
    q = _lidlar_qatorlari(db)[-1]
    assert q["phone"] == "935552222" and json.loads(q["context"])["manba"] == "boshqa" and json.loads(q["context"])["ism"] == ""


def test_lid_csv_yuklash():
    c, db = _kirgan()
    tok = _tok(c)

    def yukla(baytlar, nom="lidlar.csv", **kw):
        return c.post("/lidlar/csv", data={"csrf": tok}, files={"fayl": (nom, baytlar, "text/csv")}, **kw)
    matn = ("\ufeffTelefon;Ism;Manba;Sorov;Izoh\r\n"
            "935553001;Aziz Rahimov;instagram;suv narxi;sovuq suv\r\n"
            "+998 93 555 30 02;Malika;sayt;;\r\n"
            "935553001;Aziz takror;sayt;;\r\n"                       # fayl ichida takror
            "12345;Noto'g'ri;sayt;;\r\n"
            f"{TEL};Mijoz;sayt;;\r\n"                                # yaqinda o'zi qo'ng'iroq qilgan
            ";;;;\r\n"                                               # bo'sh qator — hisoblanmaydi
            "935553003;Nodir;noma'lum;;\r\n")
    r = yukla(matn.encode("utf-8"))
    assert r.status_code == 200
    assert "Qo'shildi: 3, takror: 2, noto'g'ri raqam: 1." in _mat(r.text), _mat(r.text)[:1500]
    q = _lidlar_qatorlari(db)
    assert [x["phone"] for x in q] == ["935553001", "935553002", "935553003"]
    ctx = json.loads(q[0]["context"])
    assert ctx["ism"] == "Aziz" and ctx["manba"] == "instagram" and ctx["sorov"] == "suv narxi" and ctx["izoh"] == "sovuq suv"
    assert json.loads(q[2]["context"])["manba"] == "boshqa"
    # vergulli, inglizcha ustun nomlari (phone, name)
    r = yukla(b"phone,name\n935554001,Ali\n935554002,Vali\n")
    assert "Qo'shildi: 2, takror: 0" in _mat(r.text) and len(_lidlar_qatorlari(db)) == 5
    # telefon ustuni yo'q / bo'sh / UTF-8 emas / fayl yo'q / CSRF yo'q
    assert yukla(b"ism,manba\nAli,sayt\n").status_code == 400
    assert yukla(b"").status_code == 400
    r = yukla("telefon\n935555555\n".encode("utf-16"))
    assert r.status_code == 400
    r = yukla(bytes([116, 101, 108, 101, 102, 111, 110, 10, 57, 51, 53, 255, 254, 10]))
    assert r.status_code == 400 and "UTF-8" in _mat(r.text)
    assert c.post("/lidlar/csv", data={"csrf": tok}).status_code == 400
    assert c.post("/lidlar/csv", files={"fayl": ("a.csv", b"telefon\n935556666\n")}).status_code == 403
    assert len(_lidlar_qatorlari(db)) == 5
    # 2000 qatordan ortig'i o'tkazib yuboriladi
    qatorlar = ["telefon"] + [f"9356{i:05d}" for i in range(2005)]
    r = yukla("\n".join(qatorlar).encode("utf-8"))
    assert r.status_code == 200 and "Qo'shildi: 2000" in _mat(r.text) and "o'tkazib yuborildi: 5" in _mat(r.text)
    assert len(_lidlar_qatorlari(db)) == 2005
    # juda katta fayl
    assert yukla(b"telefon\n" + b"9" * 1_100_000).status_code == 413


# ── POST /api/lid ──
def _api(c, body, token=TOKEN, **kw):
    h = {"X-Lid-Token": token} if token is not None else {}
    if isinstance(body, (dict, list)):
        return c.post("/api/lid", json=body, headers=h, **kw)
    return c.post("/api/lid", content=body, headers={**h, "Content-Type": "application/json"}, **kw)


def test_api_lid_token_yoq_bolsa_404():
    c, db = _ilova(lid_token="")                      # sozlanmagan — endpoint yo'q
    for token in (None, "", TOKEN):
        r = _api(c, {"telefon": "935557001"}, token=token)
        assert r.status_code == 404 and r.json()["ok"] is False
    assert _lidlar_qatorlari(db) == []
    c2, db2 = _ilova()                                # Sozlama bermasa — sunop.config.LID_API_TOKEN
    with _cfg(LID_API_TOKEN=""):
        assert _api(c2, {"telefon": "935557001"}).status_code == 404
    with _cfg(LID_API_TOKEN=TOKEN):
        r = _api(c2, {"telefon": "935557001", "ism": "Karim"})
        assert r.status_code == 200 and r.json()["ok"] is True
    assert len(_lidlar_qatorlari(db2)) == 1


def test_api_lid_token_va_yaratish():
    c, db = _ilova(lid_token=TOKEN)                   # sessiyasiz, CSRF'siz ishlaydi
    for yomon in (None, "", "xato", TOKEN + "x", TOKEN[:-1], TOKEN.upper()):
        r = _api(c, {"telefon": "935557001"}, token=yomon)
        assert r.status_code in (401, 403) and r.json() == {"ok": False, "sabab": "token_notogri"}, yomon
    assert _lidlar_qatorlari(db) == []
    r = _api(c, {"telefon": "+998 93 555-70-01", "ism": "Karim Ergashev", "manba": "Instagram", "sorov": "narx",
                 "izoh": "reklama"})
    assert r.status_code == 200 and r.json()["ok"] is True
    job = jurnal.get_job(r.json()["job_id"], path=db)
    assert job["phone"] == "935557001" and job["name"] == "Karim Ergashev" and job["status"] == "navbatda"
    assert job["context"] == {"ism": "Karim", "manba": "instagram", "sorov": "narx", "izoh": "reklama",
                                          "sana": bugun().isoformat()}
    # manba berilmasa "sayt"; faqat telefon yetarli
    r = _api(c, {"telefon": "935557002"})
    assert r.json()["ok"] is True
    assert jurnal.get_job(r.json()["job_id"], path=db)["context"]["manba"] == "sayt"
    # takror (navbatda bor) va o'zi qo'ng'iroq qilgan mijoz
    r = _api(c, {"telefon": "935557001"})
    assert r.status_code == 200 and r.json() == {"ok": False, "sabab": "takror"}
    assert _api(c, {"telefon": TEL}).json() == {"ok": False, "sabab": "takror"}
    # noto'g'ri raqam
    for yomon in ("123", "", None, "abc", 12345, ["9"], {"a": 1}):
        r = _api(c, {"telefon": yomon})
        assert r.status_code == 422 and r.json() == {"ok": False, "sabab": "raqam_notogri"}, yomon
    r = _api(c, {"ism": "Telefonsiz"})
    assert r.json()["sabab"] == "raqam_notogri"
    # noto'g'ri JSON / ro'yxat / bo'sh tana / katta tana
    for tana in (b"{buzuq", b"[1,2]", b"", b'"matn"', b"\xff\xfe"):
        assert _api(c, tana).status_code == 400, tana
    assert _api(c, b'{"telefon": "935557003", "izoh": "' + b"x" * 9000 + b'"}').status_code == 413
    assert len(_lidlar_qatorlari(db)) == 2
    # raqam son ko'rinishida ham (JSON number) — tekshiriladi
    r = _api(c, {"telefon": 935557004})
    assert r.json()["ok"] is True
    # boshqaruv belgilari va uzun matn kesiladi
    r = _api(c, {"telefon": "935557005", "ism": "A\x00li\n" + "z" * 300, "sorov": "q" * 1000})
    ctx = jurnal.get_job(r.json()["job_id"], path=db)["context"]
    assert len(ctx["sorov"]) == 300 and "\x00" not in ctx["ism"] and "\n" not in ctx["ism"]
    # sessiya cookie'si bo'lmasa ham, bor bo'lsa ham bir xil; GET ruxsat etilmaydi
    assert c.get("/api/lid").status_code == 405


def test_api_lid_tezlik_chegarasi():
    c, db = _ilova(lid_token=TOKEN)
    for i in range(30):
        assert _api(c, {"telefon": "yomon"}).status_code == 422, i
    r = _api(c, {"telefon": "935558001"})
    assert r.status_code == 429 and r.json()["ok"] is False and r.headers.get("retry-after")
    assert _lidlar_qatorlari(db) == []                                             # chegaradan keyin hech narsa yozilmaydi
    assert _api(c, {"telefon": "935558001"}, token="xato").status_code == 429       # token terishga urinish ham to'xtaydi
    # noto'g'ri token ham chegaraga hisoblanadi
    c2, _ = _ilova(lid_token=TOKEN)
    for _ in range(30):
        assert _api(c2, {"telefon": "935558001"}, token="xato").status_code == 401
    assert _api(c2, {"telefon": "935558001"}).status_code == 429
    # chegara mustaqil sinfi: oyna o'tgach yana ruxsat, kalitlar mustaqil
    ch = auth.TezlikCheklov(max=2, oyna_s=0.2)
    assert ch.ruxsat("a") and ch.ruxsat("a") and not ch.ruxsat("a") and ch.ruxsat("b")
    time.sleep(0.25)
    assert ch.ruxsat("a")
    # token yo'q bo'lsa (404) chegara ham hisoblanmaydi
    c3, _ = _ilova(lid_token="")
    for _ in range(40):
        assert _api(c3, {"telefon": "935558001"}).status_code == 404


def test_api_lid_logda_raqam_yoq():
    yozuvlar = []

    class H(logging.Handler):
        def emit(self, record):
            yozuvlar.append(record.getMessage())
    h = H()
    loggerlar = [logging.getLogger("dashboard"), logging.getLogger("dashboard.kirish")]
    eski = [lg.level for lg in loggerlar]
    for lg in loggerlar:
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
    try:
        c, db = _ilova(lid_token=TOKEN)
        _api(c, {"telefon": "+998 93 555 99 88", "ism": "Maxfiy Ism"})
        _api(c, {"telefon": "935559988"})
        _api(c, {"telefon": "935559977"}, token="xato")
        c2, _ = _kirgan()
        tok = _tok(c2)
        c2.post("/lidlar", data={"telefon": "935559966", "ism": "Maxfiy Ism", "csrf": tok})
        c2.post("/lidlar/csv", data={"csrf": tok}, files={"fayl": ("a.csv", b"telefon,ism\n935559955,Maxfiy Ism\n")})
    finally:
        for lg, d in zip(loggerlar, eski):
            lg.removeHandler(h)
            lg.setLevel(d)
    assert yozuvlar and any("lid qo'shildi (api)" in y for y in yozuvlar)
    for y in yozuvlar:
        assert not re.search(r"9355599\d\d|935559955|93 555", y) and "Maxfiy" not in y and TOKEN not in y, y


# ── baza yo'q / eski baza ──
def test_baza_yoq_bolsa_ham_ishlaydi():
    papka = _papka()
    db = os.path.join(papka, "yoq.db")
    c, _ = _kirgan(papka=papka, db=db)
    for yol in ("/", "/buyurtmalar", "/buyurtmalar/eksport.csv", "/qongiroqlar", "/qongiroqlar?til=uz", "/murojaatlar",
                "/murojaatlar/eksport.csv", "/mijozlar", "/mijozlar?tel=901234567", "/lidlar"):
        r = c.get(yol)
        assert r.status_code == 200, yol
    assert c.get("/murojaatlar/1").status_code == 404 and c.get(f"/qongiroqlar/{C1}").status_code == 404
    assert c.get("/buyurtmalar/1").status_code == 404
    tok = _tok(c)
    assert c.post("/murojaatlar/1/holat", data={"holat": "jarayonda", "csrf": tok}).status_code == 404
    assert c.post("/buyurtmalar/1/holat", data={"holat": "bekor", "csrf": tok}).status_code == 404
    assert not os.path.exists(db)                                             # dashboard bo'sh baza yaratmaydi
    # lid qo'shish bazani yaratadi (dial_jobs) va keyin sahifalar ishlayveradi
    assert c.post("/lidlar", data={"telefon": "935551234", "csrf": tok}).status_code == 200
    assert os.path.exists(db) and "935551234" in c.get("/lidlar").text
    assert c.get("/buyurtmalar").status_code == 200 and c.get("/").status_code == 200

    # jurnal bor, murojaatlar jadvali hali yo'q (bot hali murojaat yozmagan)
    papka2 = _papka()
    c2, db2 = _kirgan(papka=papka2, db=_baza(papka2, murojaat_jadvali=False))
    assert "hali yaratilmagan" in c2.get("/murojaatlar").text
    assert c2.get(f"/qongiroqlar/{C1}").status_code == 200 and c2.get("/").status_code == 200

    # faqat jurnal (buyurtma jadvali yo'q)
    papka3 = _papka()
    db3 = os.path.join(papka3, "biolife.db")
    jurnal.start_call("ab01", "in", TEL, None, "", "Madina", path=db3)
    c3, _ = _kirgan(papka=papka3, db=db3)
    t = _mat(c3.get("/").text)
    assert c3.get("/buyurtmalar").status_code == 200 and "Buyurtma yo'q." in c3.get("/buyurtmalar").text
    assert re.search(r"Bugungi buyurtmalar</h3> <p class=\"katta\">0 <small>ta", t)


def test_baza_faqat_oqish_rejimida():
    papka = _papka()
    db = _baza(papka)
    con = ddata._ro_ulanish(db)
    try:
        assert con.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 4
        assert con.execute("SELECT COUNT(*) FROM buyurtmalar").fetchone()[0] == 3
        for sql in ("UPDATE calls SET status='x'", "UPDATE buyurtmalar SET holat='bekor'", "DELETE FROM murojaatlar"):
            try:
                con.execute(sql)
                raise AssertionError("o'qish rejimida yozib bo'ldi")
            except sqlite3.OperationalError as e:
                assert "readonly" in str(e).lower()
    finally:
        con.close()
    j = ddata.Jurnal(os.path.join(papka, "yoq.db"))
    assert j.royxat() == ([], 0) and j.ol("x") is None and not os.path.exists(os.path.join(papka, "yoq.db"))
    b = ddata.Buyurtmalar(db)
    rows, jami, summa = b.royxat()
    assert [r["id"] for r in rows] == [3, 2, 1] and jami == 3 and summa == 369000
    assert b.ol(2)["bonus"][0]["nom"] == "Zam-zam 0,33 l" and b.ol(2)["kutadi"] and not b.ol(1)["kutadi"]
    assert b.ol(1)["tg_holat"] == "ok" and b.ol(2)["tg_holat"] == "xato" and b.ol(3)["tg_holat"] == ""
    assert b.sanoq() == {"yangi": 2, "yetkazildi": 1}
    assert b.bugun(bugun().isoformat()) == {"soni": 2, "summa": 304000, "bekor": 0, "kutadi": 1}
    assert [r["id"] for r in b.royxat(call_id=C1)[0]] == [1]
    assert ddata.Buyurtmalar(os.path.join(papka, "yoq.db")).royxat() == ([], 0, 0)
    ls = ddata.Lidlar(db)
    assert ls.royxat() == ([], 0) and ls.sanoq() == {}
    # murojaatlar: o'qish ham ro, faqat holat_ozgartir yozadi
    m = Murojaatlar(db, w1=False)
    rows, jami, bor = m.royxat(turi="shikoyat")
    assert bor and jami == 1 and rows[0]["mazmun"]["kuryer"] == "Aziz" and "Aziz" in rows[0]["qisqa"]
    assert m.hisob(bugun().isoformat()) == {"shikoyat": 1, "operator": 1}
    assert m.ochiq_hisob() == {"shikoyat": 1, "operator": 1, "savol": 1}
    assert m.call_soni([C1, C2, "yoq"]) == {C1: 2, C2: 1}


def test_logda_raqam_yashirin():
    assert auth.raqam_yashir(f"GET /mijozlar?tel={TEL} 200") == "GET /mijozlar?tel=***4567 200"
    assert TEL not in auth.raqam_yashir(f"tel=%2B{TEL}") and "***4567" in auth.raqam_yashir(f"tel=%2B{TEL}")
    for ozgarmas in ("/qongiroqlar/c0ffee1234567abc", "sana_dan=2026-10-16", "/murojaatlar/12", "/buyurtmalar/12"):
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
        c, _ = _kirgan()
        c.get(f"/mijozlar?tel={TEL}")
        c.get(f"/qongiroqlar?tel=%2B{TEL}")
        c.get(f"/buyurtmalar?tel={TEL}")
    finally:
        lg.removeHandler(h)
        lg.setLevel(eski)
    assert any("/mijozlar?tel=***4567" in y for y in yozuvlar), yozuvlar
    assert any("/buyurtmalar?tel=***4567" in y for y in yozuvlar), yozuvlar
    assert not any(TEL in y or TEL[3:] in y for y in yozuvlar)
    assert not any(PAROL in y for y in yozuvlar)


def test_parol_hash_cli_va_sozlama():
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
    assert "Biolife" in (dashboard_run.__doc__ or "") and "KUMUSH" not in (dashboard_run.__doc__ or "").upper()
    # .env/muhitdan sozlama: DASHBOARD_* va DB yo'li sunop.config dan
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
        assert s.sessiya_soat == 8.0 and s.db_path == config.DB_PATH
        assert s.yozuv_dir is None and s.lid_token is None                       # config'dan har so'rovda o'qiladi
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
