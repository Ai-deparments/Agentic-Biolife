"""Suhbat davomida CRM'ga operator kabi yozish (crm_live.py): maydonlar, Квал лид, pipeline holati,
Учрашув (lid -> сделка), yakuniy yozuv bilan dublikatsiz ishlash. Soxta Odoo (JSON-2, Odoo 19)."""

import asyncio

from sunop import crm_live, odoo_sync, tahlil
from sunop.odoo import Odoo
from tests import fake_odoo

HOLAT = "x_studio_selection_field_2nm_1jlotirc1"
MAQSAD = [["1.\tЭлектр тўловларини камайтириш?", "1.\tЭлектр тўловларини камайтириш?"],
          ["2.\tҚўшимча даромад топиш (давлатга сотиш)?", "2.\tҚўшимча даромад топиш (давлатга сотиш)?"],
          ["3.\tСвет узилишларидан сақланиш?", "3.\tСвет узилишларидан сақланиш?"]]
# getgreen.biznesim.uz dagi haqiqiy selection qiymatlari (fields_get, 2026-09-27)
SUN_FIELDS = {
    "x_studio_kval_lid": {"string": "Квал лид", "type": "boolean"},
    "x_studio_company_type": {"string": "Клиент тури", "type": "selection",
                              "selection": [["B2B", "B2B"], ["B2C", "B2C"], ["B2G", "B2G"],
                                            ["Gigawatt", "Zaryatniy stansiya"], ["GetGreen", "GetGreen"]]},
    "x_studio_maqsad_2": {"string": "Ўрнатиш мақсади", "type": "selection", "selection": MAQSAD},
    "x_studio_type_1": {"string": "Станция тури", "type": "selection",
                        "selection": [["On-Grid", "On-Grid"], ["Off-Grid", "Off-Grid"], ["Hybrid", "Hybrid"]]},
    "x_studio_birlik": {"string": "Ўлчов бирлик", "type": "selection", "selection": [["kVt", "kVt"], ["Sum", "So'm"]]},
    "x_studio_consumptionn": {"string": "Бир ойлик ток сарфи", "type": "float"},
    "x_studio_estimation": {"string": "Керакли қувват", "type": "float", "readonly": True},
    "x_studio_stansiya_kwt": {"string": "Тавсия қувват", "type": "integer"},
    "x_studio_where": {"string": "Ўрнатиладиган жойи", "type": "selection",
                       "selection": [["Томгами?", "Томга"], ["Ергами?", "Ерга"]]},
    "x_studio_when": {"string": "Ўрнатиш муддати", "type": "selection",
                      "selection": [["1-hafta", "1-hafta"], ["2-hafta", "2-hafta"], ["1-oy", "1-oy"],
                                    ["3-oy", "3-oy"], ["6-oy", "6-oy"], ["11-yil", "1-yil"]]},
    "x_studio_date_field_8km_1jloqfun6": {"string": "Ўчрашув куни", "type": "date"},
    "x_studio_selection_field_3cu_1jloqho34": {"string": "Ўчрашув жойи", "type": "selection",
                                               "selection": [["шоурум", "шоурум"], ["объект", "объект"]]},
    "x_studio_xudud": {"string": "Xudud", "type": "char"},
    HOLAT: {"string": "Pipeline status bar", "type": "selection",
            "selection": [["status1", "Янги лид"], ["status3", "Жараёнда"], ["status4", "1-6 ой"], ["Кп", "Кп"],
                          ["status5", "Шартнома"], ["status6", "Сервис"], ["Перезвон", "Перезвон"]]},
}
HOLAT_MAP = {"obyektga_chiqish": "status3", "uchrashuv": "status3", "hisob_kitob_yuborish": "Кп",
             "shartnoma": "status5", "qayta_qongiroq": "Перезвон", "b2g_menejer": "status3", "boshqa": "status3"}


def _setup():
    store = fake_odoo.Store((19, 0))
    store.lead_fields.update(SUN_FIELDS)
    store.data["utm.source"][2] = {"id": 2, "name": "База"}
    srv, url = fake_odoo.serve(store)
    odoo_sync.reset()
    odoo_sync._client = Odoo(url=url, db="getgreen", user="bot", key=fake_odoo.API_KEY, api="auto",
                             lang="ru_RU", timeout=5).connect()
    for mod in (crm_live, odoo_sync):
        mod.ODOO_HOLAT_MAYDONI = HOLAT
        mod.ODOO_HOLAT = HOLAT_MAP
        mod.ODOO_LID_TURI = "lead"
        mod.ODOO_MANBA = "База"
    odoo_sync.ODOO_BOSQICH = {k: "" for k in ("B2C", "B2B", "B2G", "NOANIQ")}
    odoo_sync.ODOO_MASUL = {k: "" for k in ("B2C", "B2B", "B2G", "NOANIQ")}
    crm_live.CRM_JONLI_INTERVAL = 0
    tahlil.SCHEMA = tahlil.SUN_SCHEMA          # KUMUSH: Odoo (Sun) maydonlari Sun tahlil sxemasi bilan birlashtiriladi
    return store, srv


def _teardown(srv):
    for mod in (crm_live, odoo_sync):
        mod.ODOO_HOLAT_MAYDONI = ""
        mod.ODOO_HOLAT = {}
        mod.ODOO_LID_TURI = "opportunity"
    tahlil.SCHEMA = tahlil.business.TAHLIL_SCHEMA
    srv.shutdown()


def test_operator_maydonlari():
    data = {"segment": "B2C", "maqsad": "tejash", "tizim": "hybrid", "oylik_tolov_som": 900000.0,
            "joy": "tom", "ornatish_muddati": "1-yil", "viloyat": "Samarqand", "tuman": "Urgut",
            "kerakli_quvvat_kvt": 8, "keyingi_qadam": "uchrashuv", "keyingi_qadam_sana": "2099-01-05",
            "uchrashuv_joyi": "shourum"}
    v = crm_live.operator_vals(SUN_FIELDS, data)
    assert v["x_studio_company_type"] == "B2C"
    assert v["x_studio_maqsad_2"] == MAQSAD[0][0]
    assert v["x_studio_type_1"] == "Hybrid"
    assert v["x_studio_birlik"] == "Sum" and v["x_studio_consumptionn"] == 900000.0
    assert v["x_studio_stansiya_kwt"] == 8
    assert "x_studio_estimation" not in v                       # CRM o'zi hisoblaydi (readonly)
    assert v["x_studio_where"] == "Томгами?" and v["x_studio_when"] == "11-yil"
    assert v["x_studio_xudud"] == "Samarqand, Urgut"
    assert v["x_studio_date_field_8km_1jloqfun6"] == "2099-01-05"
    assert v["x_studio_selection_field_3cu_1jloqho34"] == "шоурум"
    assert v["x_studio_kval_lid"] is True
    # ehtiyoj to'liq aniqlanmagan (sarf yo'q) yoki rad etdi — Квал лид qo'yilmaydi
    assert "x_studio_kval_lid" not in crm_live.operator_vals(SUN_FIELDS, {"segment": "B2C", "maqsad": "tejash"})
    assert "x_studio_kval_lid" not in crm_live.operator_vals(SUN_FIELDS, dict(data, keyingi_qadam="rad_etdi"))
    kvt = crm_live.operator_vals(SUN_FIELDS, {"oylik_kvtsoat": 3160, "maqsad": "sotish"})
    assert kvt["x_studio_birlik"] == "kVt" and kvt["x_studio_maqsad_2"].startswith("2.")


def test_pipeline_holati():
    ns = lambda cur, d, **kw: crm_live.next_status(cur, d, mapping=HOLAT_MAP, **kw)   # noqa: E731
    q = {"segment": "B2C", "maqsad": "tejash", "oylik_kvtsoat": 500, "keyingi_qadam": "boshqa"}
    assert ns(None, {"keyingi_qadam": "boshqa"}) is None                  # suhbat davom etmoqda
    assert ns(None, {"keyingi_qadam": "boshqa"}, final=True) == "status3"
    assert ns("status1", q) == "status3"                                   # ehtiyoj aniqlandi -> Жараёнда
    assert ns("status1", dict(q, ornatish_muddati="3-oy")) == "status4"    # 1-6 oy ichida
    assert ns("status5", {"keyingi_qadam": "obyektga_chiqish"}) is None    # orqaga qaytmaydi
    assert ns("status3", {"keyingi_qadam": "qayta_qongiroq"}) == "Перезвон"
    assert ns("status4", {"keyingi_qadam": "qayta_qongiroq"}) is None      # Перезвон faqat boshida
    assert ns("Перезвон", {"keyingi_qadam": "uchrashuv"}) == "status3"


def test_jonli_yozuv_va_uchrashuv():
    store, srv = _setup()
    analyses = iter([
        {"ism": "Anvar", "segment": "B2C", "keyingi_qadam": "boshqa"},
        {"ism": "Anvar", "segment": "B2C", "maqsad": "tejash", "oylik_tolov_som": 900000, "joy": "tom",
         "keyingi_qadam": "boshqa"},
    ])
    orig = crm_live.tahlil.analyze

    async def fake_analyze(client, rec):
        return next(analyses, None)

    crm_live.tahlil.analyze = fake_analyze
    logs = []
    try:
        async def scenario():
            crm = crm_live.LiveCRM(None, "call1", "in", "998901112233", log=logs.append)
            crm.enabled = True
            turns = [{"user_text": "Assalomu alaykum, Anvar bo'laman", "bot_text": "Xush kelibsiz"}]
            crm.on_turn(turns, {}, {})
            await crm.finish()
            lead = store.data["crm.lead"][crm.lead_id]
            assert lead["type"] == "lead" and lead["name"] == "Anvar (AI)" and lead["contact_name"] == "Anvar"
            assert lead["source_id"] == 2 and lead[HOLAT] == "status1"          # Источник: База, Янги лид
            assert "x_studio_kval_lid" not in lead
            turns.append({"user_text": "Oyiga 900 ming to'layman, tomga", "bot_text": "Tushunarli"})
            crm.on_turn(turns, {}, {})
            await crm.finish()
            lead = store.data["crm.lead"][crm.lead_id]
            assert lead["x_studio_kval_lid"] is True and lead[HOLAT] == "status3"
            assert lead["x_studio_consumptionn"] == 900000.0 and lead["x_studio_where"] == "Томгами?"
            # bot lid_saqla: uchrashuv kelishildi -> Учрашув tugmasi (сделка)
            tool = {"keyingi_qadam": "uchrashuv", "keyingi_qadam_sana": "2099-01-05", "uchrashuv_joyi": "shourum"}
            crm.on_save(turns, tool, {})
            await crm.finish()
            lead = store.data["crm.lead"][crm.lead_id]
            assert lead["type"] == "opportunity" and store.conversions == [crm.lead_id]
            assert lead["x_studio_selection_field_3cu_1jloqho34"] == "шоурум"
            assert store.last_context.get("active_ids") == [crm.lead_id]
            crm.stop()
            crm.on_turn(turns, tool, {})                                        # to'xtagach — yangi yozuv yo'q
            assert crm._task.done() or crm._task.cancelled()
            return crm.lead_id, tool

        lead_id, tool = asyncio.run(scenario())
        # yakuniy yozuv (tahlil.py): o'sha lid, dublikat yo'q, qayta konvertatsiya yo'q, holat orqaga ketmaydi
        n = len(store.data["crm.lead"])
        rec = {"id": "call1", "direction": "in", "phone": "998901112233", "lead_data": tool, "calc": {},
               "turns": [{"user_text": "ha", "bot_text": "xayr"}], "started_at": "2026-09-27T10:00:00+05:00",
               "duration_s": 60}
        data = {"ism": "Anvar", "segment": "B2C", "maqsad": "tejash", "oylik_tolov_som": 900000,
                "keyingi_qadam": "uchrashuv", "keyingi_qadam_sana": "2099-01-05", "xulosa": "x"}
        res = odoo_sync.push(rec, data, known_lead_id=lead_id)
        assert res["lead_id"] == lead_id and len(store.data["crm.lead"]) == n
        assert store.conversions == [lead_id]
        assert "x_studio_estimation" not in store.data["crm.lead"][lead_id]
    finally:
        crm_live.tahlil.analyze = orig
        _teardown(srv)


def test_yakuniy_yozuv_jonlisiz():
    """Jonli yozuv bo'lmasa ham (o'chiq/xato) yakuniy yozuv operator maydonlarini to'ldiradi va Учрашув bosadi."""
    store, srv = _setup()
    try:
        rec = {"id": "c9", "direction": "in", "phone": "998907776655", "calc": {},
               "lead_data": {"keyingi_qadam": "obyektga_chiqish"}, "turns": [{"user_text": "ha", "bot_text": "ok"}],
               "started_at": "2026-09-27T10:00:00+05:00", "duration_s": 90}
        data = {"ism": "Olim", "segment": "B2B", "maqsad": "sotish", "oylik_kvtsoat": 5000,
                "keyingi_qadam": "obyektga_chiqish", "xulosa": "x"}
        res = odoo_sync.push(rec, data)
        lead = store.data["crm.lead"][res["lead_id"]]
        assert lead["source_id"] == 2 and lead["x_studio_kval_lid"] is True
        assert lead["x_studio_selection_field_3cu_1jloqho34"] == "объект" and lead[HOLAT] == "status3"
        assert lead["type"] == "opportunity" and store.conversions == [res["lead_id"]]
    finally:
        _teardown(srv)


def test_paket_va_muddat():
    pk = [(10, 3), (15, 2), (20, 4), (25, 5), (40, 8), (50, 10), (60, 12), (100, 20)]
    assert crm_live.package_ceil(45, pk) == 50          # oyiga 5 mln -> 45 kVt kerak -> 50 kVt paket
    assert crm_live.package_ceil(50, pk) == 50 and crm_live.package_ceil(5, pk) == 10
    assert crm_live.package_ceil(130, pk) == 130         # paketdan katta — o'zi
    assert crm_live.package_ceil(45, []) == 45
    v = crm_live.operator_vals(SUN_FIELDS, {"kerakli_quvvat_kvt": 45}, {}, pk)
    assert v["x_studio_stansiya_kwt"] == 50
    # qo'shimcha daromad maqsadi — kattaroq variant paketi
    v = crm_live.operator_vals(SUN_FIELDS, {"maqsad": "sotish"}, {"kerakli_quvvat_kvt": 30, "tavsiya_quvvat_kvt": 45},
                               pk)
    assert v["x_studio_stansiya_kwt"] == 50
    ns = lambda cur, d: crm_live.next_status(cur, d, mapping=HOLAT_MAP)   # noqa: E731
    # "bahorda o'rnataman" (6-oy) — kval bo'lmasa ham, uchrashuv kelishilsa ham — "1-6 ой"
    assert ns("status1", {"ornatish_muddati": "6-oy", "keyingi_qadam": "boshqa"}) == "status4"
    assert ns("status1", {"ornatish_muddati": "3-oy", "keyingi_qadam": "uchrashuv"}) == "status4"
    assert ns("status1", {"ornatish_muddati": "1-yil", "keyingi_qadam": "uchrashuv"}) == "status3"
    assert ns("status1", {"ornatish_muddati": "1-oy", "keyingi_qadam": "rad_etdi"}) is None
    assert crm_live.round_price(3961920.47) == 4150000 and crm_live.round_price(3950000) == 4100000
    assert crm_live.round_price(3866217.64, ustama=0) == 3900000


def _kp_store(store):
    store.lead_fields.update({
        "x_studio_selection_field_1kr_1jltjm4pr": {"string": "Тариф", "type": "selection",
                                                   "selection": [["Премиум", "Премиум"], ["Стандарт", "Стандарт"],
                                                                 ["Бизнес", "Бизнес"]]},
        "x_studio_power": {"string": "Quvvat", "type": "many2one", "relation": "x_power"},
        "x_studio_panel_1": {"string": "Panel", "type": "many2one", "relation": "x_panel"},
        "x_studio_inverter": {"string": "Inverter", "type": "many2one", "relation": "x_panel"},
        "x_studio_konstruksiya": {"string": "Konstruksiya", "type": "many2one", "relation": "x_panel"},
        "x_studio_elektrika": {"string": "Elektrika", "type": "many2one", "relation": "x_panel"},
        "x_studio_1kw_uchun": {"string": "1 кВт учун белгиланган нарх", "type": "float", "readonly": True},
        "x_studio_1_": {"string": "1 кВт учун нарх", "type": "float"},
        "x_studio_float_field_46_1jmlc4p0b": {"string": "Умумий нарх", "type": "float"},
    })
    store.data["x_power"] = {i: {"id": i, "x_name": n} for i, n in ((3, "10"), (10, "50"), (12, "60"))}
    rows = [(6142, "Panel", "Jinko Solar Tiger Neo 2 620Вт"), (6300, "Panel", "Solar Space 620Вт"),
            (5995, "Inverter", "Sungrow"), (5904, "Inverter", "Deye"),
            (6037, "Konstruksiya", "Йигма 0гр."), (6016, "Konstruksiya", "Йигма 30гр."),
            (6099, "Konstruksiya", "Қора метал 0гр."), (5889, "Elektrika", "ЭЛЕКТР ПРЕМИУМ")]
    store.data["x_panel"] = {i: {"id": i, "x_name": n, "x_studio_type": t, "x_studio_power": 10} for i, t, n in rows}
    orig = store._apply

    def apply(model, rec, vals):                    # CRM hisoblaydi: komplekt tanlangach 1 kVt narx
        orig(model, rec, {k: v for k, v in vals.items()})
        if model == "crm.lead" and rec.get("x_studio_power") == 10 and rec.get("x_studio_panel_1"):
            rec["x_studio_1kw_uchun"] = 3795497.9 if rec["x_studio_panel_1"] == 6142 else 3500000.0
    store._apply = apply


def test_kp_narx():
    store, srv = _setup()
    _kp_store(store)
    odoo_sync._cache.clear()
    try:
        async def scenario():
            # KUMUSH: Sun'ning hisobla tool'i yo'q — КП (crm_live.LiveCRM.quote, o'zgarmagan) to'g'ridan-to'g'ri
            crm = crm_live.LiveCRM(None, "call7", "in", "998905554433", log=print)
            crm.enabled = True
            data = {"segment": "B2C", "oylik_kvtsoat": 5000}
            # 45 kVt kerak -> 50 kVt paket, Премиум (tarif aytilmagan)
            q = await crm.quote(45, "", data)
            assert q["paket_kvt"] == 50 and q["jami_som"] == 3950000 * 50, q
            lead = store.data["crm.lead"][crm.lead_id]
            assert lead["x_studio_selection_field_1kr_1jltjm4pr"] == "Премиум" and lead["x_studio_power"] == 10
            assert lead["x_studio_panel_1"] == 6142 and lead["x_studio_inverter"] == 5995
            assert lead["x_studio_konstruksiya"] == 6016 and lead["x_studio_elektrika"] == 5889
            assert lead["x_studio_1_"] == 3950000 and lead["x_studio_float_field_46_1jmlc4p0b"] == 197500000
            assert lead["x_studio_stansiya_kwt"] == 50 and lead["source_id"] == 2
            # Стандарт — Solar Space, Deye, Қора метал
            q = await crm.quote(45, "standart", data)
            lead = store.data["crm.lead"][crm.lead_id]
            assert lead["x_studio_panel_1"] == 6300 and lead["x_studio_inverter"] == 5904
            assert lead["x_studio_konstruksiya"] == 6099 and q["jami_som"] == 3650000 * 50
            # CRM o'chiq — narx yo'q
            crm.enabled = False
            assert await crm.quote(45, "", data) is None

        asyncio.run(scenario())
    finally:
        _teardown(srv)


def test_uchrashuv_zaxira_yoli():
    """Wizard umuman ishlamasa — crm.lead.convert_opportunity (wizard ichidagi o'sha metod)."""
    store, srv = _setup()
    store.wizard_broken = True
    try:
        cli = odoo_sync.client()
        lid = cli.create("crm.lead", {"name": "x", "type": "lead"})
        assert crm_live.convert_lead(cli, lid, log=lambda m: None)
        assert store.data["crm.lead"][lid]["type"] == "opportunity" and store.conversions == [lid]
    finally:
        _teardown(srv)


def test_arxivdagi_lid_qaytsa():
    """CRM create shu raqamdagi arxivdagi eski lidni qaytarsa — qayta faollashtiriladi."""
    store, srv = _setup()
    try:
        cli = odoo_sync.client()
        lid = cli.create("crm.lead", {"name": "eski", "type": "opportunity", "active": False})
        row = crm_live.ensure_active(cli, lid, log=lambda m: None)
        assert row["type"] == "opportunity" and store.data["crm.lead"][lid]["active"] is True
    finally:
        _teardown(srv)
