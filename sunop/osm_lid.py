"""
BIOLIFE: bepul va qonuniy lid manbasi — OpenStreetMap (Overpass API, ODbL litsenziyasi) (2026-11-24).

Toshkentdagi nomi va telefoni bor ofislar, klinikalar, banklar, avtoservislar, turizm agentliklari -> lid havzasi
(osm_lidlar jadvali, jurnal bazasida). Do'kon, kafe/restoran (HoReCa), maktab va davlat idoralari OLINMAYDI —
savdo agentlarining hududi yoki keraksiz (egasi 2026-10-31).

Kunlik sikl (ledbot.tick):
  LED_SORA_SOAT (18:00) — bot "ertaga qaysi soha?" deb so'raydi (tugmalar: havzada lidi qolgan sohalar);
  tanlansa yoki LED_AVTO_SOAT (20:00) gacha javob bo'lmasa (eng katta soha) — tayyorla(): LED_KUNLIK ta lid (0 — sohaning hammasi),
  takrorlar va Linko mijozlari chiqariladi -> kompaniyalar bazasi + Excel chatga; ertalab LED_NAVBAT_SOAT da navbat.
Havza har HAVZA_KUN (7) kunda yangilanadi: yangi obyektlar qo'shiladi, olinganlari qayta olinmaydi.
Atribusiya (ODbL): "© OpenStreetMap contributors" — Excel'da yoziladi.
"""
from __future__ import annotations

import io
import json
import re
import time
import urllib.parse
import urllib.request

from . import jurnal

OVERPASS = "https://overpass-api.de/api/interpreter"
UA = "BiolifeLeads/1.0 (call-center lead list; contact via OSM data terms)"
HAVZA_KUN = 7
ATRIBUSIYA = "Manba: © OpenStreetMap contributors, ODbL (openstreetmap.org/copyright)"

SO_ROV = """[out:json][timeout:120];
area["name:en"="Tashkent"]["admin_level"="4"]->.t;
( nwr(area.t)["phone"]["name"]; nwr(area.t)["contact:phone"]["name"]; );
out tags center;"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS osm_lidlar (
    osm_id     TEXT PRIMARY KEY,               -- n123 / w456 / r789
    nomi       TEXT NOT NULL,
    soha       TEXT NOT NULL,
    telefonlar TEXT NOT NULL,                  -- JSON, 9 xonali
    manzil     TEXT DEFAULT '',
    holat      TEXT DEFAULT 'yangi',           -- yangi | olingan
    qoshilgan  TEXT,
    olingan    TEXT
);
CREATE INDEX IF NOT EXISTS osm_lid_soha ON osm_lidlar(soha, holat);
"""

_YOPIQ_OFFICE = {"government", "diplomatic", "religion", "political_party", "yes"}
_OFFICE = {"company": "Kompaniyalar", "it": "IT kompaniyalar", "lawyer": "Yuristlar va notariuslar",
           "notary": "Yuristlar va notariuslar", "insurance": "Sug'urta va moliya", "financial": "Sug'urta va moliya",
           "financial_advisor": "Sug'urta va moliya", "accountant": "Sug'urta va moliya",
           "estate_agent": "Ko'chmas mulk", "telecommunication": "Telekom ofislari", "travel_agent": "Turizm",
           "logistics": "Logistika", "advertising_agency": "Reklama va dizayn", "graphic_design": "Reklama va dizayn",
           "architect": "Qurilish va loyiha", "engineer": "Qurilish va loyiha", "construction_company": "Qurilish va loyiha",
           "ngo": "Tashkilot va fondlar", "foundation": "Tashkilot va fondlar", "association": "Tashkilot va fondlar",
           "charity": "Tashkilot va fondlar", "coworking": "Kompaniyalar", "research": "Kompaniyalar"}
_TEL_RE = re.compile(r"(?:\+?998)?[\s\-\(]*(\d{2})[\)\s\-]*(\d{3})[\s\-]*(\d{2})[\s\-]*(\d{2})(?!\d)")


def log(msg: str) -> None:
    print(f"  [{time.strftime('%H:%M:%S')}] [OSM] {msg}", flush=True)


def init(path: str | None = None) -> None:
    with jurnal.connect(path) as con:
        con.executescript(SCHEMA)


def soha(t: dict) -> str | None:
    o = t.get("office")
    if o:
        return None if o in _YOPIQ_OFFICE else _OFFICE.get(o, "Kompaniyalar")
    a = t.get("amenity")
    if a in ("clinic", "doctors", "dentist", "hospital") or t.get("healthcare"):
        return "Klinikalar"
    if a == "bank":
        return "Banklar"
    if t.get("shop") == "car_repair" or a == "car_wash":
        return "Avtoservislar"
    if t.get("shop") == "travel_agency":
        return "Turizm"
    return None


def telefonlar(t: dict) -> list[str]:
    out = []
    for key in ("phone", "contact:phone", "contact:mobile", "mobile"):
        for m in _TEL_RE.finditer(t.get(key) or ""):
            x = "".join(m.groups())
            if x not in out:
                out.append(x)
    return out[:3]


def manzil(t: dict) -> str:
    qism = [t.get("addr:district") or t.get("addr:suburb") or "", t.get("addr:street") or "",
            t.get("addr:housenumber") or ""]
    return ", ".join(x for x in qism if x) or (t.get("addr:full") or "")


def ajrat(elements: list[dict]) -> list[dict]:
    """Overpass javobi -> lidlar (faqat maqsadli sohalar, telefoni bor)."""
    out, seen = [], set()
    for e in elements:
        t = e.get("tags") or {}
        s, tels = soha(t), telefonlar(t)
        if not s or not tels or tels[0] in seen:
            continue
        seen.add(tels[0])
        out.append({"osm_id": f"{e.get('type', 'x')[:1]}{e.get('id')}", "nomi": (t.get("name") or "")[:200].strip(),
                    "soha": s, "telefonlar": tels, "manzil": manzil(t)[:300]})
    return [x for x in out if x["nomi"]]


OVERPASS_ZAXIRA = ("https://overpass.kumi.systems/api/interpreter", "https://overpass.private.coffee/api/interpreter")


def overpass(opener=None, so_rov: str = SO_ROV, sleep=time.sleep) -> list[dict]:
    """Ochiq Overpass serverlari band bo'lib turadi (502/504/429) — ko'zgularga, har biriga 2 urinish."""
    oxirgi: Exception | None = None
    for url in (OVERPASS, *OVERPASS_ZAXIRA):
        for urinish in range(2):
            req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": so_rov}).encode(),
                                         headers={"User-Agent": UA})
            try:
                with (opener or urllib.request.urlopen)(req, timeout=180) as r:
                    els = json.loads(r.read()).get("elements")
                if els is not None:
                    return els
            except Exception as e:  # noqa: BLE001
                oxirgi = e
                log(f"{url.split('/')[2]}: {str(e)[:80]} ({urinish + 1}-urinish)")
            sleep(10 * (urinish + 1))
    raise RuntimeError(f"Overpass javob bermadi: {oxirgi}")


def yangila(path: str | None = None, opener=None, elements: list[dict] | None = None) -> dict:
    """Havzani to'ldiradi: yangi osm_id lar qo'shiladi, mavjudlari tegilmaydi (olingani qayta olinmaydi)."""
    init(path)
    lids = ajrat(elements if elements is not None else overpass(opener))
    yangi = 0
    with jurnal.connect(path) as con:
        for x in lids:
            cur = con.execute("INSERT OR IGNORE INTO osm_lidlar (osm_id, nomi, soha, telefonlar, manzil, qoshilgan) "
                              "VALUES (?,?,?,?,?,?)", (x["osm_id"], x["nomi"], x["soha"], json.dumps(x["telefonlar"]),
                                                       x["manzil"], jurnal.now_iso()))
            yangi += cur.rowcount
    log(f"havza yangilandi: {len(lids)} ta maqsadli obyekt, {yangi} ta yangi")
    return {"topildi": len(lids), "yangi": yangi}


def havza(path: str | None = None) -> list[tuple[str, int]]:
    """[(soha, olinmagan lidlar soni)] — ko'pi birinchi."""
    init(path)
    with jurnal.connect(path) as con:
        return [(r[0], int(r[1])) for r in con.execute(
            "SELECT soha, COUNT(*) FROM osm_lidlar WHERE holat='yangi' GROUP BY soha ORDER BY 2 DESC, 1")]


def tayyorla(soha_: str, n: int, path: str | None = None, tekshir=None) -> dict:
    """Sohadan n ta lid: takrorlar (kompaniyalar bazasi) va Linko mijozlari chiqariladi, qolgani kompaniyalar
    bazasiga (ertalab navbat) + Excel. Ko'rilgan hamma lid 'olingan' bo'ladi (qayta taklif qilinmaydi)."""
    from .ledbot import import_rows
    from .linko_tekshir import linko_filtr
    init(path)
    cheklov = int(n or 0) > 0                                 # n <= 0 — cheklovsiz: sohadagi hamma lid
    with jurnal.connect(path) as con:
        rows = con.execute("SELECT osm_id, nomi, soha, telefonlar, manzil FROM osm_lidlar WHERE holat='yangi' AND soha=? "
                           "ORDER BY qoshilgan, osm_id" + (" LIMIT ?" if cheklov else ""),
                           (soha_, int(n) * 2) if cheklov else (soha_,)).fetchall()
    items = [{"osm_id": r[0], "nomi": r[1], "soha": r[2], "telefonlar": json.loads(r[3]), "manzil": r[4]} for r in rows]
    qoldi, linko_chiq, linko_ok = linko_filtr(items, tekshir)
    qoldi_ids = {x["osm_id"] for x in qoldi}
    linko_ids = [x["osm_id"] for x in items if x["osm_id"] not in qoldi_ids]   # Linko mijozi — hech qachon olinmaydi
    olindi = qoldi[:n] if cheklov else qoldi                                     # qolgan ortiqchasi havzada qoladi
    res = import_rows([{k: v for k, v in x.items() if k != "osm_id"} for x in olindi], "openstreetmap", path)
    olinganlar = [x["osm_id"] for x in olindi] + linko_ids
    with jurnal.connect(path) as con:
        con.executemany("UPDATE osm_lidlar SET holat='olingan', olingan=? WHERE osm_id=?",
                        [(jurnal.now_iso(), i) for i in olinganlar])
    return {"soha": soha_, "korildi": len(olinganlar), "qoshildi": res["qoshildi"], "takror": res["takror"],
            "linko_mijoz": linko_chiq, "linko_tekshirildi": linko_ok, "lidlar": olindi}


def excel(lidlar: list[dict], soha_: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.utils import get_column_letter
    wb = Workbook()
    ws = wb.active
    ws.title = "Lidlar"
    ws.append(["Nomi", "Soha", "Telefon", "Boshqa raqamlar", "Manzil", "OSM havola"])
    for x in lidlar:
        t = [f"+998{p}" for p in x["telefonlar"]]
        oid = x.get("osm_id", "")
        tur = {"n": "node", "w": "way", "r": "relation"}.get(oid[:1], "node")
        ws.append([x["nomi"], soha_, t[0] if t else "", ", ".join(t[1:]), x["manzil"],
                   f"https://www.openstreetmap.org/{tur}/{oid[1:]}" if oid else ""])
    for i, w in enumerate((42, 24, 16, 30, 45, 45), 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.append([])
    ws.append([ATRIBUSIYA])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
