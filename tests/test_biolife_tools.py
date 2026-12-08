"""BIOLIFE: hisob (narx, eng kam miqdor, bonus), mahsulotlar paketi, tool'lar — hisobla, buyurtma_saqla (yetishmagan
maydon, oldingi manzil, o'qib berish, tasdiq, o'zgarish), murojaat_saqla, operator_ulash (qayta qo'ng'iroq va jonli
ulash), dvigatel ilgaklari (handoff_bekor, qayta_qongiroq, shutdown). Tarmoqsiz; Telegram — 127.0.0.1 dagi soxta
server; bazalar sinov papkasida (tests/__main__.py: DATA_DIR)."""

import asyncio
import contextlib
import json
import os
import re
import tempfile
import uuid

from aiohttp import web

from sunop import business, buyurtma, config, guards, guruh, murojaat, tools

PHONE = "998901234567"


def _r(s: str) -> dict:
    return json.loads(s)


def _quote(res: dict) -> str:
    m = re.search(r'(?:Say(?: exactly)?(?:, nothing before or after)?|Read back|Ask(?: once)?): "([^"]+)"',
                  res.get("how_to_say") or "")
    assert m, res
    return m.group(1)


@contextlib.contextmanager
def _soat(ish: bool = True, dam: bool = False, bosh_op: bool | None = None):
    """Vaqtga bog'liq javoblar uchun: ish vaqti / dam olish kuni / bosh operator bor-yo'qligi."""
    old = business.ish_vaqti, business.dam_olish, business.bosh_operator_bor
    business.ish_vaqti = lambda at=None: ish and not dam
    business.dam_olish = lambda at=None: dam
    business.bosh_operator_bor = lambda at=None: (ish and not dam) if bosh_op is None else bosh_op
    try:
        yield
    finally:
        business.ish_vaqti, business.dam_olish, business.bosh_operator_bor = old


@contextlib.contextmanager
def _cfg(**kw):
    old = {k: getattr(config, k) for k in kw}
    for k, v in kw.items():
        setattr(config, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(config, k, v)


class FakeTelegram:
    def __init__(self, status: int = 200):
        self.sent: list[dict] = []
        self.status = status
        self.runner = None
        self.url = ""

    async def handler(self, request):
        self.sent.append({"token": request.match_info["token"], **(await request.json())})
        if self.status != 200:
            return web.json_response({"ok": False}, status=self.status)
        return web.json_response({"ok": True, "result": {"message_id": len(self.sent)}})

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


def _ctx(phone: str = PHONE, **kw) -> tools.ToolContext:
    return tools.ToolContext(call_id=kw.pop("call_id", str(uuid.uuid4())), phone=phone, **kw)


S189x5 = [{"mahsulot": "s189", "soni": 5}]


def _byudjetga_sigadi(text: str) -> None:
    """Dvigateldagidek (vl_call._guard): bo'laklarga bo'linib, gaplar byudjetidan o'tadi — hech narsa kesilmasin."""
    from sunop.nutq import SentenceAggregator
    agg = SentenceAggregator(3, 15)
    pieces = [p for p in agg.add(text + " ") + [agg.flush()] if p and p.strip()]
    budget = guards.SentenceBudget(config.VL_MAX_SENTENCES)
    kept = [p for p in pieces if budget.allow(p)]
    assert kept == pieces, f"gaplar byudjeti kesdi: {pieces[len(kept):]}"


# ══ Hisob va paket ═════════════════════════════════════════════════════════════════════════════════════════════
def test_paket_anketadagi_narxlar():
    m = business.mahsulotlar()
    assert business.KATALOG_XATO == "", business.KATALOG_XATO
    assert {k: (p["narx"], p["min"], p["birlik"]) for k, p in m.items()} == {
        "s189": (22000, 2, "dona"), "s10": (13000, 5, "dona"), "s5": (8000, 10, "dona"), "zamzam": (25000, 6, "blok")}
    assert [(b["shart"], b["har"]) for b in business.BONUSLAR] == [("s189", 5), ("s10", 10), ("s5", 12), ("zamzam", 2)]
    for p in m.values():                               # ovozda: raqamsiz va brend og'zaki shaklda
        assert not re.search(r"\d", p["ogzaki"]) and "Biolife" not in p["ogzaki"], p["ogzaki"]


def test_paket_buzuq_fayl_standartga_qaytadi():
    d = tempfile.mkdtemp()
    bad = os.path.join(d, "m.json")
    for content in ("{buzuq", json.dumps({"mahsulotlar": [{"kod": "x", "narx": "qimmat", "birlik": "dona",
                                                            "ogzaki": "suv"}]})):
        with open(bad, "w", encoding="utf-8") as f:
            f.write(content)
        items, bonus, xato = business.yukla(bad)
        assert xato and set(items) == {"s189", "s10", "s5", "zamzam"} and len(bonus) == 4, xato
    items, _, xato = business.yukla(os.path.join(d, "yoq.json"))
    assert xato and items["s189"]["narx"] == 22000


def test_mahsulot_sozdan_topiladi():
    for soz, kod in (("s189", "s189"), ("o'n sakkiz litrlik", "s189"), ("katta baklashka", "s189"), ("19 л", "s189"),
                     ("o'n litr", "s10"), ("besh litrlik", "s5"), ("zam zam", "zamzam"), ("Zam-Zam", "zamzam"),
                     ("0,33", "zamzam")):
        p = business.mahsulot_top(soz)
        assert p and p["kod"] == kod, (soz, p)
    assert business.mahsulot_top("kola") is None and business.mahsulot_top("") is None


def test_hisob_min_bonus_va_qoshish():
    h = business.hisobla([{"mahsulot": "s189", "soni": 3}, {"mahsulot": "s189", "soni": 2}])
    assert h.ok and h.jami == 110000 and h.qatorlar[0]["soni"] == 5, h            # bir xil mahsulot qo'shiladi
    assert h.bonus == [{"kod": "zamzam", "nom": "Zam-zam 0,33 l (blok)", "soni": 1, "birlik": "blok",
                        "sabab": "5 dona Biolife 18,9 l"}]
    h = business.hisobla([{"mahsulot": "s189", "soni": 10}])
    assert h.bonus[0]["soni"] == 1, "standart: karrali emas (kam va'da)"
    assert business.hisobla([{"mahsulot": "s189", "soni": 10}], karrali=True).bonus[0]["soni"] == 2
    h = business.hisobla([{"mahsulot": "s189", "soni": 5}, {"mahsulot": "s5", "soni": 12}])
    assert h.bonus[0]["soni"] == 2 and h.jami == 110000 + 96000, h                 # har xil shartlar qo'shiladi
    h = business.hisobla([{"mahsulot": "s5", "soni": 3}, {"mahsulot": "kola", "soni": 2}])
    assert not h.ok and h.kam[0]["min"] == 10 and h.nomalum == ["kola"], h
    assert business.hisobla([{"mahsulot": "s10", "soni": "beshta (5)"}]).qatorlar[0]["soni"] == 5
    assert not business.hisobla([{"mahsulot": "s10", "soni": 0}]).qatorlar


def test_ogzaki_raqamlar():
    assert business.miqdor_ogzaki(1) == "bitta" and business.miqdor_ogzaki(21) == "yigirma bitta"
    assert business.miqdor_ogzaki(5) == "beshta" and business.miqdor_ogzaki(6, "blok") == "olti blok"
    assert tools.narx_spoken(110000) == "bir yuz o'n ming so'm" and tools.narx_spoken(22000) == "yigirma ikki ming so'm"
    assert tools.narx_spoken(462000, "ru") == "четыреста шестьдесят две тысячи сумов"
    assert tools.miqdor_spoken(21, "dona", "ru") == "двадцать одна бутыль"
    assert tools.miqdor_spoken(2, "dona", "ru") == "две бутыли" and tools.miqdor_spoken(5, "blok", "ru") == "пять блоков"


# ══ hisobla ════════════════════════════════════════════════════════════════════════════════════════════════════
def test_hisobla_soz_bilan_va_taklif():
    ctx = _ctx()
    r = _r(asyncio.run(tools.hisobla({"mahsulotlar": [{"mahsulot": "s189", "soni": 4}]}, ctx)))
    say = _quote(r)
    assert r["ok"] and r["jami_som"] == 88000 and not re.search(r"\d", say), say
    assert "sakson sakkiz ming so'm" in say and "Yana bitta qo'shsangiz" in say, say      # bonusgacha bitta qoldi
    assert ctx.calc["hisoblar"][-1] == {"mahsulotlar": {"s189": 4}, "jami": 88000}
    r = _r(asyncio.run(tools.hisobla({"mahsulotlar": S189x5 + [{"mahsulot": "zamzam", "soni": 6}]}, ctx)))
    say = _quote(r)
    assert "jami ikki yuz oltmish ming so'm" in say and "Aksiya bo'yicha ikki blok Zam-zam sovg'a" in say, say
    assert "Yana" not in say
    r = _r(asyncio.run(tools.hisobla({"mahsulotlar": [{"mahsulot": "s5", "soni": 3}]}, ctx)))
    assert not r["ok"] and "eng kam buyurtma: besh litrlik o'nta" in _quote(r), r
    r = _r(asyncio.run(tools.hisobla({"mahsulotlar": "kola"}, ctx)))
    assert not r["ok"] and "We do not sell" in r["how_to_say"], r
    assert not _r(asyncio.run(tools.hisobla({}, ctx)))["ok"]


def test_hisobla_ruscha():
    ctx = _ctx(lang="ru")
    say = _quote(_r(asyncio.run(tools.hisobla({"mahsulotlar": [{"mahsulot": "s189", "soni": 5}]}, ctx))))
    assert say.startswith("пять бутылей воды Биолайф") and "сто десять тысяч сумов" in say, say
    assert "По акции в подарок один блок" in say, say


# ══ buyurtma_saqla ═════════════════════════════════════════════════════════════════════════════════════════════
async def _buyurtma_oqimi(tg: FakeTelegram, ctx: tools.ToolContext) -> list[dict]:
    out = []
    call = tools.buyurtma_saqla
    out.append(_r(await call({"mahsulotlar": S189x5}, ctx)))                                     # manzil yo'q
    out.append(_r(await call({"manzil": "Chilonzor tumani, Bunyodkor ko'chasi, 12-uy, 25-xonadon", "qavat": "4",
                              "ism": "Aziz"}, ctx)))                                              # to'lov so'raladi
    out.append(_r(await call({"tolov": "naqd pul", "tasdiqlandi": True}, ctx)))                 # o'qib berish majburiy
    out.append(_r(await call({"tasdiqlandi": True}, ctx)))                                       # saqlandi
    out.append(_r(await call({"tasdiqlandi": True}, ctx)))                                       # takror — yangi xabar yo'q
    await asyncio.sleep(0.3)
    await guruh.drain(5)
    return out


def test_buyurtma_toliq_oqim_va_guruh():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="123:sinov", GURUH_TG_CHAT="-1001", TG_API_URL=tg.url), _soat(ish=True):
                ctx = _ctx()
                return await _buyurtma_oqimi(tg, ctx), tg.sent, ctx
    res, sent, ctx = asyncio.run(go())
    assert res[0]["missing"] == ["manzil"] and "address" in res[0]["how_to_say"], res[0]
    assert res[1]["missing"] == ["tolov"], res[1]
    assert res[2]["need_confirm"], res[2]
    rb = _quote(res[2])
    assert rb == ("Buyurtmangiz: beshta o'n sakkiz butun to'qqiz litrlik Biolayf suvi, jami bir yuz o'n ming so'm, "
                  "aksiya bo'yicha bir blok Zam-zam sovg'a. Manzil: Chilonzor tumani, Bunyodkor ko'chasi, 12-uy, "
                  "25-xonadon, to'rtinchi qavat, telefon to'qson, bir yuz yigirma uch, qirq besh, oltmish yetti, "
                  "to'lov naqd. Hammasi to'g'rimi?"), rb
    _byudjetga_sigadi(rb)
    assert res[3]["ok"] and res[3]["buyurtma"], res[3]
    assert "Yigirma to'rt soat ichida yetkazib beramiz" in _quote(res[3]), res[3]
    assert res[4]["ok"] and res[4]["buyurtma"] == res[3]["buyurtma"]
    row = buyurtma.olish(res[3]["buyurtma"])
    assert row["telefon"] == "901234567" and row["phone"] == PHONE and row["jami"] == 110000, row
    assert row["mahsulotlar"][0]["soni"] == 5 and row["bonus"][0]["kod"] == "zamzam" and row["ish_vaqtida"]
    assert row["tolov"] == "naqd" and row["qavat"] == "4" and row["ism"] == "Aziz" and row["holat"] == "yangi"
    assert row["telegram"].startswith("yuborildi"), row["telegram"]
    assert len(sent) == 1 and sent[0]["chat_id"] == "-1001", sent                     # takror tasdiq — xabar yo'q
    text = sent[0]["text"]
    for part in (f"Yangi buyurtma #{row['id']}", "+998 90 123 45 67", "Chilonzor tumani", "Qavat: 4",
                 "Biolife 18,9 l × 5 dona = 110 000 so'm", "Bonus", "Jami: 110 000 so'm", "To'lov: naqd", "Ism: Aziz"):
        assert part in text, (part, text)
    assert "Ish vaqtidan tashqari" not in text
    assert ctx.saves == 1 and ctx.lead["keyingi_qadam"] == "buyurtma_qabul_qilindi" and ctx.lead["buyurtma"] == row["id"]


def test_buyurtma_ish_vaqtidan_tashqari_va_dam_olish():
    async def go(**soat):
        with _soat(**soat):
            ctx = _ctx(phone="998935550011")
            await tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "Yunusobod 4-kvartal 7-uy",
                                        "tolov": "click"}, ctx)
            r = _r(await tools.buyurtma_saqla({"tasdiqlandi": True}, ctx))
            await guruh.drain(5)
            return r
    r = asyncio.run(go(ish=False))
    assert "Ertalab operatorimiz qo'ng'iroq qilib tasdiqlaydi" in _quote(r), r
    assert buyurtma.olish(r["buyurtma"])["ish_vaqtida"] is False and "dam olish" not in _quote(r)
    r = asyncio.run(go(dam=True))
    assert "Bugun dam olish kuni" in _quote(r), r
    row = buyurtma.olish(r["buyurtma"])
    assert "Ish vaqtidan tashqari" in guruh.buyurtma_matn(row) and row["tolov"] == "click", row


def test_buyurtma_eng_kam_va_nomalum():
    ctx = _ctx()
    r = _r(asyncio.run(tools.buyurtma_saqla({"mahsulotlar": [{"mahsulot": "s189", "soni": 1}], "manzil": "x"}, ctx)))
    assert not r["ok"] and r["kam"][0]["min"] == 2 and "never accept less" in r["how_to_say"], r
    r = _r(asyncio.run(tools.buyurtma_saqla({"mahsulotlar": [{"mahsulot": "pepsi", "soni": 3}]}, ctx)))
    assert not r["ok"] and r["nomalum"] == ["pepsi"], r
    r = _r(asyncio.run(tools.buyurtma_saqla({}, ctx)))
    assert r["missing"] == ["mahsulotlar"], r
    assert not buyurtma.royxat(call_id=ctx.call_id)


def test_buyurtma_raqamsiz_va_boshqa_raqam():
    async def go():
        with _soat():
            ctx = _ctx(phone="")                                      # yashirin raqam
            a = _r(await tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "Sergeli 5", "tolov": "uzum"}, ctx))
            b = _r(await tools.buyurtma_saqla({"telefon": "+998 97 111 22 33"}, ctx))
            return ctx, a, b
    ctx, a, b = asyncio.run(go())
    assert a["phone_missing"] and not a["ok"], a
    assert b["need_confirm"] and b["telefon"] == "971112233", b
    rb = _quote(b)
    assert "telefon to'qson yetti, bir yuz o'n bir, yigirma ikki, o'ttiz uch, to'lov Uzum." in rb, rb
    # raqam guard'i: o'qib berishdagi mijoz raqami bloklanmaydi (tool natijasida va ctx.lead da bor)
    allowed_digits = {ctx.lead["telefon"], *guards.digits_of(json.dumps(b, ensure_ascii=False))}
    spoken = set().union(*(guards.spoken_forms(d) for d in allowed_digits))
    assert not guards.number_guard(rb, allowed_digits, spoken), rb
    assert guards.number_guard("Raqamimiz: to'qson bir, bir yuz o'n bir, yigirma ikki, o'ttiz uch", allowed_digits,
                               spoken)


def test_buyurtma_perechisleniye_kompaniya_soraladi():
    ctx = _ctx()
    r = _r(asyncio.run(tools.buyurtma_saqla({"mahsulotlar": [{"mahsulot": "s189", "soni": 20}], "manzil": "Mirobod",
                                             "tolov": "bank orqali o'tkazma"}, ctx)))
    assert r["missing"] == ["kompaniya"], r
    r = _r(asyncio.run(tools.buyurtma_saqla({"tolov": "karta"}, ctx)))
    assert r["missing"] == ["kompaniya"], r                          # to'lov allaqachon tanlangan — o'zgarmaydi
    ctx2 = _ctx()
    r = _r(asyncio.run(tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "Mirobod", "tolov": "karta"}, ctx2)))
    assert r["missing"] == ["tolov"] and "Click, Payme or Uzum" in r["how_to_say"], r


def test_buyurtma_oldingi_manzil_va_ozgarish():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url), _soat():
                phone = "998939990001"
                c1 = _ctx(phone=phone)
                await tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "Olmazor, Sag'bon 3-uy", "moljal":
                                            "Korzinka yonida", "qavat": "2", "tolov": "naqd"}, c1)
                first = _r(await tools.buyurtma_saqla({"tasdiqlandi": True}, c1))
                c2 = _ctx(phone=phone)
                ask = _r(await tools.buyurtma_saqla({"mahsulotlar": [{"mahsulot": "s10", "soni": 5}]}, c2))
                await tools.buyurtma_saqla({"manzil": ask["oldingi_manzil"], "moljal": ask["oldingi_moljal"],
                                            "qavat": ask["oldingi_qavat"], "tolov": "payme"}, c2)
                saved = _r(await tools.buyurtma_saqla({"tasdiqlandi": True}, c2))
                # o'zgarish: miqdor oshdi — qayta o'qib beriladi, keyin o'sha yozuv yangilanadi
                again = _r(await tools.buyurtma_saqla({"mahsulotlar": [{"mahsulot": "s10", "soni": 10}],
                                                       "tasdiqlandi": True}, c2))
                upd = _r(await tools.buyurtma_saqla({"tasdiqlandi": True}, c2))
                await guruh.drain(5)
                return first, ask, saved, again, upd, tg.sent
    first, ask, saved, again, upd, sent = asyncio.run(go())
    assert ask["missing"] == ["manzil"] and ask["oldingi_manzil"] == "Olmazor, Sag'bon 3-uy", ask
    assert "Oldingi manzilingizga — Olmazor — yetkazaylikmi?" in ask["how_to_say"] and ask["oldingi_qavat"] == "2"
    assert saved["buyurtma"] != first["buyurtma"]
    assert again["need_confirm"] and "o'nta o'n litrlik" in _quote(again), again
    assert upd["buyurtma"] == saved["buyurtma"] and _quote(upd).startswith("O'zgarish kiritildi, buyurtmangiz"), upd
    row = buyurtma.olish(saved["buyurtma"])
    assert row["jami"] == 130000 and row["bonus"][0]["soni"] == 1 and row["tolov"] == "payme", row
    assert len(sent) == 3 and sent[2]["text"].startswith(f"✏️ Buyurtma #{row['id']} o'zgardi"), [s["text"][:40]
                                                                                                  for s in sent]
    assert "Mo'ljal: Korzinka yonida" in sent[1]["text"]


def test_buyurtma_baza_xatosida_guruhga_baribir():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url), _soat():
                ctx = _ctx()
                await tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "Yakkasaroy", "tolov": "naqd"}, ctx)
                old = buyurtma.saqla
                buyurtma.saqla = lambda *a, **k: (_ for _ in ()).throw(OSError("disk to'la"))
                try:
                    r = _r(await tools.buyurtma_saqla({"tasdiqlandi": True}, ctx))
                finally:
                    buyurtma.saqla = old
                await guruh.drain(5)
                return r, tg.sent
    r, sent = asyncio.run(go())
    assert r["ok"] and r["warning"] == "db" and "qabul qilindi" in _quote(r), r
    assert len(sent) == 1 and "Yakkasaroy" in sent[0]["text"] and "Yangi buyurtma (AI" in sent[0]["text"], sent


# ══ murojaat_saqla ═════════════════════════════════════════════════════════════════════════════════════════════
def test_murojaat_va_guruh_kechiktirib_bitta_xabar():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url), _soat(ish=True):
                old = tools.GURUH_KECHIKISH_SECS
                tools.GURUH_KECHIKISH_SECS = 0.4
                try:
                    ctx = _ctx()
                    a = _r(await tools.murojaat_saqla({"turi": "shikoyat", "mazmun": {"matn": "suv loyqa keldi"}}, ctx))
                    b = _r(await tools.murojaat_saqla({"turi": "shikoyat", "mazmun": {"vaqt": "kecha",
                                                                                     "buyurtma": "12"}}, ctx))
                    for _ in range(50):                 # band serverda yuborish kechikishi mumkin (5 s gacha)
                        await asyncio.sleep(0.1)
                        if tg.sent:
                            break
                    await asyncio.sleep(0.6)            # ikkinchi (ortiqcha) xabar kelmasligini ham kutamiz
                finally:
                    tools.GURUH_KECHIKISH_SECS = old
                return ctx, a, b, list(tg.sent)
    ctx, a, b, sent = asyncio.run(go())
    assert a["ok"] and b["murojaat"] == a["murojaat"], (a, b)                   # bir qo'ng'iroqda bitta yozuv
    assert "mas'ul xodimimiz tez orada" in _quote(a), a
    assert len(sent) == 1, sent                                                  # qo'shimcha — o'sha xabarda
    for part in (f"Shikoyat #{a['murojaat']}", "suv loyqa keldi", "Vaqt: kecha", "+998 90 123 45 67"):
        assert part in sent[0]["text"], (part, sent[0]["text"])
    rec = murojaat.olish(a["murojaat"])
    assert rec["turi"] == "shikoyat" and rec["mazmun"]["telegram_yuborildi"], rec


def test_murojaat_qayta_qongiroq_vaqt_soraladi_va_raqamsiz():
    ctx = _ctx()
    r = _r(asyncio.run(tools.murojaat_saqla({"turi": "qayta_qongiroq", "mazmun": {"matn": "bandman"}}, ctx)))
    assert r["missing"] == ["qachon"], r
    r = _r(asyncio.run(tools.murojaat_saqla({"turi": "qayta_qongiroq", "mazmun": {"qachon": "ertaga soat o'nda"}},
                                            ctx)))
    assert r["ok"] and "aytgan vaqtingizda" in _quote(r), r
    r = _r(asyncio.run(tools.murojaat_saqla({"turi": "savol", "mazmun": {"matn": "idish narxi"}}, _ctx(phone=""))))
    assert r["ok"] and r["phone_missing"], r
    r = _r(asyncio.run(tools.murojaat_saqla({"turi": "hr", "mazmun": {"matn": "x"}}, ctx)))
    assert not r["ok"] and "turi must be" in r["hint"], r
    assert not _r(asyncio.run(tools.murojaat_saqla({"turi": "savol", "mazmun": {}}, ctx)))["ok"]


# ══ operator_ulash ═════════════════════════════════════════════════════════════════════════════════════════════
def test_operator_qayta_qongiroq_rejimi():
    for ish, kutilgan in ((True, "tez orada"), (False, "ish vaqtida")):
        with _soat(ish=ish):
            ctx = _ctx()
            r = _r(asyncio.run(tools.operator_ulash({"sabab": "kuler sotasizlarmi"}, ctx)))
        assert r["ok"] and "handoff" not in r and kutilgan in _quote(r), r
        assert not ctx.end_requested and ctx.handoff == "" and ctx.lead["keyingi_qadam"] == "operator"
        rec = murojaat.olish(r["murojaat"])
        assert rec["turi"] == "operator" and rec["mazmun"] == {"sabab": "kuler sotasizlarmi", "jonli_ulandi": False}


def test_operator_jonli_ulash_va_bekor():
    calls = tempfile.mkdtemp()
    with _cfg(OPERATOR_ULASH=True, BOSH_OPERATOR_RAQAM="90 765 43 21", CALLS_DIR=calls), _soat(ish=True):
        ctx = _ctx()
        r = _r(asyncio.run(tools.operator_ulash({"sabab": "noodatiy savol"}, ctx)))
        path = os.path.join(calls, f"{ctx.call_id}.next")
        assert r["handoff"] == "operator" and ctx.end_requested and ctx.handoff == "operator", r
        assert _quote(r) == business.OPERATOR_TRANSFER_TEXTS["uz"]
        with open(path, encoding="ascii") as f:
            assert f.read() == "907654321"
        again = _r(asyncio.run(tools.operator_ulash({"sabab": "x"}, ctx)))
        assert again["already"]
        tools.handoff_bekor(ctx)                                       # ibora eshitilmadi — ulash qoldiriladi
        assert not os.path.exists(path) and not ctx.end_requested and ctx.handoff == ""
        # matnli sinov / noma'lum call_id — jonli ulash yo'q (fayl yozilmaydi)
        local = tools.ToolContext(call_id="matn-1", phone=PHONE)
        assert "handoff" not in _r(asyncio.run(tools.operator_ulash({"sabab": "x"}, local)))
    with _cfg(OPERATOR_ULASH=True, BOSH_OPERATOR_RAQAM="907654321", CALLS_DIR=calls), _soat(ish=False):
        ctx = _ctx()
        r = _r(asyncio.run(tools.operator_ulash({"sabab": "kechasi"}, ctx)))
        assert "handoff" not in r and not os.listdir(calls), r            # ish vaqtidan tashqari — qayta qo'ng'iroq
    with _cfg(OPERATOR_ULASH=True, BOSH_OPERATOR_RAQAM="12345", CALLS_DIR=calls), _soat(ish=True):
        assert "handoff" not in _r(asyncio.run(tools.operator_ulash({"sabab": "x"}, _ctx())))   # raqam noto'g'ri


def test_handoff_tools_va_eslatmalar():
    assert tools.HANDOFF_TOOLS == {"operator_ulash": business.OPERATOR_TRANSFER_TEXTS}
    names = [f["name"] for f in tools.TOOLS[0]["function_declarations"]]
    assert names == ["hisobla", "buyurtma_saqla", "murojaat_saqla", "operator_ulash", "end_call"]
    for note in (tools.NUDGE_NOTE, tools.WRAP_UP_PROMPT):
        assert not re.search(r"lid_saqla|mahsulot_qidir|rop_ulash|b2b_sorov", note), note
    for t in business.OPERATOR_TRANSFER_TEXTS.values():
        assert not re.search(r"\d", t) and not business.is_goodbye(t), t
    tool = next(f for f in tools.TOOLS[0]["function_declarations"] if f["name"] == "buyurtma_saqla")
    assert tool["parameters"]["properties"]["mahsulotlar"]["items"]["properties"]["mahsulot"]["enum"] == \
        list(business.mahsulotlar())
    assert _r(asyncio.run(tools.handle_tool_call("yoq", {}, _ctx())))["error"].startswith("Unknown tool")


def test_qayta_qongiroq_ilgagi_va_shutdown():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url), _soat():
                ctx = _ctx(call_id="qq-" + uuid.uuid4().hex[:6])
                tools.qayta_qongiroq(ctx, "texnik nosozlik", [{"user_text": "alo"}, {"bot_text": "uzr"}])
                await tools.murojaat_saqla({"turi": "savol", "mazmun": {"matn": "idish narxi"}}, ctx)
                await tools.shutdown(5)                      # kechiktirilgan guruh xabari darhol ketadi
                await asyncio.sleep(0.2)
                await guruh.drain(5)
                return ctx, tg.sent
    ctx, sent = asyncio.run(go())
    rows = murojaat.royxat(call_id=ctx.call_id)
    assert sorted(r["turi"] for r in rows) == ["qayta_qongiroq", "savol"], rows
    qq = next(r for r in rows if r["turi"] == "qayta_qongiroq")
    assert qq["mazmun"]["sabab"] == "texnik nosozlik" and "Mijoz: alo" in qq["mazmun"]["oxirgi_gaplar"]
    texts = [s["text"] for s in sent]
    assert any("Qayta qo'ng'iroq so'raldi" in t for t in texts) and any("Savol" in t for t in texts), texts


def test_clean_lead():
    assert tools.clean_lead({"keyingi_qadam": "yoq", "jami": "110 000", "ism": " "}) == \
        {"keyingi_qadam": "boshqa", "jami": 110000}
    assert tools.clean_lead({"keyingi_qadam": "buyurtma_qabul_qilindi"})["keyingi_qadam"] == "buyurtma_qabul_qilindi"


# ══ Tekshiruv topilmalari (2026-10-21) — regressiya sinovlari ══════════════════════════════════════════════════
async def _tayyor(ctx, **extra):
    """Buyurtmani o'qib berish bosqichigacha olib keladi."""
    return _r(await tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "Uchtepa 5-uy", "tolov": "naqd",
                                          **extra}, ctx))


def test_saqlangandan_keyin_qoshimcha_maydon_yangilanadi():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url), _soat():
                ctx = _ctx()
                await _tayyor(ctx, qavat="3")
                saved = _r(await tools.buyurtma_saqla({"tasdiqlandi": True}, ctx))
                upd = _r(await tools.buyurtma_saqla({"qavat": "5", "moljal": "maktab yonida",
                                                     "izoh": "domofon ishlamaydi"}, ctx))
                again = _r(await tools.buyurtma_saqla({"tasdiqlandi": True}, ctx))
                await guruh.drain(5)
                return saved, upd, again, tg.sent
    saved, upd, again, sent = asyncio.run(go())
    assert upd["ok"] and upd["buyurtma"] == saved["buyurtma"] and "O'zgarishni yozib qo'ydim" in _quote(upd), upd
    row = buyurtma.olish(saved["buyurtma"])
    assert row["qavat"] == "5" and row["moljal"] == "maktab yonida" and row["izoh"] == "domofon ishlamaydi", row
    assert again["saved"] and len(sent) == 2 and sent[1]["text"].startswith("✏️"), [x["text"][:30] for x in sent]


def test_bir_raundda_ikki_tasdiq_bitta_buyurtma():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url), _soat():
                ctx = _ctx()
                await _tayyor(ctx)
                a, b = await asyncio.gather(tools.buyurtma_saqla({"tasdiqlandi": True}, ctx),
                                            tools.buyurtma_saqla({"tasdiqlandi": True}, ctx))
                await guruh.drain(5)
                return ctx, _r(a), _r(b), tg.sent
    ctx, a, b, sent = asyncio.run(go())
    assert a["buyurtma"] == b["buyurtma"] and len(buyurtma.royxat(call_id=ctx.call_id)) == 1, (a, b)
    assert len(sent) == 1, sent


def test_tasdiq_oqib_berishdan_darhol_qabul_qilinmaydi():
    with _cfg(BUYURTMA_TASDIQ_SECS=3.0), _soat():
        ctx = _ctx()
        rb = asyncio.run(_tayyor(ctx, tasdiqlandi=True))
        r = _r(asyncio.run(tools.buyurtma_saqla({"tasdiqlandi": True}, ctx)))
        assert rb["need_confirm"] and r["need_confirm"] and "WAIT" in r["how_to_say"], r
        assert not buyurtma.royxat(call_id=ctx.call_id)
        ctx.buyurtma["oqildi_t"] -= 5                                  # mijoz o'qib berishni eshitib, "ha" dedi
        assert _r(asyncio.run(tools.buyurtma_saqla({"tasdiqlandi": True}, ctx)))["buyurtma"]


def test_tolov_savoli_aytilmaguncha_otkazilmaydi():
    """BIOLIFE (2026-10-29 jonli qo'ng'iroq): model to'lov savolini aytmay darhol qayta chaqirdi — to'lov so'ralmay
    qoldi. Endi BUYURTMA_TASDIQ_SECS ichida qayta chaqiruv yana savolni qaytaradi; mijoz javob bermasa — o'tadi."""
    with _cfg(BUYURTMA_TASDIQ_SECS=3.0), _soat():
        ctx = _ctx()
        args = {"mahsulotlar": [{"mahsulot": "s189", "soni": 5}], "manzil": "Chilonzor tumani, 12-uy, 25-xonadon"}
        a = _r(asyncio.run(tools.buyurtma_saqla(args, ctx)))
        b = _r(asyncio.run(tools.buyurtma_saqla(args, ctx)))
        assert a["missing"] == ["tolov"] and b["missing"] == ["tolov"] and "WAIT" in b["how_to_say"], (a, b)
        ctx.buyurtma["tolov_soraldi_t"] -= 5                            # savol aytildi, mijoz "bilmayman" dedi
        c = _r(asyncio.run(tools.buyurtma_saqla(args, ctx)))
        assert c["need_confirm"], c


def test_ruscha_oqib_berish_raqamsiz_va_byudjetda():
    ctx = _ctx(lang="ru")
    r = asyncio.run(_tayyor(ctx, qavat="2"))
    rb = _quote(r)
    assert rb.startswith("Ваш заказ: пять бутылей воды Биолайф") and "телефон — этот номер" in rb, rb
    assert "этаж два" in rb and rb.endswith("Всё верно?") and "to'qson" not in rb, rb
    _byudjetga_sigadi(rb)
    ctx2 = _ctx(lang="ru")
    asyncio.run(tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "Uchtepa", "tolov": "naqd",
                                      "telefon": "+998 97 111 22 33"}, ctx2))
    assert "номер, который вы назвали" in _quote(_r(asyncio.run(tools.buyurtma_saqla({}, ctx2))))


def test_katta_miqdor_notogri_raqam_va_manfiy():
    ctx = _ctx()
    r = _r(asyncio.run(tools.buyurtma_saqla({"mahsulotlar": [{"mahsulot": "s189", "soni": 100000}]}, ctx)))
    assert not r["ok"] and r["katta"] and "operator_ulash" in r["how_to_say"], r
    r = _r(asyncio.run(tools.buyurtma_saqla({"mahsulotlar": S189x5, "manzil": "x", "telefon": "90 12"}, ctx)))
    assert r.get("phone_missing") and "incomplete" in r["how_to_say"], r
    assert business.hisobla([{"mahsulot": "s189", "soni": "-5"}]).qatorlar == []
    assert business.hisobla([{"mahsulot": "s189", "soni": -5}]).qatorlar == []


def test_uzilgan_qongiroqdan_keyin_osha_buyurtma_yangilanadi():
    with _soat():
        c1 = _ctx()
        asyncio.run(_tayyor(c1))
        first = _r(asyncio.run(tools.buyurtma_saqla({"tasdiqlandi": True}, c1)))
        c2 = _ctx(phone=c1.phone)                                     # xotira tiklagan qo'ng'iroq: lead bor
        c2.lead.update(c1.lead)
        asyncio.run(_tayyor(c2, mahsulotlar=[{"mahsulot": "s189", "soni": 6}]))
        r = _r(asyncio.run(tools.buyurtma_saqla({"tasdiqlandi": True}, c2)))
        asyncio.run(guruh.drain(5))
    assert r["buyurtma"] == first["buyurtma"] and buyurtma.olish(first["buyurtma"])["mahsulotlar"][0]["soni"] == 6


def test_shutdown_ilgak_xabarini_yoqotmaydi_va_yangilandi():
    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url), _soat():
                ctx = _ctx()
                tools.qayta_qongiroq(ctx, "texnik nosozlik", [])
                await tools.shutdown(5)
                return list(tg.sent)
    sent = asyncio.run(go())
    assert any("Qayta qo'ng'iroq" in x["text"] for x in sent), sent
    m = guruh.murojaat_matn("shikoyat", {"matn": "x"}, PHONE, 4, yangilandi=True)
    assert m.startswith("⚠️ Shikoyat #4 (yangilandi"), m


def test_jonli_ulash_bekor_bolsa_guruh_xabari_ketmaydi():
    calls = tempfile.mkdtemp()

    async def go():
        async with FakeTelegram() as tg:
            with _cfg(GURUH_TG_TOKEN="1:t", GURUH_TG_CHAT="-1", TG_API_URL=tg.url, OPERATOR_ULASH=True,
                      BOSH_OPERATOR_RAQAM="907654321", CALLS_DIR=calls), _soat():
                ctx = _ctx()
                await tools.operator_ulash({"sabab": "x"}, ctx)
                tools.handoff_bekor(ctx)
                await asyncio.sleep(2.5)
                return ctx, list(tg.sent)
    ctx, sent = asyncio.run(go())
    assert sent == [] and ctx.murojaatlar["operator"]["mazmun"]["jonli_ulandi"] is False


def test_jurnalga_shaxsiy_argumentlar_yozilmaydi():
    from sunop import vl_llm
    assert set(tools.LOG_YASHIRIN) <= vl_llm.LOG_YASHIRIN
    line = vl_llm._args_log("buyurtma_saqla", {"manzil": "Chilonzor 5", "telefon": "901234567"})
    assert line == "{manzil, telefon}" and "901" not in line
    assert "s189" in vl_llm._args_log("hisobla", {"mahsulotlar": S189x5})
