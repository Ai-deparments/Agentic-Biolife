"""BIOLIFE: OpenStreetMap lid havzasi va kunlik sikl (tarmoqsiz: soxta Overpass, soxta Linko, soxta Telegram)."""
import io
import json
import os
from datetime import datetime

from openpyxl import load_workbook

from sunop import business, jurnal, ledbot, osm_lid

ELS = [
    {"type": "node", "id": 1, "tags": {"name": "Alfa Klinika", "amenity": "clinic", "phone": "+998 71 200 00 01",
                                       "addr:street": "Amir Temur", "addr:housenumber": "5"}},
    {"type": "way", "id": 2, "tags": {"name": "Beta IT", "office": "it", "contact:phone": "+998901112233; +998712223344"}},
    {"type": "node", "id": 3, "tags": {"name": "Gamma Market", "shop": "convenience", "phone": "+998712000003"}},
    {"type": "node", "id": 4, "tags": {"name": "Hokimiyat", "office": "government", "phone": "+998712000004"}},
    {"type": "node", "id": 5, "tags": {"name": "Delta Dent", "amenity": "dentist", "phone": "71 200-00-05"}},
    {"type": "node", "id": 6, "tags": {"name": "Telefonsiz", "office": "company"}},
    {"type": "node", "id": 7, "tags": {"name": "Takror Klinika", "amenity": "doctors", "phone": "+998712000001"}},
    {"type": "node", "id": 8, "tags": {"name": "Eps Klinika", "amenity": "clinic", "phone": "+998712000008"}},
]


def test_ajrat_faqat_maqsadli_va_telefonli():
    lids = osm_lid.ajrat(ELS)
    assert [x["nomi"] for x in lids] == ["Alfa Klinika", "Beta IT", "Delta Dent", "Eps Klinika"]
    assert lids[0]["soha"] == "Klinikalar" and lids[0]["manzil"] == "Amir Temur, 5"
    assert lids[1]["osm_id"] == "w2" and lids[1]["telefonlar"] == ["901112233", "712223344"]


def test_havza_tayyorla_va_excel(tmp_path):
    p = str(tmp_path / "j.db")
    assert osm_lid.yangila(p, elements=ELS) == {"topildi": 4, "yangi": 4}
    assert osm_lid.yangila(p, elements=ELS)["yangi"] == 0                     # qayta qo'shilmaydi
    assert osm_lid.havza(p) == [("Klinikalar", 3), ("IT kompaniyalar", 1)]
    mijoz = lambda t: t == "712000005"                                       # noqa: E731 — Delta Dent Linko mijozi
    mijoz.ishlaydi = True
    r = osm_lid.tayyorla("Klinikalar", 1, p, tekshir=mijoz)
    assert r["qoshildi"] == 1 and r["linko_mijoz"] == 1 and [x["nomi"] for x in r["lidlar"]] == ["Alfa Klinika"]
    assert osm_lid.havza(p) == [("IT kompaniyalar", 1), ("Klinikalar", 1)]   # Eps qoldi, Delta (mijoz) olingan
    ws = load_workbook(io.BytesIO(osm_lid.excel(r["lidlar"], "Klinikalar"))).active
    rows = list(ws.values)
    assert rows[1][:3] == ("Alfa Klinika", "Klinikalar", "+998712000001") and "OpenStreetMap" in str(rows[-1][0])
    q = ledbot.navbatga("Klinikalar", 10, p)
    assert q["navbatga"] == 1


class _Bot(ledbot.LedBot):
    def __init__(self, p, at):
        super().__init__(token="t", chats="42", path=p, clock=lambda: at[0])
        self.osm, self.sent, self.docs = True, [], []

    def send(self, chat, text, buttons=None, prefix="soha:"):
        self.sent.append((chat, text, buttons, prefix))

    def send_document(self, chat, name, data, caption=""):
        self.docs.append((chat, name, len(data)))

    def call(self, method, _timeout=30, **params):
        return {"ok": True}


def test_kunlik_sikl_soha_sorov_va_avto(tmp_path):
    p = str(tmp_path / "j.db")
    ledbot.init(p)
    osm_lid.yangila(p, elements=ELS)
    ledbot._set("osm_yangilangan", jurnal.now_iso(), p)                     # tarmoqqa chiqmasin
    tz = business.TASHKENT_TZ
    at = [datetime(2026, 11, 25, 18, 1, tzinfo=tz)]
    b = _Bot(p, at)
    b.linko = type("L", (), {"ishlaydi": False, "__call__": lambda s, t: False})()
    b.tick()
    assert b.sent and b.sent[-1][3] == "osm:" and b.sent[-1][2] == ["Klinikalar", "IT kompaniyalar"]
    at[0] = datetime(2026, 11, 25, 19, 30, tzinfo=tz)
    b.tick()
    assert not b.docs                                                        # hali kutadi
    at[0] = datetime(2026, 11, 25, 20, 1, tzinfo=tz)
    b.tick()
    assert b.docs and b.docs[0][1].startswith("lidlar_2026-11-25_klinikalar")
    assert ledbot._get("ertangi_soha", p) == "Klinikalar"
    assert any("Javob bo'lmadi" in s[1] for s in b.sent)
    n = len(b.docs)
    b.tick()
    assert len(b.docs) == n                                                  # bir kunda bir marta


def test_tugma_bilan_tanlash(tmp_path):
    p = str(tmp_path / "j.db")
    ledbot.init(p)
    osm_lid.yangila(p, elements=ELS)
    b = _Bot(p, [datetime(2026, 11, 25, 18, 5, tzinfo=business.TASHKENT_TZ)])
    b.linko = type("L", (), {"ishlaydi": False, "__call__": lambda s, t: False})()
    b.handle({"callback_query": {"id": "1", "data": "osm:IT kompaniyalar", "message": {"chat": {"id": 42}}}})
    assert b.docs and ledbot._get("ertangi_soha", p) == "IT kompaniyalar"
    b.handle({"callback_query": {"id": "2", "data": "osm:Yo'q soha", "message": {"chat": {"id": 42}}}})
    assert len(b.docs) == 1
