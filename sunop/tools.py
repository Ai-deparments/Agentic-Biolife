"""
BIOLIFE operatori tool'lari (Gemini function_declarations uslubi; VoiceLab uchun voicelab.openai_tools o'giradi).
QURILISH_REJASI.md §5 shartnomasi:

  hisobla         (lookup)   mahsulotlar [{mahsulot, soni}]    → narx, jami, bonus, eng kam miqdor — so'z bilan
  buyurtma_saqla  (action)   mahsulotlar, manzil, telefon, ... → yetishmagan maydon / o'qib berish matni /
                             tasdiqlandi=true: buyurtmalar jadvali + Telegram guruh (fonda) + tasdiq matni
  murojaat_saqla  (action)   turi, mazmun                      → murojaatlar jadvali + Telegram guruh (fonda)
  operator_ulash  (action)   sabab                             → jonli ulash (.next fayl + handoff) yoki qayta
                                                                 qo'ng'iroq murojaati
  end_call        (terminal)

Narx, jami va bonus FAQAT business.hisobla dan (kompaniya/mahsulotlar.json). Natija Sun uslubida: {ok, ...,
how_to_say} — aytiladigan so'zlar kodda tayyorlanadi (raqamlar so'z bilan, suhbat tilida: ctx.lang). Bazaga yozuv —
asyncio.to_thread; Telegram — guruh.fonda (qo'ng'iroq kutmaydi).
Dvigatel shu nomlarni ishlatadi: TOOLS, ToolContext, handle_tool_call, NEXT_STEPS, clean_lead (tahlil);
KUMUSH ilgaklari: HANDOFF_TOOLS, NUDGE_NOTE (vl_llm), WRAP_UP_PROMPT, startup (vl_call.prepare), shutdown
(vl_call.serve), qayta_qongiroq (vl_call); BIOLIFE ilgagi: handoff_bekor (vl_call._finish).
"""

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date

from . import alert, business, buyurtma, config, guruh, murojaat
from .lang import number_to_english, number_to_russian
from .text_utils import local9, number_to_uzbek, phone_spoken

NEXT_STEPS = business.NEXT_STEPS
TURI_TOOL = ("shikoyat", "savol", "qayta_qongiroq", "qaytarish")      # murojaat_saqla orqali (operator — o'z tool'i)
# Keyingi qadam ustuvorligi (bir qo'ng'iroqda bir nechta natija bo'lsa — eng muhimi qoladi)
_STEP_RANK = {s: i for i, s in enumerate(["boshqa", "notogri_raqam", "rad_etdi", "oylab_koradi", "malumot_berildi",
                                          "omborga_keladi", "qayta_qongiroq", "operator", "buyurtma_qabul_qilindi"])}
TOLOV = {"naqd": "naqd", "click": "Click", "payme": "Payme", "uzum": "Uzum", "perechisleniye": "perechisleniye"}
_TOLOV_RU = {"naqd": "наличными", "click": "через Click", "payme": "через Payme", "uzum": "через Uzum",
             "perechisleniye": "перечислением"}
GURUH_KECHIKISH_SECS = 12          # murojaat guruhga shuncha jimlikdan keyin (bir qo'ng'iroqdagi qo'shimchalar bitta xabar)


@dataclass
class ToolContext:
    call_id: str = "local"
    direction: str = "in"
    phone: str = ""
    lead_id: int | None = None
    end_requested: bool = False
    lead: dict = field(default_factory=dict)       # qo'ng'iroq xulosasi (jurnal lead_data, tahlil, xotira qatori)
    calc: dict = field(default_factory=dict)       # hisoblar (jurnal calc — dashboard statistikasi)
    saves: int = 0                                 # muvaffaqiyatli yozuvlar (dvigatel: tool'siz va'da tekshiruvi)
    quote: object = None                           # Sun'dan (CRM КП narxi) — Biolife'da ishlatilmaydi
    lang: str = "uz"                               # suhbat tili — vl_llm har tool oldidan qo'yadi (# KUMUSH)
    handoff: str = ""                              # "operator" — bosh operatorga jonli ulash so'raldi
    murojaatlar: dict = field(default_factory=dict)   # turi -> {"id", "mazmun"}: bir qo'ng'iroqda bitta yozuv
    buyurtma: dict = field(default_factory=dict)      # shu qo'ng'iroqdagi buyurtma: maydonlar, o'qib berilgani, id
    qulf: object = field(default=None, repr=False)    # buyurtma_saqla ketma-ketligi (asyncio.Lock, birinchi chaqiruvda)


def _str(v, limit: int = 600) -> str:
    if isinstance(v, (list, tuple)):
        v = ", ".join(str(x) for x in v if x not in (None, ""))
    return " ".join(str(v).split())[:limit] if v not in (None, "") else ""


def _bool(v) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    t = str(v or "").strip().lower().replace("’", "'")
    if t in ("true", "ha", "xa", "yes", "да", "1", "tasdiq"):
        return True
    if t in ("false", "yo'q", "yoq", "no", "нет", "0"):
        return False
    return None


def _digits(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def _lang(ctx: "ToolContext") -> str:
    lang = getattr(ctx, "lang", "uz") or "uz"
    return lang if lang in ("uz", "ru", "en") else "uz"


def _say(texts: dict, lang: str) -> str:
    return texts.get(lang) or texts.get("uz", "")


def _dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)


# ══ Raqamlar so'z bilan ════════════════════════════════════════════════════════════════════════════════════════
def _ru_plural(n: int, forms: tuple[str, str, str]) -> str:
    if 11 <= n % 100 <= 14:
        return forms[2]
    return forms[0] if n % 10 == 1 else forms[1] if 2 <= n % 10 <= 4 else forms[2]


def son_spoken(n: int, lang: str = "uz") -> str:
    n = int(n)
    return number_to_russian(n) if lang == "ru" else number_to_english(n) if lang == "en" else number_to_uzbek(n)


def narx_spoken(som, lang: str = "uz") -> str:
    """Aniq summa: 110 000 so'm → "bir yuz o'n ming so'm"; ru: "сто десять тысяч сумов"."""
    n = int(som)
    if lang == "ru":
        return f"{number_to_russian(n)} {_ru_plural(n, ('сум', 'сума', 'сумов'))}"
    if lang == "en":
        return f"{number_to_english(n)} soum"
    w = number_to_uzbek(n)
    return f"{'bir ' + w if w.startswith('yuz') else w} so'm"


def miqdor_spoken(n: int, birlik: str, lang: str = "uz") -> str:
    if lang == "ru":
        forms = ("бутыль", "бутыли", "бутылей") if birlik == "dona" else ("блок", "блока", "блоков")
        words = number_to_russian(n)
        if birlik == "dona":                                 # бутыль — женский род: одна, две
            words = re.sub(r"\bодин$", "одна", re.sub(r"\bдва$", "две", words))
        return f"{words} {_ru_plural(n, forms)}"
    if lang == "en":
        return f"{number_to_english(n)} {'bottle' if birlik == 'dona' else 'block'}{'s' if n != 1 else ''}"
    return business.miqdor_ogzaki(n, birlik)


def _p_name(kod: str, lang: str, short: bool = False) -> str:
    p = business.mahsulotlar()[kod]
    if lang == "ru":
        return p["ogzaki_ru"]
    return p["ogzaki_qisqa"] if short else p["ogzaki"]


def _qator(q: dict, lang: str) -> str:
    return f"{miqdor_spoken(q['soni'], q['birlik'], lang)} {_p_name(q['kod'], lang)}"


def _join(parts: list[str], lang: str) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    conj = {"ru": " и ", "en": " and "}.get(lang, " va ")
    return ", ".join(parts[:-1]) + conj + parts[-1]


def _bonus_say(bonus: list, lang: str) -> str:
    if not bonus:
        return ""
    items = _join([f"{miqdor_spoken(b['soni'], b['birlik'], lang)} {_p_name(b['kod'], lang, short=True)}"
                   for b in bonus], lang)
    return {"uz": f"Aksiya bo'yicha {items} sovg'a qilinadi.", "ru": f"По акции в подарок {items}.",
            "en": f"As a promotion you get {items} free."}[lang]


# ══ Hisob ══════════════════════════════════════════════════════════════════════════════════════════════════════
def _items(v) -> list[dict]:
    """mahsulotlar argumenti: [{"mahsulot": "s189", "soni": 5}] yoki JSON matn yoki {"s189": 5}."""
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return [{"mahsulot": v, "soni": 0}] if v.strip() else []
    if isinstance(v, dict):
        if "mahsulot" in v or "kod" in v:
            v = [v]
        else:
            v = [{"mahsulot": k, "soni": n} for k, n in v.items()]
    return [x for x in v if isinstance(x, dict)][:10] if isinstance(v, list) else []


def _kam_say(kam: list, lang: str) -> str:
    parts = [f"{_p_name(k['kod'], lang, short=True)} {miqdor_spoken(k['min'], k['birlik'], lang)}" for k in kam]
    if lang == "ru":
        return f"Минимальный заказ: {_join(parts, lang)}."
    if lang == "en":
        return f"The minimum order is {_join(parts, lang)}."
    return f"Kechirasiz, eng kam buyurtma: {_join(parts, lang)}."


def _yaqin_bonus(h, lang: str) -> str:
    """Bonusgacha oz qolgan bo'lsa — bitta yumshoq taklif (aniq fakt, bosimsiz)."""
    soni = {q["kod"]: q["soni"] for q in h.qatorlar}
    have = {b["kod"] for b in h.bonus}
    for b in business.BONUSLAR:
        n = soni.get(b["shart"], 0)
        diff = b["har"] - n
        if n and 0 < diff <= max(1, b["har"] // 5) and b["bonus"] not in have:
            p = business.mahsulotlar()[b["shart"]]
            bp = business.mahsulotlar()[b["bonus"]]
            more = miqdor_spoken(diff, p["birlik"], lang)
            gift = f"{miqdor_spoken(b['soni'], bp['birlik'], lang)} {_p_name(bp['kod'], lang, short=True)}"
            return {"uz": f"Yana {more} qo'shsangiz, aksiya bo'yicha {gift} sovg'a qilinadi.",
                    "ru": f"Если добавить ещё {more}, по акции в подарок {gift}.",
                    "en": f"If you add {more} more, you get {gift} free."}[lang]
    return ""


def _hisob_payload(h, lang: str) -> dict:
    lines = [f"{_qator(q, lang)} — {narx_spoken(q['summa'], lang)}" for q in h.qatorlar]
    jami = narx_spoken(h.jami, lang)
    if len(h.qatorlar) == 1:
        summary = {"uz": f"{_qator(h.qatorlar[0], lang)} {jami} bo'ladi, yetkazib berish bepul.",
                   "ru": f"{_qator(h.qatorlar[0], lang)} — {jami}, доставка бесплатная.",
                   "en": f"{_qator(h.qatorlar[0], lang)} is {jami}, delivery is free."}[lang]
    else:
        summary = {"uz": f"{_join(lines, lang)}; jami {jami}, yetkazib berish bepul.",
                   "ru": f"{_join(lines, lang)}; итого {jami}, доставка бесплатная.",
                   "en": f"{_join(lines, lang)}; total {jami}, delivery is free."}[lang]
    return {"summary": summary, "bonus": _bonus_say(h.bonus, lang), "jami": jami}


def _note_calc(ctx: ToolContext, h) -> None:
    rows = ctx.calc.setdefault("hisoblar", [])
    rows.append({"mahsulotlar": {q["kod"]: q["soni"] for q in h.qatorlar}, "jami": h.jami,
                 **({"kam": [k["kod"] for k in h.kam]} if h.kam else {})})
    del rows[:-10]


_NOMALUM = ("We do not sell \"{x}\". Say what we have: \"Bizda o'n sakkiz butun to'qqiz, o'n va besh litrlik "
            "Biolayf suvi hamda Zam-zam suvi bor.\" For coolers, pumps or other goods → \"Bu bo'yicha operatorimiz "
            "aytadi\" (murojaat_saqla, turi savol).")


async def hisobla(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    items = _items(args.get("mahsulotlar"))
    if not items:
        return _dump({"ok": False, "hint": "Pass mahsulotlar: [{mahsulot: s189|s10|s5|zamzam, soni: n}]. Quantity "
                                           "unknown → ask \"Nechta kerak?\" first."})
    h = business.hisobla(items)
    if not h.qatorlar:
        if h.nomalum:
            return _dump({"ok": False, "nomalum": h.nomalum, "how_to_say": _NOMALUM.format(x=h.nomalum[0])})
        return _dump({"ok": False, "how_to_say": "Quantity unknown — ask: \"Nechta kerak?\""})
    _note_calc(ctx, h)
    pay = _hisob_payload(h, lang)
    out = {"ok": h.ok, "jami_som": h.jami, "qatorlar": [{**q, "summa_soz": narx_spoken(q["summa"], lang)}
                                                       for q in h.qatorlar],
           "bonus": h.bonus}
    say = [pay["summary"], pay["bonus"]]
    if h.kam:
        out["kam"] = h.kam
        say.append(_kam_say(h.kam, lang))
        hint = " Then offer the minimum quantity (one question)."
    else:
        hint = ""
        near = _yaqin_bonus(h, lang)
        if near:
            say.append(near)
            hint = " The last sentence is an optional gentle offer — say it once, never insist."
    if h.nomalum:
        hint += " " + _NOMALUM.format(x=h.nomalum[0])
    out["how_to_say"] = f"Say: \"{' '.join(s for s in say if s)}\"{hint}"
    return _dump(out)


# ══ Buyurtma ═══════════════════════════════════════════════════════════════════════════════════════════════════
_MAYDON = ("manzil", "moljal", "qavat", "ism", "vaqt", "kompaniya", "izoh")
KATTA_BUYURTMA = 300               # bitta mahsulotdan shundan ko'p — bosh operator alohida rasmiylashtiradi


def _tolov(v) -> str:
    t = _str(v, 40).lower().replace("'", "").replace(" ", "")
    for k, keys in (("naqd", ("naqd", "naxt", "nalich", "налич", "cash")), ("click", ("click", "klik", "клик")),
                    ("payme", ("payme", "peym", "пейм", "payme")), ("uzum", ("uzum", "узум")),
                    ("perechisleniye", ("perechis", "перечис", "otkazma", "o'tkazma", "bank", "shartnoma"))):
        if any(x.replace("'", "") in t for x in keys):
            return k
    return ""


def _imzo(data: dict, h) -> str:
    """Tasdiqlatiladigan asosiy maydonlar (mahsulot, manzil, telefon, to'lov): o'zgarsa — qayta o'qib beriladi."""
    return json.dumps([sorted((q["kod"], q["soni"]) for q in h.qatorlar), data.get("manzil", "").lower(),
                       local9(data.get("telefon", "")), data.get("tolov", "")], ensure_ascii=False)


def _toliq(data: dict, h) -> str:
    """Hamma maydonlar: saqlangandan keyin mo'ljal, qavat, izoh ... o'zgarsa — yozuv yangilanadi (o'qib berishsiz)."""
    return json.dumps([_imzo(data, h), [data.get(k, "") for k in _MAYDON]], ensure_ascii=False)


def _gap(text: str) -> str:
    """Mijoz aytgan matn bitta gap ichida qolsin (dvigatelning gaplar byudjeti o'qib berishni kesmasin)."""
    return re.sub(r"\s*[.!?]+\s*", ", ", _str(text, 300)).strip(" ,")


def _qavat(floor: str, lang: str) -> str:
    f = floor.strip()
    if not f:
        return ""
    if not f.isdigit():
        return f", {_gap(f)} {'этаж' if lang == 'ru' else 'floor' if lang == 'en' else 'qavat'}"
    n = int(f)
    if lang == "ru":
        return f", этаж {number_to_russian(n)}"
    if lang == "en":
        return f", floor {number_to_english(n)}"
    w = number_to_uzbek(n)
    return f", {w}{'nchi' if w[-1] in 'aeiou' else 'inchi'} qavat"


def _readback(data: dict, h, lang: str, caller: str = "") -> str:
    """O'qib berish — ATAYLAB uch gap (buyurtma; manzil, telefon, to'lov; savol): dvigatel bitta javobda ko'pi bilan
    VL_MAX_SENTENCES (+1 raqam bo'lsa) gap aytadi, ortig'i — "Hammasi to'g'rimi?" — kesilib qolardi."""
    items = _join([_qator(q, lang) for q in h.qatorlar], lang)
    jami = narx_spoken(h.jami, lang)
    gift = _join([f"{miqdor_spoken(b['soni'], b['birlik'], lang)} {_p_name(b['kod'], lang, short=True)}"
                  for b in h.bonus], lang)
    addr = _gap(data["manzil"]) + (f", {_gap(data['moljal'])}" if data.get("moljal") else "")
    addr += _qavat(re.sub(r"(?i)\s*(qavat|etaj|этаж)\s*", "", data.get("qavat", "")), lang)
    tolov = data.get("tolov", "")
    same = local9(data["telefon"]) == local9(caller)
    if lang == "ru":
        # ruscha raqam so'zlarini raqam guard'i tanimaydi — raqam aytilmaydi
        tel = "этот номер" if same else "номер, который вы назвали"
        s1 = f"Ваш заказ: {items}, итого {jami}" + (f", по акции в подарок {gift}" if gift else "") + "."
        s2 = f"Адрес: {addr}, телефон — {tel}" + (f", оплата {_TOLOV_RU[tolov]}" if tolov else "") + "."
        return f"{s1} {s2} Всё верно?"
    if lang == "en":
        s1 = f"Your order: {items}, total {jami}" + (f", plus {gift} free" if gift else "") + "."
        s2 = f"Address: {addr}, phone {'this number' if same else 'the number you gave'}" + (
            f", payment {TOLOV[tolov]}" if tolov else "") + "."
        return f"{s1} {s2} Is everything correct?"
    s1 = f"Buyurtmangiz: {items}, jami {jami}" + (f", aksiya bo'yicha {gift} sovg'a" if gift else "") + "."
    s2 = f"Manzil: {addr}, telefon {phone_spoken(data['telefon'])}" + (f", to'lov {TOLOV[tolov]}" if tolov else "") + "."
    return f"{s1} {s2} Hammasi to'g'rimi?"


def _tasdiq_say(lang: str, ozgardi: bool = False) -> str:
    if business.dam_olish():
        t = {"uz": "Buyurtmangiz qabul qilindi. Bugun dam olish kuni, operatorimiz keyingi ish kuni qo'ng'iroq qilib "
                   "tasdiqlaydi.",
             "ru": "Ваш заказ принят. Сегодня выходной, оператор позвонит вам в следующий рабочий день.",
             "en": "Your order is accepted. Today is a day off; our operator will call you on the next working day."}
    elif business.ish_vaqti():
        t = {"uz": "Buyurtmangiz qabul qilindi. Yigirma to'rt soat ichida yetkazib beramiz, kuryerimiz borishdan oldin "
                   "qo'ng'iroq qiladi.",
             "ru": "Ваш заказ принят. Доставим в течение двадцати четырёх часов, курьер позвонит перед приездом.",
             "en": "Your order is accepted. We deliver within twenty four hours; the courier will call before coming."}
    else:
        t = {"uz": "Buyurtmangiz qabul qilindi. Ertalab operatorimiz qo'ng'iroq qilib tasdiqlaydi, yigirma to'rt soat "
                   "ichida yetkazib beramiz.",
             "ru": "Ваш заказ принят. Утром оператор позвонит для подтверждения, доставим в течение суток.",
             "en": "Your order is accepted. Our operator will call you in the morning to confirm."}
    say = _say(t, lang)
    if ozgardi:                                     # birinchi gapga qo'shiladi (gaplar byudjeti)
        say = {"uz": "O'zgarish kiritildi, b", "ru": "Изменения внесены, в", "en": "The change is saved, y"}[lang] + \
            say[1:]
    return say


async def _oldingi(ctx: ToolContext, phone: str) -> dict | None:
    if "oldingi" not in ctx.buyurtma:
        try:
            ctx.buyurtma["oldingi"] = await asyncio.to_thread(buyurtma.oxirgi, phone) if phone else None
        except Exception as e:  # noqa: BLE001 — taklif qilinmasa ham buyurtma qabul qilinadi
            print(f"  [BUYURTMA] oldingi buyurtma o'qilmadi: {e!r}", flush=True)
            ctx.buyurtma["oldingi"] = None
    return ctx.buyurtma["oldingi"]


def _ask(missing: str, how: str, **extra) -> str:
    return _dump({"ok": False, "missing": [missing], **extra, "how_to_say": how})


async def buyurtma_saqla(args: dict, ctx: ToolContext) -> str:
    # bir LLM raundidagi bir nechta chaqiruv (vl_llm asyncio.gather) ketma-ket bajarilsin: ikki marta saqlanmasin
    if ctx.qulf is None:
        ctx.qulf = asyncio.Lock()
    async with ctx.qulf:
        return await _buyurtma_saqla(args, ctx)


async def _buyurtma_saqla(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    st = ctx.buyurtma
    if not st.get("id") and ctx.lead.get("buyurtma"):   # uzilgan qo'ng'iroq tiklandi (xotira): o'sha buyurtma
        st["id"] = ctx.lead["buyurtma"]
    data = dict(st.get("data") or {})
    for k in _MAYDON:                                   # shu qo'ng'iroqda aytilganlar saqlanadi (qisman chaqiruv)
        v = _str(args.get(k), 400)
        if v:
            data[k] = v
    tolov = _tolov(args.get("tolov"))
    if tolov:
        data["tolov"] = tolov
    elif _str(args.get("tolov")) and "tolov" not in data:
        return _ask("tolov", "Payment methods: naqd, Click, Payme, Uzum or perechisleniye (companies). Ask which one "
                             "(card payment = Click, Payme or Uzum).")
    items = _items(args.get("mahsulotlar")) or st.get("items") or []
    h = business.hisobla(items)
    if not h.qatorlar:
        if h.nomalum:
            return _dump({"ok": False, "nomalum": h.nomalum, "how_to_say": _NOMALUM.format(x=h.nomalum[0])})
        return _ask("mahsulotlar", "Ask what and how many: \"Qaysi suvdan va nechta kerak?\"")
    if h.kam:
        return _dump({"ok": False, "kam": h.kam, "how_to_say": (
            f"Say: \"{_kam_say(h.kam, lang)}\" Offer the minimum quantity; never accept less.")})
    katta = [q for q in h.qatorlar if q["soni"] > KATTA_BUYURTMA]
    if katta:
        return _dump({"ok": False, "katta": katta, "how_to_say": (
            f"Unusually large quantity ({', '.join(q['nom'] + ' x' + str(q['soni']) for q in katta)}). Confirm the "
            "number "
            "once; if it is really that much, such orders are arranged by our senior operator → operator_ulash "
            "(sabab: katta buyurtma).")})
    st["items"] = [{"mahsulot": q["kod"], "soni": q["soni"]} for q in h.qatorlar]
    tel_arg = _str(args.get("telefon"), 40)
    if tel_arg and _digits(tel_arg) and not local9(tel_arg):
        return _dump({"ok": False, "phone_missing": True, "how_to_say": (
            "That phone number is incomplete. Ask it again (nine digits after plus nine nine eight), repeat it back "
            "in groups, then call again with telefon.")})
    phone = next((p for p in (tel_arg, data.get("telefon", ""), ctx.phone, ctx.lead.get("telefon", ""))
                  if local9(p)), "")
    if phone:
        data["telefon"] = local9(phone)
        if local9(phone) != local9(ctx.phone):
            ctx.lead["telefon"] = data["telefon"]      # raqam guard'i: o'qib berishda bu raqam aytilishi mumkin
    st["data"] = data
    if not data.get("manzil"):
        old = await _oldingi(ctx, data.get("telefon", ""))
        if old and old.get("manzil"):
            qisqa = _gap(old["manzil"].split(",")[0])[:60]
            return _ask("manzil", (
                f"This number ordered before to: \"{old['manzil']}\" (landmark: {old.get('moljal') or '-'}, floor: "
                f"{old.get('qavat') or '-'}). Ask: \"Oldingi manzilingizga — {qisqa} — yetkazaylikmi?\" Yes → call "
                "again with manzil, moljal and qavat exactly as above; no → ask the new address."),
                oldingi_manzil=old["manzil"], oldingi_moljal=old.get("moljal", ""), oldingi_qavat=old.get("qavat", ""))
        return _ask("manzil", "Ask the delivery address: district, street, house and flat (one question).")
    if not data.get("telefon"):
        return _dump({"ok": False, "phone_missing": True, "how_to_say": (
            "Ask the phone number for the courier, repeat it back in groups, then call again with telefon.")})
    if data.get("tolov") == "perechisleniye" and not data.get("kompaniya"):
        return _ask("kompaniya", "Bank transfer → ask the company name: \"Kompaniyangiz nomini aytib yuborasizmi?\"")
    if not data.get("tolov") and (not st.get("tolov_soraldi") or
                                  time.monotonic() - st.get("tolov_soraldi_t", 0) < config.BUYURTMA_TASDIQ_SECS):
        # BIOLIFE: savol mijozga haqiqatan aytilmaguncha (model bir turnda qayta chaqirsa) o'tkazib yuborilmaydi
        st["tolov_soraldi"] = True
        st.setdefault("tolov_soraldi_t", time.monotonic())
        return _ask("tolov", "Ask once: \"To'lovni naqd qilasizmi yoki Click, Payme, Uzum orqalimi?\" Then WAIT for the "
                             "answer and call again (if they do not know yet — call again without tolov).")
    imzo, toliq = _imzo(data, h), _toliq(data, h)
    if st.get("saqlangan") == imzo:                     # asosiy maydonlar saqlanganidek
        if st.get("saqlangan_toliq") == toliq or not st.get("id"):
            return _dump({"ok": True, "buyurtma": st.get("id"), "saved": True,
                          "how_to_say": f"Already saved. Say: \"{_tasdiq_say(lang)}\""})
        # mo'ljal, qavat, vaqt, izoh ... o'zgardi — tasdiqlatish shart emas, yozuv va guruh yangilanadi
        return await _yoz(ctx, data, h, imzo, toliq, lang, faqat_qoshimcha=True)
    tasdiq = _bool(args.get("tasdiqlandi"))
    if not tasdiq or st.get("oqildi") != imzo:
        st["oqildi"], st["oqildi_t"] = imzo, time.monotonic()
        return _dump({"ok": False, "need_confirm": True, "telefon": data["telefon"], "how_to_say": (
            f"Say exactly, nothing before or after: \"{_readback(data, h, lang, ctx.phone)}\" Then WAIT for the "
            "answer. Yes → call buyurtma_saqla again with the same data and tasdiqlandi true; a correction → call "
            "again with the corrected field (always the FULL product list).")})
    if time.monotonic() - st.get("oqildi_t", 0) < config.BUYURTMA_TASDIQ_SECS:
        # o'qib berish hali aytilmagan (model bir turnning o'zida o'zi "tasdiqlamoqda")
        return _dump({"ok": False, "need_confirm": True, "how_to_say": (
            "The customer has not heard the read-back yet. Say the read-back from the previous result and WAIT for "
            "the customer's answer; only then call with tasdiqlandi true.")})
    return await _yoz(ctx, data, h, imzo, toliq, lang)


async def _yoz(ctx: ToolContext, data: dict, h, imzo: str, toliq: str, lang: str,
               faqat_qoshimcha: bool = False) -> str:
    """Bazaga (yangi yoki o'sha yozuv) + guruhga (fonda). Baza ishlamasa ham buyurtma guruhga ketadi."""
    st = ctx.buyurtma
    row = {**data, "mahsulotlar": h.qatorlar, "bonus": h.bonus, "jami": h.jami, "ish_vaqtida": business.ish_vaqti()}
    bid = st.get("id")
    ozgardi = bool(bid)

    def work():
        if bid and buyurtma.yangila(bid, row):
            return bid
        return buyurtma.saqla(row, call_id=ctx.call_id, phone=ctx.phone, yonalish=ctx.direction)
    try:
        bid = await asyncio.to_thread(work)
    except Exception as e:  # noqa: BLE001 — buyurtma yo'qolmasin: guruhga baribir yuboriladi
        print(f"  ⛔ [BUYURTMA] bazaga yozilmadi: {e!r}", flush=True)
        alert.event("buyurtma_yozilmadi", {"xato": str(e)[:120]}, "crit", ctx.call_id,
                    f"Buyurtma bazaga yozilmadi ({str(e)[:80]}) — guruhdagi xabarni tekshiring")
        bid = None
    msg = {**row, "id": bid, "phone": ctx.phone, "yonalish": ctx.direction, "created_at": murojaat.now_iso()}
    guruh.fonda(guruh.buyurtma_matn(msg, ozgardi=ozgardi),
                (lambda ok, i=bid: buyurtma.belgila_telegram(i, ok)) if bid else None,
                kalit=f"buyurtma #{bid}" if bid else "buyurtma (bazasiz)")
    st.update({"saqlangan": imzo, "saqlangan_toliq": toliq})
    if bid is None:
        return _dump({"ok": True, "warning": "db", "how_to_say": f"Say: \"{_tasdiq_say(lang)}\""})
    st["id"] = bid
    ctx.saves += 1
    ctx.lead.update({"buyurtma": bid, "jami": h.jami, "telefon": data["telefon"],
                     **({"ism": data["ism"]} if data.get("ism") else {})})
    _step(ctx, "buyurtma_qabul_qilindi")
    print(f"  🛒 [BUYURTMA] {ctx.call_id[:8]}: #{bid} {'o`zgardi' if ozgardi else 'yangi'} "
          f"({len(h.qatorlar)} mahsulot, {h.jami} so'm)", flush=True)
    if faqat_qoshimcha:
        say = {"uz": "O'zgarishni yozib qo'ydim.", "ru": "Изменение записала.", "en": "I've noted the change."}[lang]
        return _dump({"ok": True, "buyurtma": bid, "how_to_say": f"Say: \"{say}\" Then ask if there is anything "
                                                                  "else."})
    return _dump({"ok": True, "buyurtma": bid, "how_to_say": f"Say: \"{_tasdiq_say(lang, ozgardi)}\" Then ask if "
                                                               "there is anything else."})


# ══ Murojaatlar ════════════════════════════════════════════════════════════════════════════════════════════════
_MATN_KEYS = {"matn", "sabab", "mahsulot", "mijoz_istagi", "izoh", "qachon", "vaqt"}
_KECH: dict = {}                    # (call_id, turi) -> (asyncio.Task, asyncio.Event): guruhga kechiktirilgan xabar


def _merge(old: dict, new: dict) -> dict:
    """Bir qo'ng'iroqdagi o'sha murojaat: yangi maydonlar qo'shiladi; erkin matn o'zgarsa — ikkalasi qoladi."""
    out = dict(old)
    for k, v in new.items():
        o = out.get(k)
        if (k in _MATN_KEYS and isinstance(o, str) and isinstance(v, str) and o and v and o != v and o not in v
                and v not in o):
            out[k] = f"{o} | {v}"[:1200]
        else:
            out[k] = v
    return out


def _clean_mazmun(v) -> dict:
    if isinstance(v, str):
        try:
            parsed = json.loads(v) if v.strip().startswith("{") else None
        except ValueError:
            parsed = None
        v = parsed if isinstance(parsed, dict) else {"matn": v}
    if not isinstance(v, dict):
        return {}
    out = {}
    for k, x in list(v.items())[:20]:
        if x in (None, "", [], {}):
            continue
        out[_str(k, 40)] = x if isinstance(x, (bool, int, float)) else _str(
            json.dumps(x, ensure_ascii=False) if isinstance(x, (list, dict)) else x, 600)
    return out


def _phone(ctx: ToolContext, extra=None) -> str:
    for src in (extra, ctx.phone, ctx.lead.get("telefon")):
        if len(_digits(src)) >= 9:
            return str(src)
    return ""


def _step(ctx: ToolContext, step: str) -> None:
    cur = ctx.lead.get("keyingi_qadam")
    if _STEP_RANK.get(step, 0) >= _STEP_RANK.get(cur, -1):
        ctx.lead["keyingi_qadam"] = step


async def _save(ctx: ToolContext, turi: str, mazmun: dict) -> int | None:
    """Bitta qo'ng'iroqda bitta turdagi murojaat — bitta yozuv (keyingi chaqiruv yangilaydi). Xatoda None + alert."""
    prev = ctx.murojaatlar.get(turi) or {}
    data = _merge(prev.get("mazmun") or {}, mazmun)

    def work():
        if prev.get("id") and murojaat.yangila(prev["id"], data):
            return prev["id"]
        return murojaat.saqla(turi, data, call_id=ctx.call_id, phone=ctx.phone, lang=_lang(ctx))
    try:
        mid = await asyncio.to_thread(work)
    except Exception as e:  # noqa: BLE001
        print(f"  ⛔ [MUROJAAT] {turi} yozilmadi: {e!r}", flush=True)
        alert.event("murojaat_yozilmadi", {"turi": turi, "xato": str(e)[:120]}, "crit", ctx.call_id,
                    f"Murojaat ({turi}) bazaga yozilmadi: {str(e)[:100]}")
        return None
    ctx.murojaatlar[turi] = {"id": mid, "mazmun": data}
    ctx.saves += 1
    ids = ctx.lead.setdefault("murojaatlar", [])
    tag = f"{turi}#{mid}"
    if tag not in ids:
        ids.append(tag)
    # journal'ga mazmun (ism, raqam, shikoyat matni) yozilmaydi — faqat maydon nomlari (PII faqat biolife.db da)
    print(f"  📝 [MUROJAAT] {ctx.call_id[:8]}: #{mid} {turi} ({', '.join(sorted(data))[:160]})", flush=True)
    return mid


def _guruhga(ctx: ToolContext, turi: str, kechikish: float | None = None) -> None:
    """Murojaatni guruhga yuborish: GURUH_KECHIKISH_SECS jimlikdan keyin bitta xabar (shu qo'ng'iroqdagi qo'shimchalar
    bilan). Qayta chaqirilsa — kutish yangidan boshlanadi."""
    key = (ctx.call_id, turi)
    old = _KECH.get(key)
    if old is not None and not old[0].done():
        old[0].cancel()
    delay = GURUH_KECHIKISH_SECS if kechikish is None else kechikish
    ish = business.ish_vaqti()
    now = asyncio.Event()                        # shutdown() — kutmasdan darhol yuborish

    async def run():
        try:
            await asyncio.wait_for(now.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        rec = ctx.murojaatlar.get(turi) or {}
        mid, mazmun = rec.get("id"), rec.get("mazmun") or {}
        if _KECH.get(key, (None,))[0] is asyncio.current_task():
            _KECH.pop(key, None)
        yangi = bool(rec.get("guruhda"))
        rec["guruhda"] = True                        # keyingi xabar — "yangilandi" (qo'shimcha ma'lumot keldi)
        ok = await guruh.yubor(guruh.murojaat_matn(turi, mazmun, ctx.phone, mid, ish, yangilandi=yangi),
                               kalit=f"{turi} #{mid}")
        if mid:
            note = {"telegram_yuborildi": murojaat.now_iso()} if ok else {"telegram_xato": murojaat.now_iso()}
            try:
                await asyncio.to_thread(murojaat.yangila, mid, note)
            except Exception as e:  # noqa: BLE001
                print(f"  [GURUH] murojaat #{mid} yangilanmadi: {e!r}", flush=True)
        return ok
    task = asyncio.get_running_loop().create_task(run())
    _KECH[key] = (task, now)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())


SAVED_FAIL = {"uz": "Kechirasiz, hozir yozib qo'ya olmadim, iltimos birozdan so'ng qayta qo'ng'iroq qiling.",
              "ru": "Извините, сейчас не получилось записать, пожалуйста, перезвоните чуть позже.",
              "en": "Sorry, I couldn't save it right now; please call again a little later."}
PHONE_ASK = ("We have no phone number for a callback. Ask for their number now, repeat it back in groups, then call "
             "again with the number (mazmun.telefon). Do not promise a callback before that.")


def _vaqtida(uz_ish: str, uz_tash: str, ru_ish: str, ru_tash: str, lang: str) -> str:
    ish = business.ish_vaqti()
    if lang == "ru":
        return ru_ish if ish else ru_tash
    return uz_ish if ish else uz_tash


async def murojaat_saqla(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    turi = _str(args.get("turi"), 20).lower()
    if turi not in TURI_TOOL:
        return _dump({"ok": False, "hint": f"turi must be one of {', '.join(TURI_TOOL)} (an order → buyurtma_saqla, "
                                           "the senior operator → operator_ulash)."})
    mazmun = _clean_mazmun(args.get("mazmun"))
    if not mazmun:
        return _dump({"ok": False, "hint": "mazmun is empty — collect the details first, then call again."})
    if mazmun.get("ism"):
        ctx.lead["ism"] = mazmun["ism"]
    if mazmun.get("telefon") and len(_digits(mazmun["telefon"])) >= 9:
        ctx.lead["telefon"] = mazmun["telefon"]
    if turi == "qayta_qongiroq" and not mazmun.get("qachon") and not (ctx.murojaatlar.get(turi) or {}).get(
            "mazmun", {}).get("qachon"):
        return _dump({"ok": False, "missing": ["qachon"], "how_to_say": (
            "Ask when to call back: \"Qachon qo'ng'iroq qilsam qulay bo'ladi?\" Then call again with mazmun.qachon.")})
    mid = await _save(ctx, turi, mazmun)
    if mid is None:
        return _dump({"ok": False, "how_to_say": f"Say: \"{_say(SAVED_FAIL, lang)}\" Never say it was recorded."})
    _step(ctx, {"shikoyat": "qayta_qongiroq", "savol": "qayta_qongiroq", "qayta_qongiroq": "qayta_qongiroq",
                "qaytarish": "qayta_qongiroq"}[turi])
    out = {"ok": True, "murojaat": mid}
    if not _phone(ctx, mazmun.get("telefon")):
        out["phone_missing"] = True
        out["how_to_say"] = "Saved. " + PHONE_ASK
        return _dump(out)
    _guruhga(ctx, turi)
    if turi == "shikoyat":
        say = _vaqtida("Shikoyatingizni to'liq yozib oldim, mas'ul xodimimiz tez orada siz bilan bog'lanadi.",
                       "Shikoyatingizni to'liq yozib oldim, ertalab mas'ul xodimimiz siz bilan bog'lanadi.",
                       "Я полностью записала вашу жалобу, ответственный сотрудник скоро с вами свяжется.",
                       "Я полностью записала вашу жалобу, утром ответственный сотрудник с вами свяжется.", lang)
    elif turi == "qayta_qongiroq":
        say = {"uz": "Yozib qo'ydim, aytgan vaqtingizda qo'ng'iroq qilamiz.",
               "ru": "Записала, позвоним вам в удобное время.",
               "en": "Noted, we will call you at the time you said."}[lang]
    elif turi == "qaytarish":
        say = _vaqtida("Murojaatingizni yozib qo'ydim, operatorimiz qaytarish shartlarini aniqlab, siz bilan "
                       "bog'lanadi.",
                       "Murojaatingizni yozib qo'ydim, ertalab operatorimiz siz bilan bog'lanadi.",
                       "Ваше обращение записано, оператор уточнит условия возврата и свяжется с вами.",
                       "Ваше обращение записано, утром оператор с вами свяжется.", lang)
    else:
        say = _vaqtida("Savolingizni yozib qo'ydim, operatorimiz aniqlab, siz bilan bog'lanadi.",
                       "Savolingizni yozib qo'ydim, ertalab operatorimiz aniqlab, siz bilan bog'lanadi.",
                       "Ваш вопрос записан, оператор уточнит и свяжется с вами.",
                       "Ваш вопрос записан, утром оператор уточнит и свяжется с вами.", lang)
    out["how_to_say"] = f"Say: \"{say}\" Then ask if there is anything else."
    return _dump(out)


# ══ Bosh operator ══════════════════════════════════════════════════════════════════════════════════════════════
_UUID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")


def _next_path(ctx: ToolContext) -> str:
    return os.path.join(config.CALLS_DIR, f"{ctx.call_id}.next")


def _jonli_mumkin(ctx: ToolContext) -> bool:
    return (config.OPERATOR_ULASH and len(_digits(config.BOSH_OPERATOR_RAQAM)) == 9
            and bool(_UUID_RE.match(ctx.call_id or "")) and business.bosh_operator_bor())


def _write_next(path: str, number: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="ascii") as f:
        f.write(number)
    # 0640: Asterisk faylni CALLS_DIR default ACL (u:asterisk:rw) orqali o'qiydi — ACL mask'i guruh bitidan olinadi;
    # 0600 bo'lsa Asterisk ko'rmaydi va ulash jimgina bo'lmaydi
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


async def operator_ulash(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    if ctx.handoff == "operator":
        return _dump({"ok": True, "already": True, "how_to_say": "The transfer is already in progress — say nothing."})
    sabab = _str(args.get("sabab"), 300) or "mijoz operator bilan gaplashmoqchi"
    live = _jonli_mumkin(ctx)
    if live:
        try:
            await asyncio.to_thread(_write_next, _next_path(ctx), _digits(config.BOSH_OPERATOR_RAQAM))
        except OSError as e:
            print(f"  ⛔ [OPERATOR] .next yozilmadi: {e!r} — qayta qo'ng'iroq", flush=True)
            alert.event("operator_ulash_xato", {"xato": str(e)[:120]}, "crit", ctx.call_id,
                        "Bosh operatorga ulab bo'lmadi (.next fayl yozilmadi) — qayta qo'ng'iroq yozildi")
            live = False
    mid = await _save(ctx, "operator", {"sabab": sabab, "jonli_ulandi": live})
    _step(ctx, "operator")
    if live:
        ctx.handoff = "operator"
        ctx.end_requested = True                 # ibora chalingach bot go'shak qo'yadi, Asterisk ulaydi (§6)
        _guruhga(ctx, "operator", kechikish=2.0)
        print(f"  👩‍💼 [OPERATOR] {ctx.call_id[:8]}: jonli ulash (murojaat #{mid})", flush=True)
        return _dump({"ok": True, "handoff": "operator", **({"murojaat": mid} if mid else {}),
                      "how_to_say": f"Say exactly: \"{_say(business.OPERATOR_TRANSFER_TEXTS, lang)}\" — nothing else."})
    if mid is None:
        return _dump({"ok": False, "how_to_say": f"Say: \"{_say(SAVED_FAIL, lang)}\""})
    if not _phone(ctx):
        return _dump({"ok": True, "murojaat": mid, "phone_missing": True, "how_to_say": "Saved. " + PHONE_ASK})
    _guruhga(ctx, "operator")
    if business.bosh_operator_bor():
        say = {"uz": "Savolingizni bosh operatorimizga yetkazdim, u tez orada shu raqamingizga qo'ng'iroq qiladi.",
               "ru": "Я передала ваш вопрос старшему оператору, он скоро перезвонит вам на этот номер.",
               "en": "I've passed your question to our senior operator; they will call you back soon."}
    else:
        say = {"uz": "Savolingizni bosh operatorimizga yetkazdim, u ish vaqtida shu raqamingizga qo'ng'iroq qiladi.",
               "ru": "Я передала ваш вопрос старшему оператору, он перезвонит вам в рабочее время.",
               "en": "I've passed your question to our senior operator; they will call you back in working hours."}
    return _dump({"ok": True, "murojaat": mid, "how_to_say": f"Say: \"{_say(say, lang)}\" Then ask if there is "
                                                             "anything else."})


# ══ Dvigatel ilgaklari ═════════════════════════════════════════════════════════════════════════════════════════
# vl_llm: shu tool muvaffaqiyatli ("handoff" natijada) bo'lsa — LLM'ning keyingi raundi yo'q, shu ibora aytiladi
HANDOFF_TOOLS = {"operator_ulash": business.OPERATOR_TRANSFER_TEXTS}
# vl_llm (# BIOLIFE): argumentida manzil, telefon, shikoyat matni bor tool'lar — journal'ga faqat kalit nomlari
LOG_YASHIRIN = ("buyurtma_saqla", "murojaat_saqla", "operator_ulash")
# vl_llm: model "qarab beraman / yozib qo'yaman" deb tool chaqirmasa — bir martalik eslatma
NUDGE_NOTE = ("[SYSTEM: You said you would check or record something but called no tool. Call the tool NOW "
              "(hisobla / buyurtma_saqla / murojaat_saqla / operator_ulash) and then say its how_to_say — or, if "
              "nothing needs a tool, continue without announcing anything.]")
# vl_call: suhbat vaqti tugayapti (VL_MAX_CALL_SECS - 75 s)
WRAP_UP_PROMPT = ("[SYSTEM: Suhbat vaqti tugayapti (bir daqiqa qoldi). Shu gapni tugat; kelishilgan buyurtma bo'lsa — "
                  "buyurtma_saqla (o'qib berib, tasdiqlatib), javobsiz savol bo'lsa — murojaat_saqla (turi savol), "
                  "keyin xayrlash va end_call.]")


def handoff_bekor(ctx: ToolContext) -> None:
    """vl_call (# BIOLIFE): o'tkazish iborasi eshitilmay javob bekor bo'ldi (mijoz gapni davom ettirdi) — ulash
    qoldiriladi: .next o'chiriladi, go'shak so'rovi qaytariladi. LLM birlashgan gapga yana operator_ulash chaqiradi."""
    if ctx.handoff != "operator":
        return
    ctx.handoff = ""
    ctx.end_requested = False
    try:
        os.remove(_next_path(ctx))
    except OSError:
        pass
    pending = _KECH.pop((ctx.call_id, "operator"), None)     # "jonli ulandi" xabari hali ketmagan — bekor
    if pending is not None and not pending[0].done():
        pending[0].cancel()
    rec = ctx.murojaatlar.get("operator")
    if rec:
        rec.setdefault("mazmun", {})["jonli_ulandi"] = False


def qayta_qongiroq(ctx: ToolContext, sabab: str, turns: list | None = None) -> None:
    """Dvigatel operator qayta qo'ng'iroq qilishini va'da qilgan (qutqaruv yoki tool'siz va'da): murojaat
    (qayta_qongiroq) fonda yoziladi va guruhga ketadi. Sinxron joydan (event loop ichida) chaqiriladi."""
    last = [f"{'Mijoz' if t.get('user_text') else 'Bot'}: {t.get('user_text') or t.get('bot_text')}"
            for t in (turns or [])[-4:] if t.get("user_text") or t.get("bot_text")]
    data = {"sabab": sabab, "qachon": "imkon qadar tezroq", **({"oxirgi_gaplar": " | ".join(last)[:800]} if last
                                                                 else {})}
    phone = ctx.phone or ctx.lead.get("telefon", "")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    ish = business.ish_vaqti()

    def on_saved(mid):
        if loop is None or mid is None:
            return
        matn = guruh.murojaat_matn("qayta_qongiroq", data, phone, mid, ish)
        loop.call_soon_threadsafe(lambda: guruh.fonda(matn, kalit=f"qayta_qongiroq #{mid}"))
    murojaat.saqla_fonda("qayta_qongiroq", data, call_id=ctx.call_id, phone=phone, lang=_lang(ctx),
                         on_saved=on_saved)


async def startup(path: str | None = None, interval: float | None = None) -> bool:
    """vl_call.prepare (# KUMUSH): mahsulotlar paketi tekshiruvi va guruh sozlamasi — ogohlantirish bilan."""
    if business.KATALOG_XATO:
        print(f"  ⛔ [MAHSULOT] {business.KATALOG_XATO} — standart narxlar (anketa) ishlatiladi", flush=True)
        await asyncio.to_thread(alert.event, "mahsulotlar_xato", {"xato": business.KATALOG_XATO}, "crit", "",
                                f"kompaniya/mahsulotlar.json o'qilmadi ({business.KATALOG_XATO[:100]}) — bot "
                                "standart narxlarni aytadi, faylni tuzating")
    if not (config.GURUH_TG_TOKEN and config.GURUH_TG_CHAT):
        print("  ⚠ [GURUH] GURUH_TG_TOKEN / GURUH_TG_CHAT yo'q — buyurtmalar faqat dashboard'da", flush=True)
    if config.OPERATOR_ULASH and len(_digits(config.BOSH_OPERATOR_RAQAM)) != 9:
        print("  ⚠ [OPERATOR] OPERATOR_ULASH=1, lekin BOSH_OPERATOR_RAQAM 9 raqam emas — jonli ulash o'chiq",
              flush=True)
    return True


async def shutdown(timeout: float = 20) -> None:
    """vl_call.serve to'xtashi (# KUMUSH): kutayotgan guruh xabarlari darhol yuboriladi va tugashi kutiladi."""
    pending = []
    for task, now in list(_KECH.values()):
        if not task.done():
            now.set()
            pending.append(task)
    if pending:
        await asyncio.wait(pending, timeout=timeout)
    for _ in range(3):
        await murojaat.drain(timeout)                # qayta_qongiroq ilgagi: yozuvdan keyin guruh xabari qo'yiladi
        await asyncio.sleep(0.05)                    # call_soon_threadsafe navbatidagilar ishga tushsin
        await guruh.drain(timeout)
        if not murojaat._BG and not guruh._BG:
            break


# ══ Sxema va dispatch ══════════════════════════════════════════════════════════════════════════════════════════
_S = {"type": "string"}
_ITEMS = {"type": "array", "description": "products and quantities — always the FULL list of the order (on a change "
                                          "pass the whole list again)", "items": {
    "type": "object", "properties": {
        "mahsulot": {"type": "string", "enum": ["s189", "s10", "s5", "zamzam"],
                     "description": "s189 = 18,9 l, s10 = 10 l, s5 = 5 l, zamzam = Zam-zam 0,33 l (block)"},
        "soni": {"type": "integer", "description": "pieces (blocks for zamzam)"}},
    "required": ["mahsulot", "soni"]}}
TOOLS = [{
    "function_declarations": [
        {
            "name": "hisobla",
            "description": ("Price of a quantity: line sums, total, promotion bonus and the minimum order check. Call "
                            "it whenever a total or a bonus is needed; never compute it yourself."),
            "parameters": {"type": "object", "properties": {"mahsulotlar": _ITEMS}, "required": ["mahsulotlar"]},
        },
        {
            "name": "buyurtma_saqla",
            "description": ("Take an order. Call with everything known so far: it asks for the missing field, then "
                            "gives the read-back; after the customer agrees call again with tasdiqlandi true — it "
                            "saves the order and sends it to our team."),
            "parameters": {"type": "object", "properties": {
                "mahsulotlar": _ITEMS,
                "manzil": {"type": "string", "description": "district, street, house, flat"},
                "moljal": {"type": "string", "description": "landmark"},
                "qavat": {"type": "string", "description": "floor"},
                "telefon": {"type": "string", "description": "only if they gave another number"},
                "ism": _S,
                "vaqt": {"type": "string", "description": "convenient delivery time if said"},
                "tolov": {"type": "string", "enum": list(TOLOV)},
                "kompaniya": {"type": "string", "description": "company name for bank transfer"},
                "izoh": {"type": "string", "description": "anything else for the courier/operator (e.g. bottle "
                                                          "question)"},
                "tasdiqlandi": {"type": "boolean", "description": "true ONLY after the customer confirmed the "
                                                                  "read-back"},
            }, "required": ["mahsulotlar"]},
        },
        {
            "name": "murojaat_saqla",
            "description": ("Record a request for our staff (sent to the team): shikoyat (complaint), savol (question "
                            "we could not answer), qayta_qongiroq (call back later), qaytarish (return/exchange)."),
            "parameters": {"type": "object", "properties": {
                "turi": {"type": "string", "enum": list(TURI_TOOL)},
                "mazmun": {"type": "object", "description": "details", "properties": {
                    "matn": {"type": "string", "description": "what the customer said / wants, short"},
                    "qachon": {"type": "string", "description": "when to call back"},
                    "vaqt": {"type": "string", "description": "when it happened"},
                    "mahsulot": _S, "buyurtma": _S, "ism": _S,
                    "telefon": {"type": "string", "description": "only if they gave another number"}}},
            }, "required": ["turi", "mazmun"]},
        },
        {
            "name": "operator_ulash",
            "description": ("Pass the call to our senior operator (a human): unusual question, the customer asks for "
                            "an operator / a human, or is upset."),
            "parameters": {"type": "object", "properties": {"sabab": {"type": "string", "description": "why, short"}},
                           "required": ["sabab"]},
        },
        {
            "name": "end_call",
            "description": "Hang up after the goodbye sentence has been said.",
            "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}},
        },
    ]
}]

_NUMERIC = ("jami",)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def clean_lead(args: dict) -> dict:
    """tahlil.merge uchun: bo'shlar tashlanadi, raqam — raqam, sana — YYYY-MM-DD, keyingi_qadam — NEXT_STEPS dan."""
    out = {}
    for k, v in (args or {}).items():
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        if k in _NUMERIC:
            try:
                v = int(float(str(v).replace(" ", "").replace(",", ".")))
            except ValueError:
                continue
        elif isinstance(v, str):
            v = v.strip()
        out[k] = v
    if out.get("keyingi_qadam") not in NEXT_STEPS:
        out["keyingi_qadam"] = "boshqa"
    sana = out.get("keyingi_qadam_sana", "")
    if sana and not _DATE_RE.match(str(sana)):
        out.pop("keyingi_qadam_sana")
    elif sana:
        try:
            date.fromisoformat(sana)
        except ValueError:
            out.pop("keyingi_qadam_sana")
    return out


_HANDLERS = {"hisobla": hisobla, "buyurtma_saqla": buyurtma_saqla, "murojaat_saqla": murojaat_saqla,
             "operator_ulash": operator_ulash}


async def handle_tool_call(name: str, args: dict, ctx: ToolContext) -> str:
    if name == "end_call":
        ctx.end_requested = True
        return json.dumps({"ok": True})
    fn = _HANDLERS.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool: {name}"})
    return await fn(args if isinstance(args, dict) else {}, ctx)
