"""Odoo integratsiyasi soxta serverda: XML-RPC (Odoo 17) va JSON-2 (Odoo 19), lid yaratish/yangilash,
segment bosqichi, maxsus maydonlar, teglar, chatter, faoliyat, chiquvchi navbat uchun lidlar."""

from sunop import odoo_sync
from sunop.odoo import Odoo, OdooError
from tests import fake_odoo

REC = {"id": "c1", "direction": "in", "started_at": "2026-09-23T14:05:00+05:00", "duration_s": 245,
       "phone": "998901234567", "turns": [{"user_text": "Uyimga panel", "bot_text": "Juda yaxshi <b>!</b>"}]}
DATA = {"ism": "Anvar", "segment": "B2C", "viloyat": "Toshkent", "tuman": "Chilonzor", "tizim": "on-grid",
        "oylik_tolov_som": 4100000.0, "oylik_kvtsoat": 3160, "kerakli_quvvat_kvt": 30, "tavsiya_quvvat_kvt": 45,
        "yillik_qoshimcha_daromad_som": 23934600, "keyingi_qadam": "obyektga_chiqish",
        "keyingi_qadam_vaqti": "ertaga soat 15:00", "keyingi_qadam_sana": "2099-01-02", "xulosa": "Uy uchun 30 kVt",
        "sotuv_ehtimoli": 80, "etirozlar": ["qimmat"]}


def _setup(version=(17, 0), api="auto"):
    store = fake_odoo.Store(version)
    srv, url = fake_odoo.serve(store)
    odoo_sync.reset()
    odoo_sync._client = Odoo(url=url, db="getgreen", user="bot@sun.uz", key=fake_odoo.API_KEY, api=api,
                             lang="ru_RU", timeout=5).connect()
    odoo_sync.ODOO_BOSQICH = {"B2C": "Квалификация", "B2B": "B2B", "B2G": "3", "NOANIQ": ""}
    odoo_sync.ODOO_JAMOA = {"B2C": "", "B2B": "Корпоратив", "B2G": "", "NOANIQ": ""}
    odoo_sync.ODOO_MASUL = {"B2C": "", "B2B": "b2b@sun.uz", "B2G": "", "NOANIQ": ""}
    return store, srv


def test_ulanish_rejimlari():
    store, srv = _setup((17, 0))
    assert odoo_sync._client.mode == "xmlrpc" and odoo_sync._client.uid == 7
    srv.shutdown()
    store, srv = _setup((19, 0))
    assert odoo_sync._client.mode == "json2"
    srv.shutdown()
    bad = fake_odoo.Store((17, 0))
    srv, url = fake_odoo.serve(bad)
    try:
        Odoo(url=url, db="x", user="u", key="notogri", timeout=5).connect()
        raise AssertionError("noto'g'ri kalit qabul qilindi")
    except OdooError as e:
        assert "noto'g'ri" in str(e)
    srv.shutdown()


def _check_new_lead(store):
    leads = list(store.data["crm.lead"].values())
    assert len(leads) == 1
    lead = leads[0]
    assert lead["type"] == "opportunity" and lead["stage_id"] == 2          # B2C -> "Квалификация"
    assert lead["contact_name"] == "Anvar" and lead["phone"] == "+998 90 123 45 67"
    assert lead["x_studio_oylik_sarf"] == 3160 and lead["x_studio_kerakli_quvvat"] == 30
    assert lead["x_studio_tavsiya_quvvat"] == 45 and lead["x_studio_foyda"] == 23934600
    assert lead["x_studio_segment"] == "b2c" and "x_studio_hisob" not in lead   # readonly — yozilmaydi
    tags = {store.data["crm.tag"][t]["name"] for t in lead["tag_ids"]}
    assert tags == {"AI operator", "B2C", "On-Grid"}
    assert lead["priority"] == "3" and "Uy (B2C)" in lead["name"] and "30 kVt" in lead["name"]
    assert "Kerakli quvvat 30 kVt" in lead["description"].replace("kerakli", "Kerakli")
    msg = store.messages[-1]
    assert msg["res_id"] == lead["id"] and "Suhbat matni" in msg["body"] and "&lt;b&gt;" in msg["body"]
    acts = list(store.data["mail.activity"].values())
    assert len(acts) == 1 and acts[0]["activity_type_id"] == 2 and acts[0]["date_deadline"] == "2099-01-02"
    return lead


def test_yangi_lid_xmlrpc_odoo17():
    store, srv = _setup((17, 0))
    seen = []
    res = odoo_sync.push(REC, DATA, on_lead=seen.append)
    assert res["yangi"] and seen == [res["lead_id"]]
    lead = _check_new_lead(store)
    assert store.messages[-1].get("message_type") == "comment"
    # Shu raqamdan yana qo'ng'iroq — yangi lid emas, o'sha lid yangilanadi (B2B ga o'tadi)
    res2 = odoo_sync.push(dict(REC, id="c2"), dict(DATA, segment="B2B", kompaniya="Sun MChJ", lavozim="direktor"))
    assert not res2["yangi"] and res2["lead_id"] == lead["id"] and len(store.data["crm.lead"]) == 1
    lead = store.data["crm.lead"][lead["id"]]
    assert lead["stage_id"] == 3 and lead["team_id"] == 2 and lead["user_id"] == 2
    assert lead["partner_name"] == "Sun MChJ" and lead["description"].count("AI operator:") == 2
    # Yana B2C bo'lib qo'ng'iroq — bosqich orqaga (Квалификация) qaytmaydi, jamoa/mas'ul almashtirilmaydi
    odoo_sync.push(dict(REC, id="c3"), dict(DATA, segment="B2C"))
    assert store.data["crm.lead"][lead["id"]]["stage_id"] == 3 and store.data["crm.lead"][lead["id"]]["user_id"] == 2
    # Qayta urinish (lid ID ma'lum): tavsif, chatter va faoliyat ikki marta yozilmaydi
    n_msg, n_act = len(store.messages), len(store.data["mail.activity"])
    odoo_sync.push(dict(REC, id="c3"), dict(DATA, segment="B2C"), known_lead_id=lead["id"])
    assert len(store.messages) == n_msg and len(store.data["mail.activity"]) == n_act
    assert store.data["crm.lead"][lead["id"]]["description"].count("[AI:c3]") == 1
    srv.shutdown()


def test_yangi_lid_json2_odoo19():
    store, srv = _setup((19, 0))
    odoo_sync.push(REC, DATA)
    _check_new_lead(store)
    srv.shutdown()


def test_eski_odoo16_body_is_html_siz():
    store, srv = _setup((16, 0))
    odoo_sync.push(REC, DATA)
    assert store.messages and "body_is_html" not in store.messages[-1]
    srv.shutdown()


def test_maydon_avtomatik_ochirish():
    """ODOO_MAYDONLAR'da bo'sh qiymat ("") — shu kalit hech qanday maydonga avtomatik moslashtirilmaydi
    (bir xil nomli o'lik/noaniq maydon borida noto'g'ri joyga yozib qo'yishning oldi olinadi)."""
    fields = {"x_studio_oylik_sarf": {"string": "Ойлик сарф (кВт·соат)", "type": "float"},
              "x_studio_kerakli_quvvat": {"string": "Керакли қувват", "type": "float"}}
    old = odoo_sync.ODOO_MAYDONLAR
    try:
        odoo_sync.ODOO_MAYDONLAR = {}
        assert odoo_sync.custom_field_map(fields).get("oylik_kvtsoat") == "x_studio_oylik_sarf"   # odatdagi holat
        odoo_sync.ODOO_MAYDONLAR = {"oylik_kvtsoat": ""}
        mapping = odoo_sync.custom_field_map(fields)
        assert "oylik_kvtsoat" not in mapping and mapping.get("kerakli_quvvat_kvt") == "x_studio_kerakli_quvvat"
    finally:
        odoo_sync.ODOO_MAYDONLAR = old


def test_pipeline_holat_maydoni():
    """ODOO_HOLAT_MAYDONI/ODOO_HOLAT: ba'zi Odoo'larda Kanban ustuni crm.stage emas, alohida selection maydon
    (Sun-Hightech'da shunday — 'Pipeline status bar')."""
    store, srv = _setup((17, 0))
    odoo_sync.ODOO_HOLAT_MAYDONI = "x_studio_holat"
    odoo_sync.ODOO_HOLAT = {"obyektga_chiqish": "status3", "shartnoma": "status5"}
    try:
        res = odoo_sync.push(REC, DATA)               # DATA: keyingi_qadam = obyektga_chiqish
        lead = store.data["crm.lead"][res["lead_id"]]
        assert lead["x_studio_holat"] == "status3"
        odoo_sync.push(dict(REC, id="c2"), dict(DATA, keyingi_qadam="shartnoma"), known_lead_id=res["lead_id"])
        assert store.data["crm.lead"][res["lead_id"]]["x_studio_holat"] == "status5"
        # keyingi_qadam ODOO_HOLAT'da yo'q (masalan rad_etdi) — maydonga tegilmaydi
        odoo_sync.push(dict(REC, id="c3"), dict(DATA, keyingi_qadam="rad_etdi"), known_lead_id=res["lead_id"])
        assert store.data["crm.lead"][res["lead_id"]]["x_studio_holat"] == "status5"
    finally:
        odoo_sync.ODOO_HOLAT_MAYDONI = ""
        odoo_sync.ODOO_HOLAT = {}
    srv.shutdown()


def test_chiquvchi_lid_va_navbat():
    store, srv = _setup((17, 0))
    ids = store.create("crm.lead", [
        {"name": "Сайт: заявка", "contact_name": "Bobur Aliyev", "phone": "+998 93 111 22 33", "stage_id": 1,
         "tag_ids": [(4, 1)], "description": "<p>Panel narxi kerak</p>", "source_id": 1},
        {"name": "Eski", "contact_name": "X", "phone": "+998 93 000 00 00", "stage_id": 2},
        {"name": "Raqamsiz", "stage_id": 1},
        {"name": "Kiruvchida gaplashilgan", "phone": "+998 93 444 55 66", "stage_id": 1},
    ])
    ai_tag = store.create("crm.tag", [{"name": "AI operator"}])[0]
    store.write("crm.lead", [ids[3]], {"tag_ids": [(4, ai_tag)]})
    odoo_sync.ODOO_CHIQUVCHI_BOSQICH = "Новый"
    try:
        leads = odoo_sync.leads_to_call()
        assert [x["lead_id"] for x in leads] == [ids[0]]
        ctx = leads[0]["context"]
        assert leads[0]["phone"] == "931112233" and ctx["ism"] == "Bobur" and ctx["izoh"] == "Panel narxi kerak"
        assert ctx["manba"] == "Instagram"
        assert odoo_sync.lead_callable(ids[0]) and not odoo_sync.lead_callable(ids[3])
        store.write("crm.lead", [ids[0]], {"stage_id": 2})          # menejer o'zi ko'chirdi — endi terilmaydi
        assert not odoo_sync.lead_callable(ids[0])
        store.write("crm.lead", [ids[0]], {"stage_id": 1})
        # Suhbat bo'ldi -> lid yangilanadi, "qo'ng'iroq qilindi" tegi -> navbatga qayta tushmaydi
        odoo_sync.push(dict(REC, direction="out", lead_id=ids[0], phone="931112233"), DATA)
        assert odoo_sync.leads_to_call() == []
        tags = {store.data["crm.tag"][t]["name"] for t in store.data["crm.lead"][ids[0]]["tag_ids"]}
        assert "AI qo'ng'iroq qilindi" in tags
        odoo_sync.mark_called(ids[1], "3 marta javob bermadi", unanswered=True)
        assert store.messages[-1]["res_id"] == ids[1]
    finally:
        odoo_sync.ODOO_CHIQUVCHI_BOSQICH = ""
    assert odoo_sync.leads_to_call() == []          # filtr yo'q — hech kimga qo'ng'iroq qilinmaydi
    srv.shutdown()


def test_ulanish_xatosi():
    try:
        Odoo(url="http://127.0.0.1:9", key="k", user="u", db="d", timeout=2).connect()
        raise AssertionError("xato kutilgan edi")
    except OdooError as e:
        assert "ulanib bo'lmadi" in str(e)


def test_odoo_tekshir_chiqishi():
    """odoo_tekshir.py (1_SOZLASH natija fayli): bosqich + lid soni, jamoa, foydalanuvchi, teg, maydonlar."""
    import contextlib
    import io

    import odoo_tekshir
    for ver in ((17, 0), (19, 0)):
        store, srv = _setup(ver)
        store.data["crm.lead"][5] = {"id": 5, "name": "Zayavka", "stage_id": 1, "active": True}
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                odoo_tekshir.main([], cli=odoo_sync._client)
        finally:
            srv.shutdown()
        out = buf.getvalue()
        assert "Ulandi" in out and f"Odoo {ver[0]}.0" in out, out
        assert "Новый" in out and "lidlar: 1" in out and "Квалификация" in out and "lidlar: 0" in out, out
        assert "Menejer B2B" in out and "Сайт (1)" in out and "Корпоратив" in out, out
        assert "x_studio_oylik_sarf" in out and "oylik_kvtsoat" in out and "o'qib bo'lmadi" not in out, out
