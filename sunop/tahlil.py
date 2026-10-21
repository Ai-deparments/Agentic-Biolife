"""
Qo'ng'iroqdan keyin (fonda): AI tahlil -> lid ma'lumotini to'ldirish -> Odoo CRM'ga yozish.

Bot suhbat davomida lid_saqla bilan yig'gan ma'lumot asosiy; tahlil yetishmaganini (masalan model lid_saqla'ni
chaqirmay go'shak qo'yilgan bo'lsa) suhbat matnidan to'ldiradi, xulosa va sotuv ehtimolini qo'shadi.
Odoo ishlamasa — jurnalda "xato", har 5 daqiqada qayta urinadi (retry_loop).
"""

import asyncio
import functools
import json
from concurrent.futures import ThreadPoolExecutor

from google import genai
from google.genai import types

from . import alert, business, jurnal, odoo_sync
from .config import ANALYSIS_MODEL
from .tools import NEXT_STEPS, clean_lead

SCHEMA = {
    "type": "object",
    "properties": {
        "xulosa": {"type": "string", "description": "2-3 gap, o'zbekcha: mijoz nima istadi, nima kelishildi"},
        "ism": {"type": "string"},
        "segment": {"type": "string", "enum": ["B2C", "B2B", "B2G", "noaniq"]},
        "viloyat": {"type": "string"},
        "tuman": {"type": "string"},
        "manba": {"type": "string"},
        "oldin_ornatgan": {"type": "string"},
        "maqsad": {"type": "string", "enum": ["tejash", "sotish", "tok_ochishi", "boshqa"]},
        "tizim": {"type": "string", "enum": ["on-grid", "hybrid", "off-grid", "noaniq"]},
        "oylik_kvtsoat": {"type": "number"},
        "oylik_tolov_som": {"type": "number"},
        "mijoz_istagan_quvvat_kvt": {"type": "number",
                                     "description": "Mijoz o'zi aniq aytgan stansiya quvvati, kVt (masalan '50 kilovattlik "
                                                    "qo'ysam' -> 50). Aytmagan bo'lsa — bo'sh"},
        "tarif": {"type": "string", "enum": ["premium", "standart", "noaniq"]},
        "ornatish_vaqti": {"type": "string"},
        "ornatish_muddati": {"type": "string", "enum": ["1-hafta", "2-hafta", "1-oy", "3-oy", "6-oy", "1-yil"],
                             "description": "Qachon o'rnatmoqchi — eng yaqin oraliq. Noaniq aytsa ham tanla: "
                                            "'1-2 oyda' -> 1-oy yoki 3-oy; 'bahorda', 'yozda', 'yil boshida', "
                                            "'yarim yil ichida' -> 6-oy; 'kelasi yil', 'bir yildan keyin' -> 1-yil"},
        "joy": {"type": "string", "enum": ["tom", "yer"], "description": "Panellar tomgami yoki yergami"},
        "uchrashuv_joyi": {"type": "string", "enum": ["obyekt", "shourum"],
                           "description": "Kelishilgan uchrashuv qayerda: mijoz obyektidami yoki shourumda"},
        "tolov_usuli": {"type": "string"},
        "kompaniya": {"type": "string"},
        "lavozim": {"type": "string"},
        "b2g_platforma": {"type": "string"},
        "keyingi_qadam": {"type": "string", "enum": NEXT_STEPS},
        "keyingi_qadam_vaqti": {"type": "string"},
        "keyingi_qadam_sana": {"type": "string", "description": "YYYY-MM-DD"},
        "qiziqish": {"type": "string", "enum": ["issiq", "iliq", "sovuq"]},
        "sotuv_ehtimoli": {"type": "integer", "description": "0-100"},
        "etirozlar": {"type": "array", "items": {"type": "string"}},
        "javobsiz_savollar": {"type": "array", "items": {"type": "string"},
                              "description": "Mijoz so'radi, bot aniq javob bera olmadi — menejer javob bersin"},
        "bot_xatolari": {"type": "array", "items": {"type": "string"}},
        "til": {"type": "string", "enum": ["uz", "ru", "en"], "description": "Mijoz asosan qaysi tilda gaplashdi"},
    },
    "required": ["xulosa", "segment", "keyingi_qadam", "sotuv_ehtimoli", "qiziqish"],
}

PROMPT = """Sen SUN-HIGHTECH (quyosh stansiyalari o'rnatish) call-markazining sifat nazoratchisisan.
Quyida AI operator va mijoz o'rtasidagi telefon suhbati (mijoz gaplari ovozdan matnga o'girilgan, xato bo'lishi
mumkin). Suhbatdan menejer uchun ma'lumotni JSON qilib ol. Qoidalar:
- Faqat suhbatda aytilganini yoz, o'ylab topma; aytilmagan maydonni bo'sh qoldir.
- keyingi_qadam: kelishilgan narsa (obyektga_chiqish — mutaxassis borib ko'radi; uchrashuv; qayta_qongiroq;
  hisob_kitob_yuborish; shartnoma; b2g_menejer; rad_etdi; notogri_raqam — so'rov qoldirmagan yoki boshqa odam;
  boshqa). keyingi_qadam_sana — qo'ng'iroq sanasiga nisbatan YYYY-MM-DD ("ertaga" = keyingi kun).
- oylik_kvtsoat va oylik_tolov_som — raqam (so'z bilan aytilgan bo'lsa ham): "to'rt million" = 4000000.
- sotuv_ehtimoli: shartnomaga tayyor yoki obyektga chiqish kelishilgan — 60-90; hisob-kitob so'radi — 30-60;
  "o'ylab ko'raman" — 15-35; rad etdi, noto'g'ri raqam — 0-10.
- bot_xatolari: faqat haqiqiy xatolar (noto'g'ri fakt, narx o'ylab topdi, bir savolni qayta so'radi, keyingi
  qadamsiz tugatdi); bo'lmasa bo'sh.

Qo'ng'iroq: {meta}
Bot suhbatda yozib qo'ygan ma'lumot: {lead}

Suhbat:
{dialog}"""

# KUMUSH: tahlil matni va sxemasi kompaniyaga xos — business'da bo'lsa o'shasi (Sun'da yo'q: yuqoridagi o'zgarishsiz).
# Sun varianti SUN_* nomi bilan qoladi (Odoo sinovlari — tests/test_crm_live.py — shuni qo'yadi)
SUN_PROMPT, SUN_SCHEMA = PROMPT, SCHEMA
PROMPT = getattr(business, "TAHLIL_PROMPT", PROMPT)
SCHEMA = getattr(business, "TAHLIL_SCHEMA", SCHEMA)

_background: set = set()
# Odoo so'rovlari alohida bitta oqimda: Odoo sekinlashsa ham qo'ng'iroqlar (hisobla tool, audio) kutib qolmaydi
_ODOO_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="odoo")


async def _in_odoo_thread(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_ODOO_POOL, functools.partial(fn, *args))


def dialog_text(turns: list[dict]) -> str:
    lines = []
    for t in turns or []:
        if t.get("user_text"):
            lines.append(f"Mijoz: {t['user_text']}")
        if t.get("bot_text"):
            lines.append(f"Operator: {t['bot_text']}")
    return "\n".join(lines)


def merge(tool_lead: dict, calc: dict, analysis: dict | None) -> dict:
    """Bot yig'gani ustun; tahlil — bo'sh joylarni to'ldiradi; hisob-kitob natijasi qo'shiladi."""
    a = dict(analysis or {})
    data = clean_lead({k: v for k, v in a.items() if k in SCHEMA["properties"] and not isinstance(v, list)}) if a else {}
    for k, v in (tool_lead or {}).items():
        if v not in (None, "", "noaniq") or k not in data:
            data[k] = v
    if tool_lead.get("keyingi_qadam") in (None, "", "boshqa") and a.get("keyingi_qadam"):
        data["keyingi_qadam"] = a["keyingi_qadam"]
    for k in ("xulosa", "qiziqish", "sotuv_ehtimoli"):
        if a.get(k) not in (None, ""):
            data[k] = a[k]
    for k in ("etirozlar", "javobsiz_savollar"):
        if a.get(k):
            data[k] = a[k]
    if a.get("javobsiz_savollar"):
        extra = "Javobsiz savollar: " + "; ".join(a["javobsiz_savollar"])
        data["izoh"] = f"{data['izoh']}. {extra}" if data.get("izoh") else extra
    for k in ("kerakli_quvvat_kvt", "tavsiya_quvvat_kvt", "yillik_qoshimcha_daromad_som"):
        if calc and calc.get(k) is not None:
            data[k] = calc[k]
    istagan = data.pop("mijoz_istagan_quvvat_kvt", None)      # hisob-kitob bo'lmasa — mijoz aytgan quvvat
    if not data.get("kerakli_quvvat_kvt") and isinstance(istagan, (int, float)) and 0 < istagan <= 100000:
        data["kerakli_quvvat_kvt"] = int(istagan) if float(istagan).is_integer() else istagan
    if data.get("segment") == "noaniq":
        data.pop("segment")
    return data


def analysis_request(rec: dict) -> tuple[str, types.GenerateContentConfig] | None:
    """Tahlil so'rovi (prompt, config); mijoz hech narsa demagan bo'lsa — None."""
    turns = rec.get("turns") or []
    if not any(t.get("user_text") for t in turns):
        return None
    meta = (f"{rec.get('started_at', '')}, {'chiquvchi' if rec.get('direction') == 'out' else 'kiruvchi'}, "
            f"{float(rec.get('duration_s') or 0):.0f} s")
    prompt = PROMPT.format(meta=meta, lead=json.dumps(rec.get("lead_data") or {}, ensure_ascii=False),
                           dialog=dialog_text(turns))
    config = types.GenerateContentConfig(
        response_mime_type="application/json", response_schema=SCHEMA, temperature=0.2,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
    return prompt, config


def parse_analysis(text: str) -> dict:
    a = json.loads(text)
    try:
        a["sotuv_ehtimoli"] = max(0, min(100, int(a.get("sotuv_ehtimoli"))))
    except (TypeError, ValueError):
        a["sotuv_ehtimoli"] = None
    return a


async def analyze(client: genai.Client, rec: dict) -> dict | None:
    """client — Gemini (genai.Client) yoki VoiceLab (vl_llm.VoiceLabText: is_voicelab). Natija bir xil."""
    req = analysis_request(rec)
    if req is None:
        return None
    prompt, config = req
    if getattr(client, "is_voicelab", False):
        a = await client.json(prompt, SCHEMA)
        return parse_analysis(json.dumps(a, ensure_ascii=False))
    for attempt in range(4):
        try:
            resp = await client.aio.models.generate_content(model=ANALYSIS_MODEL, contents=prompt, config=config)
            return parse_analysis(resp.text)
        except Exception as e:
            if attempt < 3 and ("429" in str(e) or "RESOURCE_EXHAUSTED" in str(e)):
                await asyncio.sleep(15 * 2 ** attempt)
                continue
            raise
    return None


async def push_to_odoo(rec: dict, data: dict) -> None:
    if not odoo_sync.configured():
        jurnal.set_odoo(rec["id"], "odoo_yoq")
        return
    known = rec.get("odoo_lead_id")

    def remember(lead_id):
        jurnal.set_odoo(rec["id"], "kutmoqda", lead_id=lead_id)

    try:
        res = await _in_odoo_thread(odoo_sync.push, rec, data, known, remember)
        jurnal.set_odoo(rec["id"], "yozildi", lead_id=res["lead_id"])
        print(f"  ☁️  [ODOO] {rec['id'][:8]}: lid {res['lead_id']} ({'yangi' if res['yangi'] else 'yangilandi'})"
              + (f", bosqich {res['bosqich']}" if res.get("bosqich") else "")
              + (f", faoliyat {res['activity_id']}" if res.get("activity_id") else ""), flush=True)
    except Exception as e:
        await _in_odoo_thread(odoo_sync.reset)          # keyingi urinishda qayta ulanadi (event loop'ni to'smasdan)
        jurnal.set_odoo(rec["id"], "xato", error=str(e))
        row = jurnal.get_call(rec["id"]) or {}
        attempts = row.get("odoo_attempts") or 0
        if attempts >= jurnal.ODOO_MAX_ATTEMPTS:
            print(f"  ⚠⚠ [ODOO] {rec['id'][:8]}: {jurnal.ODOO_MAX_ATTEMPTS} urinishdan keyin ham yozilmadi — qo'lda "
                  f"kiriting (python sun_holat.py --matn {rec['id'][:8]}): {str(e)[:200]}", flush=True)
            alert.send("odoo_failed_for_good", f"Lid Odoo'ga {attempts} urinishda ham yozilmadi — qo'lda kiriting "
                       f"(sun_holat.py --matn {rec['id'][:8]}): {str(e)[:120]}", "crit", interval=3600)
        else:
            print(f"  [ODOO] {rec['id'][:8]}: yozilmadi — {str(e)[:200]} (keyinroq qayta urinadi)", flush=True)
            if attempts in (3, 10):
                alert.send("odoo_write_error", f"Odoo'ga yozib bo'lmayapti ({attempts} urinish): {str(e)[:120]}",
                           "warn")


def _failure_callback(rec: dict) -> bool:
    """Tizim nosozligi (status xato) va raqam ma'lum, lid yo'q — menejer qayta qo'ng'iroq qilsin: lid avtomatik
    (POYDEVOR 5.1 callback semantikasi, 11.1 #7). Qaytaradi: lid qo'shildimi."""
    phone = "".join(ch for ch in str(rec.get("phone") or "") if ch.isdigit())
    if rec.get("status") != "xato" or len(phone) < 9 or (rec.get("lead_data") or {}).get("keyingi_qadam"):
        return False
    lead = dict(rec.get("lead_data") or {})
    lead["keyingi_qadam"] = "qayta_qongiroq"
    lead["izoh"] = ((lead.get("izoh", "") + "; ") if lead.get("izoh") else "") + \
        f"texnik nosozlik ({(rec.get('end_detail') or '')[:60]}) — mijozga qayta qo'ng'iroq qiling"
    rec["lead_data"] = lead
    return True


async def process(client: genai.Client, rec: dict) -> None:
    spoke = any(t.get("user_text") for t in rec.get("turns") or [])
    if _failure_callback(rec):
        print(f"  🛟 [TAHLIL] {rec['id'][:8]}: tizim nosozligi — callback lidi Odoo'ga", flush=True)
    if not spoke and not rec.get("lead_data"):
        jurnal.set_odoo(rec["id"], "kerak_emas")
        return
    analysis = None
    try:
        analysis = await asyncio.wait_for(analyze(client, rec), timeout=180)
    except Exception as e:                   # tahlilsiz ham Odoo'ga bot yig'gan ma'lumot ketadi
        print(f"  [TAHLIL] {rec['id'][:8]}: {str(e)[:160]}", flush=True)
    data = merge(rec.get("lead_data") or {}, rec.get("calc") or {}, analysis)
    # Tahlil bo'lmasa ham saqlanadi — qayta urinishda pullik tahlil qayta chaqirilmaydi
    jurnal.save_analysis(rec["id"], {"ai": analysis, "lid": data})
    if analysis:
        print(f"  📊 [TAHLIL] {rec['id'][:8]}: {analysis.get('sotuv_ehtimoli')}% — "
              f"{(analysis.get('xulosa') or '')[:100]}", flush=True)
    await push_to_odoo(rec, data)


def schedule(client: genai.Client, rec: dict, before=None) -> None:
    """before — avval kutiladigan korutina (suhbat davomidagi CRM yozuvi tugashi)."""
    async def run():
        if before is not None:
            try:
                await before
            except Exception as e:
                print(f"  [CRM] {rec['id'][:8]}: {e!r}", flush=True)
        await process(client, rec)
    task = asyncio.get_running_loop().create_task(run())
    _background.add(task)
    task.add_done_callback(_background.discard)


async def retry_loop(client: genai.Client, every: int = 300) -> None:
    """Odoo'ga yozilmay qolganlar (Odoo o'chiq edi, internet uzildi) — orqaga chekinish bilan (jurnal.set_odoo)."""
    await asyncio.sleep(30)
    while True:
        for rec in jurnal.pending_odoo(limit=20):
            try:
                _failure_callback(rec)
                if rec.get("status") == "jim" and not rec.get("lead_data"):
                    jurnal.set_odoo(rec["id"], "kerak_emas")
                    continue
                stored = rec.get("analysis") or {}
                data = stored.get("lid") if isinstance(stored, dict) and stored.get("lid") else None
                if data is None:
                    await process(client, rec)
                else:
                    await push_to_odoo(rec, data)
            except Exception as e:           # bitta yozuv butun navbatni to'xtatmasin
                jurnal.set_odoo(rec["id"], "xato", error=f"qayta urinish: {e!r}")
                print(f"  [ODOO] {rec['id'][:8]}: qayta urinish xatosi: {e!r}", flush=True)
            await asyncio.sleep(2)
        await asyncio.sleep(every)
