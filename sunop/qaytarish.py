"""
Qaytarish (vozvrat) qoidalari — deterministik (LLM'siz): qaysi qoida, muloyim tushuntirish (uz/ru), nima olib kelish.

Manba: KOMPANIYA.md §8 va manba/ВОЗВРАТ ТОВАРА.md:
  - umumiy qoida — "Iste'molchilar huquqlarini himoya qilish to'g'risida"gi qonun 18-modda, FK 433-modda: sifatli
    nooziq-ovqat tovarni 10 kun ichida o'xshashiga almashtirish, o'xshashi bo'lmasa — pul qaytariladi; shart:
    ishlatilmagan, shikastlanmagan, tovar ko'rinishi, qadog'i, yorliqlari saqlangan, chek bor;
  - istisnolar (VM 75-son qaror, 13.02.2003, 1-ilova) — SIFATLI bo'lsa qaytarilmaydi/almashtirilmaydi:
      4-band: metrlab sotiladigan mollar (linoleum, plyonka, gilam qoplamalari), kabel mahsulotlari (sim, shnur,
              kabel), matolar;  7-band: maishiy kimyo;
      11-band: kafolat muddati belgilangan texnik murakkab maishiy tovarlar (drel, perforator, bolgarka ...);
  - nuqsonli tovar kafolat muddati ichida albatta qabul qilinadi (e'tirozlar hujjati);
  - "hamma qurilish moli qaytarilmaydi" — NOTO'G'RI: sement, fanera, mix, elektrod, mahkamlagich, quruq aralashmalar
    alohida baholanadi. Bot hech qachon "umuman qabul qilmaymiz" demaydi; yakuniy qarorni do'kon qabul qiladi.

Tartib (KOMPANIYA §8): nima sotib olindi → qanday sotilgan → nuqson bormi → ishlatilganmi → qadog'i, yorliqlari va
tovar ko'rinishi saqlanganmi → qachon → chek bormi.
Kalit so'zlar BUTUN so'z sifatida (o'zbekcha qo'shimchalar bilan: "kabellar", "matoni"; ruscha — o'zak: "кабеля"):
"matoviy bo'yoq" mato emas; "drel uchun parma" / "бур для перфоратора" — aksessuar, elektr asbob emas; "kabel kanal"
— plastik quti, kabel emas.
Ma'lumot yetmasa — keyingi savol (savol kaliti va matni) qaytadi, qoida "aniqlanmadi".
"""

import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache

MUDDAT_KUN = 10
USULLAR = ("piece", "pack", "weight", "meter")
USUL_UZ = {"piece": "donalab", "pack": "qadoqda", "weight": "og'irlik bo'yicha", "meter": "metrlab"}
QOIDALAR = ("nuqsonli", "metraj", "maishiy_kimyo", "texnik_murakkab", "almashtirish_10_kun", "muddat_otgan",
            "ishlatilgan", "qadoq_saqlanmagan", "aniqlanmadi")

# Kalit so'zlar (o'zbekcha lotin va ruscha; kichik harfda). Lotin so'z — butun so'z + o'zbekcha qo'shimcha ("kabellar",
# "matoni"); kirill — o'zak (har qanday ruscha qo'shimcha: "кабеля", "дрели"); "*" bilan tugasa — lotin o'zak
_METRAJ = ("kabel", "sim", "shnur", "provod", "linoleum", "plyonka", "plenka", "gilam", "kovrolin", "mato",
           "metraj", "metrlab", "кабел", "провод", "шнур", "линолеум", "плёнк", "пленк", "ковров", "ковролин", "ткан",
           "метраж")
# Faqat maishiy kimyo (qurilish kimyosi — gruntovka, germetik — avtomatik istisno emas: do'kon baholaydi)
_KIMYO = ("maishiy kimyo", "yuvish vositasi", "tozalash vositasi", "dezinfek*", "pestitsid", "agrokimyo", "o'g'it",
          "бытовая химия", "бытовой химии", "бытхим", "пестицид", "агрохим", "моющ", "чистящ", "дезинфиц", "удобрен")
_TEXNIK = ("drel", "perforator", "bolgarka", "shurupovyort", "shurupovert", "lobzik", "payvandlash", "svarka apparat",
           "elektr arra", "elektroarra", "tsirkulyar", "frezer", "elektr asbob", "elektroasbob", "kompressor",
           "generator", "nasos", "isitgich", "termofen", "дрел", "перфоратор", "болгарк", "ушм", "углошлиф",
           "шуруповерт", "шуруповёрт", "лобзик", "сварочн", "электропил", "циркуляр", "фрезер", "электроинструмент",
           "компрессор", "генератор", "насос", "обогреват", "термофен")
_ALOHIDA = ("sement", "fanera", "mix", "elektrod", "mahkamlagich", "samorez", "bolt", "quruq aralashma", "gips",
            "shpaklyovka", "suvoq", "цемент", "фанер", "гвозд", "электрод", "крепеж", "крепёж", "саморез", "болт",
            "сухая смесь", "сухие смеси", "гипс", "шпаклев", "штукатур")

YAKUNIY = {"uz": "Yakuniy qarorni do'konimiz qabul qiladi.", "ru": "Окончательное решение принимает магазин.",
           "en": "The final decision is made by the store."}

SAVOLLAR = {
    "nima": {"uz": "Qaysi tovarni sotib olgan edingiz?", "ru": "Какой товар вы купили?"},
    "nuqson": {"uz": "Tovarda nuqson yoki buzilish bormi?", "ru": "В товаре есть брак или неисправность?"},
    "usul": {"uz": "Bu tovar qanday sotilgan edi: donalabmi, qadoqdami, og'irlik bo'yichami yoki metrlabmi?",
             "ru": "Как продавался товар: поштучно, упаковкой, на вес или на метраж?"},
    "ishlatilgan": {"uz": "Tovar ishlatilganmi?", "ru": "Товар использовался?"},
    "qadoq": {"uz": "Qadog'i, yorliqlari va tovar ko'rinishi saqlanganmi?",
              "ru": "Сохранились ли упаковка, ярлыки и товарный вид?"},
    "kun": {"uz": "Tovarni qachon sotib olgan edingiz?", "ru": "Когда вы купили товар?"},
    "chek": {"uz": "Xarid chekingiz saqlanganmi?", "ru": "У вас сохранился чек?"},
}

_ALOHIDA_TEXT = {"uz": "Sement, fanera, mix kabi mollar do'konda alohida ko'rib chiqiladi.",
                 "ru": "Такие товары, как цемент, фанера, гвозди, магазин рассматривает отдельно."}

MATN = {
    "nuqsonli": {
        "uz": ("Tovarda nuqson bo'lsa, kafolat muddati ichida albatta qabul qilamiz va javob beramiz: nuqson "
               "tekshiriladi, keyin almashtirish yoki pulni qaytarish masalasi hal qilinadi."),
        "ru": ("Если в товаре есть недостаток, в пределах гарантийного срока мы обязательно его принимаем: товар "
               "проверят и решат вопрос обмена или возврата денег."),
    },
    "metraj": {
        "uz": ("Metrlab sotilgan mollar — kabel va simlar, linoleum, plyonka, gilam qoplamalari, matolar — sifatli "
               "bo'lsa, qonun bo'yicha qaytarilmaydi va almashtirilmaydi. Nuqsoni bo'lsa, albatta ko'rib chiqamiz."),
        "ru": ("Товары, отпущенные на метраж, — кабель и провода, линолеум, плёнка, ковровые покрытия, ткани — если "
               "они надлежащего качества, по закону возврату и обмену не подлежат. Если есть недостаток, обязательно "
               "рассмотрим."),
    },
    "maishiy_kimyo": {
        "uz": ("Maishiy kimyo mollari sifatli bo'lsa, qonun bo'yicha qaytarilmaydi va almashtirilmaydi. Nuqsoni "
               "bo'lsa, albatta ko'rib chiqamiz."),
        "ru": ("Товары бытовой химии надлежащего качества по закону возврату и обмену не подлежат. Если есть "
               "недостаток, обязательно рассмотрим."),
    },
    "texnik_murakkab": {
        "uz": ("Drel, perforator, bolgarka kabi kafolat muddati belgilangan elektr asboblar sifatli bo'lsa, qonun "
               "bo'yicha qaytarilmaydi. Lekin nuqsoni chiqsa, kafolat bo'yicha albatta qabul qilinadi."),
        "ru": ("Электроинструмент с гарантийным сроком — дрель, перфоратор, болгарка — надлежащего качества по "
               "закону возврату не подлежит. Но если обнаружится недостаток, его обязательно примут по гарантии."),
    },
    "almashtirish_10_kun": {
        "uz": ("Sifatli tovarni sotib olingan kundan boshlab o'n kun ichida o'xshash tovarga almashtirish mumkin, "
               "o'xshashi bo'lmasa pul qaytariladi. Shart: tovar ishlatilmagan, shikastlanmagan, qadog'i va "
               "yorliqlari saqlangan bo'lishi kerak."),
        "ru": ("Товар надлежащего качества можно обменять на аналогичный в течение десяти дней со дня покупки, а "
               "если аналогичного нет — вернуть деньги. Условие: товар не использовался, не повреждён, сохранены "
               "упаковка и ярлыки."),
    },
    "muddat_otgan": {
        "uz": ("Sifatli tovarni almashtirish muddati o'n kun, u o'tib ketgan. Shunday bo'lsa ham do'konimizga murojaat "
               "qilishingiz mumkin, vaziyatingizni ko'rib chiqishadi. Nuqson bo'lsa, kafolat muddati ichida albatta "
               "qabul qilinadi."),
        "ru": ("Срок обмена товара надлежащего качества — десять дней, и он уже прошёл. Но вы всё равно можете "
               "обратиться в магазин, вашу ситуацию рассмотрят. Если есть недостаток, в пределах гарантии его "
               "обязательно примут."),
    },
    "ishlatilgan": {
        "uz": ("Almashtirish uchun tovar ishlatilmagan bo'lishi kerak, shuning uchun ishlatilgan sifatli tovar odatda "
               "almashtirilmaydi. Nuqson bo'lsa, kafolat bo'yicha albatta ko'rib chiqamiz."),
        "ru": ("Для обмена товар не должен быть в использовании, поэтому использованный товар надлежащего качества "
               "обычно не обменивается. Если есть недостаток, по гарантии обязательно рассмотрим."),
    },
    "qadoq_saqlanmagan": {
        "uz": ("Almashtirish uchun tovarning qadog'i, yorliqlari va tovar ko'rinishi saqlangan bo'lishi kerak, shuning "
               "uchun bunday sifatli tovar odatda almashtirilmaydi. Nuqson bo'lsa, kafolat bo'yicha albatta ko'rib "
               "chiqamiz."),
        "ru": ("Для обмена должны сохраниться упаковка, ярлыки и товарный вид, поэтому такой товар надлежащего "
               "качества обычно не обменивается. Если есть недостаток, по гарантии обязательно рассмотрим."),
    },
}

OLIB_KELISH = {
    "nuqsonli": {"uz": "Tovarni, chekni va kafolat talonini, agar bo'lsa, do'konimizga olib keling.",
                 "ru": "Принесите в магазин товар, чек и гарантийный талон, если он есть."},
    "istisno": {"uz": "Nuqson bo'lsa, tovar va chek bilan do'konimizga murojaat qiling.",
                "ru": "Если есть недостаток, обратитесь в магазин с товаром и чеком."},
    "texnik_murakkab": {"uz": "Nuqson bo'lsa, asbobni, chekni va kafolat talonini olib keling.",
                        "ru": "Если есть недостаток, принесите инструмент, чек и гарантийный талон."},
    "almashtirish_10_kun": {"uz": "Tovarni qadog'i bilan va chekni do'konimizga olib keling.",
                            "ru": "Принесите товар в упаковке и чек в магазин."},
    "chek_yoq": {"uz": "Tovarni qadog'i bilan olib keling; chek bo'lmasa, xaridni tasdiqlashni do'konimiz bilan "
                       "aniqlashtirasiz.",
                 "ru": "Принесите товар в упаковке; если чека нет, подтверждение покупки уточните в магазине."},
    "murojaat": {"uz": "Tovar va chek bilan do'konimizga murojaat qiling.",
                 "ru": "Обратитесь в магазин с товаром и чеком."},
}

ASOS = {
    "nuqsonli": "kafolat (e'tirozlar hujjati); Iste'molchilar huquqlari to'g'risidagi qonun",
    "metraj": "VM 75-son qaror (13.02.2003), 1-ilova, 4-band",
    "maishiy_kimyo": "VM 75-son qaror (13.02.2003), 1-ilova, 7-band",
    "texnik_murakkab": "VM 75-son qaror (13.02.2003), 1-ilova, 11-band",
    "almashtirish_10_kun": "Iste'molchilar huquqlarini himoya qilish to'g'risidagi qonun 18-modda, FK 433-modda",
    "muddat_otgan": "qonun 18-modda: 10 kunlik muddat",
    "ishlatilgan": "qonun 18-modda: ishlatilmagan bo'lishi sharti",
    "qadoq_saqlanmagan": "qonun 18-modda: tovar ko'rinishi, qadog'i va yorliqlari saqlangan bo'lishi sharti",
    "aniqlanmadi": "",
}


@dataclass
class Natija:
    qoida: str                                   # QOIDALAR dan biri; "aniqlanmadi" — hali savol kerak
    yakuniy: bool                                # qoida aniqlandi — tushuntirish mumkin
    savol: str | None = None                     # keyingi aniqlash savoli kaliti (SAVOLLAR)
    toifa: str | None = None                     # metraj | maishiy_kimyo | texnik_murakkab | alohida | None
    usul: str | None = None                      # piece | pack | weight | meter | None
    asos: str = ""
    matn: dict = field(default_factory=dict)     # {"uz": ..., "ru": ...} — tushuntirish + yakuniy qaror jumlasi
    olib_kelish: dict = field(default_factory=dict)
    savol_matn: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)

    def say(self, lang: str = "uz") -> str:
        """Aytiladigan matn (tushuntirish + nima olib kelish) yoki keyingi savol."""
        lang = lang if lang in ("uz", "ru") else "uz"
        if not self.yakuniy:
            return self.savol_matn.get(lang, "")
        return " ".join(x for x in (self.matn.get(lang, ""), self.olib_kelish.get(lang, "")) if x)


def _norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'").replace("ʻ", "'").replace("‘", "'").replace("`", "'")
    return " " + re.sub(r"[^\w' ]+", " ", t).replace("_", " ") + " "


_UZ_QOSHIMCHA = r"(?:lar)?(?:i|si|im|imiz|ingiz)?(?:ni|ning|dan|ga|ka|da)?"
_AKSESSUAR_KEYIN = re.compile(r"^\s+uchun(?![\w'])")              # "drel uchun parma" — drel emas, parma
_AKSESSUAR_OLDIN = re.compile(r"(?<![\w'])для\s+$")                # "бур для перфоратора"
_KABEL_EMAS = re.compile(r"^\s*(?:kanal|канал|styajka|stjajka|стяжк|xomut|хомут)")   # kabel kanal, стяжка
_KABEL = ("kabel", "кабел")


@lru_cache(maxsize=16)
def _kw_re(words: tuple[str, ...]):
    parts = []
    for w in words:
        if w.endswith("*"):
            parts.append(re.escape(w[:-1]) + r"[\w']*")
        elif re.search(r"[а-яё]", w):
            parts.append(re.escape(w) + r"[а-яё]*")
        else:
            parts.append(re.escape(w) + _UZ_QOSHIMCHA)
    return re.compile(r"(?<![\w'])(" + "|".join(parts) + r")(?![\w'])")


def _has(text: str, words: tuple[str, ...]) -> bool:
    """Kalit so'z butun so'z bo'lib bor va aksessuar emas ("X uchun ...", "... для X")."""
    for m in _kw_re(words).finditer(text):
        after, before = text[m.end():], text[:m.start()]
        if _AKSESSUAR_KEYIN.match(after) or _AKSESSUAR_OLDIN.search(before):
            continue
        if m.group(1).startswith(_KABEL) and _KABEL_EMAS.match(after):
            continue
        return True
    return False


def usul_of(value) -> str | None:
    """Sotilish usuli: piece/pack/weight/meter yoki o'zbekcha/ruscha so'z ("metrlab", "на метраж") → kod."""
    v = _norm(str(value or "")).strip()
    if not v or v in ("unknown", "noaniq"):
        return None
    if v in USULLAR:
        return v
    for key, words in (("meter", ("metr", "метр", "метраж")), ("weight", ("kg", "kilo", "og'irlik", "вес", "кило")),
                       ("pack", ("qadoq", "qop", "pachka", "упаков", "мешок", "пачк")),
                       ("piece", ("dona", "штук", "поштучно"))):
        if any(w in v for w in words):
            return key
    return None


def toifa_of(text: str, usul: str | None = None, category: str = "") -> str | None:
    """Istisno toifasi (sifatli bo'lsa qaytarilmaydigan) yoki "alohida" (alohida baholanadi) yoki None."""
    t = _norm(f"{text} {category}")
    if usul == "meter" or _has(t, _METRAJ):
        return "metraj"
    if _has(t, _KIMYO):
        return "maishiy_kimyo"
    if _has(t, _TEXNIK):
        return "texnik_murakkab"
    if _has(t, _ALOHIDA):
        return "alohida"
    return None


def _final(qoida: str, toifa, usul, olib: str, extra: dict | None = None) -> Natija:
    matn = {lang: " ".join(x for x in (MATN[qoida][lang], (extra or {}).get(lang, ""), YAKUNIY[lang]) if x)
            for lang in ("uz", "ru")}
    return Natija(qoida=qoida, yakuniy=True, toifa=toifa, usul=usul, asos=ASOS[qoida], matn=matn,
                  olib_kelish=dict(OLIB_KELISH[olib]))


def _ask(key: str, toifa, usul) -> Natija:
    return Natija(qoida="aniqlanmadi", yakuniy=False, savol=key, toifa=toifa, usul=usul,
                  savol_matn=dict(SAVOLLAR[key]))


def tekshir(tavsif: str = "", *, mahsulot: dict | None = None, sotilgan_usul=None, nuqson_bor: bool | None = None,
            ishlatilgan: bool | None = None, chek_bor: bool | None = None, kun_otgan: int | None = None,
            qadoq_saqlangan: bool | None = None) -> Natija:
    """Qoidani aniqlaydi. mahsulot — katalogdagi yozuv (sold_by, unit, category, nomlar) bo'lsa aniqroq."""
    p = mahsulot or {}
    name = " ".join(str(p.get(k) or "") for k in ("name", "name_uz", "name_ru"))
    text = f"{tavsif or ''} {name}".strip()
    if not text:
        return _ask("nima", None, None)
    usul = usul_of(sotilgan_usul) or usul_of(p.get("sold_by")) or (
        "meter" if str(p.get("unit") or "").lower() in ("metr", "m") else None)
    toifa = toifa_of(text, usul, str(p.get("category") or ""))
    if nuqson_bor is None:
        return _ask("nuqson", toifa, usul)
    if nuqson_bor:
        return _final("nuqsonli", toifa, usul, "nuqsonli")
    if toifa == "metraj":
        return _final("metraj", toifa, usul, "istisno")
    if toifa == "maishiy_kimyo":
        return _final("maishiy_kimyo", toifa, usul, "istisno")
    if toifa == "texnik_murakkab":
        return _final("texnik_murakkab", toifa, usul, "texnik_murakkab")
    if usul is None and toifa is None:
        return _ask("usul", toifa, usul)
    extra = _ALOHIDA_TEXT if toifa == "alohida" else None
    if ishlatilgan is None:
        return _ask("ishlatilgan", toifa, usul)
    if ishlatilgan:
        return _final("ishlatilgan", toifa, usul, "murojaat", extra)
    if qadoq_saqlangan is None:                  # KOMPANIYA §8 (5): qadoq, yorliq, tovar ko'rinishi — alohida savol
        return _ask("qadoq", toifa, usul)
    if not qadoq_saqlangan:
        return _final("qadoq_saqlanmagan", toifa, usul, "murojaat", extra)
    if kun_otgan is None:
        return _ask("kun", toifa, usul)
    if int(kun_otgan) > MUDDAT_KUN:
        return _final("muddat_otgan", toifa, usul, "murojaat")
    if chek_bor is None:
        return _ask("chek", toifa, usul)
    return _final("almashtirish_10_kun", toifa, usul, "almashtirish_10_kun" if chek_bor else "chek_yoq", extra)
