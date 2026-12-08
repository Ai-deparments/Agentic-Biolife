"""
BIOLIFE: kompaniya faktlari, mahsulotlar paketi va hisob (narx, eng kam miqdor, bonus), ish vaqti, tayyor jumlalar
(salom, chiquvchi OPENER, xayrlashuv, bosh operatorga o'tkazish), tahlil matni.

Manba: KOMPANIYA.md (anketa, 2026-10-21) va kompaniya/mahsulotlar.json. Bot faqat shu yerdagi va tool natijasidagi
narsani aytadi. `[?]` — egasi tasdiqlashi kerak (SAVOLLAR.md); tasdiqlanmagan joyda xavfsiz standart olingan.

Dvigatel shu nomlarni ishlatadi (Sun bilan bir xil interfeys): COMPANY, CONTACTS, SEGMENTS, TASHKENT_TZ, now_tashkent,
greeting_in, greeting_out, GOODBYE / GOODBYE_RU / GOODBYE_EN, is_goodbye (vl_call, live, matn, xotira, odoo_sync).
Kumush ilgaklari o'qiydigan nomlar: PHONES / PHONES_SPOKEN (raqam guard'i), TAHLIL_PROMPT / TAHLIL_SCHEMA, NEXT_STEPS.
Biolife: OPERATOR_TRANSFER_TEXTS (tools.HANDOFF_TOOLS), mahsulotlar(), hisobla(), ish_vaqti(), bosh_operator_bor().
Aytiladigan jumlalarda raqam yo'q (so'z bilan) — tests/test_biolife_prompt.py tekshiradi.
"""

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .config import (BONUS_KARRALI, BOSH_OPERATOR_SOAT, BRAND_OGZAKI, BRAND_OGZAKI_RU, DAM_OLISH_KUNLARI, ISH_KUNLARI,
                     ISH_SOAT, KOMPANIYA_NOMI, MAHSULOTLAR_JSON, OPERATOR_ISMI, OPERATOR_ISMI_RU)
from .text_utils import number_to_uzbek, phone_spoken

TASHKENT_TZ = timezone(timedelta(hours=5))
# Ovozda aytiladigan brend: TTS "Biolife" ni harfma-harf o'qimasin [?] (SAVOLLAR P1)
BRAND_SPOKEN = {"uz": BRAND_OGZAKI or KOMPANIYA_NOMI, "ru": BRAND_OGZAKI_RU or KOMPANIYA_NOMI, "en": KOMPANIYA_NOMI}
# Dvigatel COMPANY ni ovozda aytadi (xotira.RESUME_GREETING: "Assalomu alaykum! <COMPANY>, kechirasiz, aloqa uzilib
# qolgan edi...") va ishga tushish bannerida — shuning uchun og'zaki shakl. Yozma nom: KOMPANIYA_NOMI
COMPANY = BRAND_SPOKEN["uz"]

# Reklamadagi raqam (anketa). Bot "savol bo'lsa shu raqamga qo'ng'iroq qiling" deganda aytadi (raqam guard'i ruxsati)
TELEFON = "55 500 25 55"
CONTACTS = {
    "manzil": "Toshkent shahri, Bektemir tumani, Husayn Boyqaro ko'chasi, to'qson ikkinchi uy, Bektemir tuman soliq "
              "inspeksiyasi yonida",
    "telefon": TELEFON,
    "telefon_spoken": phone_spoken(TELEFON.replace(" ", "")),
}
MANZIL_RU = ("Ташкент, Бектемирский район, улица Хусайна Байкаро, дом девяносто два, рядом с налоговой инспекцией "
             "Бектемирского района")
TELEFON_RU = "пятьдесят пять, пятьсот, двадцать пять, пятьдесят пять"
# vl_call._allowed_numbers ilgagi (# KUMUSH): ruscha og'zaki shakl (o'zbekchasi raqamdan o'zi hisoblanadi)
PHONES = ()
PHONES_SPOKEN = (TELEFON_RU.replace(",", " ").replace("  ", " "),)

# Faqat odoo_sync (Biolife'da o'chiq) ishlatadi — Sun bilan bir xil yorliqlar (tests/test_odoo.py)
SEGMENTS = {"B2C": "Uy (B2C)", "B2B": "Biznes (B2B)", "B2G": "Davlat (B2G)"}


def now_tashkent() -> datetime:
    return datetime.now(TASHKENT_TZ)


# ══ Ish vaqti ══════════════════════════════════════════════════════════════════════════════════════════════════
def _soat(spec: str, default: tuple[int, int]) -> tuple[int, int]:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$", spec or "")
    if not m:
        return default
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    return h1 * 60 + m1, h2 * 60 + m2


def _kunlar(spec: str) -> set[int]:
    days: set[int] = set()
    for part in (spec or "").replace(" ", "").split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit():
                days.update(range(int(a), int(b) + 1))
        elif part.isdigit():
            days.add(int(part))
    return {d for d in days if 1 <= d <= 7} or set(range(1, 8))


ISH_BOSHI, ISH_OXIRI = _soat(ISH_SOAT, (8 * 60, 17 * 60))
BOSH_OP_BOSHI, BOSH_OP_OXIRI = _soat(BOSH_OPERATOR_SOAT, (ISH_BOSHI, ISH_OXIRI))
_ISH_KUNLARI = _kunlar(ISH_KUNLARI)


def dam_olish(at: datetime | None = None) -> bool:
    """Dam olish kuni: 1-yanvar (anketa) va DAM_OLISH_KUNLARI dagi sanalar (hayitning birinchi kuni — har yil)."""
    at = at or now_tashkent()
    return at.strftime("%m-%d") == "01-01" or at.date().isoformat() in DAM_OLISH_KUNLARI


def ish_vaqti(at: datetime | None = None) -> bool:
    """Ofis (menejerlar) ishlayaptimi: buyurtma darhol tasdiqlanadimi yoki ertalab."""
    at = at or now_tashkent()
    minutes = at.hour * 60 + at.minute
    return not dam_olish(at) and at.isoweekday() in _ISH_KUNLARI and ISH_BOSHI <= minutes < ISH_OXIRI


def bosh_operator_bor(at: datetime | None = None) -> bool:
    at = at or now_tashkent()
    minutes = at.hour * 60 + at.minute
    return not dam_olish(at) and at.isoweekday() in _ISH_KUNLARI and BOSH_OP_BOSHI <= minutes < BOSH_OP_OXIRI


def _soat_ogzaki(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return number_to_uzbek(h) + (f" {number_to_uzbek(m)}" if m else "")


def ish_vaqti_ogzaki() -> str:
    """"har kuni soat sakkizdan o'n yettigacha" (ISH_SOAT dan)."""
    kun = "har kuni" if _ISH_KUNLARI == set(range(1, 8)) else "ish kunlari"
    return f"{kun} soat {_soat_ogzaki(ISH_BOSHI)}dan {_soat_ogzaki(ISH_OXIRI)}gacha"


# ══ Mahsulotlar paketi (kompaniya/mahsulotlar.json) ════════════════════════════════════════════════════════════
_STANDART = {
    "mahsulotlar": [
        {"kod": "s189", "nom": "Biolife 18,9 l", "ogzaki": "o'n sakkiz butun to'qqiz litrlik Biolife suvi",
         "ogzaki_qisqa": "o'n sakkiz butun to'qqiz litrlik", "ogzaki_ru": "воды Биолайф по восемнадцать и "
         "девять десятых литра", "narx": 22000, "birlik": "dona", "min": 2,
         "sinonimlar": ["18.9", "18,9", "18", "19", "katta", "kuler", "baklashka"]},
        {"kod": "s10", "nom": "Biolife 10 l", "ogzaki": "o'n litrlik Biolife suvi", "ogzaki_qisqa": "o'n litrlik",
         "ogzaki_ru": "воды Биолайф по десять литров", "narx": 13000, "birlik": "dona", "min": 5, "sinonimlar": ["10"]},
        {"kod": "s5", "nom": "Biolife 5 l", "ogzaki": "besh litrlik Biolife suvi", "ogzaki_qisqa": "besh litrlik",
         "ogzaki_ru": "воды Биолайф по пять литров", "narx": 8000, "birlik": "dona", "min": 10, "sinonimlar": ["5"]},
        {"kod": "zamzam", "nom": "Zam-zam 0,33 l (blok)", "ogzaki": "nol butun o'ttiz uch litrlik Zam-zam suvi",
         "ogzaki_qisqa": "Zam-zam", "ogzaki_ru": "воды Зам-зам по ноль тридцать три литра", "narx": 25000,
         "birlik": "blok", "min": 6, "sinonimlar": ["zam zam", "zamzam", "0.33", "0,33"]},
    ],
    "bonuslar": [{"shart": "s189", "har": 5, "bonus": "zamzam", "soni": 1},
                 {"shart": "s10", "har": 10, "bonus": "zamzam", "soni": 1},
                 {"shart": "s5", "har": 12, "bonus": "zamzam", "soni": 1},
                 {"shart": "zamzam", "har": 2, "bonus": "zamzam", "soni": 1}],
}
BIRLIKLAR = ("dona", "blok")
KATALOG_XATO = ""                                # yuklashdagi xato (tools.startup alert qiladi)


def _tekshir(paket: dict) -> tuple[dict, list]:
    """Paketni tekshiradi: {kod: mahsulot}, bonuslar. Xato — ValueError (sabab bilan)."""
    out = {}
    for p in paket.get("mahsulotlar") or []:
        kod = str(p.get("kod") or "").strip()
        if not re.fullmatch(r"[a-z0-9_]{1,20}", kod) or kod in out:
            raise ValueError(f"noto'g'ri yoki takror kod: {kod!r}")
        narx = p.get("narx")
        if not isinstance(narx, int) or not 0 < narx < 100_000_000:
            raise ValueError(f"{kod}: narx butun so'm bo'lsin ({narx!r})")
        if p.get("birlik") not in BIRLIKLAR:
            raise ValueError(f"{kod}: birlik {BIRLIKLAR} dan biri bo'lsin")
        mn = p.get("min", 1)
        if not isinstance(mn, int) or not 1 <= mn <= 1000:
            raise ValueError(f"{kod}: min 1..1000 butun son bo'lsin")
        if not str(p.get("ogzaki") or "").strip() or re.search(r"\d", str(p.get("ogzaki"))):
            raise ValueError(f"{kod}: 'ogzaki' bo'sh yoki raqam bor (ovozda so'z bilan aytiladi)")
        brand = BRAND_SPOKEN["uz"]
        out[kod] = {"kod": kod, "nom": str(p.get("nom") or kod), "narx": narx, "birlik": p["birlik"], "min": mn,
                    "ogzaki": str(p["ogzaki"]).replace(KOMPANIYA_NOMI, brand).replace("Biolife", brand),
                    "ogzaki_qisqa": str(p.get("ogzaki_qisqa") or p["ogzaki"]).replace("Biolife", brand),
                    "ogzaki_ru": str(p.get("ogzaki_ru") or p.get("nom") or kod),
                    "sinonimlar": [str(s).lower() for s in (p.get("sinonimlar") or [])][:40]}
    if not out:
        raise ValueError("mahsulot yo'q")
    bonuslar = []
    for b in paket.get("bonuslar") or []:
        if b.get("shart") not in out or b.get("bonus") not in out:
            raise ValueError(f"bonusda noma'lum mahsulot: {b!r}")
        har, soni = b.get("har"), b.get("soni", 1)
        if not isinstance(har, int) or har < 1 or not isinstance(soni, int) or soni < 1:
            raise ValueError(f"bonus: 'har' va 'soni' musbat butun son bo'lsin: {b!r}")
        bonuslar.append({"shart": b["shart"], "har": har, "bonus": b["bonus"], "soni": soni})
    return out, bonuslar


def yukla(path: str | None = None) -> tuple[dict, list, str]:
    """(mahsulotlar, bonuslar, xato). Fayl yo'q yoki buzuq — kod ichidagi standart (anketa) va xato matni."""
    path = path or MAHSULOTLAR_JSON
    try:
        with open(path, encoding="utf-8") as f:
            items, bonus = _tekshir(json.load(f))
        return items, bonus, ""
    except (OSError, ValueError) as e:
        items, bonus = _tekshir(_STANDART)
        return items, bonus, f"{os.path.basename(path)}: {e}"[:200]


MAHSULOTLAR, BONUSLAR, KATALOG_XATO = yukla()


def mahsulotlar() -> dict:
    return MAHSULOTLAR


_APOS = str.maketrans({"’": "'", "ʻ": "'", "‘": "'", "`": "'", "ʼ": "'"})


def mahsulot_top(soz) -> dict | None:
    """Kod ("s189") yoki mijoz so'zi ("o'n to'qqiz litrlik", "zam zam", "18,9") → mahsulot."""
    t = str(soz or "").strip().lower().translate(_APOS)
    if not t:
        return None
    if t in MAHSULOTLAR:
        return MAHSULOTLAR[t]
    t = re.sub(r"\s*(litrlik|litr|литр\w*|l|л)\b", "", t).strip()
    for p in MAHSULOTLAR.values():                   # aniq sinonim
        if t in p["sinonimlar"] or t == p["nom"].lower():
            return p
    words = set(re.findall(r"[\w',.-]+", t))
    for p in MAHSULOTLAR.values():                   # so'z ichida sinonim ("katta baklashka")
        if any(s in words or (len(s) > 3 and s in t) for s in p["sinonimlar"]):
            return p
    return None


# ── Hisob (buyurtma summasi, eng kam miqdor, bonus) — sof funksiya, tools.py so'z bilan aytadi ──
@dataclass
class Hisob:
    qatorlar: list = field(default_factory=list)    # [{kod, nom, soni, birlik, narx, summa}]
    bonus: list = field(default_factory=list)       # [{kod, nom, soni, birlik, sabab}]
    jami: int = 0
    kam: list = field(default_factory=list)         # eng kam miqdordan kam: [{kod, nom, soni, min, birlik}]
    nomalum: list = field(default_factory=list)     # topilmagan mahsulot so'zlari

    @property
    def ok(self) -> bool:
        return bool(self.qatorlar) and not self.kam and not self.nomalum


def _soni(v) -> int:
    """Miqdor: butun musbat son; manfiy, kasr belgisi yoki matnsiz — 0 (mahsulot hisobga olinmaydi)."""
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        return max(0, int(v))
    m = re.search(r"-?\d+", str(v or ""))
    return max(0, int(m.group())) if m else 0


def hisobla(items, karrali: bool | None = None) -> Hisob:
    """items: [{"mahsulot": kod yoki so'z, "soni": n}] (bir xil mahsulot qo'shiladi)."""
    karrali = BONUS_KARRALI if karrali is None else karrali
    h = Hisob()
    soni: dict[str, int] = {}
    for it in items or []:
        if not isinstance(it, dict):
            continue
        p = mahsulot_top(it.get("mahsulot") or it.get("kod") or it.get("nom"))
        n = _soni(it.get("soni"))
        if p is None:
            if str(it.get("mahsulot") or "").strip():
                h.nomalum.append(str(it.get("mahsulot"))[:60])
            continue
        if n > 0:
            soni[p["kod"]] = min(soni.get(p["kod"], 0) + n, 100_000)
    for kod, n in soni.items():
        p = MAHSULOTLAR[kod]
        summa = p["narx"] * n
        h.qatorlar.append({"kod": kod, "nom": p["nom"], "soni": n, "birlik": p["birlik"], "narx": p["narx"],
                           "summa": summa})
        h.jami += summa
        if n < p["min"]:
            h.kam.append({"kod": kod, "nom": p["nom"], "soni": n, "min": p["min"], "birlik": p["birlik"]})
    for b in BONUSLAR:
        n = soni.get(b["shart"], 0)
        if n >= b["har"]:
            k = (n // b["har"] if karrali else 1) * b["soni"]
            bp = MAHSULOTLAR[b["bonus"]]
            sabab = f"{b['har']} {MAHSULOTLAR[b['shart']]['birlik']} {MAHSULOTLAR[b['shart']]['nom']}"
            prev = next((x for x in h.bonus if x["kod"] == bp["kod"]), None)
            if prev:
                prev["soni"] += k
                prev["sabab"] += f"; {sabab}"
            else:
                h.bonus.append({"kod": bp["kod"], "nom": bp["nom"], "soni": k, "birlik": bp["birlik"], "sabab": sabab})
    return h


# ── Ismlar (ruscha salom uchun) ──
_RU_PAIRS = [("sh", "ш"), ("ch", "ч"), ("o'", "о"), ("g'", "г"), ("ya", "я"), ("yo", "ё"), ("yu", "ю"), ("ye", "е"),
             ("ts", "ц")]
_RU_ONE = {"a": "а", "b": "б", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к",
           "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
           "v": "в", "x": "х", "y": "й", "z": "з", "'": ""}
_VOWELS = set("aeiouy")


def ism_ru(name: str) -> str:
    """O'zbekcha (lotin) ism → ruscha yozuv: Madina → Мадина, Gulnoza → Гульноза. Kirillcha berilsa — o'zi."""
    if not name or re.search(r"[А-Яа-яЁё]", name):
        return name or ""
    low = name.lower().translate(_APOS)
    out, i = [], 0
    while i < len(low):
        two = low[i:i + 2]
        pair = next((ru for lat, ru in _RU_PAIRS if two == lat), None)
        if pair is not None:
            out.append(pair)
            i += 2
            continue
        ch = low[i]
        ru = _RU_ONE.get(ch, ch)
        if ch == "l" and i + 1 < len(low) and low[i + 1] not in _VOWELS and low[i + 1] != "'":
            ru = "ль"
        out.append(ru)
        i += 1
    word = "".join(out)
    return word[:1].upper() + word[1:]


def operator_name(name: str, lang: str = "uz") -> str:
    if lang == "ru":
        return OPERATOR_ISMI_RU if (OPERATOR_ISMI_RU and name == OPERATOR_ISMI) else ism_ru(name)
    return name


# ── Salom (kiruvchi; anketadagi matn) ──
def greeting_in(operator: str, ai_disclose: bool = False, lang: str = "uz") -> str:
    """Salom suhbat tilida (dvigatel boshida VL_LANGUAGE yoki shu raqamning oxirgi tilini beradi)."""
    if lang == "ru":
        who = f"виртуальный оператор {operator_name(operator, 'ru')}" if ai_disclose else \
            f"меня зовут {operator_name(operator, 'ru')}"
        return f"Здравствуйте, компания {BRAND_SPOKEN['ru']}, {who}. Чем могу помочь?"
    if lang == "en":
        who = f"virtual operator {operator}" if ai_disclose else operator
        return f"Hello, {BRAND_SPOKEN['en']} company, this is {who}. How can I help you?"
    who = f"virtual operator {operator}" if ai_disclose else f"ismim {operator}"
    return f"Assalomu alaykum, {BRAND_SPOKEN['uz']} kompaniyasi, {who}. Sizga qanday yordam bera olaman?"


def greeting_out(operator: str, customer: str = "", ai_disclose: bool = False) -> str:
    """Chiquvchi OPENER (sotuv skripti, 1-bosqich). Dvigatel ismsiz chaqiradi — keshdan, 0 ms (ism PII)."""
    hello = f"Assalomu alaykum, {customer}!" if customer else "Assalomu alaykum!"
    who = f"{operator}, virtual operatorman" if ai_disclose else f"{operator} bo'laman"
    # 2026-11-24: ruxsat savoli o'rniga ehtiyoj savoli (audit: lid o'zi so'rov qoldirgan — darhol ehtiyojga)
    return (f"{hello} Men {BRAND_SPOKEN['uz']} kompaniyasidan {who}. {BRAND_SPOKEN['uz']} suviga so'rov qoldirgan "
            "ekansiz, shu bo'yicha qo'ng'iroq qilyapman. Suv uyingiz uchunmi yoki ofisingiz uchunmi?")


# BIOLIFE: oldin buyurtma qilgan, keyin to'xtagan mijozga qayta qo'ng'iroq (lid manbasi "qayta")
QAYTA_MANBA = "qayta"


def greeting_out_qayta(operator: str, ai_disclose: bool = False) -> str:
    """Qaytgan mijoz OPENER'i — ismsiz (keshdan). Oldingi buyurtmani eslatadi, yangi buyurtmani taklif qiladi."""
    who = f"{operator}, virtual operatorman" if ai_disclose else f"{operator} bo'laman"
    return (f"Assalomu alaykum! Men {BRAND_SPOKEN['uz']} kompaniyasidan {who}. Oldin bizdan suv buyurtma qilgan "
            "edingiz, rahmat. Suvingiz tugab qolmadimi, yana olib kelib beraylikmi?")


# BIOLIFE: kompaniyalarga (Excel ro'yxatdan) qo'ng'iroq — lid manbasi "kompaniya"
KOMPANIYA_MANBA = "kompaniya"


def greeting_out_kompaniya(operator: str, ai_disclose: bool = False) -> str:
    """Kompaniyaga qo'ng'iroq OPENER'i — ismsiz va kompaniya nomisiz (keshdan)."""
    who = f"{operator}, virtual operatorman" if ai_disclose else f"{operator} bo'laman"
    # 2026-11-24: sabab + qiymat + mas'ul shaxsni so'rash (audit: sovuq qo'ng'iroqda "ular so'radi" taassuroti yo'q)
    return (f"Assalomu alaykum! Men {BRAND_SPOKEN['uz']} kompaniyasidan {who}. Toshkentdagi ofislarga ichimlik suvini "
            "bepul yetkazib beramiz, kuryer qavatgacha olib chiqadi. Shu masala bo'yicha kim bilan gaplashsam bo'ladi?")


# ── Xayrlashuv (anketadagi matn; aytilgach go'shak qo'yiladi) ──
GOODBYE = (f"Qo'ng'irog'ingiz uchun rahmat! {BRAND_SPOKEN['uz']}ni tanlaganingiz uchun minnatdormiz. Sog' bo'ling, "
           "kuningiz xayrli o'tsin!")
GOODBYE_RU = f"Спасибо за звонок! Благодарим, что выбрали {BRAND_SPOKEN['ru']}. Всего доброго!"
GOODBYE_EN = f"Thank you for calling {BRAND_SPOKEN['en']}. Have a nice day, goodbye!"
# "xayrli" / "xayrli kun" — salom emas (Sun bilan bir xil til ma'lumoti)
_GOODBYE_RE = re.compile(r"\bxayr\b(?!li)|salomat bo'ling|sog' bo'ling|до свидания|всего доброго|всего хорошего|"
                         r"\bgood ?bye\b|\bbye\b|have a (?:nice|good|great) day",
                         re.I)


def is_goodbye(text: str) -> bool:
    t = (text or "").lower().translate(_APOS)
    if _GOODBYE_RE.search(t):
        return True
    try:                                                # kirilldagi o'zbekcha ("хайр", "соғ бўлинг") — lotinga o'girib
        from .lang import is_mostly_cyrillic, uz_cyr_to_latin
        return is_mostly_cyrillic(t) and bool(_GOODBYE_RE.search(uz_cyr_to_latin(t)))
    except ImportError:
        return False


# ── Bosh operatorga jonli ulash (QURILISH_REJASI §6): ibora keshdan, aytilgach Asterisk ulaydi ──
OPERATOR_TRANSFER_TEXTS = {"uz": "Hozir sizni bosh operatorimizga ulayman, iltimos, liniyada kutib turing.",
                           "ru": "Сейчас соединю вас со старшим оператором, пожалуйста, оставайтесь на линии.",
                           "en": "I'm connecting you to our senior operator now, please stay on the line."}
# Dvigatel (vl_call.essential_phrases, KUMUSH C3) o'tkazish iborasini shu nom bilan oldindan keshga yozadi — ibora
# hech qachon jonli sintez bo'lmasin (POYDEVOR oltin qoida 5). ROP personasi yo'q: rop_greeting / build_rop_prompt yo'q
ROP_TRANSFER_TEXTS = OPERATOR_TRANSFER_TEXTS


def miqdor_ogzaki(n: int, birlik: str = "dona") -> str:
    """5 dona → "beshta", 1 dona → "bitta", 21 → "yigirma bitta"; blok → "olti blok"."""
    w = number_to_uzbek(int(n))
    if birlik != "dona":
        return f"{w} {birlik}"
    return (w[:-3] + "bitta") if w == "bir" or w.endswith(" bir") else f"{w}ta"


# ── Faktlar (promptdagi FACTS bloki; bot faqat shulardan va tool natijasidan gapiradi) ──
def _price_lines() -> str:
    out = []
    for p in MAHSULOTLAR.values():
        out.append(f"- {p['ogzaki']}: {number_to_uzbek(p['narx'])} so'm, bir {p['birlik']} uchun; eng kam buyurtma "
                   f"{miqdor_ogzaki(p['min'], p['birlik'])} (code {p['kod']})")
    return "\n".join(out)


def _bonus_lines() -> str:
    out = []
    for b in BONUSLAR:
        s, bp = MAHSULOTLAR[b["shart"]], MAHSULOTLAR[b["bonus"]]
        out.append(f"- {miqdor_ogzaki(b['har'], s['birlik'])} {s['ogzaki_qisqa']} → "
                   f"{miqdor_ogzaki(b['soni'], bp['birlik'])} {bp['ogzaki_qisqa']} bonus")
    return "\n".join(out)


def _facts() -> str:
    return f"""COMPANY: {BRAND_SPOKEN['uz']} (written "Biolife 24"; legal name "DANDY FOOD" MChJ) — delivers drinking
water to homes and offices in Tashkent. On the market for twenty four years (since two thousand two).
PRODUCTS AND PRICES (exact prices may be said; totals ONLY from hisobla / buyurtma_saqla):
{_price_lines()}
PROMOTION (bonus — exactly as hisobla says; never promise more):
{_bonus_lines()}
DELIVERY: only within Tashkent city, FREE, within twenty four hours of the order; couriers carry the water up to the
needed floor. Outside Tashkent city → "Hozircha faqat Toshkent shahri bo'yicha yetkazib beramiz." and record a
question (murojaat_saqla, turi savol) if they still want it.
PAYMENT: cash, Click, Payme, Uzum or bank transfer (perechisleniye, for companies). No installments: "Bo'lib to'lash
yo'q, naqd yoki pul o'tkazish orqali to'lanadi."
RETURN / EXCHANGE: within twenty four to forty eight hours (conditions — our operator explains; record qaytarish).
QUALITY: every product has a quality certificate; the company is state registered; the water is rich in the needed
minerals; we answer for the quality.
ADDRESS (office and warehouse): {CONTACTS['manzil']} (RU: {MANZIL_RU}).
PHONE (ours, for questions): "{CONTACTS['telefon_spoken']}" (RU: "{TELEFON_RU}").
HOURS: {ish_vaqti_ogzaki()}; days off: the first day of Hayit and the first of January. You (the phone line) answer
around the clock and take orders at any time.
NOT KNOWN — never guess, say "Bu bo'yicha aniq ma'lumotni operatorimiz aytadi" and record a question (murojaat_saqla,
turi savol): the price of the bottle (tara / idish / baklashka) and bottle exchange, how many bottles are in a Zam-zam
block, delivery outside Tashkent, coolers / pumps / other goods, exact delivery hour, payment timing.
NEVER SAY: warehouse stock or quantities left (ombordagi qoldiq), internal information."""


FACTS = _facts()


# ── Qo'ng'iroqdan keyingi tahlil (tahlil.py ilgagi, # KUMUSH) ──
# Keyingi qadam (lead_data.keyingi_qadam): dashboard va dvigatel (qutqaruv/va'da: qayta_qongiroq) ishlatadi
NEXT_STEPS = ["buyurtma_qabul_qilindi", "malumot_berildi", "qayta_qongiroq", "operator", "omborga_keladi",
              "oylab_koradi", "rad_etdi", "notogri_raqam", "boshqa"]
MAVZULAR = ["buyurtma", "narx", "aksiya", "yetkazish", "tolov", "manzil_ish_vaqti", "idish", "sifat", "shikoyat",
            "qaytarish", "operator", "boshqa"]

TAHLIL_SCHEMA = {
    "type": "object",
    "properties": {
        "xulosa": {"type": "string", "description": "2-3 gap, o'zbekcha: mijoz nima so'radi, bot nima javob berdi, "
                                                    "nima kelishildi"},
        "mavzu": {"type": "string", "enum": MAVZULAR},
        "natija": {"type": "string", "enum": ["buyurtma_qabul_qilindi", "javob_berildi", "murojaat_yozildi",
                                              "operatorga_yuborildi", "javobsiz_qoldi", "rad_etdi", "boshqa"]},
        "ism": {"type": "string"},
        "mahsulotlar": {"type": "array", "items": {"type": "string"}, "description": "mijoz so'ragan mahsulotlar"},
        "etiroz": {"type": "string", "description": "mijozning asosiy e'tirozi (qimmat, o'ylab ko'raman ...), "
                                                    "bo'lmasa bo'sh"},
        "keyingi_qadam": {"type": "string", "enum": NEXT_STEPS},
        "kayfiyat": {"type": "string", "enum": ["mamnun", "neytral", "norozi", "jahldor"]},
        "qiziqish": {"type": "string", "enum": ["issiq", "iliq", "sovuq"]},
        "sotuv_ehtimoli": {"type": "integer", "description": "0-100"},
        "javobsiz_savollar": {"type": "array", "items": {"type": "string"},
                              "description": "Mijoz so'radi, bot aniq javob bera olmadi — operator javob bersin"},
        "bot_xatolari": {"type": "array", "items": {"type": "string"}},
        "til": {"type": "string", "enum": ["uz", "ru", "en"], "description": "Mijoz asosan qaysi tilda gaplashdi"},
    },
    "required": ["xulosa", "mavzu", "natija", "keyingi_qadam", "til"],
}

TAHLIL_PROMPT = f"""Sen {KOMPANIYA_NOMI} (ichimlik suvi yetkazib berish, Toshkent) call-markazining sifat
nazoratchisisan. Quyida AI operator va mijoz o'rtasidagi telefon suhbati (mijoz gaplari ovozdan matnga o'girilgan, xato
bo'lishi mumkin). Suhbatdan dashboard uchun ma'lumotni JSON qilib ol. Qoidalar:
- Faqat suhbatda aytilganini yoz, o'ylab topma; aytilmagan maydonni bo'sh qoldir.
- mavzu — asosiy mavzu; natija — qo'ng'iroq nima bilan tugadi.
- keyingi_qadam: buyurtma_qabul_qilindi (bot buyurtmani yozdi), malumot_berildi, qayta_qongiroq, operator (bosh
  operatorga yuborildi yoki ulandi), omborga_keladi (o'zi kelib oladi), oylab_koradi, rad_etdi, notogri_raqam, boshqa.
- bot_xatolari: faqat haqiqiy xatolar (narx yoki jamini tool'siz aytdi, noto'g'ri fakt, bonusni ortiqcha va'da qildi,
  ombordagi qoldiqni aytdi, manzil yoki telefonni so'ramay buyurtma yozdi, buyurtmani tasdiqlatmay yozdi, va'da berib
  murojaat yozmadi, bir savolni qayta so'radi); bo'lmasa bo'sh.

Qo'ng'iroq: {{meta}}
Bot suhbatda yozib qo'ygan ma'lumot: {{lead}}

Suhbat:
{{dialog}}"""
