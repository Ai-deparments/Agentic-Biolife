"""
Bot senariylari — dashboard'dagi "Skript" sahifasi (ProAudit "Oltin senariylar" andozasi, egasi 2026-12-08).

Har senariy — "kartalar zanjiri": bosqich -> operator gapi -> mijozning ehtimoliy javoblari -> har biriga operator
javobi. Hammasi o'zbekcha, oddiy odam o'qib tahrir qila oladigan qilib. Standart senariylar promptdagi (prompts.py)
inglizcha qoidalarning o'zbekcha ko'rinishi: tahrir qilinmagan senariy promptga QO'SHILMAYDI (bot koddagi qoidalar
bilan gaplashadi, prompt bayt-ma-bayt o'zgarmaydi). Tahrir qilingan senariy promptga "egasining skripti" bo'lib
qo'shiladi va shu turdagi qo'ng'iroqda ustun turadi (halollik, faktlar, va'dalar va tool qoidalari bundan mustasno).

Saqlash skript.json ichida ("senariylar": {id: senariy}) — skript.py (tarix, atomik yozuv, qaytarish) orqali.
Bu modul prompts.py ni ham, skript.py ni ham import qilmaydi (aylanma import yo'q).
"""

from __future__ import annotations

import copy
import json
import re

# (id, sarlavha, qo'ng'iroq yo'nalishi: in | out | hammasi, qisqa izoh)
SENARIYLAR = (
    ("kiruvchi", "Kiruvchi qo'ng'iroq", "in", "Mijoz o'zi qo'ng'iroq qiladi"),
    ("ariza", "Ariza qoldirgan mijoz", "out", "Sayt yoki Instagram'da so'rov qoldirgan odamga qo'ng'iroq"),
    ("qayta", "Qayta mijoz", "out", "Avval buyurtma bergan mijozga qayta qo'ng'iroq"),
    ("kompaniya", "Kompaniyaga qo'ng'iroq", "out", "Ofis va tashkilotlarga sovuq qo'ng'iroq (lidlar)"),
    ("etirozlar", "E'tirozlar", "hammasi", "«Qimmat», «o'ylab ko'raman» va boshqa e'tirozlarga javob"),
    ("shikoyat", "Shikoyat va operator", "hammasi", "Shikoyat, qaytarish, odam so'ralganda"),
)
IDLAR = tuple(s[0] for s in SENARIYLAR)
NOMI = {s[0]: s[1] for s in SENARIYLAR}
YONALISH = {s[0]: s[2] for s in SENARIYLAR}

LIM_QADAM = 25          # bitta senariyda bosqichlar
LIM_JAVOB = 8           # bitta bosqichda mijoz javoblari
LIM_MATN = 700          # bitta karta matni (belgi)
LIM_NOM = 90
LIM_MAQSAD = 300
_BOSHQARUV = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _q(bosqich: str, operator: str, *javoblar: tuple[str, str]) -> dict:
    return {"bosqich": bosqich, "operator": operator, "javoblar": [{"mijoz": m, "operator": o} for m, o in javoblar]}


_STANDART = {
    "kiruvchi": {
        "nom": "Kiruvchi qo'ng'iroq",
        "maqsad": "Mijoz o'zi qo'ng'iroq qildi — savoliga qisqa javob berib, shu qo'ng'iroqning o'zida buyurtma olish.",
        "qadamlar": [
            _q("Salomlashish", "Assalomu alaykum, Biolife kompaniyasi, Gulnoza. Sizga qanday yordam bera olaman? "
               "(salomni tizim o'zi aytadi, operator uni takrorlamaydi)",
               ("«Alo», «salom»", "Ha, eshitaman."),
               ("«Suv buyurtma qilmoqchi edim»", "Albatta. Qaysi suvdan va nechta kerak?")),
            _q("Savolga javob", "Savolga bitta gap bilan javob beradi, keyin buyurtma tomon bitta savol beradi.",
               ("«Narxi qancha?»", "Narxni aytadi, keyin: «Nechta olib kelaylik?»"),
               ("«Yetkazib berish qanday?»", "Toshkent bo'ylab yigirma to'rt soat ichida bepul yetkazamiz, kuryer "
                "qavatgacha olib chiqadi. Buyurtma qilaylikmi?"),
               ("«Faqat bilmoqchi edim»", "Bemalol, kerak bo'lsa qulay paytda qo'ng'iroq qiling. (Qayta "
                "taklif qilmaydi.)")),
            _q("Mahsulot va son", "O'n sakkiz butun to'qqiz litrlikdan nechta kerak?",
               ("«Bitta»", "Katta suv ikki donadan boshlanadi. Ikkita olib kelaylikmi?"),
               ("«Uch-to'rtta»", "Beshta olsangiz bonus bor. Beshta qilaylikmi? (Bir marta taklif qiladi, rad "
                "etsa — boshqa aytmaydi.)")),
            _q("Manzil", "Qaysi manzilga yetkazaylik? Tuman, ko'cha, uy va xonadon raqamini ayting.",
               ("Toshkentdan tashqari manzil", "Kechirasiz, hozircha faqat Toshkent shahri bo'ylab yetkazamiz."),
               ("Oldin buyurtma bergan", "Oldingi manzilingizga yetkazaylikmi?")),
            _q("Telefon", "Kuryer shu raqamingizga qo'ng'iroq qilsa bo'ladimi?",
               ("«Boshqa raqamga»", "Ayting. (Raqamni guruhlab qaytarib aytadi.)")),
            _q("To'lov", "To'lovni naqd qilasizmi yoki Click, Payme, Uzum orqalimi?",
               ("«Kompaniya nomidan»", "Pul o'tkazish orqali to'lash mumkin. Kompaniya nomini aytib yuborasizmi?")),
            _q("Tasdiqlash", "Buyurtmani o'qib beradi: mahsulot, son, summa, manzil, to'lov. Hammasi to'g'rimi?",
               ("«Ha, to'g'ri»", "Buyurtmangiz qabul qilindi, yigirma to'rt soat ichida yetkazamiz, kuryer "
                "oldindan qo'ng'iroq qiladi. Yana savolingiz bormi?"),
               ("«Sonini o'zgartiraman»", "Albatta, nechta qilaylik?")),
            _q("Xayrlashish", "Qo'ng'irog'ingiz uchun rahmat! Biolifeni tanlaganingiz uchun minnatdormiz. Sog' "
               "bo'ling, kuningiz xayrli o'tsin!"),
        ],
    },
    "ariza": {
        "nom": "Ariza qoldirgan mijoz",
        "maqsad": "Sayt yoki Instagram'da so'rov qoldirgan odam — shu qo'ng'iroqda birinchi buyurtmani olish.",
        "qadamlar": [
            _q("Tanishtirish", "Assalomu alaykum! Men Biolife kompaniyasidan Gulnoza bo'laman. Biolife suviga so'rov "
               "qoldirgan ekansiz, shu bo'yicha qo'ng'iroq qilyapman. Suv uyingiz uchunmi yoki ofisingiz uchunmi?",
               ("«Uyim uchun»", "Uyda necha kishisiz? (Faqat sonni tanlay olmasa so'raydi.)"),
               ("«Ofis uchun»", "Ofisingizda taxminan necha kishi ishlaydi? Pul o'tkazish orqali to'lash ham "
                "mumkin."),
               ("«Qaysi kompaniya? Ariza qoldirmaganman»", "Biolife kompaniyasidan. Balki Instagram'da tasodifan "
                "bosib yuborgandirsiz. Aytgancha, uyingiz yoki ofisingiz uchun toza ichimlik suvi kerakmi?"),
               ("Noto'g'ri odam", "Kechirasiz, bezovta qilganim uchun uzr. (Xayrlashadi.)")),
            _q("Taklif", "Mos mahsulot, narxi va boshlang'ich miqdorni bir-ikki gapda aytadi: «Sizga o'n sakkiz "
               "butun to'qqiz litrlik mos keladi, ikki donadan boshlash mumkin.»"),
            _q("Yopish", "Ikki donadan boshlaysizmi yoki bonusli beshtalikni olasizmi?",
               ("«Ikkita»", "Yaxshi. Qaysi manzilga yetkazaylik?"),
               ("«Qimmat ekan»", "E'tirozlar senariysi bo'yicha javob beradi.")),
            _q("Buyurtma", "Manzil, telefon va to'lovni birma-bir so'raydi, buyurtmani o'qib berib tasdiqlatadi "
               "(kiruvchi qo'ng'iroqdagidek)."),
            _q("Natija", "Har qo'ng'iroq bitta aniq natija bilan tugaydi: buyurtma, qayta qo'ng'iroq vaqti, taklif "
               "yuborish, «hozir kerak emas», «qo'ng'iroq qilmang» yoki noto'g'ri raqam. Aniq «yo'q» — to'g'ri "
               "natija, quvlamaydi."),
        ],
    },
    "qayta": {
        "nom": "Qayta mijoz",
        "maqsad": "Avval buyurtma bergan mijoz — kompaniya haqida gapirmasdan, yangi buyurtmani olish.",
        "qadamlar": [
            _q("Tanishtirish", "Assalomu alaykum! Men Biolife kompaniyasidan Gulnoza bo'laman. Oldin bizdan suv "
               "buyurtma qilgan edingiz, rahmat. Suvingiz tugab qolmadimi, yana olib kelib beraylikmi?",
               ("«Ha, olib keling»", "Oxirgi safar beshta katta suv olgan edingiz — yana beshta olib kelaylikmi? "
                "(Oldingi buyurtma ma'lum bo'lmasa: «Nechta olib kelaylik?»)"),
               ("«Hali bor»", "Odatda necha kunda tugaydi? Shunda o'zim qo'ng'iroq qilay."),
               ("«Boshqa joydan olyapmiz»", "Bizdan nimadir yoqmadimi yoki shunchaki boshqasi qulay bo'ldimi?")),
            _q("Manzilni tasdiqlash", "Manzil ma'lum bo'lsa qayta so'ramaydi, faqat tasdiqlatadi: «… ga olib "
               "boraylikmi?»",
               ("«Boshqa manzilga»", "Yangi manzilni ayting.")),
            _q("Tasdiqlash", "Buyurtmani o'qib beradi va «Hammasi to'g'rimi?» deb so'raydi."),
            _q("Norozi mijoz", "Noqulaylik uchun uzr so'raymiz. Nima bo'lganini aytib bersangiz, bosh operatorimiz "
               "siz bilan bog'lanadi.",
               ("Shunchaki boshqasi qulay", "Bitta mos dalil va kichik taklif: «Solishtirish uchun ikki donadan "
                "sinab ko'ring.»")),
        ],
    },
    "kompaniya": {
        "nom": "Kompaniyaga qo'ng'iroq",
        "maqsad": "Bizdan so'ramagan ofis yoki tashkilot — mas'ul odamga chiqib, sinov buyurtmasini olish.",
        "qadamlar": [
            _q("Tanishtirish va mas'ulni so'rash", "Assalomu alaykum! Men Biolife kompaniyasidan Gulnoza bo'laman. "
               "Toshkentdagi ofislarga ichimlik suvini bepul yetkazib beramiz, kuryer qavatgacha olib chiqadi. Shu "
               "masala bo'yicha kim bilan gaplashsam bo'ladi?",
               ("«Men hal qilaman»", "Ehtiyoj bosqichiga o'tadi."),
               ("Qabulxona yoki kotiba", "Rahmat! Ismlarini va qachon qo'ng'iroq qilsam qulayligini aytib "
                "yuborasizmi?"),
               ("«Aytolmayman»", "Unda raqamimizni qoldiraman. Kerak bo'lsa, bemalol qo'ng'iroq qiling. "
                "(Xayrlashadi.)"),
               ("«Raqamimni qayerdan oldingiz?»", "Ochiq kompaniyalar ma'lumotnomasidan. Bezovta qilmasligimizni "
                "xohlasangiz, boshqa qo'ng'iroq qilmaymiz.")),
            _q("Ehtiyoj", "Ofisingizda taxminan necha kishi ishlaydi? Hozir suvni qayerdan olyapsiz? (Bittadan "
               "so'raydi.)",
               ("«Yetkazib beruvchimiz bor»", "Ular o'z vaqtida olib kelishyaptimi?")),
            _q("Taklif", "Aytganiga mos bir-ikki gap: kechiksa — yigirma to'rt soat ichida, qavatgacha; hujjat "
               "kerak bo'lsa — pul o'tkazish orqali to'lov; sifat — yigirma to'rt yillik tajriba va sifat "
               "sertifikati; mehmon ko'p bo'lsa — Zam-zam kichik idishlari. Shartnoma, chegirma, kuler va doimiy "
               "jadval va'da qilinmaydi."),
            _q("Yopish", "Sinab ko'rish uchun ikki donadan boshlaysizmi yoki bonusli beshtalikni olasizmi?",
               ("«Ikkitadan boshlaymiz»", "Kompaniya nomi, ofis manzili, mas'ul odam telefoni va to'lov turini "
                "so'rab buyurtma qiladi.")),
            _q("Hozir emas", "Qachon qo'ng'iroq qilsam qulay? Yoki taklifimizni Telegram'ga yuboraymi?",
               ("«Taklif yuboring»", "Albatta. Qaysi raqamga Telegram orqali yuboray?"),
               ("«Kerak emas»", "Tushunarli, vaqtingiz uchun rahmat. Kerak bo'lsa, kutib qolamiz.")),
        ],
    },
    "etirozlar": {
        "nom": "E'tirozlar",
        "maqsad": "Har e'tirozga bir marta: tan olish → bitta aniqlovchi savol → bitta mos dalil → kichik keyingi "
                  "qadam. Ikkinchi rad — «yo'q» deb qabul qilinadi.",
        "qadamlar": [
            _q("«Qimmat ekan»", "Tushunaman. Bir donasining narximi yoki umumiy summami?",
               ("«Bir donasi»", "Narxga yetkazib berish va qavatgacha olib chiqish kiradi, alohida to'lov yo'q."),
               ("«Umumiy summa»", "Unda ikki donadan boshlash mumkin.")),
            _q("«O'ylab ko'raman»", "Albatta. Nimani o'ylab ko'rmoqchisiz — narxnimi yoki miqdornimi?",
               ("Hali ham ikkilanadi", "Qachon qo'ng'iroq qilsam qulay?"),
               ("Kiruvchi qo'ng'iroqda", "Bemalol, qulay paytda qo'ng'iroq qiling.")),
            _q("«Sifatiga ishonmayman»", "To'g'ri savol. Firmamiz bozorda yigirma to'rt yildan beri ishlaydi, har "
               "bir mahsulotimizning sifat sertifikati bor, davlat ro'yxatidan o'tgan. Ikki donadan sinab "
               "ko'rasizmi?"),
            _q("«Hozir pulim yo'q»", "Tushundim, hozir buyurtma qilmaymiz. Qulay kuni o'zim qo'ng'iroq qilaymi? "
               "(Keyin to'lash yoki bo'lib to'lash taklif qilinmaydi.)"),
            _q("«Bizda yetkazib beruvchi bor»", "Yaxshi. Ular o'z vaqtida olib kelishyaptimi?",
               ("Muammo bor", "Mos dalil + «Solishtirish uchun ikki donadan sinab ko'ring.»"),
               ("Muammo yo'q", "Zarur bo'lsa, bizni zaxira sifatida yodda tuting.")),
            _q("«Rahbar hal qiladi»", "Ularning ismi nima va qachon qo'ng'iroq qilsam bo'ladi?"),
            _q("«Shartnoma yoki hisob-faktura kerak»", "Pul o'tkazish orqali to'lash mumkin. Hujjatlar bo'yicha "
               "operatorimiz siz bilan bog'lanadi."),
            _q("Kuler, chegirma, haftalik jadval", "Bu bo'yicha aniq ma'lumotni operatorimiz aytadi. (Keyin "
               "buyurtmaga qaytadi.)"),
            _q("«Kerak emas»", "Chiquvchida, birinchi marta, sababsiz: «Tushunarli. Suvni hozir qayerdan "
               "olyapsiz?»",
               ("Yana «kerak emas» yoki sabab aytdi", "Tushunarli, vaqtingiz uchun rahmat. Kerak bo'lsa, kutib "
                "qolamiz.")),
            _q("«Hozir bandman»", "Qachon qo'ng'iroq qilsam qulay: bugun kechqurunmi yoki ertagami?"),
            _q("«Qo'ng'iroq qilmang»", "Kechirasiz, boshqa bezovta qilmaymiz. (Darhol xayrlashadi, savolsiz.)"),
        ],
    },
    "shikoyat": {
        "nom": "Shikoyat va operator",
        "maqsad": "Norozi mijozni xotirjam tinglash, hamma tafsilotni yozib olish va bosh operatorga uzatish.",
        "qadamlar": [
            _q("Shikoyat", "Noqulaylik uchun uzr so'raymiz. Nima bo'ldi, qachon va qaysi buyurtma yoki manzil? "
               "(Bir marta uzr so'raydi, hamma tafsilotni yozib oladi.)"),
            _q("Qaytarish yoki almashtirish", "Qaysi mahsulot, qachon yetkazilgan va nimasi noto'g'ri? (Yozib "
               "oladi.)"),
            _q("Odam so'raydi", "Mijoz operator, odam yoki rahbar so'rasa, juda jahli chiqqan bo'lsa yoki javobi "
               "FAKTlarda yo'q savol bersa — boshlangan buyurtmani saqlab, bosh operatorga ulaydi yoki qayta "
               "qo'ng'iroqqa yozadi.",
               ("«Robotmisiz?»", "Men Biolife kompaniyasining sun'iy intellekt yordamchisiman — savollaringizga "
                "javob beraman va buyurtmangizni qabul qilaman.")),
            _q("Qayta qo'ng'iroq", "Keyinroq gaplashmoqchi bo'lsa yoki aloqa yomon bo'lsa — qulay vaqtni so'rab "
               "yozib oladi."),
        ],
    },
}


def standart(sid: str | None = None):
    """Koddagi standart senariy(lar) — nusxa (o'zgartirish xavfsiz)."""
    return copy.deepcopy(_STANDART[sid] if sid else _STANDART)


def _matn(s, n: int) -> str:
    """Bir qatorli karta matni: boshqaruv belgilari va ortiqcha bo'shliqlar olib tashlanadi."""
    return re.sub(r"\s+", " ", _BOSHQARUV.sub(" ", str(s or ""))).strip()[:n]


def tozala(s) -> tuple[dict, list[str]]:
    """Bitta senariyni tekshiradi va tozalaydi. Bo'sh bosqich va bo'sh javob tashlanadi."""
    xato: list[str] = []
    if not isinstance(s, dict):
        return {"nom": "", "maqsad": "", "qadamlar": []}, ["senariy noto'g'ri"]
    qadamlar = []
    xom = s.get("qadamlar") if isinstance(s.get("qadamlar"), list) else []
    if len(xom) > LIM_QADAM:
        xato.append(f"Bosqichlar soni {LIM_QADAM} tadan oshmasin")
    for q in xom[:LIM_QADAM]:
        if not isinstance(q, dict):
            continue
        javoblar = []
        jx = q.get("javoblar") if isinstance(q.get("javoblar"), list) else []
        if len(jx) > LIM_JAVOB:
            xato.append(f"Bitta bosqichda mijoz javoblari {LIM_JAVOB} tadan oshmasin")
        for j in jx[:LIM_JAVOB]:
            if not isinstance(j, dict):
                continue
            m, o = _matn(j.get("mijoz"), LIM_MATN), _matn(j.get("operator"), LIM_MATN)
            if m or o:
                javoblar.append({"mijoz": m, "operator": o})
        b, o = _matn(q.get("bosqich"), LIM_NOM), _matn(q.get("operator"), LIM_MATN)
        if b or o or javoblar:
            qadamlar.append({"bosqich": b or "Bosqich", "operator": o, "javoblar": javoblar})
    toza = {"nom": _matn(s.get("nom"), LIM_NOM), "maqsad": _matn(s.get("maqsad"), LIM_MAQSAD), "qadamlar": qadamlar}
    if not qadamlar:
        xato.append("Senariyda kamida bitta bosqich bo'lsin")
    return toza, xato


def tekshir_hammasi(d) -> tuple[dict, list[str]]:
    """{id: senariy} — tozalangan; standartga teng senariy saqlanmaydi (standart ishlaydi)."""
    out, xato = {}, []
    if not isinstance(d, dict):
        return {}, []
    for sid, s in d.items():
        if sid not in IDLAR:
            continue
        t, x = tozala(s)
        if x:
            xato += [f"«{NOMI[sid]}»: {e}" for e in x]
            continue
        if not t["nom"]:
            t["nom"] = NOMI[sid]
        if t == tozala(_STANDART[sid])[0]:
            continue
        out[sid] = t
    return out, xato


def joriy(saqlangan: dict | None, sid: str) -> dict:
    """Saqlangan (tahrir qilingan) senariy yoki standart."""
    s = (saqlangan or {}).get(sid)
    return copy.deepcopy(s) if s else standart(sid)


def matn(s: dict) -> str:
    """Senariyning o'qiladigan matni (prompt, DOCX va AI uchun bir xil ko'rinish)."""
    q = [f"«{s.get('nom', '')}». Maqsad: {s.get('maqsad', '')}".strip()]
    for i, x in enumerate(s.get("qadamlar") or [], 1):
        q.append(f"{i}. {x['bosqich']}")
        if x.get("operator"):
            q.append(f"   Operator: {x['operator']}")
        for j in x.get("javoblar") or []:
            q.append(f"   - Mijoz: {j['mijoz'] or '…'} → Operator: {j['operator'] or '…'}")
    return "\n".join(q)


CHIQUVCHI_TURLAR = ("ariza", "qayta", "kompaniya")


def prompt_matn(saqlangan: dict | None, direction: str, tur: str = "ariza") -> str:
    """Promptga qo'shiladigan blok: faqat TAHRIR QILINGAN va shu qo'ng'iroqqa tegishli senariylar (yo'q bo'lsa — bo'sh).
    Chiquvchida faqat shu lid turining senariysi (tur: ariza | qayta | kompaniya) — prompt hajmi chegarada qolsin."""
    def kerak(sid: str) -> bool:
        y = YONALISH[sid]
        return y == "hammasi" or (y == direction and (direction == "in" or sid == tur))
    ids = [sid for sid in IDLAR if (saqlangan or {}).get(sid) and kerak(sid)]
    if not ids:
        return ""
    q = ["OWNER'S CALL SCRIPT (written in Uzbek by the company in the dashboard). For the matching kind of call follow "
         "its steps in order and use its operator lines (short and natural; a line in brackets is an instruction, "
         "not words to say). Where it differs from the flow above, this script wins — but HONESTY, FACTS ONLY, "
         "PROMISES, VOICE RULES and the tool rules always apply; prices, totals and bonuses still come only from "
         "FACTS and the tools."]
    for sid in ids:
        q.append(matn(saqlangan[sid]))
    return "\n".join(q)


# ── AI bilan yaxshilash (real qo'ng'iroqlar asosida) ──
AI_SXEMA = {
    "type": "object",
    "properties": {
        "nom": {"type": "string"},
        "maqsad": {"type": "string"},
        "qadamlar": {"type": "array", "items": {"type": "object", "properties": {
            "bosqich": {"type": "string"}, "operator": {"type": "string"},
            "javoblar": {"type": "array", "items": {"type": "object", "properties": {
                "mijoz": {"type": "string"}, "operator": {"type": "string"}}}}}}},
        "izoh": {"type": "string"},
    },
    "required": ["nom", "maqsad", "qadamlar"],
}


def ai_sorov(sid: str, s: dict, suhbatlar: list[str], faktlar: str) -> str:
    """LLM'ga so'rov matni: joriy senariy + real suhbatlar -> yaxshilangan senariy (o'sha JSON tuzilishida)."""
    namuna = "\n\n".join(suhbatlar) or "(Bu turdagi qo'ng'iroq hali yo'q — faqat senariyni aniqroq va qisqaroq qiling.)"
    return f"""Siz call-markaz sotuv skriptlari bo'yicha tajribali murabbiysiz. Kompaniya: Biolife — Toshkentda uy va
ofislarga ichimlik suvi yetkazib berish. Telefon operatori — AI (Gulnoza), ovozli qo'ng'iroqda gaplashadi.

Vazifa: «{NOMI[sid]}» senariysini quyidagi REAL qo'ng'iroqlar asosida yaxshilang. Mijozlar haqiqatda nima deyapti,
qayerda suhbat buzilyapti, qaysi e'tirozlar ko'p — shularni hisobga oling. Har bosqich: "bosqich" (qisqa nom),
"operator" (operator aynan nima deydi — 1-2 qisqa gap, o'zbekcha lotin, "siz" bilan), "javoblar" (mijozning
ehtimoliy javoblari va har biriga operator javobi). Qavs ichidagi matn — operatorga ko'rsatma.

Qoidalar: faqat FAKTLAR dagi narsalarni va'da qiling; narx, chegirma, kuler, shartnoma, aniq yetkazish soati
o'ylab topilmasin; yetkazish faqat "yigirma to'rt soat ichida". Bosqichlar ko'pi bilan {LIM_QADAM} ta, har birida
javoblar ko'pi bilan {LIM_JAVOB} ta, har karta {LIM_MATN} belgidan qisqa. "izoh" maydoniga nimani nima uchun
o'zgartirganingizni 2-4 gapda yozing.

FAKTLAR:
{faktlar[:6000]}

JORIY SENARIY (JSON):
{json.dumps(s, ensure_ascii=False)}

REAL QO'NG'IROQLAR (M — mijoz, O — operator):
{namuna}"""
