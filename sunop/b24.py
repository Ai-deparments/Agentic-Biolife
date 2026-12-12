"""
BIOLIFE → BioLife24 paneli: AI operator qabul qilgan buyurtma panelning O'ZIGA yoziladi, Linko'ga EMAS (egasi,
2026-12-08: «ai operatorimiz shu joyga yozishi kerak»; 2026-12-12: «linkoga emas — shu joyga, polniy zakazni»).

Bot panel API'si `POST /api/orders/ai` (BioLife24 core/ai_zakaz.py) bilan, alohida operator logini (B24_LOGIN /
B24_PAROL) orqali yozadi: zakaz panelda «AI-<n>» raqami bilan «Yangi» bo'lib turadi; kuryer, holat, kassa, hisobot
panelda ishlaydi; operator xohlasa «Linko'ga yuborish» tugmasi bilan Linko'da ochadi. Mahsulot, narx, blok qadami va
kun — panelning «Yangi zakaz» qoidalari bilan tekshiriladi; bir xil kalit bilan qayta kelsa panel o'sha zakazni qaytaradi.

Qachon yuboriladi: `buyurtmalar` jadvalidagi yozuv mijoz tasdig'idan keyingina paydo bo'ladi; qo'ng'iroq davomida
o'zgarishi mumkin, shuning uchun oxirgi o'zgarishdan B24_KUTISH soniya o'tgach yuboriladi. Faqat B24_DAN dan keyin
yaratilgan, bekor qilinmagan buyurtmalar.

Mijoz: telefon (9 raqam) panel qidiruvida → o'sha mijoz. Panelda yo'q, Linko'da bor kartochka → «Linko'dan ochish»
bilan panelga qo'shiladi (Linko'dan faqat o'qiladi). Umuman yangi mijoz → panelda yangi mijoz; manzil Yandex
geokoderida uy/ko'cha aniqligida topilsa xaritadagi nuqtasi ham yoziladi (keyin «Linko'ga yuborish» uchun kerak).

Holat `b24_yuborish` jadvalida (buyurtma bilan bir bazada): kutmoqda → yuborildi (panel raqami AI-<n>) | qolda
(sababi, ogohlantirish). Javob kelmasa — o'sha kalit bilan qayta yuboriladi (panel takrorni qaytaradi).

  python -m sunop.b24            — doimiy sikl (biolife-zakaz.service)
  python -m sunop.b24 --bir      — bir marta o'tib chiqish
  python -m sunop.b24 --holat    — oxirgi yozuvlar
"""
from __future__ import annotations

import http.cookiejar
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, datetime, timedelta

from . import alert, buyurtma, config

# bizning mahsulot kodi → panel (Linko) mahsulot nomidagi belgilar; zamzam blokda (panelda dona, qadam 12)
MAHSULOT = {
    "s189": ("18.9", "18,9"),
    "s10": ("10 л",),
    "s5": ("5 л",),
    "zamzam": ("зам зам 0.33",),
}
PANEL_TOLOV = {"perechisleniye": "otkazma"}           # qolgani (naqd, Click, Payme, Uzum) — naqd, izohda asl turi
TOLOV_NOMI = {"naqd": "naqd", "click": "Click", "payme": "Payme", "uzum": "Uzum", "perechisleniye": "perechisleniye"}
GEO_TUR = ("house", "street")                         # yangi mijoz nuqtasi shu aniqlikda bo'lsa
MAX_URINISH = 5
SCHEMA = """
CREATE TABLE IF NOT EXISTS b24_yuborish (
  buyurtma_id INTEGER PRIMARY KEY,
  kalit TEXT NOT NULL,
  holat TEXT NOT NULL,
  raqam TEXT, linko_id TEXT, mijoz TEXT, xato TEXT,
  urinish INTEGER NOT NULL DEFAULT 0,
  yuborilgan_versiya TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""


def _ogoh(key: str, text: str, level: str = "warn") -> None:
    """Ogohlantirish (alert: jsonl + Telegram, sozlangan bo'lsa). Sinovlar shu funksiyani almashtiradi."""
    alert.send(key, text, level)


class Qolda(Exception):
    """Zakazni avtomatik ochib bo'lmaydi — operator panelda o'zi uradi (sababi matnda)."""


class Nomalum(Exception):
    """So'rov ketdi, javob kelmadi — zakaz ochilgan bo'lishi mumkin; qayta yuborilmaydi."""


class Vaqtincha(Exception):
    """Panel yoki tarmoq hozir javob bermadi, hech narsa yuborilmagan — keyingi siklda qayta."""


# --- panel mijozi ------------------------------------------------------------------------------------------
class Panel:
    """BioLife24 API: cookie sessiya, POST'da X-Requested-With: biolife24 (panelning CSRF qoidasi)."""

    def __init__(self, url: str | None = None, login: str | None = None, parol: str | None = None, opener=None):
        self.url = (url if url is not None else config.B24_URL).rstrip("/")
        self.login = login if login is not None else config.B24_LOGIN
        self.parol = parol if parol is not None else config.B24_PAROL
        self.opener = opener or urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.kirgan = False

    def _sorov(self, method: str, yol: str, data: dict | None = None, timeout: float = 60) -> tuple[int, dict]:
        body = json.dumps(data or {}, ensure_ascii=False).encode() if method == "POST" else None
        req = urllib.request.Request(self.url + yol, data=body, method=method, headers={
            "Content-Type": "application/json", "Accept": "application/json", "X-Requested-With": "biolife24"})
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    def kir(self) -> None:
        if not (self.url and self.login and self.parol):
            raise Qolda("B24_URL / B24_LOGIN / B24_PAROL sozlanmagan")
        try:
            kod, d = self._sorov("POST", "/api/login", {"login": self.login, "password": self.parol}, timeout=20)
        except OSError as e:
            raise Vaqtincha(f"panel ochilmadi: {e}") from None
        if kod != 200:
            raise Qolda(f"panelga kirib bo'lmadi ({kod}): {d.get('error', '')}")
        self.kirgan = True

    def get(self, yol: str) -> dict:
        """O'qish: xato bo'lsa Vaqtincha (hech narsa yozilmagan)."""
        for _ in range(2):
            if not self.kirgan:
                self.kir()
            try:
                kod, d = self._sorov("GET", yol)
            except OSError as e:
                raise Vaqtincha(f"{yol}: {e}") from None
            if kod == 401:
                self.kirgan = False
                continue
            if kod != 200:
                raise Vaqtincha(f"{yol}: {kod} {d.get('error', '')}")
            return d
        raise Qolda("panel sessiyasi ochilmadi")

    def post(self, yol: str, data: dict, timeout: float = 90) -> tuple[int, dict]:
        if not self.kirgan:
            self.kir()
        return self._sorov("POST", yol, data, timeout=timeout)


# --- yordamchilar -------------------------------------------------------------------------------------------
def tel9(v) -> str:
    d = buyurtma.digits(v)
    return d[-9:] if len(d) >= 9 else ""


def _toza(s) -> str:
    return " ".join(str(s or "").split())


def mahsulotlar(qatorlar: list[dict], katalog: list[dict]) -> list[dict]:
    """Bizning qatorlar → panel `items` [{id, qty}]. Narx yuborilmaydi (panel narxlar ro'yxatidagisi)."""
    out = []
    for q in qatorlar:
        belgilar = MAHSULOT.get(q.get("kod"))
        if not belgilar:
            raise Qolda(f"«{q.get('nom') or q.get('kod')}» panel mahsulotlariga bog'lanmagan")
        topildi = [p for p in katalog if any(b in str(p.get("name", "")).lower().replace("-", " ") for b in belgilar)]
        if q.get("kod") == "s189":
            topildi = [p for p in topildi if p.get("kind") == "suv19"] or topildi
        if len(topildi) != 1:
            raise Qolda(f"«{q.get('nom')}» panelda {'topilmadi' if not topildi else 'bir nechta'}")
        p = topildi[0]
        soni = int(q.get("soni") or 0) * (int(p.get("step") or 1) if q.get("kod") == "zamzam" else 1)
        if soni <= 0:
            continue
        out.append({"id": p["id"], "qty": soni})
    if not out:
        raise Qolda("mahsulot yo'q")
    return out


def kun(vaqt: str, bugun: str) -> str:
    """Yetkazish kuni: matnda «bugun» / «indin» / «ertaga»; aytilmagan bo'lsa — B24_KUN (standart ertaga)."""
    t = (vaqt or "").lower()
    b = date.fromisoformat(bugun)
    if re.search(r"\bbugun|сегодня", t):
        n = 0
    elif re.search(r"indin|послезавтра", t):
        n = 2
    elif re.search(r"ertaga|завтра", t):
        n = 1
    else:
        n = max(0, config.B24_KUN)
    return (b + timedelta(days=n)).isoformat()


def izoh(b: dict) -> str:
    """Panel izohi: kim urgani, mijoz aytgan manzil, mo'ljal, qavat, vaqt, to'lov — operator va kuryer ko'radi."""
    qism = [f"AI operator ({config.OPERATOR_ISMI}), buyurtma #{b['id']}"]
    for nom, k in (("Ism", "ism"), ("Manzil", "manzil"), ("Mo'ljal", "moljal"), ("Qavat", "qavat"),
                   ("Vaqt", "vaqt"), ("Kompaniya", "kompaniya"), ("Izoh", "izoh")):
        if _toza(b.get(k)):
            qism.append(f"{nom}: {_toza(b.get(k))}")
    if b.get("tolov"):
        qism.append(f"To'lov: {TOLOV_NOMI.get(b['tolov'], b['tolov'])}")
    return "; ".join(qism)[:500]


def mijoz_top(panel: Panel, tel: str) -> tuple[int | None, str]:
    """Panelda shu raqamli mijoz → (customer_id, qisqa yozuv). Linko'da bor, panelda yo'q kartochka panelga qo'shiladi."""
    d = panel.get("/api/orders/new/customers?" + urllib.parse.urlencode({"q": tel}))
    rows = d.get("rows") or []
    aniq = [r for r in rows if tel9(r.get("phone_view")) == tel]
    if aniq or len(rows) == 1:
        r = (aniq or rows)[0]
        return int(r["id"]), f"panel #{r['id']}"
    if len(rows) > 1:
        raise Qolda(f"raqam bo'yicha {len(rows)} ta mijoz chiqdi — qaysi biri ekanini operator tanlasin")
    kart = [m for m in d.get("linko_cards") or [] if tel in buyurtma.digits(json.dumps(m, ensure_ascii=False))]
    if len(kart) == 1:
        kod, r = panel.post(f"/api/customers/linko/{urllib.parse.quote(str(kart[0]['id']))}", {}, timeout=60)
        if kod == 200 and r.get("id"):
            return int(r["id"]), f"Linko kartochkasi {kart[0]['id']} → panel #{r['id']}"
        raise Qolda(f"Linko kartochkasini panelga qo'shib bo'lmadi: {r.get('error', kod)}")
    if len(kart) > 1:
        raise Qolda("raqam Linko'da bir nechta kartochkada — operator tanlasin")
    return None, ""


def yangi_mijoz(panel: Panel, b: dict, tel: str) -> dict:
    """Yangi mijoz: manzil Yandex'da (panel orqali) uy/ko'cha aniqligida topilsa — {name, phone, address, door, lat, lng}."""
    manzil = _toza(b.get("manzil"))
    if len(manzil) < 4:
        raise Qolda("yangi mijoz, manzil yo'q")
    try:
        d = panel.get("/api/geo/search?" + urllib.parse.urlencode({"q": f"Toshkent, {manzil}"[:200]}))
    except (Vaqtincha, Qolda):
        d = {}                                           # geokoder ishlamasa ham zakaz yoziladi (nuqtasiz)
    joy = next((r for r in d.get("rows") or [] if r.get("kind") in GEO_TUR), None)
    eshik = "; ".join(x for x in (_toza(b.get("moljal")), f"qavat {_toza(b['qavat'])}" if _toza(b.get("qavat")) else "") if x)
    out = {"name": _toza(b.get("ism")) or "Mijoz (AI operator)", "phone": tel, "address": manzil[:250],
           "door": eshik[:250]}
    if joy is not None:
        out.update(lat=joy["lat"], lng=joy["lng"])
    return out


# --- baza ---------------------------------------------------------------------------------------------------
def _db(path: str | None = None):
    con = sqlite3.connect(path or config.DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def _yoz(con, bid: int, **kw) -> None:
    kw["updated_at"] = buyurtma.now_iso()
    sets = ", ".join(f"{k}=?" for k in kw)
    con.execute(f"UPDATE b24_yuborish SET {sets} WHERE buyurtma_id=?", (*kw.values(), bid))
    con.commit()


def navbat(path: str | None = None, hozir: datetime | None = None) -> list[dict]:
    """Yuborilishi kerak bo'lgan buyurtmalar: B24_DAN dan keyin, bekor emas, B24_KUTISH o'tgan, hali yakunlanmagan."""
    hozir = hozir or datetime.now(buyurtma.TASHKENT_TZ)
    chegara = (hozir - timedelta(seconds=config.B24_KUTISH)).isoformat(timespec="seconds")
    with buyurtma.connect(path):                        # jadval yaratilgan bo'lsin
        pass
    con = _db(path)
    try:
        rows = con.execute(
            "SELECT b.* FROM buyurtmalar b LEFT JOIN b24_yuborish y ON y.buyurtma_id=b.id "
            "WHERE b.holat!='bekor' AND b.created_at>=? AND b.updated_at<=? "
            "AND (y.buyurtma_id IS NULL OR (y.holat='kutmoqda' AND y.urinish<?)) ORDER BY b.id",
            (config.B24_DAN or "9999", chegara, MAX_URINISH)).fetchall()
        return [buyurtma._row(r) for r in rows]
    finally:
        con.close()


def yubor(b: dict, panel: Panel, path: str | None = None) -> dict:
    """Bitta buyurtmani panelda ochadi. Natija: {holat, raqam?, xato?}. Hech qachon istisno ko'tarmaydi."""
    con = _db(path)
    try:
        bid = int(b["id"])
        r = con.execute("SELECT * FROM b24_yuborish WHERE buyurtma_id=?", (bid,)).fetchone()
        if r is None:
            ts = buyurtma.now_iso()
            con.execute("INSERT INTO b24_yuborish(buyurtma_id, kalit, holat, created_at, updated_at) VALUES(?,?,?,?,?)",
                        (bid, uuid.uuid4().hex, "kutmoqda", ts, ts))
            con.commit()
            r = con.execute("SELECT * FROM b24_yuborish WHERE buyurtma_id=?", (bid,)).fetchone()
        kalit, urinish = r["kalit"], int(r["urinish"]) + 1
        _yoz(con, bid, urinish=urinish)
        try:
            tel = tel9(b.get("telefon")) or tel9(b.get("phone"))
            if not tel:
                raise Qolda("telefon raqami yo'q")
            opt = panel.get("/api/orders/ai")               # mahsulotlar (Linko narxlar ro'yxati), bugun
            items = mahsulotlar(b.get("mahsulotlar") or [], opt.get("products") or [])
            try:                                         # bot hisoblagan sovg'a (Zam-zam) — panelda 0 so'mlik qator
                gifts = mahsulotlar(b.get("bonus") or [], opt.get("products") or [])
            except Qolda:
                gifts = []
            cid, mijoz = mijoz_top(panel, tel)
            day = kun(b.get("vaqt") or "", opt.get("today") or date.today().isoformat())
            if date.fromisoformat(day).weekday() == 6 and not opt.get("sunday_ok"):
                day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()   # panel yakshanbani qabul qilmaydi
            forma = {"key": kalit, "items": items, "gifts": gifts, "day": day,
                     "pay": PANEL_TOLOV.get(b.get("tolov") or "", "naqd"), "comment": izoh(b)}
            if cid:
                forma["customer_id"] = cid
            else:
                forma["new"] = yangi_mijoz(panel, b, tel)
                mijoz = "yangi mijoz" + (" (xaritada nuqtasi bilan)" if "lat" in forma["new"] else " (nuqtasiz)")
            try:
                kod, res = panel.post("/api/orders/ai", forma)
            except OSError as e:                     # javob kelmadi — o'sha kalit bilan qayta (panel takrorni qaytaradi)
                raise Vaqtincha(f"panel javob bermadi: {e}") from None
            if kod == 200 and res.get("id"):
                raqam = str(res.get("number") or res["id"])
                _yoz(con, bid, holat="yuborildi", raqam=raqam, linko_id=str(res["id"]), mijoz=mijoz, xato=None,
                     yuborilgan_versiya=b.get("updated_at"))
                print(f"  📦 [B24] #{bid} → panel zakaz {raqam} ({mijoz})", flush=True)
                if res.get("warning"):
                    _ogoh(f"b24-ogoh-{bid}", f"BioLife24 zakaz №{raqam} (AI #{bid}): {res['warning']}", "warn")
                return {"holat": "yuborildi", "raqam": raqam}
            xato = str(res.get("error") or f"HTTP {kod}")
            if kod >= 500 or kod == 401 or "qayta urinib ko'ring" in xato:   # hech narsa yuborilmagan
                if kod == 401:
                    panel.kirgan = False
                raise Vaqtincha(xato)
            raise Qolda(f"panel qabul qilmadi: {xato}")
        except Vaqtincha as e:
            holat = "kutmoqda" if urinish < MAX_URINISH else "qolda"
            _yoz(con, bid, holat=holat, xato=str(e)[:300])
            print(f"  ⏳ [B24] #{bid}: {e} (urinish {urinish})", flush=True)
            if holat == "qolda":
                _ogoh(f"b24-{bid}", f"AI buyurtma #{bid} BioLife24 ga {MAX_URINISH} urinishda yozilmadi: {e}. "
                                         "Panelda tekshiring, yo'q bo'lsa qo'lda uring.", "warn")
            return {"holat": holat, "xato": str(e)}
        except Nomalum as e:
            _yoz(con, bid, holat="nomalum", xato=str(e)[:300])
            _ogoh(f"b24-{bid}", f"AI buyurtma #{bid}: BioLife24 javob bermadi ({e}). Zakaz ochilgan bo'lishi "
                                     "mumkin — panelda tekshiring, yo'q bo'lsa qo'lda uring.", "warn")
            return {"holat": "nomalum", "xato": str(e)}
        except Qolda as e:
            _yoz(con, bid, holat="qolda", xato=str(e)[:300])
            print(f"  ✋ [B24] #{bid}: qo'lda — {e}", flush=True)
            _ogoh(f"b24-{bid}", f"AI buyurtma #{bid} BioLife24 ga avtomatik yozilmadi: {e}. Panelda qo'lda "
                                     "uring (dashboard → Buyurtmalar).", "warn")
            return {"holat": "qolda", "xato": str(e)}
    except Exception as e:  # noqa: BLE001 — sikl to'xtamasin
        print(f"  ⛔ [B24] #{b.get('id')}: {e!r}", flush=True)
        return {"holat": "xato", "xato": repr(e)}
    finally:
        con.close()


def holat(ids: list[int], path: str | None = None) -> dict[int, dict]:
    """Dashboard uchun: {buyurtma_id: {holat, raqam, xato}}."""
    if not ids:
        return {}
    con = _db(path)
    try:
        q = f"SELECT * FROM b24_yuborish WHERE buyurtma_id IN ({','.join('?' * len(ids))})"
        return {r["buyurtma_id"]: dict(r) for r in con.execute(q, [int(i) for i in ids])}
    finally:
        con.close()


def bir_marta(panel: Panel | None = None, path: str | None = None) -> list[dict]:
    if not config.B24_YOQIQ:
        return []
    out = []
    p = panel or Panel()
    for b in navbat(path):
        out.append({"id": b["id"], **yubor(b, p, path)})
    return out


def main(argv: list[str]) -> int:
    if "--holat" in argv:
        con = _db()
        for r in con.execute("SELECT * FROM b24_yuborish ORDER BY buyurtma_id DESC LIMIT 20"):
            print(dict(r))
        return 0
    if "--bir" in argv:
        print(bir_marta())
        return 0
    print(f"B24 sikl: yoqiq={config.B24_YOQIQ} panel={config.B24_URL} dan={config.B24_DAN} kutish={config.B24_KUTISH}s",
          flush=True)
    panel = Panel()
    while True:
        try:
            bir_marta(panel)
        except Exception as e:  # noqa: BLE001
            print(f"  ⛔ [B24] sikl: {e!r}", flush=True)
        time.sleep(max(15, config.B24_SIKL))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
