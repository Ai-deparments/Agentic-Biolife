"""
KUMUSH NUR operatori tool'lari (Gemini function_declarations uslubi; VoiceLab uchun voicelab.openai_tools o'giradi).
QURILISH_REJASI.md §4 shartnomasi:

  mahsulot_qidir    (lookup)   sorov, olcham?, rang?, filial?  → top-3: nom, narx (so'z bilan), birlik, qayerda bor
  mahsulot_tarkibi  (lookup)   mahsulot_id                     → tasdiqlangan specs; yo'q — "mutaxassisimiz aytadi"
  qaytarish_tekshir (lookup)   tavsif, ...                     → qoida (qaytarish.py) + muloyim tushuntirish;
                                                                 so'rov murojaat(qaytarish) bo'lib yoziladi
  murojaat_saqla    (action)   turi, mazmun                    → murojaatlar jadvali (dashboard)
  b2b_sorov         (action)   kompaniya, kontakt_ismi, ...    → murojaat(b2b) + menejerga Telegram (fonda)
  rop_ulash         (action)   sabab                           → ROP personasiga o'tish (vl_call) + murojaat(rop)
  end_call          (terminal)

Narx, qoldiq va tarkib FAQAT katalogdan (katalog_snapshot.KatalogStore / katalog.CatalogIndex, RAM — qo'ng'iroq
paytida bazaga so'rov yo'q). Natija Sun uslubida: {ok, ..., how_to_say} — aytiladigan so'zlar kodda tayyorlanadi
(raqamlar so'z bilan, suhbat tilida: ctx.lang). Bazaga yozuv — asyncio.to_thread (event loop kutmaydi).
Dvigatel shu nomlarni ishlatadi: TOOLS, ToolContext, handle_tool_call, NEXT_STEPS, clean_lead (tahlil);
KUMUSH ilgaklari: HANDOFF_TOOLS, NUDGE_NOTE (vl_llm), startup (vl_call.prepare), shutdown (vl_call.serve),
qayta_qongiroq (vl_call).
"""

import asyncio
import functools
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from types import SimpleNamespace

from . import alert, business, murojaat, qaytarish
from .config import KATALOG_ESKIRISH_SOAT, KATALOG_KUZATISH_SECS, KATALOG_SNAPSHOT, QOLDIQ_SONI
from .lang import number_to_english, number_to_russian
from .text_utils import number_to_uzbek, phone_pretty

NEXT_STEPS = business.NEXT_STEPS
TURI_TOOL = ("shikoyat", "qaytarish", "savol", "hr")          # murojaat_saqla orqali (b2b, rop — o'z tool'lari)
# Keyingi qadam ustuvorligi (bir qo'ng'iroqda bir nechta murojaat bo'lsa — eng muhimi qoladi)
_STEP_RANK = {s: i for i, s in enumerate(["boshqa", "malumot_berildi", "hr_yonaltirildi", "dokonga_keladi",
                                          "menejer_boglanadi", "qayta_qongiroq", "rop"])}


@dataclass
class ToolContext:
    call_id: str = "local"
    direction: str = "in"
    phone: str = ""
    lead_id: int | None = None
    end_requested: bool = False
    lead: dict = field(default_factory=dict)       # qo'ng'iroq xulosasi (jurnal lead_data, tahlil, xotira qatori)
    calc: dict = field(default_factory=dict)       # katalog qidiruvlari (jurnal calc — dashboard statistikasi)
    saves: int = 0                                 # muvaffaqiyatli yozuvlar (dvigatel: tool'siz va'da tekshiruvi)
    quote: object = None                           # Sun'dan (CRM КП narxi) — Kumush'da ishlatilmaydi
    lang: str = "uz"                               # suhbat tili — vl_llm har tool oldidan qo'yadi (# KUMUSH)
    handoff: str = ""                              # "rop" — ROP personasiga o'tish so'raldi (vl_call bajaradi)
    murojaatlar: dict = field(default_factory=dict)   # turi -> {"id", "mazmun"}: bir qo'ng'iroqda bitta yozuv


def _str(v, limit: int = 600) -> str:
    if isinstance(v, (list, tuple)):                     # ["sement", "armatura"] → "sement, armatura"
        v = ", ".join(str(x) for x in v if x not in (None, ""))
    return " ".join(str(v).split())[:limit] if v not in (None, "") else ""


def _num(v) -> float:
    try:
        return float(str(v).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def _bool(v) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    t = str(v or "").strip().lower().replace("’", "'")
    if t in ("true", "ha", "xa", "bor", "yes", "да", "есть", "1", "ishlatilgan", "nuqsonli"):
        return True
    if t in ("false", "yo'q", "yoq", "yuq", "no", "нет", "0", "ishlatilmagan"):
        return False
    return None


def _int(v) -> int | None:
    if isinstance(v, bool) or v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return max(0, int(v))
    m = re.search(r"\d+", str(v))
    return int(m.group()) if m else None


def _digits(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def _lang(ctx: "ToolContext") -> str:
    lang = getattr(ctx, "lang", "uz") or "uz"
    return lang if lang in ("uz", "ru", "en") else "uz"


def _say(texts: dict, lang: str) -> str:
    return texts.get(lang) or texts.get("uz", "")


def _dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)


# ══ Raqamlar va birliklar (so'z bilan) ═════════════════════════════════════════════════════════════════════════
def _ru_plural(n: int, forms: tuple[str, str, str]) -> str:
    if 11 <= n % 100 <= 14:
        return forms[2]
    return forms[0] if n % 10 == 1 else forms[1] if 2 <= n % 10 <= 4 else forms[2]


def son_spoken(n: int, lang: str = "uz") -> str:
    n = int(n)
    return number_to_russian(n) if lang == "ru" else number_to_english(n) if lang == "en" else number_to_uzbek(n)


def narx_spoken(som, lang: str = "uz") -> str:
    """Aniq narx (yaxlitlashsiz — 12 500 so'm "o'n ikki ming besh yuz so'm"); ru: "двенадцать тысяч пятьсот сумов"."""
    n = int(round(_num(som)))
    if lang == "ru":
        return f"{number_to_russian(n)} {_ru_plural(n, ('сум', 'сума', 'сумов'))}"
    if lang == "en":
        return f"{number_to_english(n)} soum"
    return f"{number_to_uzbek(n)} so'm"


# birlik: (o'zbekcha "narx egasi", ruscha "за ...", inglizcha, o'zbekcha son birligi, ruscha son shakllari)
BIRLIK = {
    "dona": ("donasi", "за штуку", "per piece", "dona", ("штука", "штуки", "штук")),
    "metr": ("metri", "за метр", "per metre", "metr", ("метр", "метра", "метров")),
    "kg": ("kilogrammi", "за килограмм", "per kilogram", "kilogramm", ("килограмм", "килограмма", "килограммов")),
    "qop": ("qopi", "за мешок", "per bag", "qop", ("мешок", "мешка", "мешков")),
    "m2": ("kvadrat metri", "за квадратный метр", "per square metre", "kvadrat metr",
           ("квадратный метр", "квадратных метра", "квадратных метров")),
    "m3": ("kub metri", "за кубометр", "per cubic metre", "kub metr", ("кубометр", "кубометра", "кубометров")),
    "rulon": ("ruloni", "за рулон", "per roll", "rulon", ("рулон", "рулона", "рулонов")),
    "litr": ("litri", "за литр", "per litre", "litr", ("литр", "литра", "литров")),
    "komplekt": ("komplekti", "за комплект", "per set", "komplekt", ("комплект", "комплекта", "комплектов")),
}
_UNIT_ALIAS = {"шт": "dona", "штука": "dona", "pcs": "dona", "m": "metr", "м": "metr", "метр": "metr", "кг": "kg",
               "мешок": "qop", "м2": "m2", "м²": "m2", "m²": "m2", "м3": "m3", "м³": "m3", "m³": "m3",
               "рулон": "rulon", "л": "litr", "литр": "litr", "l": "litr", "компл": "komplekt", "комплект": "komplekt"}


def _unit(u) -> str:
    u = str(u or "").strip().lower().rstrip(".")
    return u if u in BIRLIK else _UNIT_ALIAS.get(u, "")


_SOM_VALYUTA = ("UZS", "SUM", "SO'M", "SOM", "СУМ", "860")


def narx_som(p: dict) -> float:
    """Narx so'mda; boshqa valyutada (USD, EUR — OX narx ro'yxati) yoki yo'q bo'lsa 0: dollar narxi "so'm" deb
    aytilmasin (QURILISH_REJASI §0.6) — bot "narxini menejerimiz aniqlab beradi" deydi."""
    cur = str(p.get("currency") or "UZS").strip().upper().replace("’", "'")
    if cur not in _SOM_VALYUTA:
        return 0.0
    return _num(p.get("price"))


def narx_ibora(p: dict, lang: str = "uz") -> str:
    """"metri o'n ikki ming so'm" / "двенадцать тысяч сумов за метр". Narx yo'q, 0 yoki so'mda emas — "" (nol so'm
    yoki dollar narxi so'm deb aytilmaydi)."""
    price = narx_som(p)
    if price <= 0:
        return ""
    b = BIRLIK.get(_unit(p.get("unit")))
    spoken = narx_spoken(price, lang)
    if lang == "ru":
        return f"{spoken} {b[1]}" if b else f"цена {spoken}"
    if lang == "en":
        return f"{spoken} {b[2]}" if b else f"{spoken}"
    return f"{b[0]} {spoken}" if b else f"narxi {spoken}"


def _ru_feminine(words: str) -> str:
    """"двадцать один" → "двадцать одна", "два" → "две" (штука — ayol jinsi)."""
    return re.sub(r"\bодин$", "одна", re.sub(r"\bдва$", "две", words))


def miqdor_spoken(qty, unit, lang: str = "uz") -> str:
    q = _num(qty)
    n = int(q) if q == int(q) else round(q, 2)
    b = BIRLIK.get(_unit(unit))
    if isinstance(n, float):                        # 12.5 / 3.25 metr — kasr bilan (ikki xonagacha)
        whole = int(n)
        frac_s = f"{n:.2f}".split(".")[1].rstrip("0") or "0"
        frac = int(frac_s)
        if lang == "ru":                            # 3,05 — "три запятая ноль пять"
            num = f"{number_to_russian(whole)} запятая {'ноль ' if frac_s.startswith('0') else ''}" \
                  f"{number_to_russian(frac)}"
        else:                                       # 3,25 — "uch butun yuzdan yigirma besh"
            num = f"{number_to_uzbek(whole)} butun {'yuzdan ' if len(frac_s) == 2 else ''}{number_to_uzbek(frac)}"
        return f"{num} {b[4][1] if b and lang == 'ru' else (b[3] if b else '')}".strip()
    if lang == "ru":
        words = number_to_russian(n)
        if b and _unit(unit) == "dona":
            words = _ru_feminine(words)
        return f"{words} {_ru_plural(n, b[4]) if b else ''}".strip()
    return f"{son_spoken(n, lang)} {b[3] if b else ''}".strip()


_U_WORDS = {"mm2": ("kvadrat millimetr", ("квадратный миллиметр", "квадратных миллиметра", "квадратных миллиметров")),
            "mm": ("millimetr", ("миллиметр", "миллиметра", "миллиметров")),
            "sm": ("santimetr", ("сантиметр", "сантиметра", "сантиметров")),
            "m": ("metr", ("метр", "метра", "метров")),
            "kg": ("kilogramm", ("килограмм", "килограмма", "килограммов")),
            "l": ("litr", ("литр", "литра", "литров")),
            "m2": ("kvadrat metr", ("квадратный метр", "квадратных метра", "квадратных метров")),
            "m3": ("kub metr", ("кубометр", "кубометра", "кубометров"))}
_U_KEYS = {"мм2": "mm2", "мм²": "mm2", "mm2": "mm2", "mm²": "mm2", "мм": "mm", "mm": "mm", "см": "sm", "sm": "sm", "cm": "sm", "м": "m", "m": "m", "кг": "kg", "kg": "kg",
           "л": "l", "l": "l", "м2": "m2", "m2": "m2", "м²": "m2", "m²": "m2", "м3": "m3", "m3": "m3", "м³": "m3",
           "m³": "m3"}
_UNIT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(мм2|мм²|mm2|mm²|мм|mm|см|sm|cm|кг|kg|м2|m2|м²|m²|м3|m3|м³|m³|м|m|л|l)"
                      r"(?![\w²³])", re.I)
_X_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*[xхX×*]\s*(?=\d)")
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
# Dyuym (santexnika: "Кран шаровой 1/2\"", "3/4''", "1 1/4\"") — "yarim dyuym" / "полдюйма"
_DYUYM_FRAC = {"1/2": ("yarim", "пол"), "3/4": ("uch chorak", "три четверти"), "1/4": ("chorak", "четверть"),
               "3/8": ("sakkizdan uch", "три восьмых"), "1/8": ("sakkizdan bir", "одна восьмая")}
_DYUYM_RE = re.compile(r"(?:(\d+)[\s-]+)?(\d)/(\d)\s*(?:\"|″|''|”|дюйм\w*|dyuym\w*)?|(\d+)\s*(?:\"|″|''|”)")


def _num_words(s: str, lang: str) -> str:
    if re.search(r"[.,]", s):
        a, b = re.split(r"[.,]", s, maxsplit=1)
        if lang == "ru":
            return f"{number_to_russian(int(a))} запятая {number_to_russian(int(b))}"
        return f"{number_to_uzbek(int(a))} butun {number_to_uzbek(int(b))}"
    return son_spoken(int(s), lang if lang in ("uz", "ru") else "uz")


def _dyuym(m, lang: str) -> str:
    """"1/2\"" → "yarim dyuym" / "полдюйма"; "1 1/4\"" → "bir butun chorak dyuym"; "2\"" → "ikki dyuym"."""
    whole, a, b, only = m.group(1), m.group(2), m.group(3), m.group(4)
    ru = lang == "ru"
    if only:
        n = int(only)
        return f" {son_spoken(n, lang)} {_ru_plural(n, ('дюйм', 'дюйма', 'дюймов')) if ru else 'dyuym'} "
    frac = _DYUYM_FRAC.get(f"{a}/{b}")
    if frac is None:
        return m.group(0)
    if ru:
        if whole:
            part = "половина" if frac[1] == "пол" else frac[1]
            return f" {number_to_russian(int(whole))} и {part} дюйма "
        return f" {frac[1]}дюйма " if frac[1] == "пол" else f" {frac[1]} дюйма "
    if whole:
        w = number_to_uzbek(int(whole))
        return f" {w} yarim dyuym " if frac[0] == "yarim" else f" {w} butun {frac[0]} dyuym "
    return f" {frac[0]} dyuym "


def nom_spoken(name: str, lang: str = "uz") -> str:
    """Mahsulot nomi ovoz uchun: "PP quvur 20 mm" → "PP quvur yigirma millimetr", "3х2.5" → "uch ga ikki butun besh",
    "VVG 3x2.5 mm2" → "... uch ga ikki butun besh kvadrat millimetr", "Кран 1/2\"" → "Кран yarim dyuym"."""
    lang = lang if lang in ("uz", "ru") else "uz"

    def unit(m):
        num, key = m.group(1), _U_KEYS.get(m.group(2).lower(), "")
        words = _U_WORDS.get(key)
        if not words:
            return m.group(0)
        if lang == "ru":
            n = int(re.split(r"[.,]", num)[0])
            form = words[1][1] if re.search(r"[.,]", num) else _ru_plural(n, words[1])
            return f" {_num_words(num, lang)} {form} "
        return f" {_num_words(num, lang)} {words[0]} "

    t = _DYUYM_RE.sub(lambda m: _dyuym(m, lang), str(name or ""))
    # "3x2.5 mm2": avval ko'paytma (aks holda birlik "2.5 mm2" ni olib, "3x" so'zsiz qolardi)
    t = _X_RE.sub(lambda m: f" {_num_words(m.group(1), lang)} {'на' if lang == 'ru' else 'ga'} ", t)
    t = _UNIT_RE.sub(unit, t)
    t = _NUM_RE.sub(lambda m: f" {_num_words(m.group(0), lang)} ", t)
    return re.sub(r"\s+", " ", t).strip()


_HAS_CYR = re.compile(r"[Ѐ-ӿ]")


def lotincha(text: str) -> str:
    """O'zbekcha suhbatda OX'ning ruscha (kirill) nomi: lotinga o'giriladi (TTS bir tilda o'qisin, prompt: "Uzbek
    always in LATIN"). Katta harfli qisqartma ("ППР") — katta harf bilan ("PPR")."""
    if not _HAS_CYR.search(text or ""):
        return text or ""
    try:
        from .katalog import _translit
    except Exception:  # noqa: BLE001 — katalog moduli yo'q: o'zi
        return text

    def word(m):
        w = m.group(0)
        if not _HAS_CYR.search(w):
            return w
        t = _translit(w.lower())
        if len(w) > 1 and w.isupper():
            return t.upper()
        return t[:1].upper() + t[1:] if w[:1].isupper() else t
    return re.sub(r"[^\s\d.,;:()/\"'-]+", word, text)


def _name(p: dict, lang: str) -> str:
    raw = (p.get("name_ru") if lang == "ru" else p.get("name_uz")) or p.get("name") or p.get("name_uz") or \
        p.get("name_ru") or ""
    if lang != "ru":                       # name_uz yo'q — OX nomi (odatda ruscha, kirill) lotinga
        raw = lotincha(raw)
    return nom_spoken(raw, lang)


# ══ Katalog (RAM) ══════════════════════════════════════════════════════════════════════════════════════════════
# Qidiruv uchun alohida oqimlar: murojaat yozuvlari (SQLite, timeout 10 s) standart pool'ni band qilsa ham jonli narx
# so'rovi navbatda turmaydi (tahlil._ODOO_POOL naqshi)
_KATALOG_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="katalog")


async def _qidir(fn, *args, **kwargs):
    return await asyncio.get_running_loop().run_in_executor(_KATALOG_POOL, functools.partial(fn, *args, **kwargs))


_STORE = None                     # katalog_snapshot.KatalogStore
_INDEX = None                     # qo'lda berilgan (sinov) yoki zaxira yuklangan CatalogIndex
_MANUAL = False
_STARTED_LOOP = None
_LAZY_AT = 0.0
_STALE_ALERTED = False


def set_katalog(index) -> None:
    """Indeksni qo'lda o'rnatish (sinovlar, matnli sinov). None — qo'lda rejim bekor."""
    global _INDEX, _MANUAL, _STORE
    _INDEX, _MANUAL, _STORE = index, index is not None, None


def katalog_current():
    store = _STORE
    if store is not None and not _MANUAL:
        try:
            idx = store.current()
        except Exception:  # noqa: BLE001
            idx = None
        if idx is not None:
            return idx
    return _INDEX


async def startup(path: str | None = None, interval: float | None = None) -> bool:
    """vl_call.prepare ilgagi (# KUMUSH): katalog snapshot'ini RAM'ga yuklash va fayl o'zgarishini kuzatish (bir
    marta, shu event loop uchun). Modul yoki fayl yo'q — alert, bot "aniq narxni menejer aytadi" deydi."""
    global _STORE, _INDEX, _STARTED_LOOP
    loop = asyncio.get_running_loop()
    if _MANUAL or _STARTED_LOOP is loop:
        return katalog_current() is not None
    _STARTED_LOOP = loop
    path = path or KATALOG_SNAPSHOT
    interval = KATALOG_KUZATISH_SECS if interval is None else interval
    try:
        from . import katalog_snapshot as ks
    except ImportError as e:
        print(f"  ⛔ [KATALOG] katalog_snapshot moduli yo'q ({e}) — narx/qoldiq aytilmaydi", flush=True)
        alert.event("katalog_moduli_yoq", {"xato": str(e)[:120]}, "crit", "",
                    "Katalog moduli yuklanmadi — bot narx va qoldiqni ayta olmaydi")
        return False
    try:
        try:
            store = ks.KatalogStore()
        except TypeError:
            store = ks.KatalogStore(path)
    except Exception as e:  # noqa: BLE001
        print(f"  ⛔ [KATALOG] KatalogStore yaratilmadi: {e!r}", flush=True)
        store = None
    _STORE = store
    watch = None
    if store is not None:
        async def run_watch():
            try:
                await store.start_watch(path, interval=interval)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — kuzatish ishlamasa ham oxirgi indeks qoladi
                print(f"  ⚠ [KATALOG] kuzatish to'xtadi: {e!r}", flush=True)
        watch = loop.create_task(run_watch())
        t0 = time.monotonic()
        while katalog_current() is None and not watch.done() and time.monotonic() - t0 < 5:
            await asyncio.sleep(0.05)
    if katalog_current() is None:
        try:
            _INDEX = await asyncio.to_thread(ks.load, path)
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠ [KATALOG] {path} o'qilmadi: {e!r}", flush=True)
    idx = katalog_current()
    if idx is None:
        print(f"  ⛔ [KATALOG] snapshot yo'q yoki yaroqsiz: {path} — sync_ox ishlaganini tekshiring", flush=True)
        alert.event("katalog_yoq", {"path": path}, "crit", "",
                    "Katalog snapshot yuklanmadi — bot narx va qoldiqni ayta olmaydi (sync_ox ni tekshiring)")
        return False
    try:
        st = idx.stats() or {}
    except Exception:  # noqa: BLE001
        st = {}
    print(f"  📦 [KATALOG] yuklandi: {json.dumps(st, ensure_ascii=False, default=str)[:160]}", flush=True)
    return True


async def shutdown(timeout: float = 20) -> None:
    """vl_call.serve ilgagi (# KUMUSH): jarayon to'xtashida fondagi B2B Telegram xabarlari va murojaat yozuvlari
    tugashini kutadi (POYDEVOR 3.7 drenaj), katalog kuzatuvchisini to'xtatadi. Hech qachon istisno ko'tarmaydi."""
    global _STARTED_LOOP
    try:
        await murojaat.drain(timeout)
    except Exception as e:  # noqa: BLE001
        print(f"  [MUROJAAT] drenaj: {e!r}", flush=True)
    store = _STORE
    if store is not None and hasattr(store, "stop"):
        try:
            await store.stop()
        except Exception as e:  # noqa: BLE001
            print(f"  [KATALOG] kuzatuvchi to'xtamadi: {e!r}", flush=True)
    _STARTED_LOOP = None


async def _katalog():
    """Joriy indeks. Dvigatel startup qilmagan bo'lsa (matnli sinov) — bir marta fonda yuklaydi (60 s da bir)."""
    global _INDEX, _LAZY_AT
    idx = katalog_current()
    if idx is not None or time.monotonic() - _LAZY_AT < 60:
        return idx
    _LAZY_AT = time.monotonic()
    try:
        from . import katalog_snapshot as ks
        _INDEX = await asyncio.to_thread(ks.load, KATALOG_SNAPSHOT)
    except Exception as e:  # noqa: BLE001
        print(f"  [KATALOG] yuklanmadi: {e!r}", flush=True)
    return _INDEX


def _stale(idx) -> bool:
    """Snapshot KATALOG_ESKIRISH_SOAT dan eski — narx "taxminiy" (bir marta alert)."""
    global _STALE_ALERTED
    try:
        gen = (idx.stats() or {}).get("generated_at")
        if not gen:
            return False
        at = datetime.fromisoformat(str(gen).replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=business.TASHKENT_TZ)
        hours = (business.now_tashkent() - at).total_seconds() / 3600
    except Exception:  # noqa: BLE001
        return False
    if hours <= KATALOG_ESKIRISH_SOAT:
        return False
    if not _STALE_ALERTED:
        _STALE_ALERTED = True
        alert.event("katalog_eskirgan", {"soat": round(hours)}, "warn", "",
                    f"Katalog snapshot {hours:.0f} soat oldin yangilangan — narxlar eskirgan bo'lishi mumkin")
    return True


def _locations(idx) -> list[dict]:
    try:
        return [x for x in (idx.locations() or []) if isinstance(x, dict) and x.get("code")]
    except Exception:  # noqa: BLE001
        return []


_FILIAL_KEYS = {"hub": ("hub", "cho'lpon", "cholpon", "чулпон", "markaziy", "центральн", "omborxona", "склад",
                        "birinchi", "первый", "первом"),
                "spoke2": ("spoke2", "ohangaron", "охангарон", "ахангарон", "amir temur", "амир темур", "ikkinchi",
                           "второй", "втором")}


def _filial(text, idx) -> str | None:
    t = _str(text).lower().replace("’", "'").replace("ʻ", "'")
    if not t:
        return None
    locs = _locations(idx)
    codes = {x["code"] for x in locs} | set(_FILIAL_KEYS)
    if t in codes:
        return t
    for code, keys in _FILIAL_KEYS.items():
        if any(k in t for k in keys):
            return code
    for x in locs:                                       # snapshot'dagi nom/manzil so'zlari bo'yicha
        words = {w for k in ("name_uz", "name_ru", "address_uz", "address_ru")
                 for w in re.findall(r"[\w']{5,}", str(x.get(k) or "").lower())}
        if any(w in t for w in words):
            return x["code"]
    return None


def _joyda(code: str, lang: str, locs: list[dict]) -> str:
    """"Cho'lpon ko'chasidagi markaziy do'konimizda" / "в центральном магазине на улице Чулпон"."""
    loc = business.LOCATIONS.get(code) or {}
    key = "joyda_ru" if lang == "ru" else "joyda_uz"
    if loc.get(key):
        return loc[key]
    snap = next((x for x in locs if x.get("code") == code), {})
    name = snap.get("name_ru" if lang == "ru" else "name_uz") or snap.get("name_uz") or code
    return f"в {name}" if lang == "ru" else f"{name}da"


def _in_stock(p: dict) -> dict:
    stock = p.get("stock") if isinstance(p.get("stock"), dict) else {}
    return {c: q for c, q in stock.items() if _num(q) > 0}


def _hit_product(h) -> dict:
    p = getattr(h, "product", None)
    if p is None and isinstance(h, dict):
        p = h.get("product", h)
    return p if isinstance(p, dict) else {}


def _hit_score(h) -> float:
    return float(getattr(h, "score", 0) or (h.get("score", 0) if isinstance(h, dict) else 0) or 0)


def _note_search(ctx: ToolContext, sorov: str, n, pid: str = "") -> None:
    q = ctx.calc.setdefault("qidiruvlar", [])
    q.append({"sorov": sorov[:80], "topildi": n, **({"id": pid} if pid else {})})
    del q[:-20]
    if pid:
        ctx.calc["oxirgi_mahsulot_id"] = pid


def _attr_missed(idx, hit, sorov: str, olcham, rang) -> str:
    """So'ralgan o'lcham/rang eng yaxshi natijada YO'Q (katalog.py: atributlar yumshoq filtr — umuman bo'lmasa eng
    yaqinlari qaytadi, Hit.matched da "size"/"color" belgisi bo'lmaydi). Bot "13 mm yo'q, 12 va 14 bor" deydi, 12 mm
    ni so'ralgan mahsulot deb aytmaydi. Belgilar faqat W2 indeksida (extract_attrs bor); boshqa indeksda — "".
    Qaytaradi: "size" / "color" / "both" / "" (hammasi mos)."""
    ex = getattr(idx, "extract_attrs", None)
    if not callable(ex):
        return ""
    try:
        attrs = ex(sorov) or {}
    except Exception:  # noqa: BLE001
        attrs = {}
    tags = set(getattr(hit, "matched", None) or ())
    size = bool((olcham or attrs.get("size")) and "size" not in tags)
    color = bool((rang or attrs.get("color")) and "color" not in tags)
    return "both" if size and color else "size" if size else "color" if color else ""


def _oxshash(idx, sorov: str, lang: str, code, seen: set) -> dict | None:
    """So'ralgan mahsulot(lar) hammasi tugagan: o'lcham/raqamsiz so'rov bilan ("sement M500" -> "sement") omborda bor
    o'xshash mahsulot. katalog.py da aniq o'lcham mos kelsa boshqa o'lchamlar natijadan tushadi, shuning uchun
    "o'xshashi" alohida qidiriladi (KATALOG_ARXITEKTURA §5: "tugagan — o'xshashini taklif qilaman"). Bloklovchi."""
    try:
        from .katalog import normalize
        text = normalize(sorov)
    except Exception:  # noqa: BLE001 — katalog moduli yo'q: so'rov o'zi
        text = sorov
    q = " ".join(w for w in text.split() if not any(ch.isdigit() for ch in w))
    if not q or q == text:
        return None
    for h in idx.search(q, lang=lang, location=code, limit=8) or []:
        p = _hit_product(h)
        if p and p.get("id") not in seen and _in_stock(p):
            return p
    return None


NO_CATALOG = {"uz": "Hozir aniq narx va qoldiqni ko'ra olmayapman, menejerimiz aytib beradi.",
              "ru": "Сейчас я не вижу точную цену и наличие, их подскажет наш менеджер.",
              "en": "I can't see the exact price and stock right now; our manager will tell you."}


async def mahsulot_qidir(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    sorov = _str(args.get("sorov"), 200)
    if not sorov:
        return _dump({"ok": False, "how_to_say": "Ask which product they need (name, size), then call again."})
    idx = await _katalog()
    if idx is None:
        _note_search(ctx, sorov, None)
        return _dump({"ok": False, "katalog_yoq": True, "how_to_say": (
            f"Say: \"{_say(NO_CATALOG, lang)}\" Then offer to record the request (murojaat_saqla, turi savol) so "
            "the manager calls back. Never name a price or stock yourself.")})
    olcham, rang = _str(args.get("olcham"), 40) or None, _str(args.get("rang"), 40) or None
    code = _filial(args.get("filial"), idx)
    slang = lang if lang in ("uz", "ru") else "uz"
    filtered_out = ""                                     # "size" / "color" / "both" — so'ralgani topilmadi
    try:
        hits = await _qidir(idx.search, sorov, lang=slang, size=olcham, color=rang, location=code, limit=3)
        if not hits and (olcham or rang):                 # shu o'lcham/rangda yo'q — boshqasini taklif qilamiz
            hits = await _qidir(idx.search, sorov, lang=slang, location=code, limit=3)
            filtered_out = ("both" if olcham and rang else "size" if olcham else "color") if hits else ""
        elif hits:                                        # W2: atribut — yumshoq filtr, eng yaqinlari qaytgan bo'lishi mumkin
            filtered_out = await _qidir(_attr_missed, idx, hits[0], sorov, olcham, rang)
    except Exception as e:  # noqa: BLE001
        print(f"  [KATALOG] qidiruv xatosi: {e!r}", flush=True)
        return _dump({"ok": False, "how_to_say": f"Say: \"{_say(NO_CATALOG, lang)}\" and offer a request "
                                                 "(murojaat_saqla, turi savol)."})
    hits = [h for h in (hits or []) if _hit_product(h)][:3]
    locs = _locations(idx)
    if not hits:
        _note_search(ctx, sorov, 0)
        say = {"uz": "Kechirasiz, bunday mahsulotni hozir topa olmadim.",
               "ru": "Извините, такой товар я сейчас не нашла.", "en": "Sorry, I couldn't find that product."}
        return _dump({"ok": True, "topildi": 0, "how_to_say": (
            f"Say: \"{_say(say, lang)}\" Then ask ONE clarifying question (another name, size or brand) and search "
            "again. If it is still not found, offer that a manager checks and calls back (murojaat_saqla, turi "
            "savol, with the product in mazmun). Never guess a product, price or stock.")})
    items = []
    for h in hits:
        p = _hit_product(h)
        stock = _in_stock(p)
        item = {"id": p.get("id"), "nom": _name(p, lang), "narx": int(narx_som(p)) or None,
                "narx_spoken": narx_ibora(p, lang), "bor": sorted(stock), "tugagan": not stock}
        for k in ("size_text", "color", "brand"):
            if p.get(k):
                item[k] = str(p[k])[:40]
        if QOLDIQ_SONI and stock:
            item["qoldiq_spoken"] = {c: miqdor_spoken(q, p.get("unit"), lang) for c, q in stock.items()}
        items.append(item)
    if not any(x["bor"] for x in items):          # hammasi tugagan — omborda bor o'xshashi alohida qidiriladi
        try:
            alt = await _qidir(_oxshash, idx, sorov, slang, code, {x["id"] for x in items})
        except Exception as e:  # noqa: BLE001
            print(f"  [KATALOG] o'xshash qidiruv xatosi: {e!r}", flush=True)
            alt = None
        if alt is not None:
            stock = _in_stock(alt)
            items.append({"id": alt.get("id"), "nom": _name(alt, lang), "narx": int(narx_som(alt)) or None,
                          "narx_spoken": narx_ibora(alt, lang), "bor": sorted(stock), "tugagan": False,
                          "oxshash": True, **{k: str(alt[k])[:40] for k in ("size_text", "color", "brand")
                                              if alt.get(k)}})
            hits = [*hits, SimpleNamespace(product=alt, score=0.0, matched=())]   # aniqlashtirish savoliga kirmaydi
    best, best_p = items[0], _hit_product(hits[0])
    _note_search(ctx, sorov, len(items), str(best.get("id") or ""))
    stale = _stale(idx)
    how = _how_found(items, best, best_p, hits, code, locs, lang, olcham, rang, filtered_out)
    if best.get("qoldiq_spoken"):                         # QOLDIQ_SONI=1 — aniq son faqat so'rashsa
        counts = "; ".join(f"{_joyda(c, lang, locs)}: {q}" for c, q in best["qoldiq_spoken"].items())
        how += f" Exact quantity only if asked: \"{counts}\"."
    if stale:
        how += (" The price list may be outdated: add \"" + {"uz": "narx taxminiy, aniq narxni do'konimiz tasdiqlaydi",
                                                              "ru": "цена ориентировочная, точную подтвердит магазин",
                                                              "en": "the price is approximate"}[lang] + "\".")
    return _dump({"ok": True, "topildi": len(items), "mahsulotlar": items, "how_to_say": how})


_T = {"uz": {"bor": "bor", "tugagan": "hozir omborda tugagan", "joyda_tug": "hozir tugagan", "lekin": "lekin",
              "oxshash": "O'xshashi bor", "keltir": "keltirish muddatini menejerimiz aytadi",
              "narxsiz": "narxini menejerimiz aniqlab beradi", "olcham": "Bu o'lcham yoki rangda topa olmadim",
              "olcham_size": "Bu o'lchamda topa olmadim", "olcham_color": "Bu rangda topa olmadim",
              "ikkala": "ikkala do'konimizda ham", "yoki": " yoki ", "va": " va ", "yaqin": "Eng yaqinlari"},
      "ru": {"bor": "есть", "tugagan": "сейчас закончился на складе", "joyda_tug": "сейчас закончился", "lekin": "но",
             "oxshash": "Есть похожий", "keltir": "срок поступления подскажет наш менеджер",
             "narxsiz": "цену уточнит наш менеджер", "olcham": "Такого размера или цвета я не нашла",
             "olcham_size": "Такого размера я не нашла", "olcham_color": "Такого цвета я не нашла",
             "ikkala": "в обоих наших магазинах", "yoki": " или ", "va": " и ", "yaqin": "Ближайшие варианты"},
      "en": {"bor": "is available", "tugagan": "is out of stock right now", "joyda_tug": "is out of stock",
             "lekin": "but", "oxshash": "A similar one is available", "keltir": "our manager will tell the date",
             "narxsiz": "our manager will confirm the price", "olcham": "I couldn't find that size or colour",
             "olcham_size": "I couldn't find that size", "olcham_color": "I couldn't find that colour",
             "ikkala": "in both our stores", "yoki": " or ", "va": " and ", "yaqin": "The closest options"}}
_TAIL = (" Then, only if it fits the conversation, ask ONE short question whether they also need something else for "
         "this job (no pressure; never invent a product or price — search it first). Never say the id.")


def _where(codes: list[str], lang: str, locs: list[dict]) -> str:
    # ofis (W3 snapshot'ida "office") — do'kon emas: "ikkala do'konimizda" faqat hub va spoke2 bo'yicha
    stores = {x["code"] for x in locs if x.get("code") not in ("office", "ofis")} or {"hub", "spoke2"}
    if len(codes) >= 2 and set(codes) >= stores:
        return _T[lang]["ikkala"]
    if lang == "en":
        return "in our store"
    return _T[lang]["va"].join(_joyda(c, lang, locs) for c in codes)


def _available(name: str, where: str, price: str, lang: str) -> str:
    """"PP quvur ... Cho'lpon ko'chasidagi markaziy do'konimizda bor, metri o'n ikki ming so'm." (uch tilda)."""
    if lang == "ru":
        return f"{name} есть {where}, {price}." if where else f"{name} есть, {price}."
    if lang == "en":
        return f"{name} is available {where}, {price}." if where else f"{name} is available, {price}."
    return f"{name} {where} bor, {price}." if where else f"{name} bor, {price}."


def _how_found(items, best, best_p, hits, code, locs, lang, olcham, rang, filtered_out) -> str:
    T = _T[lang]
    miss = T.get(f"olcham_{filtered_out}", T["olcham"])
    # so'ralgan o'lcham/rang yo'q, eng yaqinlari bor — so'ralgani deb aytilmaydi, tanlash uchun bitta savol
    if filtered_out and len(items) >= 2:
        q = T["yoki"].join(x["nom"] for x in items[:3])
        return (f"Say: \"{miss}. {T['yaqin']}: {q}?\" (no prices yet; never present them as the size or colour "
                "the customer asked for). After they choose, give that item's price and availability from mahsulotlar.")
    # yaqin natijalar, o'lcham/rang aytilmagan — avval bitta aniqlashtiruvchi savol (taxmin qilib aytilmaydi)
    if (len(items) >= 2 and not (olcham or rang) and _hit_score(hits[0]) - _hit_score(hits[1]) <= 0.03
            and (best.get("size_text"), best.get("color")) != (items[1].get("size_text"), items[1].get("color"))):
        q = T["yoki"].join(x["nom"] for x in items[:3])
        return (f"Several close matches — ask ONE short question to choose: \"{q}?\" (no prices yet). After they "
                "choose, give that item's price and availability from mahsulotlar.")
    price = best["narx_spoken"] or T["narxsiz"]
    lead = f"{miss}. " if filtered_out else ""
    if best["bor"]:
        if code and code not in best["bor"]:             # so'ralgan do'konda tugagan, boshqasida bor
            here = _joyda(code, lang, locs) if lang != "en" else "in that store"
            say = (f"{lead}{best['nom']} {here} {T['joyda_tug']}, {T['lekin']} "
                   f"{_available('', _where(best['bor'], lang, locs), price, lang).strip()}")
            return f"Say: \"{say}\"{_TAIL}"
        where = (_joyda(code, lang, locs) if lang != "en" else "in that store") if code else \
            _where(best["bor"], lang, locs)
        return f"Say: \"{lead}{_available(best['nom'], where, price, lang)}\"{_TAIL}"
    alt = next((x for x in items[1:] if x["bor"]), None)
    if alt:                                               # "mavjud emas" deb kesilmaydi — o'xshashi taklif qilinadi
        say = (f"{lead}{best['nom']} {T['tugagan']}. {T['oxshash']}: {alt['nom']}, "
               f"{alt['narx_spoken'] or T['narxsiz']}.")
        return (f"Say: \"{say}\" Never say only that it is unavailable. If they want exactly the first one: "
                f"\"{T['keltir']}\" and offer a request (murojaat_saqla, turi savol).{_TAIL}")
    say = f"{lead}{best['nom']} {T['tugagan']}, {T['keltir']}."
    return (f"Say: \"{say}\" Then offer to record a request (murojaat_saqla, turi savol, product in mazmun) so the "
            "manager calls back with the arrival date, or to search a similar product. Its price only if asked: "
            f"\"{price}\".")


async def mahsulot_tarkibi(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    pid = _str(args.get("mahsulot_id"), 80)
    idx = await _katalog()
    if idx is None:
        return _dump({"ok": False, "how_to_say": f"Say: \"{_say(NO_CATALOG, lang)}\""})
    try:
        p = idx.get(pid) if pid else None
    except Exception:  # noqa: BLE001
        p = None
    if not p:
        return _dump({"ok": False, "hint": "Unknown mahsulot_id — call mahsulot_qidir first and use its id."})
    facts = []
    for s in p.get("specs") or []:
        if not isinstance(s, dict):
            continue
        v = s.get(f"value_{lang}") or s.get("value_uz") or s.get("value_ru")
        if v:
            facts.append({"maydon": str(s.get("field") or "")[:40], "qiymat": _str(v, 300)})
    known = {k: str(p[k])[:60] for k in ("brand", "manufacturer", "color", "size_text") if p.get(k)}
    if not facts:
        say = {"uz": "Bu haqda aniq ma'lumotni mutaxassisimiz aytib beradi.",
               "ru": "Точную информацию об этом подскажет наш специалист.",
               "en": "Our specialist will give you the exact information about that."}
        return _dump({"ok": False, "nom": _name(p, lang), "katalogda": known, "how_to_say": (
            f"Say: \"{_say(say, lang)}\" (only brand/manufacturer from katalogda may be said if asked). Offer to "
            "record the question (murojaat_saqla, turi savol) so the specialist calls back. Never guess.")})
    return _dump({"ok": True, "nom": _name(p, lang), "faktlar": facts[:8], "katalogda": known, "how_to_say": (
        "Answer ONLY the asked part from faktlar (and katalogda), in one or two short sentences, numbers in words. "
        "Never add anything that is not listed.")})


# ══ Murojaatlar ════════════════════════════════════════════════════════════════════════════════════════════════
_MATN_KEYS = {"matn", "dokon", "vaqt", "xodim", "mahsulot", "mijoz_istagi", "izoh", "sabab", "tovar", "mahsulotlar",
              "hajm"}


def _merge(old: dict, new: dict) -> dict:
    """Bir qo'ng'iroqdagi o'sha murojaat: yangi maydonlar qo'shiladi; erkin matn maydoni o'zgarsa — ikkalasi qoladi,
    qolganlari (qoida, holat belgilari) — yangisi."""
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
        try:                                             # ba'zi modellar obyektni JSON matn qilib yuboradi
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
    # journal'ga mazmun (ism, raqam, shikoyat matni) yozilmaydi — faqat maydon nomlari (PII faqat kumush.db da)
    print(f"  📝 [MUROJAAT] {ctx.call_id[:8]}: #{mid} {turi} ({', '.join(sorted(data))[:160]})", flush=True)
    return mid


SAVED_FAIL = {"uz": "Kechirasiz, hozir yozib qo'ya olmadim, iltimos birozdan so'ng qayta qo'ng'iroq qiling.",
              "ru": "Извините, сейчас не получилось записать, пожалуйста, перезвоните чуть позже.",
              "en": "Sorry, I couldn't save it right now; please call again a little later."}
PHONE_ASK = ("We have no phone number for a callback. Ask for their number now, repeat it back in groups, then call "
             "again with the number (mazmun.telefon / telefon). Do not promise a callback before that.")


def _hr_text(lang: str) -> str:
    h = business.HR
    if lang == "ru":
        return (f"Напишите, пожалуйста, сначала в Телеграм нашему HR-директору {h['ism_ru']}: "
                f"{h['telegram_spoken_ru']}. Его телефон: {h['telefon_spoken_ru']}.")
    return (f"HR direktorimiz {h['ism']}ga avval Telegram orqali yozing: {h['telegram_spoken_uz']}. Telefon raqami: "
            f"{h['telefon_spoken_uz']}.")


# Xodim ustidan shikoyat (KOMPANIYA §7: yozib olinadi va ROP'ga ulanadi — so'ralmaydi); sifat va yetkazib berish
# shikoyatida — ulash faqat taklif qilinadi
_XODIM_RE = re.compile(r"kassir|sotuvchi|xodim|menejer|operator|konsultant|qorovul|haydovchi|yukchi|ishchi|"
                       r"кассир|продав|сотрудник|персонал|менеджер|консультант|охран|водител|грузчик|работник", re.I)


def xodim_shikoyati(mazmun: dict) -> bool:
    if _str(mazmun.get("xodim")):
        return True
    return bool(_XODIM_RE.search(" ".join(_str(mazmun.get(k)) for k in ("matn", "izoh", "mijoz_istagi"))))


async def murojaat_saqla(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    turi = _str(args.get("turi"), 20).lower()
    if turi not in TURI_TOOL:
        return _dump({"ok": False, "hint": f"turi must be one of {', '.join(TURI_TOOL)} (bank transfer → b2b_sorov, "
                                           "head of sales → rop_ulash)."})
    mazmun = _clean_mazmun(args.get("mazmun"))
    if not mazmun and turi != "hr":
        return _dump({"ok": False, "hint": "mazmun is empty — collect the details first, then call again."})
    if turi == "hr" and "matn" not in mazmun:
        mazmun["matn"] = "ish so'radi — HR'ga yo'naltirildi"
    if mazmun.get("ism"):
        ctx.lead["ism"] = mazmun["ism"]
    if mazmun.get("telefon") and len(_digits(mazmun["telefon"])) >= 9:
        ctx.lead["telefon"] = mazmun["telefon"]
    if turi == "shikoyat" and ctx.handoff:                  # ROP yozmoqda: dashboard'da "ROP'ga ulanganmi" (§10)
        mazmun["rop"] = True
        rop_id = (ctx.murojaatlar.get("rop") or {}).get("id")
        if rop_id:
            mazmun["rop_id"] = rop_id
    mid = await _save(ctx, turi, mazmun)
    if turi == "hr":                                        # HR — faqat hisob uchun: yozilmasa ham kontakt aytiladi
        _step(ctx, "hr_yonaltirildi")
        return _dump({"ok": True, **({"murojaat": mid} if mid else {}),
                      "how_to_say": f"Say: \"{_hr_text(lang)}\" Offer to repeat it once; no promises from us."})
    if mid is None:
        return _dump({"ok": False, "how_to_say": f"Say: \"{_say(SAVED_FAIL, lang)}\" Never say it was recorded."})
    _step(ctx, {"shikoyat": "menejer_boglanadi", "savol": "menejer_boglanadi", "qaytarish": "dokonga_keladi"}[turi])
    out = {"ok": True, "murojaat": mid}
    if turi in ("shikoyat", "savol") and not _phone(ctx, mazmun.get("telefon")):
        out["phone_missing"] = True
        out["how_to_say"] = "Saved. " + PHONE_ASK
        return _dump(out)
    if turi == "shikoyat":
        if ctx.handoff:                                     # ROP o'zi yozdi
            say = {"uz": "Shikoyatingizni to'liq yozib oldim. Rahbariyat masalangizni ko'rib chiqib, siz bilan "
                         "bog'lanadi.",
                   "ru": "Я полностью записала вашу жалобу. Руководство рассмотрит ваш вопрос и свяжется с вами.",
                   "en": "I have recorded your complaint in full. The management will review it and contact you."}
            out["how_to_say"] = f"Say: \"{_say(say, lang)}\" Then ask if there is anything else."
            return _dump(out)
        say = {"uz": "Shikoyatingizni to'liq yozib oldim, rahbariyatimizga yetkaziladi.",
               "ru": "Я полностью записала вашу жалобу, она будет передана руководству.",
               "en": "I have recorded your complaint in full; it will be passed to our management."}
        if xodim_shikoyati(ctx.murojaatlar.get("shikoyat", {}).get("mazmun") or mazmun):
            # KOMPANIYA §7: xodim (kassir, sotuvchi) ustidan shikoyat — yozib olinadi va ROP'ga ulanadi
            out["xodim"] = True
            out["how_to_say"] = (f"Say: \"{_say(say, lang)}\" and in the SAME reply call rop_ulash (sabab: \"xodim "
                                 "ustidan shikoyat\") — do not ask; the system says the transfer phrase.")
            return _dump(out)
        offer = {"uz": "Xohlasangiz, sizni hozir savdo bo'limimiz rahbariga ulayman.",
                 "ru": "Если хотите, я сейчас соединю вас с руководителем отдела продаж.",
                 "en": "If you like, I can connect you to our head of sales now."}
        out["how_to_say"] = (f"Say: \"{_say(say, lang)}\" Then offer once: \"{_say(offer, lang)}\" — they agree "
                             "or are still upset → rop_ulash.")
        return _dump(out)
    if turi == "qaytarish":
        say = {"uz": "Murojaatingizni yozib qo'ydim. Yakuniy qarorni do'konimiz qabul qiladi.",
               "ru": "Ваше обращение записано. Окончательное решение принимает магазин.",
               "en": "Your request is recorded. The final decision is made by the store."}
    else:
        say = {"uz": "So'rovingizni yozib qo'ydim, menejerimiz siz bilan bog'lanadi.",
               "ru": "Ваш запрос записан, наш менеджер с вами свяжется.",
               "en": "Your request is recorded; our manager will contact you."}
    out["how_to_say"] = f"Say: \"{_say(say, lang)}\" Then ask if there is anything else."
    return _dump(out)


async def qaytarish_tekshir(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    pid = _str(args.get("mahsulot_id"), 80)
    p = None
    if pid:
        idx = await _katalog()
        try:
            p = idx.get(pid) if idx is not None else None
        except Exception:  # noqa: BLE001
            p = None
    tavsif = _str(args.get("tavsif"), 300)
    n = qaytarish.tekshir(tavsif, mahsulot=p, sotilgan_usul=args.get("sotilgan_usul"),
                          nuqson_bor=_bool(args.get("nuqson_bor")), ishlatilgan=_bool(args.get("ishlatilgan")),
                          qadoq_saqlangan=_bool(args.get("qadoq_saqlangan")),
                          chek_bor=_bool(args.get("chek_bor")), kun_otgan=_int(args.get("kun_otgan")))
    mid = None
    if tavsif or p:
        data = {"tovar": tavsif or (p or {}).get("name", ""), "qoida": n.qoida}
        for k, v in (("mahsulot_id", pid), ("sotilgan_usul", n.usul), ("toifa", n.toifa),
                     ("nuqson_bor", _bool(args.get("nuqson_bor"))), ("ishlatilgan", _bool(args.get("ishlatilgan"))),
                     ("qadoq_saqlangan", _bool(args.get("qadoq_saqlangan"))),
                     ("chek_bor", _bool(args.get("chek_bor"))), ("kun_otgan", _int(args.get("kun_otgan")))):
            if v not in (None, ""):
                data[k] = v
        if n.yakuniy:
            data.update({"asos": n.asos, "tushuntirish": n.say("uz")})
        mid = await _save(ctx, "qaytarish", data)
        if n.yakuniy:                    # do'konga keladi — faqat tovar qabul qilinishi mumkin bo'lgan qoidalarda
            _step(ctx, "dokonga_keladi" if n.qoida in ("nuqsonli", "almashtirish_10_kun", "muddat_otgan")
                  else "malumot_berildi")
    out = {"ok": True, "qoida": n.qoida, "yakuniy": n.yakuniy, **({"murojaat": mid} if mid else {})}
    if not n.yakuniy:
        out["how_to_say"] = (f"Ask exactly ONE question: \"{n.say(lang)}\" Then call qaytarish_tekshir again with "
                             "ALL answers so far (tavsif, sotilgan_usul, nuqson_bor, ishlatilgan, qadoq_saqlangan, kun_otgan, "
                             "chek_bor).")
    else:
        out["how_to_say"] = (f"Say politely, calmly, in your own short sentences but with exactly this meaning: "
                             f"\"{n.say(lang)}\" Never say that we never accept returns; never promise a refund or an "
                             "exchange yourself — the store decides.")
    return _dump(out)


async def b2b_sorov(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    mazmun = {k: _str(args.get(k), 600) for k in ("kompaniya", "kontakt_ismi", "mahsulotlar", "hajm", "izoh")
              if _str(args.get(k))}
    labels = {"kompaniya": "company name", "kontakt_ismi": "contact person's name", "mahsulotlar": "which goods"}
    missing = [k for k in ("kompaniya", "kontakt_ismi", "mahsulotlar") if not mazmun.get(k)]
    if missing:
        return _dump({"ok": False, "missing": missing, "how_to_say": (
            f"Ask for the {', '.join(labels[k] for k in missing)} — one question at a time — then call b2b_sorov "
            "again with everything.")})
    phone = _phone(ctx, args.get("telefon"))
    if not phone:
        return _dump({"ok": False, "phone_missing": True, "how_to_say": PHONE_ASK})
    if _digits(phone) != _digits(ctx.phone):
        mazmun["telefon"] = phone
        ctx.lead["telefon"] = phone
    ctx.lead.update({"kompaniya": mazmun["kompaniya"], "ism": mazmun["kontakt_ismi"]})
    first = "b2b" not in ctx.murojaatlar
    mid = await _save(ctx, "b2b", mazmun)
    _step(ctx, "menejer_boglanadi")
    if first:                                             # bazaga yozilmasa ham menejer xabarni oladi
        murojaat.fonda_yubor(ctx.murojaatlar.get("b2b", {}).get("mazmun") or mazmun, phone_pretty(phone), mid)
    if mid is None and not first:
        return _dump({"ok": False, "how_to_say": f"Say: \"{_say(SAVED_FAIL, lang)}\""})
    say = {"uz": "Rahmat! So'rovingizni yozib, menejerimizga yubordim — u shu raqamingizga qo'ng'iroq qilib, shartnoma "
                 "va to'lov tafsilotlarini kelishib oladi.",
           "ru": "Спасибо! Я записала ваш запрос и передала менеджеру — он перезвонит вам на этот номер и согласует "
                 "договор и оплату.",
           "en": "Thank you! I've passed your request to our manager; they will call you back about the contract "
                 "and payment."}
    return _dump({"ok": True, "murojaat": mid, "how_to_say": f"Say: \"{_say(say, lang)}\" Then ask if there is "
                                                            "anything else."})


async def rop_ulash(args: dict, ctx: ToolContext) -> str:
    lang = _lang(ctx)
    if ctx.handoff:
        return _dump({"ok": True, "already": True, "how_to_say": (
            "You ARE the head of sales now — do not transfer again; keep helping the customer yourself.")})
    sabab = _str(args.get("sabab"), 300) or "mijoz rahbarni so'radi"
    ctx.handoff = "rop"
    data = {"sabab": sabab}
    if ctx.murojaatlar.get("shikoyat"):
        data["shikoyat_id"] = ctx.murojaatlar["shikoyat"]["id"]
    mid = await _save(ctx, "rop", data)
    if ctx.murojaatlar.get("shikoyat"):                     # dashboard: shikoyat ROP'ga ulanganmi (KOMPANIYA §10)
        await _save(ctx, "shikoyat", {"rop": True, **({"rop_id": mid} if mid else {})})
    _step(ctx, "rop")
    say = _say(business.ROP_TRANSFER_TEXTS, lang)
    return _dump({"ok": True, "handoff": "rop", **({"murojaat": mid} if mid else {}),
                  "how_to_say": f"Say exactly: \"{say}\" — nothing else."})


# ══ Dvigatel ilgaklari (# KUMUSH) ══════════════════════════════════════════════════════════════════════════════
# vl_llm: shu tool muvaffaqiyatli ("handoff" natijada) bo'lsa — LLM'ning keyingi raundi yo'q, shu ibora aytiladi
HANDOFF_TOOLS = {"rop_ulash": business.ROP_TRANSFER_TEXTS}
# vl_llm: model "qarab beraman / yozib qo'yaman" deb tool chaqirmasa — bir martalik eslatma
NUDGE_NOTE = ("[SYSTEM: You said you would check or record something but called no tool. Call the tool NOW "
              "(mahsulot_qidir / murojaat_saqla / qaytarish_tekshir / b2b_sorov) and then say its how_to_say — or, if "
              "nothing needs a tool, continue without announcing anything.]")
# vl_call: suhbat vaqti tugayapti (VL_MAX_CALL_SECS - 75 s) — Sun matnidagi lid_saqla o'rniga Kumush tool'i
WRAP_UP_PROMPT = ("[SYSTEM: Suhbat vaqti tugayapti (bir daqiqa qoldi). Shu gapni tugat; javobsiz qolgan savol yoki "
                  "kelishilgan narsa bo'lsa — murojaat_saqla (turi savol: menejer qayta qo'ng'iroq qiladi), keyin "
                  "xayrlash va end_call.]")


def qayta_qongiroq(ctx: ToolContext, sabab: str, turns: list | None = None) -> None:
    """Dvigatel menejer qayta qo'ng'iroq qilishini va'da qilgan (qutqaruv yoki tool'siz va'da): murojaat(savol)
    fonda yoziladi — dashboard'da ko'rinadi (Sun'da bu Odoo lidi edi). Sinxron joydan chaqiriladi."""
    last = [f"{'Mijoz' if t.get('user_text') else 'Bot'}: {t.get('user_text') or t.get('bot_text')}"
            for t in (turns or [])[-4:] if t.get("user_text") or t.get("bot_text")]
    data = {"sabab": sabab, "qayta_qongiroq": True, **({"oxirgi_gaplar": " | ".join(last)[:800]} if last else {})}
    murojaat.saqla_fonda("savol", data, call_id=ctx.call_id, phone=ctx.phone or ctx.lead.get("telefon", ""),
                         lang=_lang(ctx))


# ══ Sxema va dispatch ══════════════════════════════════════════════════════════════════════════════════════════
_S = {"type": "string"}
_B = {"type": "boolean"}
TOOLS = [{
    "function_declarations": [
        {
            "name": "mahsulot_qidir",
            "description": ("Find a product in our catalog: price, unit and in which store it is in stock. Call it "
                            "whenever the customer names a product; never say a price or stock without it."),
            "parameters": {"type": "object", "properties": {
                "sorov": {"type": "string", "description": "product as the customer said it (name, type, brand)"},
                "olcham": {"type": "string", "description": "size if said, e.g. '20 mm', 'M500'"},
                "rang": {"type": "string", "description": "colour if said"},
                "filial": {"type": "string", "description": "store if asked: Cho'lpon (hub) or Ohangaron (spoke2)"},
            }, "required": ["sorov"]},
        },
        {
            "name": "mahsulot_tarkibi",
            "description": "Confirmed composition/material/manufacturer facts of a product (id from mahsulot_qidir).",
            "parameters": {"type": "object", "properties": {"mahsulot_id": _S}, "required": ["mahsulot_id"]},
        },
        {
            "name": "qaytarish_tekshir",
            "description": ("Return/exchange rule for a purchased item. Call with everything known; it tells the next "
                            "question or the rule to explain. Records the return request."),
            "parameters": {"type": "object", "properties": {
                "tavsif": {"type": "string", "description": "what was bought"},
                "mahsulot_id": _S,
                "sotilgan_usul": {"type": "string", "enum": ["piece", "pack", "weight", "meter"]},
                "nuqson_bor": _B, "ishlatilgan": _B, "chek_bor": _B,
                "qadoq_saqlangan": {"type": "boolean", "description": "packaging, labels and look kept"},
                "kun_otgan": {"type": "integer", "description": "days since purchase"},
            }, "required": ["tavsif"]},
        },
        {
            "name": "murojaat_saqla",
            "description": ("Record a customer request for our staff: shikoyat (complaint, full details), qaytarish, "
                            "savol (callback / delivery / not found / other), hr (job seeker, after the HR answer)."),
            "parameters": {"type": "object", "properties": {
                "turi": {"type": "string", "enum": list(TURI_TOOL)},
                "mazmun": {"type": "object", "description": "details", "properties": {
                    "matn": {"type": "string", "description": "what the customer said / wants, short"},
                    "dokon": _S, "vaqt": {"type": "string", "description": "when it happened"},
                    "xodim": {"type": "string", "description": "staff name or appearance"},
                    "mahsulot": _S, "mijoz_istagi": _S, "ism": _S,
                    "telefon": {"type": "string", "description": "only if they gave another number"}}},
            }, "required": ["turi", "mazmun"]},
        },
        {
            "name": "b2b_sorov",
            "description": ("Corporate purchase / payment by bank transfer under a contract (perechisleniye): sends "
                            "the request to the sales manager, who calls back."),
            "parameters": {"type": "object", "properties": {
                "kompaniya": _S, "kontakt_ismi": _S,
                "mahsulotlar": {"type": "string", "description": "goods needed"},
                "hajm": {"type": "string", "description": "volume / quantity"},
                "izoh": _S, "telefon": {"type": "string", "description": "only if they gave another number"},
            }, "required": ["kompaniya", "kontakt_ismi", "mahsulotlar"]},
        },
        {
            "name": "rop_ulash",
            "description": ("Transfer the call to our head of sales: the customer is angry, asks for a boss/director/"
                            "manager, or wants it after a complaint."),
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

_NUMERIC = ("oylik_kvtsoat", "oylik_tolov_som")          # (tahlil.merge — eski sxema bilan ham ishlasin)
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def clean_lead(args: dict) -> dict:
    """tahlil.merge uchun: bo'shlar tashlanadi, raqam — raqam, sana — YYYY-MM-DD, keyingi_qadam — NEXT_STEPS dan."""
    out = {}
    for k, v in (args or {}).items():
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        if k in _NUMERIC:
            v = _num(v) or None
            if v is None:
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


_HANDLERS = {"mahsulot_qidir": mahsulot_qidir, "mahsulot_tarkibi": mahsulot_tarkibi,
             "qaytarish_tekshir": qaytarish_tekshir, "murojaat_saqla": murojaat_saqla, "b2b_sorov": b2b_sorov,
             "rop_ulash": rop_ulash}


async def handle_tool_call(name: str, args: dict, ctx: ToolContext) -> str:
    if name == "end_call":
        ctx.end_requested = True
        return json.dumps({"ok": True})
    fn = _HANDLERS.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool: {name}"})
    return await fn(args if isinstance(args, dict) else {}, ctx)
