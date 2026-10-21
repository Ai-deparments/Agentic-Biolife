"""
Suhbat DAVOMIDA Odoo CRM'ga operator kabi yozish (parallel — bot gapirishiga halaqit bermaydi).

Operator ish tartibi (Sun-Hightech videosi, 2026-09-26):
  1. Лиды → Новое: nom, Имя контакта, Телефон, Клиент тури, Источник (База), Команда продаж.
  2. Квал лид ✓ → ФИЛЬТЕРЛАШ: Ўрнатиш мақсади, Станция тури, Ўлчов бирлик + Бир ойлик ток сарфи, Тавсия қувват
     (Керакли қувват / Ойлик сарф / Кутилаётган фойда — CRM o'zi hisoblaydi, ular YOZILMAYDI)
     → ОБЪЕКТ МАЪЛУМОТ: Ўрнатиладиган жойи (Том/Ер), Ўрнатиш муддати, Учрашув куни, Учрашув жойи.
  3. Pipeline status: Янги лид → Жараёнда → 1-6 ой (Кп / Шартнома / Перезвон).
     Mijoz 1-6 oy ichida o'rnatmoqchi (yoki "bahorda/yozda", "1-2 oyda") — "1-6 ой".
  3a. Тавсия қувват — Керакли қувватdan katta yoki teng eng yaqin PAKET (x_power: 10, 15, 20, 25, 40, 50, 60 …):
     masalan oyiga 5 mln so'm → 45 kVt kerak → 50 kVt taklif qilinadi (operatorlar ovozli ko'rsatmasi, 2026-09-27).
  3b. КП tab: Тариф (Премиум → Jinko, Стандарт → Solar Space …) + Quvvat + Panel/Inverter/Konstruksiya/Elektrika →
     CRM "1 кВт учун белгиланган нарх"ni hisoblaydi → "1 кВт учун нарх" (yaxlitlangan) × quvvat = Умумий нарх;
     imkon bo'lsa bot shu narxni mijozga aytadi (hisobla tool'i orqali).
  4. Учрашув tugmasi = crm.lead2opportunity.partner → сделка, Сотув бўлими (menejerni CRM avtomatikasi tanlaydi).

Qanday ishlaydi: har bir gap almashuvidan keyin (≥ CRM_JONLI_INTERVAL soniyada bir marta, lid_saqla'da darhol)
fonda suhbat matni tahlil qilinadi (tahlil.analyze — o'sha arzon matn modeli), bot yig'gani bilan birlashtiriladi
(tahlil.merge) va faqat O'ZGARGAN maydonlar Odoo'ga yoziladi. Lid ism/ehtiyoj aniq bo'lgach ochiladi (spam/jim
qo'ng'iroqlar uchun bo'sh lid yo'q). Qo'ng'iroqdan keyingi yakuniy yozuv (xulosa, suhbat matni, faoliyat) —
tahlil.py/odoo_sync.push, o'sha lidga (dublikat yo'q).
"""

import asyncio
import math
import re
import time

from . import odoo_sync, tahlil
from .config import (CRM_JONLI, CRM_JONLI_INTERVAL, KP_KOMPLEKT, KP_TARIF, KP_USTAMA, KP_YAXLITLASH, ODOO_HOLAT,
                     ODOO_HOLAT_MAYDONI, ODOO_JAMOA, ODOO_LID_TURI, ODOO_MANBA, ODOO_OPERATOR_MAYDONLAR)
from .text_utils import phone_pretty

# Sun-Hightech CRM texnik nomlari (fields_get bilan tekshirilgan). Boshqa CRM uchun sozlamalar.env:
# ODOO_OPERATOR_MAYDONLAR='{"kval": "x_...", ...}' — ustiga yoziladi; bo'sh qiymat = o'chirish.
DEFAULT_FIELDS = {
    "kval": "x_studio_kval_lid",                         # Квал лид (boolean)
    "segment": "x_studio_company_type",                  # Клиент тури: B2C/B2B/B2G
    "maqsad": "x_studio_maqsad_2",                       # Ўрнатиш мақсади: "1.\t..." / "2.\t..." / "3.\t..."
    "tizim": "x_studio_type_1",                          # Станция тури: On-Grid/Off-Grid/Hybrid
    "birlik": "x_studio_birlik",                         # Ўлчов бирлик: kVt / Sum
    "sarf": "x_studio_consumptionn",                     # Бир ойлик ток сарфи (float)
    "tavsiya": "x_studio_stansiya_kwt",                  # Тавсия қувват (integer)
    "joy": "x_studio_where",                             # Ўрнатиладиган жойи: Томгами? / Ергами?
    "muddat": "x_studio_when",                           # Ўрнатиш муддати: 1-hafta … 1-yil
    "uchr_kun": "x_studio_date_field_8km_1jloqfun6",     # Учрашув куни (date)
    "uchr_joy": "x_studio_selection_field_3cu_1jloqho34",  # Учрашув жойи: шоурум / объект
    "xudud": "x_studio_xudud",                           # Xudud (char)
}
FIELDS = {**DEFAULT_FIELDS, **ODOO_OPERATOR_MAYDONLAR}

MAQSAD_PREFIX = {"tejash": "1.", "sotish": "2.", "tok_ochishi": "3."}
TIZIM = {"on-grid": "On-Grid", "hybrid": "Hybrid", "off-grid": "Off-Grid"}
JOY = {"tom": "том", "yer": "ер"}
MUDDAT = {"1-hafta": "1-hafta", "2-hafta": "2-hafta", "1-oy": "1-oy", "3-oy": "3-oy", "6-oy": "6-oy",
          "1-yil": "1-yil"}
UCHR_JOY = {"obyekt": "объект", "shourum": "шоурум"}
MEETING = {"uchrashuv", "obyektga_chiqish"}
REJECT = {"rad_etdi", "notogri_raqam"}
# KP tab (x_panel yozuvlari turi va quvvati bo'yicha: domain x_studio_type + x_studio_power)
KP_FIELDS = {"tarif": "x_studio_selection_field_1kr_1jltjm4pr", "quvvat": "x_studio_power",
             "Panel": "x_studio_panel_1", "Inverter": "x_studio_inverter", "Konstruksiya": "x_studio_konstruksiya",
             "Elektrika": "x_studio_elektrika", "narx_min": "x_studio_1kw_uchun", "narx_1kvt": "x_studio_1_",
             "jami": "x_studio_float_field_46_1jmlc4p0b"}
TARIF_LABEL = {"premium": "Премиум", "standart": "Стандарт", "biznes": "Бизнес"}
DEFAULT_KOMPLEKT = {
    "Премиум": {"Panel": ["Jinko Solar Tiger Neo", "Jinko"], "Inverter": ["Sungrow"],
                "Konstruksiya": ["Йигма 30", "Йигма"], "Elektrika": ["ПРЕМИУМ"]},
    "Стандарт": {"Panel": ["Solar Space", "RONMA", "Era"], "Inverter": ["Deye", "Auxsol"],
                 "Konstruksiya": ["Қора метал 0", "Қора метал"], "Elektrika": ["СТАНДАРТ", "ПРЕМИУМ"]},
}
KOMPLEKT = {**DEFAULT_KOMPLEKT, **KP_KOMPLEKT}
# "1-6 ой" ustuni: shu muddatlarda o'rnatmoqchi (1 oydan tezroq ham — issiq mijoz)
TEZ_MUDDAT = ("1-hafta", "2-hafta", "1-oy", "3-oy", "6-oy")

# Pipeline status bar tartibi — faqat oldinga siljiydi (Перезвон — faqat boshlang'ich holatdan)
RANK = {"status1": 0, "status3": 1, "status4": 2, "Кп": 3, "status5": 4, "status6": 5}


def _sel(meta: dict, want: str, prefix: bool = False) -> str | None:
    """Selection kalitini topadi: aniq kalit, yorliq (label) yoki (prefix=True) boshlanishi bo'yicha."""
    if not meta or not want:
        return None
    opts = meta.get("selection") or []
    w = want.lower().strip()
    for key, label in opts:
        if str(key).lower() == w or str(label).lower() == w:
            return key
    for key, label in opts:
        k, lab = str(key).lower(), str(label).lower()
        if (prefix and (k.startswith(w) or lab.startswith(w))) or (not prefix and (w in k or w in lab)):
            return key
    return None


def qualified(data: dict) -> bool:
    """Квал лид: mijoz rad etmagan, segment + maqsad + oylik sarf (kVt*soat yoki so'm) aniq."""
    if data.get("keyingi_qadam") in REJECT:
        return False
    return bool(data.get("segment") in ("B2C", "B2B", "B2G") and data.get("maqsad") in MAQSAD_PREFIX
                and (data.get("oylik_kvtsoat") or data.get("oylik_tolov_som")))


def package_ceil(kvt, packages: list | None):
    """Керакли қувват -> taklif qilinadigan paket: undan katta yoki teng eng kichik paket (45 -> 50).
    packages: [(kvt, id), ...] (o'sish tartibida). Paket topilmasa — kvt o'zi (butun)."""
    try:
        need = float(kvt)
    except (TypeError, ValueError):
        return None
    if need <= 0:
        return None
    for size, _pid in packages or []:
        if size >= need - 1e-9:
            return size
    return int(math.ceil(need))


def need_kvt(data: dict, calc: dict | None = None):
    """Mijozga kerakli quvvat: hisob-kitob yoki mijoz o'zi aytgani; qo'shimcha daromad (sotish) maqsadida —
    kattaroq tavsiya varianti."""
    calc = calc or {}
    if data.get("maqsad") == "sotish" and (calc.get("tavsiya_quvvat_kvt") or data.get("tavsiya_quvvat_kvt")):
        return calc.get("tavsiya_quvvat_kvt") or data.get("tavsiya_quvvat_kvt")
    return calc.get("kerakli_quvvat_kvt") or data.get("kerakli_quvvat_kvt")


def operator_vals(fields: dict, data: dict, calc: dict | None = None, packages: list | None = None) -> dict:
    """data (tahlil.merge natijasi) → operator to'ldiradigan maydonlar. Faqat CRM'da bor maydonlar."""
    calc = calc or {}
    vals: dict = {}

    def put(key: str, value):
        fname = FIELDS.get(key)
        if fname and fname in fields and value not in (None, "", False) and not fields[fname].get("readonly"):
            vals[fname] = value

    if data.get("segment") in ("B2C", "B2B", "B2G"):
        put("segment", _sel(fields.get(FIELDS.get("segment", "")), data["segment"]))
    if data.get("maqsad") in MAQSAD_PREFIX:
        put("maqsad", _sel(fields.get(FIELDS.get("maqsad", "")), MAQSAD_PREFIX[data["maqsad"]], prefix=True))
    if data.get("tizim") in TIZIM:
        put("tizim", _sel(fields.get(FIELDS.get("tizim", "")), TIZIM[data["tizim"]]))
    if data.get("oylik_kvtsoat"):
        put("birlik", _sel(fields.get(FIELDS.get("birlik", "")), "kVt"))
        put("sarf", float(data["oylik_kvtsoat"]))
    elif data.get("oylik_tolov_som"):
        put("birlik", _sel(fields.get(FIELDS.get("birlik", "")), "Sum"))
        put("sarf", float(data["oylik_tolov_som"]))
    # Тавсия қувват: kerakli quvvatdan katta/teng eng yaqin paket (45 kVt kerak -> 50 kVt paket)
    tavsiya = package_ceil(need_kvt(data, calc), packages)
    if tavsiya:
        put("tavsiya", int(round(float(tavsiya))))
    if data.get("joy") in JOY:
        put("joy", _sel(fields.get(FIELDS.get("joy", "")), JOY[data["joy"]]))
    if data.get("ornatish_muddati") in MUDDAT:
        put("muddat", _sel(fields.get(FIELDS.get("muddat", "")), MUDDAT[data["ornatish_muddati"]]))
    xudud = ", ".join(x for x in (data.get("viloyat"), data.get("tuman")) if x)
    if xudud:
        put("xudud", xudud)
    if data.get("keyingi_qadam") in MEETING:
        if data.get("keyingi_qadam_sana"):
            put("uchr_kun", data["keyingi_qadam_sana"])
        joy = data.get("uchrashuv_joyi") or ("obyekt" if data["keyingi_qadam"] == "obyektga_chiqish" else "shourum")
        put("uchr_joy", _sel(fields.get(FIELDS.get("uchr_joy", "")), UCHR_JOY.get(joy, joy)))
    if qualified(data):
        put("kval", True)
    return vals


def next_status(current: str | None, data: dict, final: bool = False, mapping: dict | None = None) -> str | None:
    """Pipeline status bar: qaysi holatga o'tkazish (None — o'zgarmaydi). Faqat oldinga siljiydi.
    final=False (suhbat davom etmoqda): "boshqa" — hali qadam kelishilmagan, holat faqat ehtiyoj aniqlangach siljiydi."""
    step = data.get("keyingi_qadam") or ""
    target = (ODOO_HOLAT if mapping is None else mapping).get(step) if step and (final or step != "boshqa") else None
    if not target and qualified(data):
        target = "status3"
    # 1-6 oy ichida o'rnatmoqchi ("bahorda", "1-2 oyda" ham) — "1-6 ой" ustuni (Жараёндан oldinroq turadi)
    if data.get("ornatish_muddati") in TEZ_MUDDAT and target in (None, "status3") \
            and data.get("keyingi_qadam") not in REJECT:
        target = "status4"
    if not target:
        return None
    if target == "Перезвон":
        return target if (current or "status1") in ("status1", "status3", "Перезвон") and current != target else None
    if current == "Перезвон":
        return target
    cur, new = RANK.get(current or "status1", 0), RANK.get(target)
    return target if new is not None and new > cur else None


class LiveCRM:
    """Bitta qo'ng'iroq uchun. on_turn()/on_save() — tez qaytadi, ish fonda (bitta vazifa, ketma-ket)."""

    def __init__(self, client, call_id: str, direction: str, phone: str, lead_id: int | None = None,
                 started_at: str = "", log=print):
        self.client, self.call_id, self.direction, self.phone = client, call_id, direction, phone
        self.started_at, self.log = started_at, log
        self.lead_id: int | None = lead_id
        self.enabled = CRM_JONLI and odoo_sync.configured()
        self.written: dict = {}
        self.lead_type = ""
        self.converted = False
        self.auto_name = False              # lid nomi hali telefon raqami (ism keyin aniqlanadi)
        self._task: asyncio.Task | None = None
        self._dirty = False
        self._force = False
        self._last = 0.0
        self._running = False
        self._stopped = False
        self._snapshot: tuple = ([], {}, {})

    # ── Tashqi API (live.py) ──
    def on_turn(self, turns: list, tool_lead: dict, calc: dict):
        self._schedule(turns, tool_lead, calc, force=False)

    def on_save(self, turns: list, tool_lead: dict, calc: dict):
        """lid_saqla chaqirildi — kutmasdan yozamiz (uchrashuv kelishilgan bo'lishi mumkin)."""
        self._schedule(turns, tool_lead, calc, force=True)

    def stop(self):
        """Qo'ng'iroq tugadi: yangi yozuv boshlanmaydi (yakuniy yozuvni tahlil.py qiladi); navbatdagi kutish bekor."""
        self._stopped = True
        if self._task and not self._task.done() and not self._running:
            self._task.cancel()

    async def finish(self, timeout: float = 20):
        if self._task and not self._task.done():
            await asyncio.wait({self._task}, timeout=timeout)     # xato/bekor qilish bu yerga chiqmaydi

    # ── Ichki ──
    def _schedule(self, turns, tool_lead, calc, force: bool):
        if not self.enabled or self._stopped:
            return
        self._snapshot = (list(turns), dict(tool_lead), dict(calc))
        self._force = self._force or force
        if self._task and not self._task.done():
            self._dirty = True
            return
        self._task = asyncio.create_task(self._loop())

    async def _loop(self):
        while True:
            self._dirty = False
            wait = 0 if self._force else max(0.0, self._last + CRM_JONLI_INTERVAL - time.monotonic())
            if wait:
                await asyncio.sleep(wait)
            if self._stopped:
                return
            self._force = False
            turns, tool_lead, calc = self._snapshot
            self._last = time.monotonic()
            self._running = True
            try:
                await self._run(turns, tool_lead, calc)
            except Exception as e:                  # CRM xatosi qo'ng'iroqqa ta'sir qilmaydi
                self.log(f"[CRM] jonli yozuv xatosi: {str(e)[:160]}")
            finally:
                self._running = False
            if not self._dirty or self._stopped:
                return

    async def _run(self, turns, tool_lead, calc):
        if not any(t.get("user_text") for t in turns) and not tool_lead:
            return
        rec = {"id": self.call_id, "direction": self.direction, "started_at": self.started_at,
               "duration_s": 0, "turns": turns, "lead_data": tool_lead}
        analysis = None
        try:
            analysis = await asyncio.wait_for(tahlil.analyze(self.client, rec), timeout=40)
        except Exception as e:
            self.log(f"[CRM] tahlil bo'lmadi ({str(e)[:80]}) — faqat bot yig'gani yoziladi")
        data = tahlil.merge(tool_lead, calc, analysis)
        agreed_meeting = tool_lead.get("keyingi_qadam") in MEETING      # faqat bot o'zi saqlagan (kelishilgan)
        await asyncio.to_thread(self._write, data, calc, agreed_meeting)

    def _write(self, data: dict, calc: dict, agreed_meeting: bool):
        with odoo_sync._lock:
            cli = odoo_sync.client()
            fields = odoo_sync.lead_fields(cli)
            if not self.lead_id and self.phone:
                found = odoo_sync.find_lead_by_phone(cli, self.phone)
                if found:
                    self.lead_id = found["id"]
                    self.log(f"[CRM] mavjud lid topildi: {self.lead_id}")
            vals = operator_vals(fields, data, calc, packages(cli))
            if self.lead_id and self.auto_name and (data.get("kompaniya") or data.get("ism")):
                vals["name"] = f"{data.get('kompaniya') or data.get('ism')} (AI)"
                self.auto_name = False
            if data.get("ism"):
                vals["contact_name"] = data["ism"]
            if data.get("kompaniya") and "partner_name" in fields:
                vals["partner_name"] = data["kompaniya"]
            if data.get("lavozim") and "function" in fields:
                vals["function"] = data["lavozim"]
            current = None
            if self.lead_id:
                row = (cli.read("crm.lead", [self.lead_id], ["type"] + ([ODOO_HOLAT_MAYDONI]
                                                                        if ODOO_HOLAT_MAYDONI in fields else [])) or [{}])[0]
                self.lead_type = row.get("type") or self.lead_type
                current = row.get(ODOO_HOLAT_MAYDONI) if ODOO_HOLAT_MAYDONI else None
            if ODOO_HOLAT_MAYDONI and ODOO_HOLAT_MAYDONI in fields:
                st = next_status(current or self.written.get(ODOO_HOLAT_MAYDONI), data)
                if st:
                    vals[ODOO_HOLAT_MAYDONI] = st
            if not self.lead_id:
                if not self._worth_creating(data, agreed_meeting):
                    return
                vals.update(self._create_vals(cli, fields, data))
                self.lead_id = cli.create("crm.lead", vals)
                self.lead_type = ensure_active(cli, self.lead_id, self.log).get("type") or vals.get("type", "")
                self.written = dict(vals)
                self.log(f"☁️  [CRM] lid ochildi {self.lead_id}: {', '.join(k for k in vals if k != 'name')}")
            else:
                diff = {k: v for k, v in vals.items() if self.written.get(k) != v}
                if diff:
                    cli.write("crm.lead", [self.lead_id], diff)
                    self.written.update(diff)
                    self.log(f"☁️  [CRM] lid {self.lead_id} yangilandi: {', '.join(diff)}")
            if agreed_meeting and not self.converted and self.lead_type == "lead":
                self._convert(cli)

    # ── КП: tarif + paket → CRM narxi (hisobla tool'i shu yerdan narx oladi) ──
    async def quote(self, kvt, tarif: str = "", data: dict | None = None, timeout: float = 8) -> dict | None:
        """Suhbat paytida: КП ni to'ldiradi va CRM hisoblagan narxni qaytaradi. Kechiksa/xato — None (bot narx
        aytmaydi, "mutaxassis hisoblab beradi")."""
        if not self.enabled or not kvt:
            return None
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._quote_sync, kvt, tarif, dict(data or {})), timeout)
        except Exception as e:
            self.log(f"[CRM] КП narxi olinmadi: {str(e)[:160] or type(e).__name__}")
            return None

    def _quote_sync(self, kvt, tarif: str, data: dict) -> dict | None:
        with odoo_sync._lock:
            cli = odoo_sync.client()
            fields = odoo_sync.lead_fields(cli)
            if not all(KP_FIELDS[k] in fields for k in ("tarif", "quvvat", "Panel", "narx_min")):
                return None
            pk = packages(cli)
            size = package_ceil(kvt, pk)
            pid = next((i for sz, i in pk if sz == size), None)
            if not pid:
                return None
            label = TARIF_LABEL.get((tarif or "").lower(), tarif) or KP_TARIF
            tkey = _sel(fields[KP_FIELDS["tarif"]], label)
            if not tkey:
                return None
            if not self.lead_id and self.phone:
                found = odoo_sync.find_lead_by_phone(cli, self.phone)
                self.lead_id = found["id"] if found else None
            if not self.lead_id:                            # hisob-kitob bo'ldi — ehtiyoj aniq, lid ochamiz
                vals = self._create_vals(cli, fields, data)
                if data.get("ism"):
                    vals["contact_name"] = data["ism"]
                self.lead_id = cli.create("crm.lead", vals)
                self.lead_type = ensure_active(cli, self.lead_id, self.log).get("type") or vals.get("type", "")
                self.written.update(vals)
                self.log(f"☁️  [CRM] lid ochildi {self.lead_id} (КП uchun)")
            vals = {KP_FIELDS["tarif"]: tkey, KP_FIELDS["quvvat"]: pid}
            tav = FIELDS.get("tavsiya")
            if tav in fields and not fields[tav].get("readonly"):
                vals[tav] = int(size) if float(size).is_integer() else size
            for typ in ("Panel", "Inverter", "Konstruksiya", "Elektrika"):
                if KP_FIELDS[typ] in fields:
                    rid = pick_component(cli, typ, pid, label)
                    if rid:
                        vals[KP_FIELDS[typ]] = rid
            cli.write("crm.lead", [self.lead_id], vals)
            self.written.update(vals)
            row = (cli.read("crm.lead", [self.lead_id], [KP_FIELDS["narx_min"]]) or [{}])[0]
            base = float(row.get(KP_FIELDS["narx_min"]) or 0)
            out = {"paket_kvt": size, "tarif": label, "narx_1kvt": 0, "jami_som": 0}
            if base > 0:
                n1 = round_price(base)
                out.update(narx_1kvt=n1, jami_som=int(round(n1 * float(size))))
                extra = {}
                if KP_FIELDS["narx_1kvt"] in fields and not fields[KP_FIELDS["narx_1kvt"]].get("readonly"):
                    extra[KP_FIELDS["narx_1kvt"]] = n1
                if extra:
                    cli.write("crm.lead", [self.lead_id], extra)
                jf = KP_FIELDS["jami"]
                if jf in fields and not fields[jf].get("readonly"):
                    got = (cli.read("crm.lead", [self.lead_id], [jf]) or [{}])[0].get(jf)
                    if not got:                             # CRM o'zi ko'paytirmagan bo'lsa
                        cli.write("crm.lead", [self.lead_id], {jf: out["jami_som"]})
            self.log(f"🧾 [CRM] КП: {label}, {size} kVt, 1 kVt {out['narx_1kvt']:,} so'm → {out['jami_som']:,} so'm"
                     .replace(",", " "))
            return out

    def _worth_creating(self, data: dict, agreed_meeting: bool) -> bool:
        if data.get("keyingi_qadam") == "notogri_raqam":
            return False
        return bool(data.get("ism") or agreed_meeting or data.get("keyingi_qadam") in ("qayta_qongiroq",)
                    or (data.get("segment") in ("B2C", "B2B", "B2G")
                        and (data.get("maqsad") or data.get("oylik_kvtsoat") or data.get("oylik_tolov_som"))))

    def _create_vals(self, cli, fields: dict, data: dict) -> dict:
        who = data.get("kompaniya") or data.get("ism")
        self.auto_name = not who
        who = who or phone_pretty(self.phone) or "Yangi mijoz"
        vals = {"name": f"{who} (AI)"}
        if self.phone and "phone" in fields:
            vals["phone"] = phone_pretty(data.get("telefon") or self.phone)
        if "type" in fields:
            vals["type"] = "lead" if ODOO_LID_TURI == "lead" else "opportunity"
        if ODOO_MANBA and "source_id" in fields:
            src = odoo_sync.resolve(cli, "utm.source", ODOO_MANBA)
            if src:
                vals["source_id"] = src
        seg = data.get("segment") if data.get("segment") in ("B2C", "B2B", "B2G") else "NOANIQ"
        team = odoo_sync.resolve(cli, "crm.team", ODOO_JAMOA.get(seg) or ODOO_JAMOA.get("NOANIQ"))
        if team and "team_id" in fields:
            vals["team_id"] = team
        if ODOO_HOLAT_MAYDONI and ODOO_HOLAT_MAYDONI in fields and ODOO_HOLAT_MAYDONI not in vals:
            vals[ODOO_HOLAT_MAYDONI] = "status1"
        return vals

    def _convert(self, cli):
        if convert_lead(cli, self.lead_id, self.log):
            self.converted = True
            self.lead_type = "opportunity"


def ensure_active(cli, lead_id: int, log=print) -> dict:
    """Bu CRM'da create shu telefondagi ESKI lidni qaytarishi mumkin (dublikatga qarshi modul) — hatto arxivdagisini
    ham. Arxivda bo'lsa, operatorlar ko'rishi uchun qayta faollashtiriladi. Qaytaradi: {"active", "type"}."""
    try:
        row = (cli.read("crm.lead", [lead_id], ["active", "type"]) or [{}])[0]
        if row and row.get("active") is False:
            cli.write("crm.lead", [lead_id], {"active": True})
            log(f"♻️  [CRM] lid {lead_id} arxivda edi (CRM shu raqamdagi eski lidni qaytardi) — qayta faollashtirildi")
        return row
    except Exception as e:
        log(f"[CRM] lid {lead_id} holati o'qilmadi: {str(e)[:120]}")
        return {}


def convert_lead(cli, lead_id: int, log=print) -> bool:
    """Учрашув tugmasi: lid → сделка (crm.lead2opportunity.partner). Menejerni CRM avtomatikasi tanlaydi."""
    ctx = {"active_model": "crm.lead", "active_id": lead_id, "active_ids": [lead_id]}
    try:
        wid = cli.create("crm.lead2opportunity.partner", {"name": "convert", "lead_id": lead_id}, context=ctx)
        cli.call("crm.lead2opportunity.partner", "action_apply", [wid], context=ctx)
        log(f"🤝 [CRM] Учрашув: lid {lead_id} сделкага айлантирилди (Сотув бўлими)")
        return True
    except Exception as e:
        log(f"[CRM] Учрашув wizard'i bo'lmadi ({str(e)[:140]}) — to'g'ridan-to'g'ri convert_opportunity")
    try:                                    # wizard ichida chaqiriladigan o'sha metod (mijoz kontakti yaratilmaydi)
        cli.call("crm.lead", "convert_opportunity", [lead_id], context=ctx, partner=False)
        log(f"🤝 [CRM] Учрашув: lid {lead_id} сделкага айлантирилди (Сотув бўлими)")
        return True
    except Exception as e:
        log(f"[CRM] Учрашув (конвертация) bo'lmadi: {str(e)[:160]}")
        return False


def packages(cli) -> list:
    """Stansiya paketlari (КП "Quvvat", x_power): [(kvt, id), ...] o'sish tartibida. Keshlanadi."""
    key = "x_power.packages"
    if key not in odoo_sync._cache:
        out = []
        try:
            for r in cli.search_read("x_power", [], ["x_name"]):
                m = re.search(r"\d+(?:[.,]\d+)?", str(r.get("x_name") or ""))
                if m:
                    v = float(m.group(0).replace(",", "."))
                    out.append((int(v) if v.is_integer() else v, r["id"]))
        except Exception as e:                       # bu CRM'da paketlar yo'q — oddiy yaxlitlash
            print(f"  [CRM] paketlar (x_power) o'qilmadi: {str(e)[:120]}", flush=True)
        odoo_sync._cache[key] = sorted(out)
    return odoo_sync._cache[key]


def pick_component(cli, typ: str, power_id: int, tarif: str) -> int | None:
    """КП komponenti (x_panel): shu tur va quvvatdagi yozuvlardan tarif bo'yicha afzal brend (Премиум → Jinko ...)."""
    key = ("x_panel", typ, power_id)
    if key not in odoo_sync._cache:
        odoo_sync._cache[key] = cli.search_read(
            "x_panel", [("x_studio_type", "=", typ), ("x_studio_power", "=", power_id)], ["x_name"], order="id")
    rows = odoo_sync._cache[key]
    if not rows:
        return None
    for want in (KOMPLEKT.get(tarif) or {}).get(typ, []):
        for r in rows:
            if want.lower() in str(r.get("x_name") or "").lower():
                return r["id"]
    return None if typ == "Panel" else rows[0]["id"]          # panel — faqat tarifga mosi (aks holda bo'sh)


def round_price(value: float, step: float = KP_YAXLITLASH, ustama: float = KP_USTAMA) -> int:
    """"1 кВт учун белгиланган нарх" -> operator yozadigan "1 кВт учун нарх": ustiga 150 ming so'm qo'shiladi va
    yuqoriga yaxlitlanadi (50 ming). Masalan 3 961 920 + 150 000 = 4 111 920 -> 4 150 000."""
    step = step or 1
    return int(math.ceil((float(value) + (ustama or 0)) / step - 1e-9) * step)


# tahlil/odoo_sync.push: bu kalitlarni operator maydonlari yozadi (nom bo'yicha avtomatik moslash emas)
OPERATOR_KEYS = {"segment", "maqsad", "tizim", "oylik_kvtsoat", "oylik_tolov_som", "tavsiya_quvvat_kvt",
                 "kerakli_quvvat_kvt", "viloyat", "tuman", "keyingi_qadam_vaqti", "ornatish_muddati", "joy"}


def has_operator_fields(fields: dict) -> bool:
    return sum(1 for f in FIELDS.values() if f and f in fields) >= 3
