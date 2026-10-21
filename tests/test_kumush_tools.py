"""Kumush tool'lari (tools.py): sxema, mahsulot_qidir (bor / tugagan + o'xshashi / topilmadi / aniqlashtirish /
filial / narxsiz, uz va ru so'z bilan), mahsulot_tarkibi, qaytarish_tekshir, murojaat_saqla, b2b_sorov, rop_ulash,
end_call, tahlil.merge (Kumush sxemasi), og'zaki raqamlar. Katalog — QURILISH_REJASI §1 formatidagi kichik snapshot:
mantiq sinovlari shartnoma bo'yicha soxta indeks bilan (deterministik), bitta sinov — W2 ning haqiqiy CatalogIndex'i."""

import asyncio
import json
import re
from dataclasses import dataclass

from sunop import business, murojaat, tahlil, tools
from sunop.text_utils import local9, number_to_uzbek, phone_pretty, phone_spoken, som_spoken
from sunop.tools import TOOLS, ToolContext, handle_tool_call

KATALOG = {
    "version": 1, "generated_at": "2099-01-01T12:00:00+05:00", "source": "fixture",
    "locations": [
        {"code": "hub", "name_uz": "Markaziy omborxona va 1-do'kon", "name_ru": "Центральный склад и магазин №1",
         "address_uz": "Toshkent shahri, Yashnobod tumani, Cho'lpon ko'chasi, 15A-uy",
         "address_ru": "г. Ташкент, Яшнабадский район, ул. Чулпон, дом 15А", "hours": "08:00-21:00"},
        {"code": "spoke2", "name_uz": "2-sonli savdo shoxobchasi", "name_ru": "Магазин №2",
         "address_uz": "Toshkent shahri, Yashnobod tumani, Ohangaron shoh ko'chasi, 55/2-uy",
         "address_ru": "г. Ташкент, Яшнабадский район, ул. Ахангарон шох, дом 55/2", "hours": "08:00-21:00"},
    ],
    "products": [
        {"id": "ox:1", "sku": "PP-20", "barcode": "4780000000001", "name": "Труба ПП 20мм белая",
         "name_uz": "PP quvur 20 mm oq", "name_ru": "Труба ПП 20 мм белая", "category": "Quvurlar",
         "brand": "Kalde", "manufacturer": "Kalde", "color": "oq", "size_text": "20 mm", "unit": "dona",
         "sold_by": "piece", "price": 12000, "price_wholesale": None, "currency": "UZS", "active": True,
         "stock": {"hub": 340, "spoke2": 25}, "aliases": ["polipropilen truba", "пп труба"],
         "specs": [{"field": "material", "value_uz": "polipropilen PPR", "value_ru": "полипропилен PPR",
                    "source": "site", "url": "https://example.invalid/pp", "fetched_at": "2026-10-16"}]},
        {"id": "ox:2", "sku": "PP-25", "name": "Труба ПП 25мм белая", "name_uz": "PP quvur 25 mm oq",
         "name_ru": "Труба ПП 25 мм белая", "category": "Quvurlar", "brand": "Kalde", "color": "oq",
         "size_text": "25 mm", "unit": "dona", "sold_by": "piece", "price": 15500, "currency": "UZS", "active": True,
         "stock": {"hub": 0, "spoke2": 12}, "aliases": [], "specs": []},
        {"id": "ox:3", "sku": "SEM-500", "name": "Цемент М500 50кг", "name_uz": "Sement M500 50 kg",
         "name_ru": "Цемент М500 50 кг", "category": "Quruq aralashmalar", "brand": "Qizilqumsement",
         "size_text": "M500", "unit": "qop", "sold_by": "pack", "price": 78000, "currency": "UZS", "active": True,
         "stock": {"hub": 0, "spoke2": 0}, "aliases": ["sement"], "specs": []},
        {"id": "ox:4", "sku": "SEM-400", "name": "Цемент М400 50кг", "name_uz": "Sement M400 50 kg",
         "name_ru": "Цемент М400 50 кг", "category": "Quruq aralashmalar", "brand": "Qizilqumsement",
         "size_text": "M400", "unit": "qop", "sold_by": "pack", "price": 72000, "currency": "UZS", "active": True,
         "stock": {"hub": 120}, "aliases": ["sement"], "specs": []},
        {"id": "ox:5", "sku": "VVG-325", "name": "Кабель ВВГ 3х2.5", "name_uz": "Kabel VVG 3x2.5",
         "name_ru": "Кабель ВВГ 3х2,5", "category": "Kabel mahsulotlari", "brand": "Uzkabel", "size_text": "3x2.5",
         "unit": "metr", "sold_by": "meter", "price": 9800, "currency": "UZS", "active": True,
         "stock": {"hub": 500, "spoke2": 300}, "aliases": ["sim", "provod"], "specs": []},
        {"id": "ox:6", "sku": "GBH-226", "name": "Перфоратор Bosch GBH 2-26", "name_uz": "Perforator Bosch GBH 2-26",
         "name_ru": "Перфоратор Bosch GBH 2-26", "category": "Elektr asboblar", "brand": "Bosch", "unit": "dona",
         "sold_by": "piece", "price": 2350000, "currency": "UZS", "active": True, "stock": {"hub": 3}, "aliases": [],
         "specs": []},
        {"id": "ox:8", "sku": "KN-25", "name": "Шпаклевка Knauf 25кг", "name_uz": "Shpaklyovka Knauf 25 kg",
         "name_ru": "Шпаклевка Knauf 25 кг", "category": "Quruq aralashmalar", "brand": "Knauf", "unit": "qop",
         "sold_by": "pack", "price": 0, "currency": "UZS", "active": True, "stock": {"hub": 10}, "aliases": [],
         "specs": []},
    ],
}


@dataclass(frozen=True)
class Hit:                                     # katalog.Hit shartnomasi (QURILISH_REJASI §2)
    product: dict
    score: float
    matched: tuple = ()


class FakeIndex:
    """CatalogIndex shartnomasining deterministik dublyori: so'z mosligi ulushi (tool mantig'ini sinash uchun)."""

    def __init__(self, snap: dict):
        self.snap = snap
        self.by_id = {p["id"]: p for p in snap["products"]}

    @classmethod
    def from_snapshot(cls, snap: dict) -> "FakeIndex":
        return cls(snap)

    @staticmethod
    def _toks(text: str) -> set[str]:
        return set(re.findall(r"[\w']+", (text or "").lower()))

    def search(self, query, *, lang="uz", size=None, color=None, location=None, limit=3):
        q = self._toks(query) | self._toks(size or "")
        out = []
        for p in self.snap["products"]:
            words = self._toks(" ".join([p.get("name_uz", ""), p.get("name_ru", ""), p.get("size_text", ""),
                                         " ".join(p.get("aliases") or [])]))
            score = len(q & words) / max(1, len(q))
            if score >= 0.5:
                out.append(Hit(p, round(score, 3), tuple(sorted(q & words))))
        out.sort(key=lambda h: -h.score)
        return out[:limit]

    def get(self, pid):
        return self.by_id.get(pid)

    def locations(self):
        return [dict(x) for x in self.snap["locations"]]

    def stats(self):
        return {"products": len(self.by_id), "generated_at": self.snap["generated_at"], "source": "fixture"}


def katalog_index(real: bool = False):
    """Sinov katalogi: real=True — W2 ning haqiqiy CatalogIndex'i (modul bo'lmasa — dublyor)."""
    if real:
        try:
            from sunop.katalog import CatalogIndex
            return CatalogIndex.from_snapshot(json.loads(json.dumps(KATALOG)))
        except ImportError:
            pass
    return FakeIndex.from_snapshot(KATALOG)


def _call(name, args, ctx):
    return json.loads(asyncio.run(handle_tool_call(name, args, ctx)))


def _said(how: str) -> str:
    m = re.search(r'Say(?: exactly)?: "([^"]+)"', how)
    return m.group(1) if m else ""


def _ctx(phone="998901234567", lang="uz", cid="kt") -> ToolContext:
    c = ToolContext(call_id=cid, phone=phone)
    c.lang = lang
    return c


def setup():
    tools.set_katalog(katalog_index())


def test_tool_sxemasi():
    names = [f["name"] for f in TOOLS[0]["function_declarations"]]
    assert names == ["mahsulot_qidir", "mahsulot_tarkibi", "qaytarish_tekshir", "murojaat_saqla", "b2b_sorov",
                     "rop_ulash", "end_call"], names
    size = len(json.dumps(TOOLS, ensure_ascii=False))
    assert size < 4500, size                      # har chaqiruvda modelga ketadi
    text = json.dumps(TOOLS, ensure_ascii=False).lower()
    assert "hisobla" not in text and "lid_saqla" not in text and "kvt" not in text
    req = {f["name"]: f["parameters"].get("required", []) for f in TOOLS[0]["function_declarations"]}
    assert req["mahsulot_qidir"] == ["sorov"] and req["b2b_sorov"] == ["kompaniya", "kontakt_ismi", "mahsulotlar"]
    assert tools.HANDOFF_TOOLS["rop_ulash"]["uz"] == business.ROP_TRANSFER_TEXTS["uz"]


def test_qidir_bor_ozbekcha():
    setup()
    ctx = _ctx()
    r = _call("mahsulot_qidir", {"sorov": "PP quvur 20 mm"}, ctx)
    assert r["ok"] and r["topildi"] >= 1 and r["mahsulotlar"][0]["id"] == "ox:1", r
    say = _said(r["how_to_say"])
    assert say.startswith("PP quvur yigirma millimetr oq ikkala do'konimizda ham bor"), say
    assert "donasi o'n ikki ming so'm" in say and not re.search(r"\d", say), say
    assert "mavjud emas" not in r["how_to_say"]
    assert ctx.calc["qidiruvlar"][-1] == {"sorov": "PP quvur 20 mm", "topildi": r["topildi"], "id": "ox:1"}


def test_qidir_ruscha():
    setup()
    r = _call("mahsulot_qidir", {"sorov": "труба пп 20 мм"}, _ctx(lang="ru"))
    say = _said(r["how_to_say"])
    assert "Труба ПП двадцать миллиметров белая есть" in say and "двенадцать тысяч сумов за штуку" in say, say
    assert "в обоих наших магазинах" in say and not re.search(r"\d", say), say


def test_qidir_filial_va_metr():
    setup()
    r = _call("mahsulot_qidir", {"sorov": "PP quvur 25 mm", "filial": "Cho'lpondagi do'kon"}, _ctx())
    say = _said(r["how_to_say"])
    assert "Cho'lpon ko'chasidagi markaziy do'konimizda hozir tugagan, lekin" in say, say
    assert "Ohangaron shoh ko'chasidagi ikkinchi do'konimizda bor, donasi o'n besh ming besh yuz so'm" in say, say
    r = _call("mahsulot_qidir", {"sorov": "kabel VVG 3x2.5"}, _ctx())
    say = _said(r["how_to_say"])
    assert "Kabel VVG uch ga ikki butun besh" in say and "metri to'qqiz ming sakkiz yuz so'm" in say, say


def test_qidir_tugagan_oxshashi_taklif():
    """Omborda 0 — "mavjud emas" deb kesilmaydi: "hozir omborda tugagan" + o'xshashi (Adamari saboqi)."""
    setup()
    r = _call("mahsulot_qidir", {"sorov": "sement M500"}, _ctx())
    say = _said(r["how_to_say"])
    assert say.startswith("Sement M besh yuz ellik kilogramm hozir omborda tugagan."), say
    assert "O'xshashi bor: Sement M to'rt yuz ellik kilogramm, qopi yetmish ikki ming so'm" in say, say
    assert "mavjud emas" not in r["how_to_say"].lower() and "keltirish muddatini" in r["how_to_say"]
    ru = _said(_call("mahsulot_qidir", {"sorov": "sement M500"}, _ctx(lang="ru"))["how_to_say"])
    assert "сейчас закончился на складе" in ru and "Есть похожий" in ru, ru


def test_qidir_topilmadi_va_aniqlashtirish():
    setup()
    ctx = _ctx()
    r = _call("mahsulot_qidir", {"sorov": "qizil g'isht"}, ctx)
    assert r["ok"] and r["topildi"] == 0 and "topa olmadim" in r["how_to_say"]
    assert "murojaat_saqla" in r["how_to_say"] and "Never guess" in r["how_to_say"]
    assert ctx.calc["qidiruvlar"][-1]["topildi"] == 0
    r = _call("mahsulot_qidir", {"sorov": "PP quvur"}, _ctx())     # 20 va 25 mm — teng: avval savol
    assert "ask ONE short question" in r["how_to_say"] and " yoki " in r["how_to_say"], r["how_to_say"]
    assert "yigirma millimetr" in r["how_to_say"] and "yigirma besh millimetr" in r["how_to_say"]


def test_qidir_narxsiz_nol_aytilmaydi():
    setup()
    r = _call("mahsulot_qidir", {"sorov": "shpaklyovka knauf"}, _ctx())
    say = _said(r["how_to_say"])
    assert "narxini menejerimiz aniqlab beradi" in say and "nol" not in say, say


def test_qoldiq_soni_va_argument_shakllari():
    """QOLDIQ_SONI=1 — aniq son faqat so'rashsa; mazmun JSON matn bo'lib, mahsulotlar ro'yxat bo'lib kelsa ham."""
    setup()
    old = tools.QOLDIQ_SONI
    tools.QOLDIQ_SONI = True
    try:
        r = _call("mahsulot_qidir", {"sorov": "sement M400"}, _ctx())
        assert "Exact quantity only if asked" in r["how_to_say"] and "yuz yigirma qop" in r["how_to_say"], r
    finally:
        tools.QOLDIQ_SONI = old
    assert "Exact quantity" not in _call("mahsulot_qidir", {"sorov": "sement M400"}, _ctx())["how_to_say"]
    ctx = _ctx(cid="kt-args")
    r = _call("murojaat_saqla", {"turi": "savol", "mazmun": '{"matn": "yetkazib berish", "ism": "Olim"}'}, ctx)
    assert r["ok"] and ctx.lead["ism"] == "Olim"
    r = _call("b2b_sorov", {"kompaniya": "A", "kontakt_ismi": "B", "mahsulotlar": ["sement", "armatura"]},
              _ctx(phone="", cid="kt-args2"))
    assert r["phone_missing"]
    assert tools._str(["sement", "armatura"]) == "sement, armatura"


def test_katalog_yoq():
    tools.set_katalog(None)
    tools._LAZY_AT = 0.0
    try:
        r = _call("mahsulot_qidir", {"sorov": "sement"}, _ctx())
        assert r["ok"] is False and r["katalog_yoq"] and "menejerimiz aytib beradi" in r["how_to_say"], r
        assert _call("mahsulot_tarkibi", {"mahsulot_id": "ox:1"}, _ctx())["ok"] is False
    finally:
        setup()


def test_haqiqiy_katalog_bilan():
    """W2 ning CatalogIndex'i (bor bo'lsa) bilan uchidan-uchiga: shartnoma (Hit.product/score) mos keladi."""
    tools.set_katalog(katalog_index(real=True))
    try:
        r = _call("mahsulot_qidir", {"sorov": "PP quvur 20 mm"}, _ctx())
        assert r["ok"] and r["topildi"] >= 1 and r["mahsulotlar"][0]["id"] == "ox:1", r
        assert "o'n ikki ming so'm" in r["how_to_say"]
        r = _call("mahsulot_qidir", {"sorov": "sement M500"}, _ctx())
        assert r["ok"] and "ox:3" in [x["id"] for x in r["mahsulotlar"]], r
        assert "tugagan" in r["how_to_say"] or "bor" in r["how_to_say"]
    finally:
        setup()


def test_haqiqiy_katalog_olcham_yoq_va_oxshashi():
    """KUMUSH integratsiya (W2 Hit.matched): so'ralgan o'lcham yo'q — eng yaqinlari "so'ralgani" deb aytilmaydi;
    hammasi tugagan — omborda bor o'xshashi alohida topiladi (W2 aniq o'lchamda boshqa o'lchamlarni tushiradi)."""
    tools.set_katalog(katalog_index(real=True))
    try:
        r = _call("mahsulot_qidir", {"sorov": "PP quvur", "olcham": "32 mm"}, _ctx())
        say = _said(r["how_to_say"])
        assert say.startswith("Bu o'lchamda topa olmadim. Eng yaqinlari:"), say
        assert "yigirma millimetr" in say and "yigirma besh millimetr" in say, say
        r = _call("mahsulot_qidir", {"sorov": "PP quvur 20 mm"}, _ctx())       # o'lcham bor — odatdagidek
        assert _said(r["how_to_say"]).startswith("PP quvur yigirma millimetr oq"), r["how_to_say"]
        r = _call("mahsulot_qidir", {"sorov": "sement M500"}, _ctx())
        ids = [x["id"] for x in r["mahsulotlar"]]
        assert ids[0] == "ox:3" and "ox:4" in ids and r["mahsulotlar"][-1].get("oxshash"), r
        say = _said(r["how_to_say"])
        assert "hozir omborda tugagan" in say and "O'xshashi bor: Sement M to'rt yuz" in say, say
    finally:
        setup()


def test_tarkibi():
    setup()
    r = _call("mahsulot_tarkibi", {"mahsulot_id": "ox:1"}, _ctx())
    assert r["ok"] and r["faktlar"] == [{"maydon": "material", "qiymat": "polipropilen PPR"}], r
    assert r["katalogda"]["brand"] == "Kalde" and "ONLY" in r["how_to_say"]
    ru = _call("mahsulot_tarkibi", {"mahsulot_id": "ox:1"}, _ctx(lang="ru"))
    assert ru["faktlar"][0]["qiymat"] == "полипропилен PPR"
    r = _call("mahsulot_tarkibi", {"mahsulot_id": "ox:6"}, _ctx())
    assert r["ok"] is False and "mutaxassisimiz aytib beradi" in r["how_to_say"], r
    assert _call("mahsulot_tarkibi", {"mahsulot_id": "ox:404"}, _ctx())["ok"] is False


def test_qaytarish_tool_va_murojaat():
    setup()
    ctx = _ctx(cid="kt-qayt")
    r = _call("qaytarish_tekshir", {"tavsif": "perforator", "mahsulot_id": "ox:6"}, ctx)
    assert r["ok"] and not r["yakuniy"] and "nuqson" in r["how_to_say"], r            # avval nuqson so'raladi
    r = _call("qaytarish_tekshir", {"tavsif": "perforator", "mahsulot_id": "ox:6", "nuqson_bor": "yo'q"}, ctx)
    assert r["yakuniy"] and r["qoida"] == "texnik_murakkab", r
    assert "Yakuniy qarorni do'konimiz qabul qiladi." in r["how_to_say"] and "never accept" in r["how_to_say"]
    rows = murojaat.royxat(call_id="kt-qayt")
    assert len(rows) == 1 and rows[0]["turi"] == "qaytarish", rows                    # bitta yozuv yangilandi
    m = rows[0]["mazmun"]
    assert m["qoida"] == "texnik_murakkab" and m["nuqson_bor"] is False and "Yakuniy" in m["tushuntirish"], m
    # texnik murakkab (sifatli) — qaytarilmaydi: "do'konga keladi" emas, ma'lumot berildi
    assert ctx.lead["keyingi_qadam"] == "malumot_berildi" and ctx.saves == 2
    r = _call("qaytarish_tekshir", {"tavsif": "kabel", "mahsulot_id": "ox:5", "nuqson_bor": False},
              _ctx(lang="ru", cid="kt-qayt2"))
    assert r["qoida"] == "metraj" and "на метраж" in r["how_to_say"], r


def test_murojaat_shikoyat_hr_savol():
    setup()
    ctx = _ctx(cid="kt-shik")
    r = _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "kassir qo'pol gapirdi", "dokon": "Cho'lpon",
                                                                "vaqt": "bugun", "ism": "Anvar"}}, ctx)
    assert r["ok"] and "Shikoyatingizni to'liq yozib oldim" in r["how_to_say"] and "rop_ulash" in r["how_to_say"]
    r = _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"xodim": "baland bo'yli yigit",
                                                                "mijoz_istagi": "kechirim"}}, ctx)
    rows = murojaat.royxat(call_id="kt-shik")
    assert len(rows) == 1 and rows[0]["mazmun"]["xodim"] == "baland bo'yli yigit", rows
    assert rows[0]["mazmun"]["matn"] == "kassir qo'pol gapirdi" and rows[0]["phone"] == "998901234567"
    assert ctx.lead["ism"] == "Anvar" and ctx.lead["keyingi_qadam"] == "menejer_boglanadi"
    # HR: kontakt so'z bilan (telegram avval, keyin telefon), yozuv turi hr
    r = _call("murojaat_saqla", {"turi": "hr", "mazmun": {"matn": "kassir bo'lib ishlamoqchi"}}, _ctx(cid="kt-hr"))
    say = _said(r["how_to_say"])
    assert "Eltuzar Kamolov" in say and business.HR["telegram_spoken_uz"] in say, say
    assert business.HR["telefon_spoken_uz"] in say and not re.search(r"\d", say), say
    assert say.index("Telegram") < say.index("Telefon")
    ru = _said(_call("murojaat_saqla", {"turi": "hr", "mazmun": {}}, _ctx(lang="ru", cid="kt-hr2"))["how_to_say"])
    assert "Телеграм" in ru and business.HR["telefon_spoken_ru"] in ru, ru
    assert murojaat.royxat(call_id="kt-hr")[0]["turi"] == "hr"
    # raqamsiz (yashirin raqam): yoziladi, lekin raqam so'raladi — va'da yo'q
    r = _call("murojaat_saqla", {"turi": "savol", "mazmun": {"matn": "yetkazib berish narxi"}}, _ctx(phone=""))
    assert r["ok"] and r["phone_missing"] and "Ask for their number" in r["how_to_say"]
    bad = _call("murojaat_saqla", {"turi": "b2b", "mazmun": {"matn": "x"}}, _ctx())
    assert bad["ok"] is False and "b2b_sorov" in bad["hint"]


def test_b2b_sorov():
    setup()
    ctx = _ctx(cid="kt-b2b")
    r = _call("b2b_sorov", {"kompaniya": "Qurilish Invest MChJ"}, ctx)
    assert r["ok"] is False and r["missing"] == ["kontakt_ismi", "mahsulotlar"], r
    r = _call("b2b_sorov", {"kompaniya": "Qurilish Invest", "kontakt_ismi": "Jasur", "mahsulotlar": "sement M400"},
              _ctx(phone="", cid="kt-b2b0"))
    assert r["phone_missing"] and not murojaat.royxat(call_id="kt-b2b0")             # raqamsiz — yozilmaydi

    async def run():
        out = json.loads(await handle_tool_call("b2b_sorov", {
            "kompaniya": "Qurilish Invest", "kontakt_ismi": "Jasur", "mahsulotlar": "sement M400",
            "hajm": "o'n tonna", "izoh": "perechisleniye"}, ctx))
        await murojaat.drain(10)                                       # Telegram fonda (sinovda sozlanmagan)
        return out

    r = asyncio.run(run())
    assert r["ok"] and "menejerimizga yubordim" in r["how_to_say"], r
    row = murojaat.royxat(call_id="kt-b2b")[0]
    assert row["turi"] == "b2b" and row["mazmun"]["kompaniya"] == "Qurilish Invest" and row["mazmun"]["hajm"]
    assert "telegram_xato" in row["mazmun"], row                       # token yo'q — dashboard'da belgisi bor
    assert ctx.lead["kompaniya"] == "Qurilish Invest" and ctx.lead["keyingi_qadam"] == "menejer_boglanadi"


def test_rop_ulash():
    setup()
    ctx = _ctx(cid="kt-rop")
    _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "yetkazib berish kechikdi"}}, ctx)
    r = _call("rop_ulash", {"sabab": "mijoz jahldor, rahbarni so'radi"}, ctx)
    assert r["ok"] and r["handoff"] == "rop" and ctx.handoff == "rop", r
    assert business.ROP_TRANSFER_TEXTS["uz"] in r["how_to_say"]
    rows = {x["turi"]: x for x in murojaat.royxat(call_id="kt-rop")}
    assert rows["rop"]["mazmun"]["shikoyat_id"] == rows["shikoyat"]["id"], rows
    again = _call("rop_ulash", {"sabab": "yana"}, ctx)
    assert again["already"] and "handoff" not in again and len(murojaat.royxat(call_id="kt-rop")) == 2
    assert ctx.lead["keyingi_qadam"] == "rop"
    # ROP o'zi shikoyatni yozsa — "rahbariyat bog'lanadi" (chegirma/qaytarish va'dasi yo'q)
    r = _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"mijoz_istagi": "pul qaytarilsin"}}, ctx)
    assert "Rahbariyat masalangizni ko'rib chiqib" in r["how_to_say"] and "rop_ulash" not in r["how_to_say"]
    from sunop import vl_llm
    calls = [{"name": "rop_ulash", "args": {}}]
    assert vl_llm._handoff_text(calls, [{"content": json.dumps({"ok": True, "handoff": "rop"})}], "ru") == \
        business.ROP_TRANSFER_TEXTS["ru"]
    assert vl_llm._handoff_text(calls, [{"content": json.dumps({"ok": True, "already": True})}], "uz") == ""


def test_end_call_va_nomalum():
    ctx = _ctx()
    assert _call("end_call", {"reason": "xayr"}, ctx)["ok"] and ctx.end_requested
    assert "error" in _call("hisobla", {}, ctx) and "error" in _call("lid_saqla", {}, ctx)


def test_qayta_qongiroq_ilgagi():
    ctx = _ctx(cid="kt-cb")

    async def run():
        tools.qayta_qongiroq(ctx, "texnik nosozlik", [{"user_text": "sement bormi", "bot_text": ""}])
        await murojaat.drain(10)

    asyncio.run(run())
    row = murojaat.royxat(call_id="kt-cb")[0]
    assert row["turi"] == "savol" and row["mazmun"]["qayta_qongiroq"] is True and "sement" in \
        row["mazmun"]["oxirgi_gaplar"], row


def test_tahlil_merge_kumush():
    assert tahlil.SCHEMA is business.TAHLIL_SCHEMA and "KUMUSH NUR" in tahlil.PROMPT
    assert "{meta}" in tahlil.PROMPT and "{dialog}" in tahlil.PROMPT and "quyosh" not in tahlil.PROMPT.lower()
    tool = {"ism": "Anvar", "keyingi_qadam": "menejer_boglanadi", "murojaatlar": ["savol#3"]}
    ai = {"xulosa": "Sement narxini so'radi", "mavzu": "narx", "natija": "murojaat_yozildi", "ism": "Anvarjon",
          "keyingi_qadam": "dokonga_keladi", "til": "uz", "javobsiz_savollar": ["yetkazish narxi"],
          "topilmagan_mahsulotlar": ["qizil g'isht"]}
    d = tahlil.merge(tool, {"qidiruvlar": []}, ai)
    assert d["ism"] == "Anvar" and d["keyingi_qadam"] == "menejer_boglanadi" and d["mavzu"] == "narx"
    assert d["xulosa"] == "Sement narxini so'radi" and "yetkazish narxi" in d["izoh"]
    d2 = tahlil.merge({}, {}, {"xulosa": "x", "mavzu": "boshqa", "segment": "B2C", "oylik_kvtsoat": 500})
    assert d2["mavzu"] == "boshqa" and "segment" not in d2 and "oylik_kvtsoat" not in d2   # Sun maydonlari yo'q


def test_ogzaki_raqamlar():
    assert number_to_uzbek(3160) == "uch ming yuz oltmish"
    assert som_spoken(30_704_000) == "o'ttiz million yetti yuz ming so'm"
    assert local9("+998 90 123-45-67") == "901234567" and local9("123") == ""
    assert phone_pretty("998901234567") == "+998 90 123 45 67"
    assert phone_spoken("935291433") == business.HR["telefon_spoken_uz"]
    assert tools.narx_spoken(12500) == "o'n ikki ming besh yuz so'm"            # narx yaxlitlanmaydi
    assert tools.narx_spoken(2_350_000) == "ikki million uch yuz ellik ming so'm"
    assert tools.narx_spoken(12500, "ru") == "двенадцать тысяч пятьсот сумов"
    assert tools.narx_spoken(1, "ru") == "один сум" and tools.narx_spoken(22, "ru") == "двадцать два сума"
    assert tools.narx_spoken(11, "ru") == "одиннадцать сумов"
    assert tools.miqdor_spoken(34, "qop") == "o'ttiz to'rt qop"
    assert tools.miqdor_spoken(34, "qop", "ru") == "тридцать четыре мешка"
    assert tools.nom_spoken("Труба ПП 20мм белая", "ru") == "Труба ПП двадцать миллиметров белая"
    assert tools.nom_spoken("Sement M500 50 kg") == "Sement M besh yuz ellik kilogramm"
    assert tools.narx_ibora({"price": 9800, "unit": "metr"}, "ru") == "девять тысяч восемьсот сумов за метр"
    assert tools.narx_ibora({"price": 0, "unit": "metr"}) == ""


def test_xayrlashuv():
    assert business.is_goodbye(business.GOODBYE) and business.is_goodbye(business.GOODBYE_RU)
    assert business.is_goodbye(business.GOODBYE_EN)
    assert not business.is_goodbye("Xayrli kun! Sizga qanday yordam bera olaman?")
    assert not business.is_goodbye(business.ROP_TRANSFER_TEXTS["uz"])


def test_narx_guard_ruscha_va_qoshimcha():
    """Narx raqam guard'ida bloklanmaydi: ruscha "сума" (2-4 bilan tugagan son), 7+ so'zli narx, o'zbekcha "so'mdan" /
    "so'mga" — telefon raqami deb "Точный номер ... не могу" bilan almashtirilmaydi (G1)."""
    from sunop import guards
    for n in (345672, 1234562, 234563, 72000):
        say = f"Труба есть, {tools.narx_ibora({'price': n, 'unit': 'metr'}, 'ru')}."
        assert not guards.number_guard(say, set(), set()), say
    for say in ("Narxi uch yuz qirq besh ming olti yuz yetmish ikki so'mdan.",
                "Bu uch yuz qirq besh ming olti yuz yetmish ikki so'mga tushadi.",
                f"Quvur bor, {tools.narx_ibora({'price': 1234562, 'unit': 'metr'})}."):
        assert not guards.number_guard(say, set(), set()), say
    # telefon raqami (so'm bilan tugamaydi) — baribir bloklanadi
    assert guards.number_guard("Raqam to'qson bir, bir yuz yigirma uch, qirq besh, oltmish yetti.", set(), set())


def test_valyuta_somda_emas_narx_aytilmaydi():
    """OX narxi USD/EUR da bo'lsa — "yuz yigirma so'm" deb aytilmaydi (narx o'ylab topilmaydi, §0.6)."""
    usd = {"id": "ox:90", "name_uz": "Nasos Grundfos", "name_ru": "Насос Grundfos", "unit": "dona", "price": 120,
           "currency": "USD", "active": True, "stock": {"hub": 2}, "aliases": [], "specs": []}
    assert tools.narx_ibora(usd) == "" and tools.narx_som(usd) == 0
    assert tools.narx_ibora(dict(usd, currency="UZS")) == "donasi yuz yigirma so'm"
    assert tools.narx_ibora(dict(usd, currency=None)) and tools.narx_ibora(dict(usd, currency="сум"))
    tools.set_katalog(FakeIndex.from_snapshot(dict(KATALOG, products=[usd])))
    try:
        r = _call("mahsulot_qidir", {"sorov": "nasos grundfos"}, _ctx())
        item = r["mahsulotlar"][0]
        assert item["narx"] is None and item["narx_spoken"] == "", item
        assert "narxini menejerimiz aniqlab beradi" in r["how_to_say"] and "so'm" not in r["how_to_say"], r
    finally:
        setup()


def test_xodim_shikoyati_rop_ga_ulanadi():
    """KOMPANIYA §7: xodim ustidan shikoyat — yoziladi va ROP'ga ulanadi (so'ralmaydi); sifat/yetkazish — taklif."""
    setup()
    r = _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "sotuvchi qo'pol gapirdi"}},
              _ctx(cid="kt-xodim"))
    assert r["xodim"] and "SAME reply call rop_ulash" in r["how_to_say"] and "do not ask" in r["how_to_say"], r
    assert "Xohlasangiz" not in r["how_to_say"]
    r = _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "кассир нагрубил"}},
              _ctx(lang="ru", cid="kt-xodim-ru"))
    assert r.get("xodim") and "rop_ulash" in r["how_to_say"], r
    r = _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "sement nam bo'lib chiqdi"}},
              _ctx(cid="kt-sifat"))
    assert not r.get("xodim") and "Xohlasangiz" in r["how_to_say"], r
    assert tools.xodim_shikoyati({"xodim": "Dilshod"}) and not tools.xodim_shikoyati({"matn": "kechikdi"})


def test_shikoyat_rop_belgisi():
    """Dashboard (KOMPANIYA §10): shikoyat yozuvida "ROP'ga ulanganmi" — rop_ulash'dan keyin ham, ROP yozganda ham."""
    setup()
    ctx = _ctx(cid="kt-ropbelgi")
    _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "yetkazib berish kechikdi"}}, ctx)
    _call("rop_ulash", {"sabab": "shikoyat"}, ctx)
    rows = {x["turi"]: x for x in murojaat.royxat(call_id="kt-ropbelgi")}
    assert rows["shikoyat"]["mazmun"]["rop"] is True and rows["shikoyat"]["mazmun"]["rop_id"] == rows["rop"]["id"]
    ctx2 = _ctx(cid="kt-ropbelgi2")
    _call("rop_ulash", {"sabab": "rahbarni so'radi"}, ctx2)              # avval ulash, keyin ROP shikoyatni yozadi
    _call("murojaat_saqla", {"turi": "shikoyat", "mazmun": {"matn": "kassir qo'pol"}}, ctx2)
    rows = {x["turi"]: x for x in murojaat.royxat(call_id="kt-ropbelgi2")}
    assert rows["shikoyat"]["mazmun"]["rop"] is True and rows["shikoyat"]["mazmun"]["rop_id"] == rows["rop"]["id"]


def test_hr_kontakt_yozuv_xatosida_ham():
    """HR yozuvi faqat hisob uchun (KOMPANIYA §10): baza yozmasa ham mijoz Eltuzar Kamolov kontaktini oladi."""
    old = murojaat.saqla

    def boom(*a, **k):
        raise RuntimeError("database is locked")
    murojaat.saqla = boom
    try:
        r = _call("murojaat_saqla", {"turi": "hr", "mazmun": {"matn": "ish"}}, _ctx(cid="kt-hr-xato"))
        assert r["ok"] and "Eltuzar Kamolov" in r["how_to_say"] and "murojaat" not in r, r
        r = _call("murojaat_saqla", {"turi": "savol", "mazmun": {"matn": "x"}}, _ctx(cid="kt-savol-xato"))
        assert r["ok"] is False and tools.SAVED_FAIL["uz"] in r["how_to_say"]
    finally:
        murojaat.saqla = old


def test_qaytarish_keyingi_qadam():
    """dokonga_keladi — faqat tovar qabul qilinishi mumkin bo'lgan qoidalarda; qadoq — alohida savol."""
    setup()
    ctx = _ctx(cid="kt-qq")
    r = _call("qaytarish_tekshir", {"tavsif": "eshik qulfi", "sotilgan_usul": "piece", "nuqson_bor": False,
                                    "ishlatilgan": False}, ctx)
    assert not r["yakuniy"] and "yorliqlari" in r["how_to_say"] and "qadoq_saqlangan" in r["how_to_say"], r
    assert "keyingi_qadam" not in ctx.lead
    r = _call("qaytarish_tekshir", {"tavsif": "eshik qulfi", "sotilgan_usul": "piece", "nuqson_bor": False,
                                    "ishlatilgan": False, "qadoq_saqlangan": True, "kun_otgan": 2, "chek_bor": True},
              ctx)
    assert r["qoida"] == "almashtirish_10_kun" and ctx.lead["keyingi_qadam"] == "dokonga_keladi", r
    assert murojaat.royxat(call_id="kt-qq")[0]["mazmun"]["qadoq_saqlangan"] is True
    ctx2 = _ctx(cid="kt-qq2")
    r = _call("qaytarish_tekshir", {"tavsif": "linoleum", "nuqson_bor": False}, ctx2)
    assert r["qoida"] == "metraj" and ctx2.lead["keyingi_qadam"] == "malumot_berildi", r
    props = TOOLS[0]["function_declarations"][2]["parameters"]["properties"]
    assert "qadoq_saqlangan" in props


def test_nom_va_miqdor_ovozi():
    assert tools.nom_spoken('Кран шаровой 1/2"', "ru") == "Кран шаровой полдюйма"
    assert tools.nom_spoken("Kran 3/4''") == "Kran uch chorak dyuym"
    assert tools.nom_spoken('Mufta 1 1/4"') == "Mufta bir butun chorak dyuym"
    assert tools.nom_spoken("VVG 3x2.5 mm2") == "VVG uch ga ikki butun besh kvadrat millimetr"
    assert tools.nom_spoken("Кабель ВВГ 3х2.5 мм2", "ru") == "Кабель ВВГ три на два запятая пять квадратных миллиметра"
    assert tools.nom_spoken("Kabel VVG 3x2.5") == "Kabel VVG uch ga ikki butun besh"
    # o'zbekcha suhbat, name_uz yo'q — OX ning ruscha nomi lotinda (aralash yozuv yo'q)
    name = tools._name({"name": "Труба ППР 20мм PN20 белая"}, "uz")
    assert name == "Truba PPR yigirma millimetr PN yigirma belaya" and not re.search(r"[Ѐ-ӿ]", name), name
    assert tools._name({"name": "Труба ППР 20мм"}, "ru") == "Труба ППР двадцать миллиметров"
    assert tools.miqdor_spoken(3.25, "metr") == "uch butun yuzdan yigirma besh metr"
    assert tools.miqdor_spoken(3.25, "metr", "ru") == "три запятая двадцать пять метра"
    assert tools.miqdor_spoken(21, "dona", "ru") == "двадцать одна штука"
    assert tools.miqdor_spoken(22, "dona", "ru") == "двадцать две штуки"
    assert tools.miqdor_spoken(12.5, "metr") == "o'n ikki butun besh metr"


def test_yakunlash_eslatmasi_kumush_tooli():
    """Suhbat oxiridagi eslatma (VL_MAX_CALL_SECS - 75 s) Sun'ning lid_saqla tool'ini aytmaydi (C14)."""
    from sunop import vl_call
    assert vl_call.WRAP_UP_PROMPT == tools.WRAP_UP_PROMPT
    assert "lid_saqla" not in vl_call.WRAP_UP_PROMPT and "murojaat_saqla" in vl_call.WRAP_UP_PROMPT
