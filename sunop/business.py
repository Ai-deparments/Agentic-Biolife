"""
KUMUSH NUR: kompaniya faktlari, tayyor jumlalar (salom, xayrlashuv, o'tkazish, ROP), tahlil matni.

Manba: KOMPANIYA.md (2026-10-16 qoralama) va manba/ hujjatlari (nizom, e'tirozlarga javoblar, qaytarish qoidalari).
Bot faqat shu yerdagi, katalogdagi (narx, qoldiq, tarkib — faqat tool'lar orqali) va tasdiqlangan hujjatdagi narsani
aytadi. `[?]` — egasi tasdiqlashi kerak (SAVOLLAR.md); tasdiqlanmagan joyda xavfsiz standart olingan.

Dvigatel shu nomlarni ishlatadi (Sun bilan bir xil interfeys): COMPANY, CONTACTS, SEGMENTS, TASHKENT_TZ, now_tashkent,
greeting_in, greeting_out, GOODBYE / GOODBYE_RU / GOODBYE_EN, is_goodbye (vl_call, live, matn, xotira, odoo_sync).
Kumush qo'shimchalari: PHONES / PHONES_SPOKEN (raqam guard'i), ROP_TRANSFER_TEXTS, rop_greeting, TAHLIL_PROMPT /
TAHLIL_SCHEMA, NEXT_STEPS. Aytiladigan jumlalarda raqam yo'q (so'z bilan) — tests/test_kumush_prompt.py tekshiradi.
"""

import re
from datetime import datetime, timedelta, timezone

from .config import KOMPANIYA_NOMI, OPERATOR_ISMI, OPERATOR_ISMI_RU, ROP_ISMI, ROP_ISMI_RU

TASHKENT_TZ = timezone(timedelta(hours=5))
COMPANY = KOMPANIYA_NOMI                         # "KUMUSH NUR" (xotira.RESUME_GREETING ham shuni aytadi)
# Ovozda aytiladigan brend. [?] Salomni tinglab ko'ring: TTS "NUR" ni harfma-harf o'qisa — "Kumush Nur" qiling
BRAND_SPOKEN = {"uz": f"{KOMPANIYA_NOMI} stroy market", "ru": f"{KOMPANIYA_NOMI} строй маркет",
                "en": f"{KOMPANIYA_NOMI} building materials store"}

# Mijozlar teradigan ommaviy raqam hali ma'lum emas [?] (SAVOLLAR T1) — bo'sh: bot hech qanday kompaniya raqamini
# o'zi aytmaydi (vl_call raqam guard'i shu yerdan oladi)
CONTACTS = {
    "manzil": "Toshkent shahri, Yashnobod tumani, Cho'lpon ko'chasi, o'n sakkiz A uy (ofis)",
    "telefon": "",
    "telefon_spoken": "",
}

# HR direktori (KOMPANIYA §1, §7): avval Telegram'dan yozish kerak
HR = {
    "ism": "Eltuzar Kamolov",
    "ism_ru": "Элтузар Камолов",
    "telegram": "@else_kamolov",
    "telefon": "+998 93 529 14 33",
    "telegram_spoken_uz": "else, pastki chiziq, kamolov",
    "telegram_spoken_ru": "элсе, нижнее подчёркивание, камолов",
    "telefon_spoken_uz": "to'qson uch, besh yuz yigirma to'qqiz, o'n to'rt, o'ttiz uch",
    "telefon_spoken_ru": "девяносто три, пятьсот двадцать девять, четырнадцать, тридцать три",
}


def _flat(text: str) -> str:
    """Raqam guard'i solishtiradigan ko'rinish: vergulsiz, kichik harf, bitta bo'shliq."""
    return re.sub(r"\s+", " ", text.replace(",", " ")).strip().lower()


# Bot aytishi mumkin bo'lgan kompaniya raqamlari (vl_call._allowed_numbers ilgagi, # KUMUSH). O'zbekcha og'zaki shakl
# raqamdan o'zi hisoblanadi (guards.spoken_forms); ruschasi shu yerda
PHONES = (HR["telefon"],)
PHONES_SPOKEN = (_flat(HR["telefon_spoken_ru"]),)

# Faqat odoo_sync (Kumush'da o'chiq) ishlatadi — Sun bilan bir xil yorliqlar (tests/test_odoo.py)
SEGMENTS = {"B2C": "Uy (B2C)", "B2B": "Biznes (B2B)", "B2G": "Davlat (B2G)"}

# Do'konlar va ofis (KOMPANIYA §2). Kodlar katalog snapshot'idagi locations[].code bilan bir xil (hub, spoke2,
# office — oxsync/locations.py)
LOCATIONS = {
    "hub": {"uz": "markaziy omborxona va birinchi do'kon — Yashnobod tumani, Cho'lpon ko'chasi, o'n besh A uy",
            "ru": "центральный склад и первый магазин — Яшнабадский район, улица Чулпон, дом пятнадцать А",
            "joyda_uz": "Cho'lpon ko'chasidagi markaziy do'konimizda",
            "joyda_ru": "в центральном магазине на улице Чулпон"},
    "spoke2": {"uz": "ikkinchi do'kon — Yashnobod tumani, Amir Temur mahallasi, Ohangaron shoh ko'chasi, ellik besh "
                     "kasr ikki uy",
               "ru": "второй магазин — Яшнабадский район, махалля Амир Темур, улица Ахангарон шох, дом пятьдесят "
                     "пять дробь два",
               "joyda_uz": "Ohangaron shoh ko'chasidagi ikkinchi do'konimizda",
               "joyda_ru": "во втором магазине на улице Ахангарон шох"},
    "office": {"uz": "ofis — Yashnobod tumani, Cho'lpon ko'chasi, o'n sakkiz A uy",
               "ru": "офис — Яшнабадский район, улица Чулпон, дом восемнадцать А"},
}
# Do'konlar ish vaqti [?] (e'tirozlar hujjatidan): haftada yetti kun, 08:00-21:00, dam olish kunisiz. Bot 24/7 javob beradi
OCHILISH_SOAT, YOPILISH_SOAT = 8, 21


def now_tashkent() -> datetime:
    return datetime.now(TASHKENT_TZ)


def stores_open(at: datetime | None = None) -> bool:
    at = at or now_tashkent()
    return OCHILISH_SOAT <= at.hour < YOPILISH_SOAT


# ── Ismlar (ruscha salom uchun) ──
_RU_PAIRS = [("sh", "ш"), ("ch", "ч"), ("o'", "о"), ("g'", "г"), ("ya", "я"), ("yo", "ё"), ("yu", "ю"), ("ye", "е"),
             ("ts", "ц")]
_RU_ONE = {"a": "а", "b": "б", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к",
           "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у",
           "v": "в", "x": "х", "y": "й", "z": "з", "'": ""}
_VOWELS = set("aeiouy")


def ism_ru(name: str) -> str:
    """O'zbekcha (lotin) ism → ruscha yozuv: Gulnoza → Гульноза, Madina → Мадина. Kirillcha berilsa — o'zi."""
    if not name or re.search(r"[А-Яа-яЁё]", name):
        return name or ""
    low = name.lower().replace("’", "'").replace("ʻ", "'").replace("‘", "'")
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
            ru = "ль"                                 # Gul-noza → Гуль-ноза
        out.append(ru)
        i += 1
    word = "".join(out)
    return word[:1].upper() + word[1:]


def operator_name(name: str, lang: str = "uz") -> str:
    if lang == "ru":
        return OPERATOR_ISMI_RU if (OPERATOR_ISMI_RU and name == OPERATOR_ISMI) else ism_ru(name)
    return name


# ── Salom (kiruvchi). [?] so'zma-so'z matnni egasi tasdiqlaydi (SAVOLLAR P1) ──
def greeting_in(operator: str, ai_disclose: bool = False, lang: str = "uz") -> str:
    """Salom suhbat tilida (dvigatel boshida VL_LANGUAGE yoki shu raqamning oxirgi tilini beradi)."""
    if lang == "ru":
        who = f"виртуальный оператор {operator_name(operator, 'ru')}" if ai_disclose else operator_name(operator, "ru")
        return f"Здравствуйте, {BRAND_SPOKEN['ru']}, {who}, слушаю вас."
    if lang == "en":
        who = f"virtual operator {operator}" if ai_disclose else operator
        return f"Hello, {BRAND_SPOKEN['en']}, this is {who}. How can I help you?"
    who = f"virtual operator {operator}" if ai_disclose else operator
    return f"Assalomu alaykum, {BRAND_SPOKEN['uz']}, {who}, sizni tinglayman."


def greeting_out(operator: str, customer: str = "", ai_disclose: bool = False) -> str:
    """Chiquvchi OPENER — Kumush'da dialer o'chiq (faqat kiruvchi); dvigatel interfeysi uchun neytral matn."""
    hello = f"Assalomu alaykum, {customer}!" if customer else "Assalomu alaykum!"
    who = f"virtual operatori {operator}" if ai_disclose else operator
    return (f"{hello} Men {BRAND_SPOKEN['uz']}dan, {who}. So'rovingiz bo'yicha qo'ng'iroq qilyapman, hozir gaplasha "
            "olamizmi?")


# ── Xayrlashuv (aytilgach go'shak qo'yiladi) ──
GOODBYE = (f"Qo'ng'iroqingiz uchun rahmat! {BRAND_SPOKEN['uz']}da sizni kutib qolamiz. Xayr, salomat bo'ling!")
GOODBYE_RU = f"Спасибо за звонок! Ждём вас в {BRAND_SPOKEN['ru']}. До свидания!"
GOODBYE_EN = f"Thank you for calling {BRAND_SPOKEN['en']}. Goodbye!"
# "xayrli" / "xayrli kun" — salom emas (Sun bilan bir xil til ma'lumoti)
_GOODBYE_RE = re.compile(r"\bxayr\b(?!li)|salomat bo'ling|sog' bo'ling|до свидания|всего доброго|всего хорошего|"
                         r"\bgood ?bye\b|\bbye\b|have a (?:nice|good|great) day",
                         re.I)


def is_goodbye(text: str) -> bool:
    t = (text or "").lower().replace("’", "'").replace("ʻ", "'").replace("‘", "'").replace("`", "'")
    if _GOODBYE_RE.search(t):
        return True
    try:                                                # kirilldagi o'zbekcha ("хайр", "соғ бўлинг") — lotinga o'girib
        from .lang import is_mostly_cyrillic, uz_cyr_to_latin
        return is_mostly_cyrillic(t) and bool(_GOODBYE_RE.search(uz_cyr_to_latin(t)))
    except ImportError:
        return False


# ── ROP (savdo bo'limi rahbari, AI agent — QURILISH_REJASI §5) ──
# Operator aytadigan o'tkazish iborasi (keshdan, operator ovozida); keyin ~1 s pauza va ROP salomi (ROP ovozida)
ROP_TRANSFER_TEXTS = {"uz": "Hozir sizni savdo bo'limimiz rahbariga ulayman.",
                      "ru": "Сейчас соединю вас с руководителем нашего отдела продаж.",
                      "en": "I'm connecting you to our head of sales now."}
ROP_TITLE = {"uz": "savdo bo'limi rahbari", "ru": "руководитель отдела продаж", "en": "head of sales"}


def rop_name(lang: str = "uz") -> str:
    if lang == "ru":
        return ROP_ISMI_RU or ism_ru(ROP_ISMI)
    return ROP_ISMI


def rop_greeting(lang: str = "uz") -> str:
    """ROP salomi — ism berilmasa faqat lavozim ([?] SAVOLLAR R2). Ishga tushishda ROP ovozida keshga yoziladi."""
    name = rop_name(lang)
    if lang == "ru":
        who = f"я {name}, {ROP_TITLE['ru']}" if name else f"я {ROP_TITLE['ru']}"
        return f"Здравствуйте, {who}, внимательно вас слушаю."
    if lang == "en":
        who = f"this is {name}, {ROP_TITLE['en']}" if name else f"I'm the {ROP_TITLE['en']}"
        return f"Hello, {who}. I'm listening carefully."
    who = f"men {ROP_TITLE['uz']} {name}" if name else f"men {ROP_TITLE['uz']}man"
    return f"Assalomu alaykum, {who}, sizni diqqat bilan tinglayman."


# ── Faktlar (promptdagi FACTS bloki; bot faqat shulardan va tool natijasidan gapiradi) ──
# "Har bir molning sifat sertifikati bor" — [?] egasi tasdiqlaydi (SAVOLLAR S7): tasdiqlanguncha NOT CONFIRMED da
# (qo'lda yasalgan / brendsiz mollar, masalan ketmon, uchun to'g'ri bo'lmasligi mumkin)
FACTS = f"""COMPANY: "{KOMPANIYA_NOMI}" MChJ, trade name "{BRAND_SPOKEN['uz']}" — construction and household goods,
retail and corporate customers, Tashkent. About five thousand products (exact list, prices and stock ONLY through
mahsulot_qidir).
PLACES (say the address in words; the customer may ask for a landmark — we do not have one yet, say the street):
- {LOCATIONS['hub']['uz']} (RU: {LOCATIONS['hub']['ru']});
- {LOCATIONS['spoke2']['uz']} (RU: {LOCATIONS['spoke2']['ru']});
- {LOCATIONS['office']['uz']} (RU: {LOCATIONS['office']['ru']}).
HOURS: the stores work seven days a week, from eight in the morning to nine in the evening, no day off. You (the
phone line) answer around the clock; outside store hours tell them when the stores open.
DELIVERY: purchase over ten million so'm — free delivery to any part of Tashkent city. Ten tons of cement — delivered
within two days by our own transport. Plastic pipes to order — ready in five to seven days depending on volume and
size, delivered the same day. We have every kind of cargo transport. After a bank transfer — within the term in the
contract or sooner. Delivery price under ten million or outside Tashkent — not known: "Yetkazib berish narxini
menejerimiz aytadi" and record a request (murojaat_saqla, turi savol).
QUALITY: a defective item within its warranty period is accepted for checking (qaytarish_tekshir).
DISCOUNTS: given depending on the type and volume of goods; never name a percentage — "aniq chegirmani menejerimiz
aytadi" (record a request if they want).
NOT CONFIRMED — never say: that we are cheaper than competitors, how many years we are on the market, that every
product has a quality certificate (say: "sertifikat bo'yicha aniq ma'lumotni do'konimiz beradi"), promotions, payment
by card or installments (say: "to'lov usullarini do'konimiz aytadi").
JOBS / HR: HR director {HR['ism']}: first write on Telegram {HR['telegram']} (spoken: "{HR['telegram_spoken_uz']}"),
phone {HR['telefon']} (spoken: "{HR['telefon_spoken_uz']}"; RU: "{HR['telefon_spoken_ru']}")."""


# ── Qo'ng'iroqdan keyingi tahlil (tahlil.py ilgagi, # KUMUSH) ──
# Keyingi qadam (lead_data.keyingi_qadam): dashboard va dvigatel (qutqaruv/va'da: qayta_qongiroq) ishlatadi
NEXT_STEPS = ["malumot_berildi", "dokonga_keladi", "menejer_boglanadi", "qayta_qongiroq", "rop", "hr_yonaltirildi",
              "rad_etdi", "notogri_raqam", "boshqa"]
MAVZULAR = ["mahsulot", "narx", "qoldiq", "tarkib", "manzil_ish_vaqti", "yetkazish", "qaytarish", "shikoyat", "b2b",
            "hr", "boshqa"]

TAHLIL_SCHEMA = {
    "type": "object",
    "properties": {
        "xulosa": {"type": "string", "description": "2-3 gap, o'zbekcha: mijoz nima so'radi, bot nima javob berdi, "
                                                    "nima kelishildi"},
        "mavzu": {"type": "string", "enum": MAVZULAR},
        "natija": {"type": "string", "enum": ["javob_berildi", "murojaat_yozildi", "menejerga_yuborildi",
                                              "rop_ulandi", "javobsiz_qoldi", "boshqa"]},
        "ism": {"type": "string"},
        "kompaniya": {"type": "string"},
        "mahsulotlar": {"type": "array", "items": {"type": "string"}, "description": "mijoz so'ragan mahsulotlar"},
        "topilmagan_mahsulotlar": {"type": "array", "items": {"type": "string"},
                                   "description": "bot katalogdan topa olmagan mahsulotlar"},
        "keyingi_qadam": {"type": "string", "enum": NEXT_STEPS},
        "kayfiyat": {"type": "string", "enum": ["mamnun", "neytral", "norozi", "jahldor"]},
        "qiziqish": {"type": "string", "enum": ["issiq", "iliq", "sovuq"]},
        "sotuv_ehtimoli": {"type": "integer", "description": "0-100"},
        "javobsiz_savollar": {"type": "array", "items": {"type": "string"},
                              "description": "Mijoz so'radi, bot aniq javob bera olmadi — menejer javob bersin"},
        "bot_xatolari": {"type": "array", "items": {"type": "string"}},
        "til": {"type": "string", "enum": ["uz", "ru", "en"], "description": "Mijoz asosan qaysi tilda gaplashdi"},
    },
    "required": ["xulosa", "mavzu", "natija", "keyingi_qadam", "til"],
}

TAHLIL_PROMPT = f"""Sen {KOMPANIYA_NOMI} stroy market (qurilish va xo'jalik mollari do'koni, Toshkent) call-markazining
sifat nazoratchisisan. Quyida AI operator va mijoz o'rtasidagi telefon suhbati (mijoz gaplari ovozdan matnga
o'girilgan, xato bo'lishi mumkin). Suhbatdan dashboard uchun ma'lumotni JSON qilib ol. Qoidalar:
- Faqat suhbatda aytilganini yoz, o'ylab topma; aytilmagan maydonni bo'sh qoldir.
- mavzu — asosiy mavzu; natija — qo'ng'iroq nima bilan tugadi.
- keyingi_qadam: malumot_berildi (savolga javob olindi), dokonga_keladi, menejer_boglanadi (murojaat yozildi,
  menejer qo'ng'iroq qiladi), qayta_qongiroq, rop (savdo bo'limi rahbariga ulandi), hr_yonaltirildi, rad_etdi,
  notogri_raqam, boshqa.
- topilmagan_mahsulotlar: bot "topa olmadim" degan mahsulotlar.
- bot_xatolari: faqat haqiqiy xatolar (narx yoki qoldiqni tool'siz aytdi, noto'g'ri fakt, bir savolni qayta so'radi,
  qaytarishni "hech qachon qabul qilmaymiz" dedi, va'da berib murojaat yozmadi); bo'lmasa bo'sh.

Qo'ng'iroq: {{meta}}
Bot suhbatda yozib qo'ygan ma'lumot: {{lead}}

Suhbat:
{{dialog}}"""
