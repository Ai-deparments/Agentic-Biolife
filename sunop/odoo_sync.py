"""
Qo'ng'iroq natijasini Odoo CRM'ga yozish va chiquvchi qo'ng'iroq uchun lidlarni olish.

push(): lidni topadi (chiquvchida — o'sha lid, kiruvchida — shu raqamli ochiq lid) yoki yangisini yaratadi,
  segment bo'yicha bosqich/jamoa/mas'ulga o'tkazadi, teglar qo'yadi, maxsus maydonlarni to'ldiradi (masalan
  "Ойлик сарф", "Керакли қувват" — nomidan avtomatik topiladi), chatter'ga xulosa va suhbat matnini yozadi,
  keyingi qadam uchun menejerga faoliyat (activity) qo'yadi.
leads_to_call(): sun_dialer.py uchun — belgilangan bosqich/tegdagi yangi lidlar.
Odoo ishlamasa xato ko'tariladi — tahlil.py keyinroq qayta urinadi (jurnalda odoo_status).
"""

import html
import re
import threading
from datetime import date, datetime, timedelta, timezone

from . import business as B
from .config import (
    ODOO_API_KEY, ODOO_BOSQICH, ODOO_BOSQICH_YANGILASH, ODOO_CHIQUVCHI_BOSQICH, ODOO_CHIQUVCHI_KUN,
    ODOO_CHIQUVCHI_TEG, ODOO_FAOLIYAT, ODOO_HOLAT, ODOO_HOLAT_MAYDONI, ODOO_JAMOA, ODOO_JAVOBSIZ_BOSQICH,
    ODOO_LID_TURI, ODOO_MANBA, ODOO_MASUL, ODOO_MAYDONLAR, ODOO_SUHBAT_MATNI,
    ODOO_TEG, ODOO_TEG_QONGIROQ_QILINDI, ODOO_TEG_SEGMENT, ODOO_URL,
)
from .odoo import Odoo, OdooError
from .text_utils import local9, phone_pretty

_lock = threading.RLock()
_client: Odoo | None = None
_cache: dict = {}

STEP_LABELS = {
    "obyektga_chiqish": "Obyektga bepul chiqish (o'lchov, 3D chizma)",
    "uchrashuv": "Menejer bilan uchrashuv",
    "qayta_qongiroq": "Qayta qo'ng'iroq",
    "hisob_kitob_yuborish": "Hisob-kitob / tijorat taklifini yuborish",
    "shartnoma": "Shartnoma tayyorlash",
    "b2g_menejer": "Davlat yo'nalishi menejeri bog'lanadi",
    "rad_etdi": "Rad etdi",
    "notogri_raqam": "Noto'g'ri raqam / so'rov qoldirmagan",
    "boshqa": "Boshqa",
}
ACTIVITY_STEPS = {"obyektga_chiqish", "uchrashuv", "qayta_qongiroq", "hisob_kitob_yuborish", "shartnoma",
                  "b2g_menejer"}
MEETING_STEPS = {"obyektga_chiqish", "uchrashuv"}
LEAD_READ = ["id", "name", "contact_name", "partner_name", "phone", "stage_id", "team_id", "user_id", "description"]

# Maxsus (x_...) maydonlarni nomi (label) bo'yicha avtomatik topish. Tartib muhim: aniqrog'i oldin.
AUTO_LABELS = [
    ("tavsiya_quvvat_kvt", ["тавсия қувват", "tavsiya quvvat", "рекомендуем"]),
    ("kerakli_quvvat_kvt", ["керакли қувват", "kerakli quvvat", "необходим", "требуем"]),
    ("yillik_qoshimcha_daromad_som", ["қўшимча фойда", "qo'shimcha foyda", "қўшимча даромад", "qo'shimcha daromad",
                                      "дополнительн"]),
    ("oylik_tolov_som", ["ойлик тўлов", "oylik to'lov", "тўлов сумма", "сумма оплат", "ежемесячн"]),
    ("oylik_kvtsoat", ["ойлик сарф", "oylik sarf", "истеъмол", "iste'mol", "расход", "потреблени"]),
    ("segment", ["сегмент", "segment", "соҳа", "soha", "сфера", "тип клиента", "mijoz turi"]),
    ("tizim", ["тизим", "tizim", "тип станц", "тип систем"]),
    ("tarif", ["тариф", "tarif", "комплектац"]),
    ("viloyat", ["вилоят", "viloyat", "регион", "област"]),
    ("tuman", ["туман", "tuman", "район"]),
    ("manba", ["манба", "manba", "откуда узнал", "қаердан"]),
    ("oldin_ornatgan", ["аввал ўрнат", "oldin o'rnat", "ранее установ"]),
    ("keyingi_qadam_vaqti", ["учрашув", "uchrashuv", "встреч"]),
]


def configured() -> bool:
    return bool(ODOO_URL and ODOO_API_KEY)


def client() -> Odoo:
    global _client
    with _lock:
        if _client is None:
            _client = Odoo().connect()
        return _client


def reset() -> None:
    global _client
    with _lock:
        _client = None
        _cache.clear()


def _norm(text: str) -> str:
    return re.sub(r"[ʻʼ‘’`´]", "'", (text or "").lower()).strip()


def lead_fields(cli: Odoo) -> dict:
    key = "fields"
    if key not in _cache:
        _cache[key] = cli.fields_get("crm.lead", ["string", "type", "readonly", "selection", "relation", "store"])
    return _cache[key]


def resolve(cli: Odoo, model: str, value, extra_domain: list | None = None) -> int | None:
    """Nom yoki ID -> ID. Nom avval aniq (=ilike), keyin qisman (ilike) qidiriladi."""
    if value in (None, "", 0):
        return None
    if isinstance(value, int) or str(value).strip().isdigit():
        return int(value)
    ck = ("id", model, str(value), str(extra_domain))
    if ck in _cache:
        return _cache[ck]
    name = str(value).strip()
    field = "login" if model == "res.users" and "@" in name else "name"
    found = None
    for op in ("=ilike", "ilike"):
        rows = cli.search_read(model, [(field, op, name)] + (extra_domain or []), ["id"], limit=1)
        if rows:
            found = rows[0]["id"]
            break
    _cache[ck] = found
    return found


def tag_id(cli: Odoo, name: str, create: bool = True) -> int | None:
    if not name:
        return None
    tid = resolve(cli, "crm.tag", name)
    if tid or not create:
        return tid
    try:
        tid = cli.create("crm.tag", {"name": name})
    except OdooError as e:                  # teg yaratishga huquq bo'lmasa — tegsiz davom etamiz
        print(f"  [ODOO] teg yaratilmadi ({name}): {e}", flush=True)
        return None
    _cache[("id", "crm.tag", name, "None")] = tid
    return tid


def custom_field_map(fields: dict) -> dict:
    """Bizning ma'lumot kaliti -> Odoo maydoni. Qo'lda (ODOO_MAYDONLAR) + avtomatik (x_ maydonlar nomidan).
    ODOO_MAYDONLAR'da bo'sh qiymat ("") — shu kalitni avtomatik moslashtirmaslik (masalan bir xil nomli bir
    nechta noaniq/o'lik maydon bo'lsa, noto'g'ri joyga yozib qo'yishdan ko'ra umuman yozilmagani afzal)."""
    mapping = {k: v for k, v in ODOO_MAYDONLAR.items() if v and v in fields}
    skip = {k for k, v in ODOO_MAYDONLAR.items() if not v}
    used = set(mapping.values())
    for key, labels in AUTO_LABELS:
        if key in mapping or key in skip:
            continue
        for fname, meta in fields.items():
            if not fname.startswith("x_") or fname in used or meta.get("readonly"):
                continue
            if meta.get("type") in ("one2many", "many2many", "binary"):
                continue
            label = _norm(meta.get("string", ""))
            if any(_norm(lbl) in label for lbl in labels):
                mapping[key] = fname
                used.add(fname)
                break
    return mapping


def _convert(cli: Odoo, meta: dict, value):
    """Qiymatni maydon turiga moslash. Mos kelmasa — None (yozilmaydi)."""
    t = meta.get("type")
    if value in (None, ""):
        return None
    if t in ("integer",):
        try:
            return int(round(float(value)))
        except (TypeError, ValueError):
            return None
    if t in ("float", "monetary"):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if t == "boolean":
        return _norm(str(value)) not in ("yo'q", "yoq", "no", "false", "0", "нет")
    if t == "selection":
        v = _norm(str(value))
        for key, label in meta.get("selection") or []:
            if v in (_norm(str(key)), _norm(str(label))) or v in _norm(str(label)) or _norm(str(key)) in v:
                return key
        return None
    if t == "many2one":
        rel = meta.get("relation")
        if not rel:
            return None
        try:
            found = cli.name_search(rel, str(value), 1)
        except OdooError:
            return None
        return found[0][0] if found else None
    if t == "date":
        return str(value)[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", str(value)) else None
    if t in ("char", "text", "html"):
        return str(value)
    return None


def _fmt_num(x) -> str:
    try:
        return f"{int(round(float(x))):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(x)


def summary_lines(rec: dict, data: dict) -> list[str]:
    """Lid tavsifi va chatter uchun qisqa, o'qilishi oson qatorlar (o'zbekcha)."""
    direction = "chiquvchi" if rec.get("direction") == "out" else "kiruvchi"
    mins = max(1, round(float(rec.get("duration_s") or 0) / 60))
    started = (rec.get("started_at") or "")[:16].replace("T", " ")
    seg = B.SEGMENTS.get(data.get("segment", ""), data.get("segment") or "aniqlanmadi")
    lines = [f"AI operator: {direction} qo'ng'iroq, {started}, ~{mins} daq."]
    if data.get("xulosa"):
        lines.append(f"Xulosa: {data['xulosa']}")
    place = ", ".join(x for x in (data.get("viloyat"), data.get("tuman")) if x)
    lines.append(" | ".join(x for x in (f"Segment: {seg}", f"Joy: {place}" if place else "",
                                        f"Manba: {data['manba']}" if data.get("manba") else "") if x))
    if data.get("kompaniya") or data.get("lavozim"):
        lines.append(" | ".join(x for x in (f"Kompaniya: {data.get('kompaniya', '')}" if data.get("kompaniya") else "",
                                            f"Lavozim: {data['lavozim']}" if data.get("lavozim") else "") if x))
    sys_line = " | ".join(x for x in (
        f"Maqsad: {data['maqsad']}" if data.get("maqsad") else "",
        f"Tizim: {data['tizim']}" if data.get("tizim") else "",
        f"Tarif: {data['tarif']}" if data.get("tarif") else "",
        f"Oldin o'rnatgan: {data['oldin_ornatgan']}" if data.get("oldin_ornatgan") else "") if x)
    if sys_line:
        lines.append(sys_line)
    if data.get("oylik_kvtsoat") or data.get("oylik_tolov_som"):
        need = f"Oylik iste'mol: {_fmt_num(data['oylik_kvtsoat'])} kVt*soat" if data.get("oylik_kvtsoat") else \
            "Oylik iste'mol: —"
        if data.get("oylik_tolov_som"):
            need += f" (to'lov {_fmt_num(data['oylik_tolov_som'])} so'm)"
        if data.get("kerakli_quvvat_kvt"):
            need += f" -> kerakli quvvat {_fmt_num(data['kerakli_quvvat_kvt'])} kVt"
        lines.append(need)
    if data.get("tavsiya_quvvat_kvt") and data.get("yillik_qoshimcha_daromad_som"):
        lines.append(f"Qo'shimcha daromad varianti: {_fmt_num(data['tavsiya_quvvat_kvt'])} kVt, "
                     f"~{_fmt_num(data['yillik_qoshimcha_daromad_som'])} so'm/yil")
    plan = " | ".join(x for x in (f"O'rnatish: {data['ornatish_vaqti']}" if data.get("ornatish_vaqti") else "",
                                  f"To'lov: {data['tolov_usuli']}" if data.get("tolov_usuli") else "",
                                  f"B2G platforma: {data['b2g_platforma']}" if data.get("b2g_platforma") else "")
                     if x)
    if plan:
        lines.append(plan)
    step = data.get("keyingi_qadam")
    if step:
        when = " — ".join(x for x in (data.get("keyingi_qadam_vaqti"), data.get("keyingi_qadam_sana")) if x)
        lines.append(f"Keyingi qadam: {STEP_LABELS.get(step, step)}" + (f" ({when})" if when else ""))
    if data.get("etirozlar"):
        lines.append("E'tirozlar: " + "; ".join(data["etirozlar"]))
    if data.get("izoh"):
        lines.append(f"Izoh: {data['izoh']}")
    if data.get("sotuv_ehtimoli") is not None:
        lines.append(f"Sotuv ehtimoli (AI): {data['sotuv_ehtimoli']}%"
                     + (f", qiziqish: {data['qiziqish']}" if data.get("qiziqish") else ""))
    return [ln for ln in lines if ln]


def _html(lines: list[str]) -> str:
    return "".join(f"<p>{html.escape(ln)}</p>" for ln in lines)


def transcript_html(turns: list[dict]) -> str:
    out = []
    for t in turns or []:
        if t.get("user_text"):
            out.append(f"<b>Mijoz:</b> {html.escape(t['user_text'])}")
        if t.get("bot_text"):
            out.append(f"<b>Operator:</b> {html.escape(t['bot_text'])}")
    return "<br/>".join(out)


def find_lead_by_phone(cli: Odoo, phone: str) -> dict | None:
    l9 = local9(phone)
    if not l9:
        return None
    fields = lead_fields(cli)
    spaced = f"{l9[:2]} {l9[2:5]} {l9[5:7]} {l9[7:]}"
    conds = [("phone", "ilike", l9), ("phone", "ilike", spaced)]
    if "phone_sanitized" in fields:
        conds.append(("phone_sanitized", "ilike", l9))
    if "mobile" in fields:
        conds += [("mobile", "ilike", l9), ("mobile", "ilike", spaced)]
    domain = ["|"] * (len(conds) - 1) + conds + [("active", "=", True), ("stage_id.is_won", "=", False)]
    rows = cli.search_read("crm.lead", domain, LEAD_READ, limit=1, order="create_date desc")
    return rows[0] if rows else None


def _deadline(data: dict) -> str:
    s = data.get("keyingi_qadam_sana") or ""
    try:
        d = date.fromisoformat(s)
        if d >= B.now_tashkent().date():
            return d.isoformat()
    except ValueError:
        pass
    d = B.now_tashkent().date() + timedelta(days=1)
    if d.weekday() == 6:                     # yakshanba -> dushanba
        d += timedelta(days=1)
    return d.isoformat()


def schedule_activity(cli: Odoo, lead_id: int, data: dict, user_id: int | None, token: str = "") -> int | None:
    """Menejerga faoliyat (activity). Huquq yetmasa yoki xato bo'lsa — lid baribir yozilgan, faqat log."""
    if data.get("keyingi_qadam") not in ACTIVITY_STEPS:
        return None
    try:
        return _schedule_activity(cli, lead_id, data, user_id, token)
    except OdooError as e:
        print(f"  [ODOO] faoliyat qo'yilmadi (lid {lead_id}): {e}", flush=True)
        return None


def _schedule_activity(cli: Odoo, lead_id: int, data: dict, user_id: int | None, token: str = "") -> int | None:
    step = data.get("keyingi_qadam")
    model_id = _cache.get("crm.lead.model_id")
    if model_id is None:
        rows = cli.search_read("ir.model", [("model", "=", "crm.lead")], ["id"], limit=1)
        model_id = _cache["crm.lead.model_id"] = rows[0]["id"] if rows else None
    if not model_id:
        return None
    category = "meeting" if step in MEETING_STEPS else "phonecall"
    type_key = ("activity_type", category)
    if type_key not in _cache:
        rows = []
        for dom in ([("category", "=", category), "|", ("res_model", "=", False), ("res_model", "=", "crm.lead")],
                    [("category", "=", category)],
                    ["|", ("res_model", "=", False), ("res_model", "=", "crm.lead")], []):
            try:
                rows = cli.search_read("mail.activity.type", dom, ["id"], limit=1)
            except OdooError:
                rows = []
            if rows:
                break
        _cache[type_key] = rows[0]["id"] if rows else None
    when = data.get("keyingi_qadam_vaqti") or ""
    vals = {"res_model_id": model_id, "res_id": lead_id, "activity_type_id": _cache[type_key],
            "summary": f"AI: {STEP_LABELS.get(step, step)}" + (f" — {when}" if when else "") + (f" {token}" if token
                                                                                                 else ""),
            "note": _html([ln for ln in (data.get("xulosa"), f"Kelishilgan vaqt: {when}" if when else "") if ln]),
            "date_deadline": _deadline(data)}
    if user_id:
        vals["user_id"] = user_id
    if not vals["activity_type_id"]:
        vals.pop("activity_type_id")
    return cli.create("mail.activity", vals)


def _m2o_id(v) -> int | None:
    if isinstance(v, (list, tuple)) and v:
        return int(v[0])
    return int(v) if isinstance(v, int) and v else None


def _stage_forward(cli: Odoo, existing: dict, target: int) -> bool:
    """Mavjud lid faqat oldinga siljiydi (menejer ilgari surgan lid orqaga qaytmasin); yutilgan lidga tegilmaydi."""
    cur = _m2o_id(existing.get("stage_id"))
    if not cur:
        return True
    if cur == target:
        return False
    rows = cli.search_read("crm.stage", [("id", "in", [cur, target])], ["id", "sequence", "is_won"])
    by_id = {r["id"]: r for r in rows}
    if by_id.get(cur, {}).get("is_won"):
        return False
    return (by_id.get(target, {}).get("sequence") or 0) > (by_id.get(cur, {}).get("sequence") or 0)


def _already(cli: Odoo, model: str, lead_id: int, field: str, token: str) -> bool:
    """Qayta urinish: bu qo'ng'iroqning yozuvi (token) Odoo'da allaqachon bormi."""
    try:
        return bool(cli.search_read(model, [("res_model" if model == "mail.activity" else "model", "=", "crm.lead"),
                                            ("res_id", "=", lead_id), (field, "ilike", token)], ["id"], limit=1))
    except OdooError:
        return False


def _priority(p) -> str | None:
    try:
        p = int(p)
    except (TypeError, ValueError):
        return None
    return "3" if p >= 75 else "2" if p >= 50 else "1" if p >= 25 else "0"


def push(rec: dict, data: dict, known_lead_id: int | None = None, on_lead=None) -> dict:
    """Bitta qo'ng'iroqni Odoo'ga yozadi. on_lead(lead_id) — lid yaratilishi bilan (qayta urinishda dublikat bo'lmasin)."""
    with _lock:
        cli = client()
        fields = lead_fields(cli)
        seg = data.get("segment") if data.get("segment") in ("B2C", "B2B", "B2G") else "NOANIQ"
        lead_id = known_lead_id or rec.get("lead_id")
        existing = None
        if lead_id:
            rows = cli.read("crm.lead", [int(lead_id)], LEAD_READ)
            existing = rows[0] if rows else None
            if not existing:
                lead_id = None
        if not lead_id and rec.get("phone"):
            existing = find_lead_by_phone(cli, rec["phone"])
            lead_id = existing["id"] if existing else None

        token = f"[AI:{str(rec.get('id', ''))[:8]}]"
        lines = summary_lines(rec, data)
        lines[0] = f"{lines[0]} {token}"
        vals: dict = {}
        from . import crm_live                          # (aylanma import bo'lmasin)
        op_mode = crm_live.has_operator_fields(fields)
        cur_holat, cur_type = None, (existing or {}).get("type")
        if existing:
            extra = [f for f in ("type", ODOO_HOLAT_MAYDONI) if f and f in fields]
            row = (cli.read("crm.lead", [existing["id"]], extra) or [{}])[0] if extra else {}
            cur_holat, cur_type = row.get(ODOO_HOLAT_MAYDONI) if ODOO_HOLAT_MAYDONI else None, row.get("type")
        if not existing:
            title_bits = [B.SEGMENTS.get(seg, ""), data.get("tizim", ""),
                          f"{_fmt_num(data['kerakli_quvvat_kvt'])} kVt" if data.get("kerakli_quvvat_kvt") else "",
                          data.get("viloyat", "")]
            vals["name"] = "AI qo'ng'iroq: " + (", ".join(x for x in title_bits if x) or phone_pretty(
                rec.get("phone", "")) or "yangi mijoz")
            if "type" in fields:
                vals["type"] = cur_type = "lead" if ODOO_LID_TURI == "lead" else "opportunity"
            if ODOO_MANBA and "source_id" in fields:
                src = resolve(cli, "utm.source", ODOO_MANBA)
                if src:
                    vals["source_id"] = src
        if data.get("ism") and not (existing or {}).get("contact_name"):
            vals["contact_name"] = data["ism"]
        if data.get("kompaniya") and not (existing or {}).get("partner_name"):
            vals["partner_name"] = data["kompaniya"]
        if data.get("lavozim") and "function" in fields:
            vals["function"] = data["lavozim"]
        phone = data.get("telefon") or rec.get("phone") or ""
        if phone and not (existing or {}).get("phone"):
            vals["phone"] = phone_pretty(phone)
        city = ", ".join(x for x in (data.get("viloyat"), data.get("tuman")) if x)
        if city and "city" in fields and not existing:
            vals["city"] = city
        prio = _priority(data.get("sotuv_ehtimoli"))
        if prio and "priority" in fields:
            vals["priority"] = prio
        stage = resolve(cli, "crm.stage", ODOO_BOSQICH.get(seg) or ODOO_BOSQICH.get("NOANIQ"))
        if stage and (not existing or (ODOO_BOSQICH_YANGILASH and _stage_forward(cli, existing, stage))):
            vals["stage_id"] = stage
        team = resolve(cli, "crm.team", ODOO_JAMOA.get(seg) or ODOO_JAMOA.get("NOANIQ"))
        if team and not (existing or {}).get("team_id"):
            vals["team_id"] = team
        user = resolve(cli, "res.users", ODOO_MASUL.get(seg) or ODOO_MASUL.get("NOANIQ"))
        if user and not (existing or {}).get("user_id"):
            vals["user_id"] = user
        user = user or _m2o_id((existing or {}).get("user_id"))
        # Operator maydonlari (Квал лид, ФИЛЬТЕРЛАШ, ОБЪЕКТ МАЪЛУМОТ) — suhbat davomida crm_live ham yozadi
        op_vals = (crm_live.operator_vals(fields, data, rec.get("calc") or {}, crm_live.packages(cli))
                   if op_mode else {})
        vals.update(op_vals)
        # Maxsus maydonlar ("Ойлик сарф", "Керакли қувват" ...)
        for key, fname in custom_field_map(fields).items():
            if key in ("segment",) and seg == "NOANIQ":
                continue
            if op_mode and (key in crm_live.OPERATOR_KEYS or fname in set(crm_live.FIELDS.values())):
                continue
            v = _convert(cli, fields[fname], data.get(key))
            if v is not None:
                vals[fname] = v
        # Pipeline "holati" (ba'zi Odoo'larda Kanban ustuni crm.stage emas, alohida maydon)
        if ODOO_HOLAT_MAYDONI and ODOO_HOLAT_MAYDONI in fields:
            holat = crm_live.next_status(cur_holat if existing else None, data, final=True, mapping=ODOO_HOLAT)
            if holat:
                vals[ODOO_HOLAT_MAYDONI] = holat
            elif not existing and op_mode:
                vals[ODOO_HOLAT_MAYDONI] = "status1"
        # Tavsif (description): mavjudiga qo'shiladi
        desc_meta = fields.get("description", {})
        if desc_meta and not desc_meta.get("readonly"):
            block = _html(lines) if desc_meta.get("type") == "html" else "\n".join(lines)
            old = (existing or {}).get("description") or ""
            if token not in old:
                sep = "<hr/>" if desc_meta.get("type") == "html" else "\n\n"
                vals["description"] = (old + sep + block) if old and old not in ("<p><br></p>",) else block
        tags = [tag_id(cli, ODOO_TEG)] if ODOO_TEG else []
        if ODOO_TEG_SEGMENT:
            if seg in ("B2C", "B2B", "B2G"):
                tags.append(tag_id(cli, seg))
            if data.get("tizim") in ("on-grid", "hybrid", "off-grid"):
                tags.append(tag_id(cli, {"on-grid": "On-Grid", "hybrid": "Hybrid", "off-grid": "Off-Grid"}[
                    data["tizim"]]))
        if rec.get("direction") == "out" and ODOO_TEG_QONGIROQ_QILINDI:
            tags.append(tag_id(cli, ODOO_TEG_QONGIROQ_QILINDI))
        tags = [t for t in tags if t]
        if tags and "tag_ids" in fields:
            vals["tag_ids"] = [(4, t) for t in tags]

        created = False
        if existing:
            lead_id = existing["id"]
            if on_lead:
                on_lead(lead_id)
            if vals:
                cli.write("crm.lead", [lead_id], vals)
        else:
            lead_id = cli.create("crm.lead", vals)
            created = True
            row = crm_live.ensure_active(cli, lead_id, lambda m: print(f"  {m}", flush=True))
            cur_type = row.get("type") or cur_type
            if on_lead:
                on_lead(lead_id)

        # Учрашув kelishilgan (bot lid_saqla'da saqlagan) — lid hali "lead" bo'lsa, сделкага (Сотув бўлими)
        if (op_mode and cur_type == "lead"
                and (rec.get("lead_data") or {}).get("keyingi_qadam") in crm_live.MEETING):
            crm_live.convert_lead(cli, lead_id, lambda m: print(f"  {m}", flush=True))

        retry = bool(known_lead_id)
        body = _html(lines)
        if ODOO_SUHBAT_MATNI and rec.get("turns"):
            body += "<p><b>Suhbat matni</b></p><p>" + transcript_html(rec["turns"]) + "</p>"
        if not (retry and _already(cli, "mail.message", lead_id, "body", token)):
            try:
                cli.message_post("crm.lead", lead_id, body)
            except OdooError as e:
                print(f"  [ODOO] chatter'ga yozilmadi (lid {lead_id}): {e}", flush=True)
        activity = None
        if ODOO_FAOLIYAT and not (retry and _already(cli, "mail.activity", lead_id, "summary", token)):
            activity = schedule_activity(cli, lead_id, data, user, token)
        return {"lead_id": lead_id, "yangi": created, "activity_id": activity,
                "bosqich": vals.get("stage_id"), "maydonlar": [k for k in vals if k.startswith("x_")]}


def _plain(text: str, limit: int = 300) -> str:
    t = re.sub(r"<[^>]+>", " ", text or "")
    t = html.unescape(re.sub(r"\s+", " ", t)).strip()
    return t[:limit]


def leads_to_call(limit: int = 20) -> list[dict]:
    """Chiquvchi navbat uchun lidlar. Filtr (bosqich yoki teg) berilmasa — hech narsa (butun CRM'ga qo'ng'iroq
    qilib yubormaslik uchun)."""
    with _lock:
        cli = client()
        fields = lead_fields(cli)
        domain: list = [("active", "=", True), ("stage_id.is_won", "=", False)]
        filtered = False
        if ODOO_CHIQUVCHI_BOSQICH:
            ids = [resolve(cli, "crm.stage", s.strip()) for s in ODOO_CHIQUVCHI_BOSQICH.split(",") if s.strip()]
            ids = [i for i in ids if i]
            if not ids:
                print(f"  [DIALER] bosqich topilmadi: {ODOO_CHIQUVCHI_BOSQICH}", flush=True)
                return []
            domain.append(("stage_id", "in", ids))
            filtered = True
        if ODOO_CHIQUVCHI_TEG:
            tid = tag_id(cli, ODOO_CHIQUVCHI_TEG, create=False)
            if not tid:
                return []
            domain.append(("tag_ids", "in", [tid]))
            filtered = True
        if not filtered:
            print("  [DIALER] ODOO_CHIQUVCHI_BOSQICH yoki ODOO_CHIQUVCHI_TEG berilmagan — qo'ng'iroq qilinmaydi",
                  flush=True)
            return []
        # Bot allaqachon tegan lidlar (kiruvchi qo'ng'iroqda gaplashilgan ham) — qayta qo'ng'iroq qilinmaydi
        skip = [t for t in (tag_id(cli, ODOO_TEG_QONGIROQ_QILINDI, create=False) if ODOO_TEG_QONGIROQ_QILINDI else None,
                            tag_id(cli, ODOO_TEG, create=False) if ODOO_TEG else None) if t]
        if skip:
            domain.append(("tag_ids", "not in", skip))
        since = datetime.now(timezone.utc) - timedelta(days=ODOO_CHIQUVCHI_KUN)
        domain.append(("create_date", ">=", since.strftime("%Y-%m-%d %H:%M:%S")))
        want = ["id", "name", "contact_name", "partner_name", "phone", "description", "create_date"]
        want += [f for f in ("mobile", "source_id") if f in fields]
        rows = cli.search_read("crm.lead", domain, want, limit=limit, order="create_date desc")
    out = []
    for r in rows:
        phone = local9(r.get("phone") or "") or local9(r.get("mobile") or "")
        if not phone:
            continue
        src = r.get("source_id")
        out.append({"lead_id": r["id"], "phone": phone,
                    "name": r.get("contact_name") or r.get("partner_name") or "",
                    "context": {"ism": (r.get("contact_name") or "").split()[0] if r.get("contact_name") else "",
                                "sorov": _plain(r.get("name") or "", 120), "izoh": _plain(r.get("description") or ""),
                                "sana": (r.get("create_date") or "")[:10],
                                "manba": src[1] if isinstance(src, list) and len(src) > 1 else ""}})
    return out


def lead_callable(lead_id: int) -> bool:
    """Terishdan oldin: lid hali faol, belgilangan bosqich/tegda va bot unga tegmagan."""
    with _lock:
        cli = client()
        rows = cli.read("crm.lead", [lead_id], ["id", "active", "stage_id", "tag_ids"])
        if not rows or rows[0].get("active") is False:
            return False
        lead = rows[0]
        tags = set(lead.get("tag_ids") or [])
        for name in (ODOO_TEG_QONGIROQ_QILINDI, ODOO_TEG):
            tid = tag_id(cli, name, create=False) if name else None
            if tid and tid in tags:
                return False
        if ODOO_CHIQUVCHI_BOSQICH:
            ids = {resolve(cli, "crm.stage", x.strip()) for x in ODOO_CHIQUVCHI_BOSQICH.split(",") if x.strip()}
            if _m2o_id(lead.get("stage_id")) not in ids:
                return False
        if ODOO_CHIQUVCHI_TEG:
            tid = tag_id(cli, ODOO_CHIQUVCHI_TEG, create=False)
            if not tid or tid not in tags:
                return False
        return True


def mark_called(lead_id: int, note: str = "", unanswered: bool = False) -> None:
    """Chiquvchi urinishlar tugadi: "qo'ng'iroq qilindi" tegi (qayta navbatga tushmasin) + izoh."""
    with _lock:
        cli = client()
        vals = {}
        tid = tag_id(cli, ODOO_TEG_QONGIROQ_QILINDI) if ODOO_TEG_QONGIROQ_QILINDI else None
        if tid:
            vals["tag_ids"] = [(4, tid)]
        if unanswered and ODOO_JAVOBSIZ_BOSQICH:
            st = resolve(cli, "crm.stage", ODOO_JAVOBSIZ_BOSQICH)
            if st:
                vals["stage_id"] = st
        if vals:
            cli.write("crm.lead", [int(lead_id)], vals)
        if note:
            try:
                cli.message_post("crm.lead", int(lead_id), _html([note]))
            except OdooError as e:
                print(f"  [ODOO] izoh yozilmadi (lid {lead_id}): {e}", flush=True)
