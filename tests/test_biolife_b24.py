"""BIOLIFE: AI buyurtmasi → BioLife24 «Yangi zakaz» (soxta panel, tarmoqsiz)."""
import io
import json
import os
import tempfile
import urllib.error
from datetime import datetime, timedelta

from sunop import b24, buyurtma, config

KATALOG = [
    {"id": 96, "name": "Био Лайф 18.9", "kind": "suv19", "price": 22000, "step": 1},
    {"id": 14, "name": "Био Лайф 10 л", "kind": "boshqa", "price": 13000, "step": 1},
    {"id": 15, "name": "Био Лайф 5 л", "kind": "boshqa", "price": 8000, "step": 1},
    {"id": 7, "name": "Био Лайф 0.33 л без газ", "kind": "boshqa", "price": 2083.33, "step": 12},
    {"id": 98, "name": "Биолайф Зам Зам 0.33 л без газ", "kind": "boshqa", "price": 2083.33, "step": 12},
    {"id": 302, "name": "Помпа 18,9 л учун", "kind": "jihoz", "price": 45000, "step": 1},
]


class _J(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class SoxtaPanel:
    """BioLife24 API'ning kerakli qismi. mijozlar: {tel9: id}; linko: {tel9: market_id}; geo: [rows]."""

    def __init__(self, mijozlar=None, linko=None, geo=None, zakaz_kod=200, zakaz_javob=None):
        self.mijozlar, self.linko, self.geo = mijozlar or {}, linko or {}, geo or []
        self.zakaz_kod, self.zakaz_javob = zakaz_kod, zakaz_javob
        self.zakazlar, self.sorovlar, self.kirgan = [], [], False

    def open(self, req, timeout=None):
        yol = req.full_url.split("8150", 1)[1]
        self.sorovlar.append((req.get_method(), yol))
        body = json.loads(req.data) if req.data else {}
        if req.get_method() == "POST":
            assert req.headers.get("X-requested-with") == "biolife24"
        if yol == "/api/login":
            if body.get("password") != "p":
                return self._xato(401, "Login yoki parol noto'g'ri")
            self.kirgan = True
            return _J(b'{"ok": true}')
        if not self.kirgan:
            return self._xato(401, "Tizimga qayta kiring")
        if yol == "/api/orders/ai":
            if req.get_method() == "GET":
                return _J(json.dumps({"today": "2026-12-08", "sunday_ok": True, "products": KATALOG}).encode())
            self.zakazlar.append(body)
            if self.zakaz_kod == "uzilish":
                raise OSError("timed out")
            if self.zakaz_kod != 200:
                return self._xato(self.zakaz_kod, self.zakaz_javob or "xato")
            return _J(json.dumps({"id": "ai-1", "number": "AI-1", "total": 1}).encode())
        if yol.startswith("/api/orders/new/customers"):
            q = yol.split("q=")[1]
            rows = [{"id": cid, "phone_view": f"+998 {t[:2]} {t[2:5]} {t[5:7]} {t[7:]}"}
                    for t, cid in self.mijozlar.items() if t == q]
            cards = [{"id": str(m), "name": f"Ali {q[:2]} {q[2:5]} {q[5:7]} {q[7:]}"}
                     for t, m in self.linko.items() if t == q]
            return _J(json.dumps({"rows": rows, "linko_cards": cards}).encode())
        if yol.startswith("/api/customers/linko/"):
            return _J(json.dumps({"id": 555, "created": True}).encode())
        if yol.startswith("/api/geo/search"):
            return _J(json.dumps({"rows": self.geo}).encode())
        return self._xato(404, "yo'q")

    @staticmethod
    def _xato(kod, matn):
        return _raise(urllib.error.HTTPError("u", kod, matn, {}, io.BytesIO(json.dumps({"error": matn}).encode())))


def _raise(e):
    raise e


def _muhit():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "b.db")
    config.B24_YOQIQ, config.B24_DAN, config.B24_KUTISH, config.B24_KUN = True, "2026-01-01", 180, 1
    ogoh = []
    b24._ogoh = lambda key, text, level="warn": ogoh.append(text)
    return path, ogoh


def _buyurtma(path, **kw):
    data = {"telefon": "901234567", "ism": "Ali", "manzil": "Chilonzor 9-kvartal 12-uy", "moljal": "Maktab yonida",
            "qavat": "3", "tolov": "payme",
            "mahsulotlar": [{"kod": "s189", "nom": "Biolife 18,9 l", "soni": 5, "narx": 22000, "summa": 110000},
                            {"kod": "zamzam", "nom": "Zam-zam 0,33 l (blok)", "soni": 2, "narx": 25000, "summa": 50000}],
            "bonus": [{"kod": "zamzam", "nom": "Zam-zam 0,33 l (blok)", "soni": 1, "birlik": "blok"}],
            "jami": 160000}
    data.update(kw)
    bid = buyurtma.saqla(data, call_id="c1", phone="901234567", path=path)
    eski = (datetime.now(buyurtma.TASHKENT_TZ) - timedelta(minutes=10)).isoformat(timespec="seconds")
    with buyurtma.connect(path) as con:                     # qo'ng'iroq 10 daqiqa oldin tugagan
        con.execute("UPDATE buyurtmalar SET created_at=?, updated_at=? WHERE id=?", (eski, eski, bid))
    return bid


def _panel(soxta):
    return b24.Panel("http://127.0.0.1:8150", "ai-operator", "p", opener=soxta)


def test_mavjud_mijozga_zakaz():
    path, ogoh = _muhit()
    bid = _buyurtma(path)
    s = SoxtaPanel(mijozlar={"901234567": 42})
    natija = b24.bir_marta(_panel(s), path)
    assert natija == [{"id": bid, "holat": "yuborildi", "raqam": "AI-1"}]
    z = s.zakazlar[0]
    assert z["customer_id"] == 42 and "new" not in z
    assert z["items"] == [{"id": 96, "qty": 5}, {"id": 98, "qty": 24}]       # zamzam 2 blok = 24 dona
    assert z["gifts"] == [{"id": 98, "qty": 12}]                                # bonus 1 blok Zam-zam
    assert z["pay"] == "naqd" and z["day"] == "2026-12-09"                    # payme → naqd, kun aytilmagan → ertaga
    assert "AI operator" in z["comment"] and "To'lov: Payme" in z["comment"] and "Maktab yonida" in z["comment"]
    assert len(z["key"]) == 32 and not ogoh
    assert b24.bir_marta(_panel(s), path) == []                              # ikkinchi marta yuborilmaydi
    assert b24.holat([bid], path)[bid]["raqam"] == "AI-1"


def test_kutish_va_bekor():
    path, _ = _muhit()
    bid = buyurtma.saqla({"telefon": "901234567", "manzil": "x uy", "mahsulotlar": [{"kod": "s189", "soni": 2}]},
                         path=path)
    s = SoxtaPanel(mijozlar={"901234567": 42})
    assert b24.bir_marta(_panel(s), path) == []                              # qo'ng'iroq hali tugamagan bo'lishi mumkin
    bid2 = _buyurtma(path)
    buyurtma.holat_ozgartir(bid2, "bekor", path=path)
    assert b24.bir_marta(_panel(s), path) == [] and not s.zakazlar
    config.B24_DAN = ""                                                        # B24_DAN bo'sh — hech biri
    assert b24.navbat(path) == []
    assert bid


def test_linko_kartochkasi_panelga_qoshiladi():
    path, _ = _muhit()
    _buyurtma(path, vaqt="bugun kechqurun", tolov="perechisleniye")
    s = SoxtaPanel(linko={"901234567": 103290})
    b24.bir_marta(_panel(s), path)
    z = s.zakazlar[0]
    assert z["customer_id"] == 555 and z["day"] == "2026-12-08" and z["pay"] == "otkazma"
    assert ("POST", "/api/customers/linko/103290") in s.sorovlar


def test_yangi_mijoz_xaritada_topilsa():
    path, _ = _muhit()
    _buyurtma(path)
    s = SoxtaPanel(geo=[{"kind": "locality", "lat": 41.3, "lng": 69.2},
                        {"kind": "house", "lat": 41.28, "lng": 69.21}])
    b24.bir_marta(_panel(s), path)
    n = s.zakazlar[0]["new"]
    assert (n["lat"], n["lng"], n["phone"], n["name"]) == (41.28, 69.21, "901234567", "Ali")
    assert "Maktab yonida" in n["door"] and "qavat 3" in n["door"]


def test_yangi_mijoz_xaritada_topilmasa_nuqtasiz():
    path, ogoh = _muhit()
    _buyurtma(path)
    s = SoxtaPanel(geo=[{"kind": "district", "lat": 41.3, "lng": 69.2}])
    assert b24.bir_marta(_panel(s), path)[0]["holat"] == "yuborildi"
    n = s.zakazlar[0]["new"]
    assert "lat" not in n and n["address"].startswith("Chilonzor") and not ogoh


def test_panel_rad_etsa_va_javobsiz():
    path, ogoh = _muhit()
    _buyurtma(path)
    s = SoxtaPanel(mijozlar={"901234567": 42}, zakaz_kod=400, zakaz_javob="Kuryer topilmadi")
    assert b24.bir_marta(_panel(s), path)[0]["holat"] == "qolda"
    path2, _ = _muhit()
    _buyurtma(path2)
    s2 = SoxtaPanel(mijozlar={"901234567": 42}, zakaz_kod="uzilish")
    assert b24.bir_marta(_panel(s2), path2)[0]["holat"] == "kutmoqda"        # javob kelmadi — shu kalit bilan qayta
    s2.zakaz_kod = 200
    assert b24.bir_marta(_panel(s2), path2)[0]["holat"] == "yuborildi"
    assert s2.zakazlar[0]["key"] == s2.zakazlar[1]["key"]


def test_vaqtincha_xato_qayta_urinadi_shu_kalit_bilan():
    path, _ = _muhit()
    _buyurtma(path)
    s = SoxtaPanel(mijozlar={"901234567": 42}, zakaz_kod=400,
                   zakaz_javob="Linko javob bermadi: 503. Zakaz yuborilmadi — qayta urinib ko'ring")
    assert b24.bir_marta(_panel(s), path)[0]["holat"] == "kutmoqda"
    s.zakaz_kod = 200
    assert b24.bir_marta(_panel(s), path)[0]["holat"] == "yuborildi"
    assert s.zakazlar[0]["key"] == s.zakazlar[1]["key"]


def test_notogri_parol_qolda():
    path, ogoh = _muhit()
    _buyurtma(path)
    s = SoxtaPanel(mijozlar={"901234567": 42})
    p = b24.Panel("http://127.0.0.1:8150", "ai-operator", "xato", opener=s)
    assert b24.bir_marta(p, path)[0]["holat"] == "qolda" and not s.zakazlar


def test_ochiq_emas():
    path, _ = _muhit()
    _buyurtma(path)
    config.B24_YOQIQ = False
    assert b24.bir_marta(_panel(SoxtaPanel()), path) == []


def test_dashboard_holatni_koradi():
    from dashboard.data import Buyurtmalar
    path, _ = _muhit()
    bid = _buyurtma(path)
    assert Buyurtmalar(path).ol(bid)["b24"] is None
    b24.bir_marta(_panel(SoxtaPanel(mijozlar={"901234567": 42})), path)
    y = Buyurtmalar(path).ol(bid)["b24"]
    assert y["holat"] == "yuborildi" and y["raqam"] == "AI-1"
