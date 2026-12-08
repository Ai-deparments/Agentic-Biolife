"""BIOLIFE: Telegram guruh (guruh.py) — yuborish, qayta urinish, noto'g'ri token, https qoidasi, token logga tushmasligi,
xabar matnlari; buyurtmalar bazasi (buyurtma.py) — majburiy maydonlar, ro'yxat, oldingi buyurtma, holat."""

import asyncio
import os
import tempfile

from aiohttp import web

from sunop import buyurtma, guruh


class Srv:
    def __init__(self, statuses=(200,)):
        self.statuses = list(statuses)
        self.hits: list[dict] = []
        self.runner = None
        self.url = ""

    async def handler(self, request):
        self.hits.append(await request.json())
        st = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return web.json_response({"ok": st == 200}, status=st)

    async def __aenter__(self):
        app = web.Application()
        app.router.add_post("/bot{token}/sendMessage", self.handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *exc):
        await self.runner.cleanup()


def _send(srv_statuses, **kw):
    logs = []

    async def go():
        async with Srv(srv_statuses) as s:
            ok = await guruh.yubor("salom", token="111:MAXFIY", chat="-1001,-1002", api_url=s.url, pauza=0.01,
                                   log=logs.append, **kw)
            return ok, s.hits
    ok, hits = asyncio.run(go())
    return ok, hits, logs


def test_yuborish_ikki_chat():
    ok, hits, logs = _send([200])
    assert ok and [h["chat_id"] for h in hits] == ["-1001", "-1002"] and hits[0]["text"] == "salom"
    assert not any("MAXFIY" in x for x in logs), logs


def test_qayta_urinish_va_4xx_toxtatadi():
    ok, hits, _ = _send([500, 200, 200], urinish=3)
    assert ok and len(hits) == 3, hits                         # birinchi chat 500 → faqat u qayta yuboriladi
    ok, hits, logs = _send([401], urinish=4)
    assert not ok and len(hits) == 2, hits                     # noto'g'ri token — qayta urinilmaydi
    assert not any("MAXFIY" in x for x in logs), logs


def test_sozlanmagan_va_https_qoidasi():
    logs = []
    assert not asyncio.run(guruh.yubor("x", token="", chat="", log=logs.append))
    assert "faqat dashboard'da" in logs[-1]
    assert not asyncio.run(guruh.yubor("x", token="1:t", chat="-1", api_url="http://telegram.example", log=logs.append))
    assert "https" in logs[-1]


def test_xabar_matnlari():
    b = {"id": 7, "telefon": "971112233", "phone": "998901234567", "ism": "Aziz", "manzil": "Chilonzor 9",
         "moljal": "maktab yonida", "qavat": "3", "mahsulotlar": [{"kod": "s189", "nom": "Biolife 18,9 l", "soni": 5,
                                                                    "birlik": "dona", "narx": 22000, "summa": 110000}],
         "bonus": [{"kod": "zamzam", "nom": "Zam-zam 0,33 l (blok)", "soni": 1, "birlik": "blok"}], "jami": 110000,
         "tolov": "naqd", "vaqt": "ertaga ertalab", "izoh": "idish narxini so'radi", "ish_vaqtida": False,
         "yonalish": "out", "created_at": "2026-10-21T18:05:00+05:00"}
    t = guruh.buyurtma_matn(b)
    for part in ("🛒 Yangi buyurtma #7", "Ish vaqtidan tashqari", "Telefon: +998 97 111 22 33",
                 "Qo'ng'iroq qilgan raqam: +998 90 123 45 67", "Mo'ljal: maktab yonida", "Qavat: 3",
                 "Biolife 18,9 l × 5 dona = 110 000 so'm", "Zam-zam 0,33 l (blok) × 1 blok", "Jami: 110 000 so'm",
                 "Qulay vaqt: ertaga ertalab", "Izoh: idish narxini so'radi", "chiquvchi (lid) · 2026-10-21 18:05"):
        assert part in t, (part, t)
    assert guruh.buyurtma_matn({**b, "ish_vaqtida": True}, ozgardi=True).startswith("✏️ Buyurtma #7 o'zgardi")
    m = guruh.murojaat_matn("shikoyat", {"matn": "suv loyqa", "jonli_ulandi": False}, "998901234567", 3)
    assert m.startswith("⚠️ Shikoyat #3") and "Mazmun: suv loyqa" in m and "Jonli ulandi: yo'q" in m, m
    assert "+998 90 123 45 67" in m
    assert len(guruh.buyurtma_matn({**b, "izoh": "x" * 9000})) <= guruh.MAX_MATN


def test_fonda_natija_yoziladi():
    seen = []

    async def go():
        async with Srv([200]) as s:
            t = guruh.fonda("x", seen.append, token="1:t", chat="-1", api_url=s.url)
            assert await t
            await guruh.drain(5)
    asyncio.run(go())
    assert seen == [True]


# ══ buyurtma.py ════════════════════════════════════════════════════════════════════════════════════════════════
def _db() -> str:
    return os.path.join(tempfile.mkdtemp(), "b.db")


ITEMS = [{"kod": "s10", "nom": "Biolife 10 l", "soni": 5, "birlik": "dona", "narx": 13000, "summa": 65000}]


def test_buyurtma_majburiy_maydonlar():
    db = _db()
    for data in ({"manzil": "x", "mahsulotlar": ITEMS}, {"telefon": "901234567", "mahsulotlar": ITEMS},
                 {"telefon": "901234567", "manzil": "x", "mahsulotlar": []}, {"telefon": "12", "manzil": "x",
                                                                               "mahsulotlar": ITEMS}):
        try:
            buyurtma.saqla(data, path=db)
            raise AssertionError(f"ValueError kutilgan edi: {data}")
        except ValueError:
            pass


def test_buyurtma_royxat_oxirgi_holat():
    db = _db()
    a = buyurtma.saqla({"telefon": "+998 90 123 45 67", "manzil": "A", "mahsulotlar": ITEMS, "jami": 65000,
                        "ish_vaqtida": True}, call_id="c1", phone="998901234567", path=db)
    b = buyurtma.saqla({"telefon": "901234567", "manzil": "B", "mahsulotlar": ITEMS, "jami": 65000,
                        "ish_vaqtida": False, "kutilmagan": "x"}, phone="998935550000", yonalish="out", path=db)
    assert [r["id"] for r in buyurtma.royxat(path=db)] == [b, a]
    assert [r["id"] for r in buyurtma.royxat(phone="935550000", path=db)] == [b]       # qo'ng'iroq raqami bo'yicha
    assert [r["id"] for r in buyurtma.royxat(phone="90 123 45 67", path=db)] == [b, a]  # buyurtma raqami bo'yicha
    assert buyurtma.olish(b, path=db)["yonalish"] == "out" and buyurtma.olish(b, path=db)["ish_vaqtida"] is False
    assert buyurtma.oxirgi("998901234567", path=db)["manzil"] == "B"
    assert buyurtma.holat_ozgartir(b, "bekor", "mijoz qaytdi", path=db)
    assert buyurtma.oxirgi("901234567", path=db)["manzil"] == "A"                      # bekor qilingan — hisobga olinmaydi
    assert buyurtma.oxirgi("12", path=db) is None
    assert buyurtma.sanoq(path=db) == {"yangi": 1, "bekor": 1}
    assert buyurtma.olish(b, path=db)["xodim_izoh"] == "mijoz qaytdi"
    try:
        buyurtma.holat_ozgartir(a, "yolda", path=db)
        raise AssertionError("noto'g'ri holat qabul qilindi")
    except ValueError:
        pass
    assert buyurtma.yangila(a, {"manzil": "A2", "jami": 70000}, path=db)
    row = buyurtma.olish(a, path=db)
    assert row["manzil"] == "A2" and row["jami"] == 70000 and row["updated_at"] >= row["created_at"]
    buyurtma.belgila_telegram(a, True, path=db)
    assert buyurtma.olish(a, path=db)["telegram"].startswith("yuborildi")
    assert not buyurtma.yangila(999, {"manzil": "x"}, path=db)
