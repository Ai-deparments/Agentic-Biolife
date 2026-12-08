"""BIOLIFE: kompaniyalarga qo'ng'iroq (2026-10-29) — @Biolifeled_bot (Excel/CSV qabul, takror, soha, navbat, hisobot),
dialer (birinchi raqam ko'tarmasa ikkinchisi; parallel oqimlar call-file'lari aralashmaydi), kompaniya OPENER/prompt,
dashboard "Kampaniyalar" ma'lumoti. Tarmoqsiz: Telegram chaqiruvlari soxta."""

import json
import os
import tempfile
from datetime import datetime

from sunop import business, jurnal, ledbot, personas, prompts, vl_call
from sunop import dialer as D

TZ = business.TASHKENT_TZ


def _db() -> str:
    return os.path.join(tempfile.mkdtemp(), "led.db")


def test_excel_sarlavha_va_raqamlar():
    rows = [["Golden Pages eksport", "", "", ""],
            ["Kompaniya nomi", "Rubrika", "Telefon", "Manzil"],
            ["\"VITAL WORLD\" MChJ", "Suv", "+998 (99) 904-80-80, +998 (99) 914-80-80", "Zangiota, 1A"],
            ["IT Park", "IT kompaniyalar", "71 203 10 10", "Toshkent"],
            ["Raqamsiz MChJ", "IT kompaniyalar", "", ""],
            ["", "IT kompaniyalar", "90 111 22 33", ""]]
    items = ledbot.parse_rows(rows)
    assert [i["nomi"] for i in items] == ["\"VITAL WORLD\" MChJ", "IT Park"]
    assert items[0]["telefonlar"] == ["999048080", "999148080"] and items[0]["soha"] == "Suv"
    assert items[1]["telefonlar"] == ["712031010"] and items[1]["manzil"] == "Toshkent"
    # sarlavhasiz: raqamli ustun — telefon, birinchi matnli — nom; soha fayl izohidan
    items = ledbot.parse_rows([["Alfa MChJ", "90 123 45 67"], ["Beta", "tel: 93-555-12-34"]], soha_default="Maktablar")
    assert [(i["nomi"], i["telefonlar"], i["soha"]) for i in items] == [
        ("Alfa MChJ", ["901234567"], "Maktablar"), ("Beta", ["935551234"], "Maktablar")]
    # CSV (; bilan)
    data = "Наименование;Телефон;Категория\nGamma;+998 97 111 22 33;Klinikalar\n".encode("utf-8")
    items = ledbot.parse_rows(ledbot.read_file("ro'yxat.csv", data))
    assert items == [{"nomi": "Gamma", "soha": "Klinikalar", "telefonlar": ["971112233"], "manzil": ""}]


def test_import_takror_va_navbat():
    p = _db()
    items = [{"nomi": "Alfa", "soha": "IT", "telefonlar": ["901234567", "931234567"], "manzil": ""},
             {"nomi": "Beta", "soha": "IT", "telefonlar": ["902222222"], "manzil": ""},
             {"nomi": "Gamma", "soha": "Maktab", "telefonlar": ["903333333"], "manzil": ""}]
    assert ledbot.import_rows(items, "a.xlsx", path=p) == {"qoshildi": 3, "takror": 0, "sohalar": {"IT": 2, "Maktab": 1}}
    # ikkinchi fayl: Alfa'ning ikkinchi raqami bilan kelgan yozuv — takror
    r = ledbot.import_rows([{"nomi": "Alfa filial", "soha": "IT", "telefonlar": ["931234567"], "manzil": ""}], path=p)
    assert r["qoshildi"] == 0 and r["takror"] == 1
    assert ledbot.sohalar(p) == [("IT", 2, 2), ("Maktab", 1, 1)]
    assert ledbot.match_soha("it", p) == "IT" and ledbot.match_soha("mak", p) == "Maktab" and not ledbot.match_soha("x", p)
    # Beta raqami avval navbatda bo'lgan — o'tkazib yuboriladi (bir raqamga bir marta)
    jurnal.add_job("902222222", "eski", None, {}, path=p)
    assert ledbot.navbatga("IT", 10, p) == {"navbatga": 1, "otkazildi": 1}
    assert ledbot.navbatga("IT", 10, p) == {"navbatga": 0, "otkazildi": 0}
    with jurnal.connect(p) as con:
        job = jurnal._row(con.execute("SELECT * FROM dial_jobs WHERE phone='901234567'").fetchone())
    assert job["context"] == {"manba": "kompaniya", "kompaniya": "Alfa", "sorov": "IT",
                              "telefonlar": ["901234567", "931234567"]}
    assert ledbot.sohalar(p)[0] == ("Maktab", 1, 1)


def test_navbat_cheklovsiz():
    """LED_KUNLIK=0 (egasi 12-08): kunlik chegara yo'q — sohadagi hamma yangi kompaniya navbatga; son berilsa cheklanadi."""
    p = _db()
    ledbot.import_rows([{"nomi": f"K{i}", "soha": "IT", "telefonlar": [f"90{i:07d}"], "manzil": ""} for i in range(5)],
                       path=p)
    assert ledbot.navbatga("IT", 2, p) == {"navbatga": 2, "otkazildi": 0}
    assert ledbot.navbatga("IT", 0, p) == {"navbatga": 3, "otkazildi": 0}


def test_hisobot_va_kampaniya_jadvali():
    p = _db()
    ledbot.import_rows([{"nomi": "Alfa", "soha": "IT", "telefonlar": ["901234567"], "manzil": ""},
                        {"nomi": "Beta", "soha": "IT", "telefonlar": ["902222222"], "manzil": ""}], path=p)
    ledbot.navbatga("IT", 10, p)
    with jurnal.connect(p) as con:
        jobs = [r[0] for r in con.execute("SELECT id FROM dial_jobs ORDER BY phone")]
    jurnal.update_job(jobs[0], status="gaplashildi", attempts=1, path=p)
    jurnal.update_job(jobs[1], status="javobsiz", attempts=3, path=p)
    jurnal.start_call("c1", "out", "901234567", None, jobs[0], "Madina", path=p)
    from sunop import buyurtma
    buyurtma.saqla({"mahsulotlar": [{"mahsulot": "s189", "soni": 2}], "manzil": "IT Park", "tolov": "naqd",
                    "telefon": "901234567"},
                   call_id="c1", phone="901234567", yonalish="out", path=p)
    h = ledbot.hisobot(path=p)
    assert (h["qilindi"], h["kotardi"], h["javobsiz"], h["buyurtma"], h["qolgan"]) == (2, 1, 1, 1, 0), h
    assert "Buyurtma berdi: 1" in ledbot.hisobot_matn(h) and "Ertaga qaysi soha" in ledbot.hisobot_matn(h)
    k = ledbot.kampaniya_jadvali(p)
    assert k["rows"] == [{"guruh": "Kompaniyalar", "soha": "IT", "jami": 2, "gaplashdi": 1, "javobsiz": 1,
                          "navbatda": 0, "buyurtma": 1}], k["rows"]
    assert k["baza"] == [{"soha": "IT", "yangi": 0, "jami": 2}]


class FakeBot(ledbot.LedBot):
    def __init__(self, path):
        super().__init__(token="t", chats="100", path=path, clock=lambda: datetime(2026, 10, 29, 20, 30, tzinfo=TZ))
        self.out = []

    def call(self, method, _timeout=30, **params):
        return {"ok": True, "result": []}

    def send(self, chat, text, buttons=None):
        self.out.append((str(chat), text, buttons))


def test_bot_buyruqlari_va_jadval():
    p = _db()
    ledbot.import_rows([{"nomi": "Alfa", "soha": "Maktablar", "telefonlar": ["901234567"], "manzil": ""}], path=p)
    b = FakeBot(p)
    b.handle({"message": {"chat": {"id": 555}, "text": "/start", "from": {"first_name": "Begona"}}})
    assert b.out[-1][0] == "555" and "Chat ID: 555" in b.out[-1][1]          # ruxsatsiz — faqat ID
    b.handle({"message": {"chat": {"id": 100}, "text": "ertaga maktab"}})
    assert ledbot._get("ertangi_soha", p) == "Maktablar" and "Maktablar" in b.out[-1][1]
    b.handle({"callback_query": {"id": "q", "data": "soha:Maktablar", "message": {"chat": {"id": 100}}}})
    b.handle({"message": {"chat": {"id": 100}, "text": "/sohalar"}})
    assert "Maktablar: 1 ta yangi" in b.out[-1][1]
    b.tick()                                    # 20:30 — navbat (07:45 dan keyin) va hisobot (20:15 dan keyin) bir marta
    texts = [t for _, t, _ in b.out]
    assert any("1 ta kompaniyaga" in t for t in texts) and any("hisobot" in t.lower() for t in texts)
    n = len(b.out)
    b.tick()
    assert len(b.out) == n


def test_dialer_ikkinchi_raqam_va_parallel():
    job = jurnal.add_job("905550001", "Alfa", None, {"manba": "kompaniya", "telefonlar": ["905550001", "935550001"]})
    d = D.Dialer(*[tempfile.mkdtemp() for _ in range(3)], source="csv")
    d.handle(jurnal.get_job(job), "javobsiz")
    j = jurnal.get_job(job)
    assert j["phone"] == "935550001" and j["attempts"] == 0 and j["context"]["tel_idx"] == 1   # urinish hisoblanmadi
    d.handle(j, "javobsiz")                     # ikkinchisi ham — urinish +1, keyingisi yana birinchidan
    j = jurnal.get_job(job)
    assert j["phone"] == "905550001" and j["attempts"] == 1 and j["context"]["tel_idx"] == 0 and j["status"] == "qayta"
    # parallel: har oqim faqat o'z call-file'larini kutadi
    out = tempfile.mkdtemp()
    d0, d1 = D.Dialer(out, out, out, source="csv"), D.Dialer(out, out, out, source="csv", slot=1)
    open(os.path.join(out, f"{D.CALL_PREFIX}s1_abc_1_1.call"), "w").close()
    assert d0.pending_files() == [] and d1.pending_files() == [f"{D.CALL_PREFIX}s1_abc_1_1.call"]
    assert d1.place({"id": "x", "phone": "901234567", "attempts": 0}).startswith(f"{D.CALL_PREFIX}s1_x_")
    d0.siblings.append(d1)
    d0.request_stop()
    assert d1.stopping


def test_kompaniya_opener_va_prompt():
    p = personas.ALL[0]
    op = vl_call.opener_text(p, manba="kompaniya")
    assert op == business.greeting_out_kompaniya(p.name, vl_call.AI_OSHKOR) and "ofislarga ichimlik suvini" in op
    assert all(x in vl_call.essential_phrases() for x in vl_call.split_like_llm(op))
    pr = prompts.build_prompt(p, "out", "998901234567", {"manba": "kompaniya", "kompaniya": "IT Park",
                                                         "sorov": "IT kompaniyalar"})
    assert "COMPANY COLD CALL" in pr and "company: IT Park" in pr and 'business area: "IT kompaniyalar"' in pr
    assert op in pr
    q = prompts.build_prompt(p, "out", "998901234567", {"manba": "qayta", "ism": "Aziza", "manzil": "Chilonzor 5-12"})
    assert "address on file: Chilonzor 5-12" in q and "never ask the address" in q


def test_dashboard_kampaniya_sahifasi_menyuda():
    from dashboard import app as A
    assert ("/kampaniya", "Kampaniyalar") in A.MENYU
    tpl = os.path.join(os.path.dirname(A.__file__), "templates", "kampaniya.html")
    assert os.path.exists(tpl) and "Buyurtma (sotdi)" in open(tpl, encoding="utf-8").read()
    assert json.loads(json.dumps(ledbot.kampaniya_jadvali(_db())))["rows"] == []
