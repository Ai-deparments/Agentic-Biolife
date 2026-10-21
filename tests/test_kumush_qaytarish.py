"""Qaytarish qoidalari (qaytarish.py, KOMPANIYA.md §8): har qoida — 10 kunlik almashtirish, metraj / kabel / mato
istisnosi, maishiy kimyo, texnik murakkab tovar (drel, perforator, bolgarka), nuqsonli tovar, muddat o'tgan,
ishlatilgan; savollar tartibi; har tushuntirishda "yakuniy qaror do'konniki"; hech qachon "umuman qabul qilmaymiz"."""

import re

from sunop import qaytarish as Q

TAM = dict(nuqson_bor=False, ishlatilgan=False, qadoq_saqlangan=True, kun_otgan=3, chek_bor=True)


def _ok(n: Q.Natija, qoida: str):
    assert n.yakuniy and n.qoida == qoida, n
    for lang in ("uz", "ru"):
        text = n.say(lang)
        assert text and Q.YAKUNIY[lang] in text, (lang, text)
        assert not re.search(r"\d", text), text                       # ovozga raqamsiz
        low = text.lower()
        assert "hech qachon" not in low and "umuman qabul qilmaymiz" not in low and "никогда" not in low, text
    assert n.olib_kelish.get("uz") and n.olib_kelish.get("ru")


def test_almashtirish_10_kun():
    n = Q.tekshir("bo'yoq cho'tkasi", sotilgan_usul="piece", **TAM)
    _ok(n, "almashtirish_10_kun")
    assert "o'n kun ichida" in n.matn["uz"] and "десяти дней" in n.matn["ru"] and n.asos.startswith("Iste'mol")
    assert "chekni" in n.olib_kelish["uz"]
    n = Q.tekshir("bo'yoq cho'tkasi", sotilgan_usul="piece", **dict(TAM, chek_bor=False))
    _ok(n, "almashtirish_10_kun")
    assert "chek bo'lmasa" in n.olib_kelish["uz"]
    assert Q.tekshir("cho'tka", sotilgan_usul="piece", **dict(TAM, kun_otgan=10)).qoida == "almashtirish_10_kun"


def test_metraj_kabel_mato():
    for tavsif in ("kabel VVG", "simlar", "linoleum", "plyonka", "mato", "провод ПВС", "ковровое покрытие"):
        n = Q.tekshir(tavsif, **TAM)
        _ok(n, "metraj")
        assert n.toifa == "metraj" and "4-band" in n.asos, tavsif
    # katalogdagi sold_by: meter — nomida kalit so'z bo'lmasa ham
    n = Q.tekshir("setka", mahsulot={"name": "Setka 1x50", "sold_by": "meter", "unit": "metr"}, **TAM)
    _ok(n, "metraj")
    assert Q.tekshir("setka", sotilgan_usul="metrlab", **TAM).qoida == "metraj"


def test_maishiy_kimyo():
    n = Q.tekshir("idish yuvish vositasi", **TAM)
    _ok(n, "maishiy_kimyo")
    assert "7-band" in n.asos
    assert Q.tekshir("x", mahsulot={"name": "Fairy", "category": "Бытовая химия", "sold_by": "piece"},
                     **TAM).qoida == "maishiy_kimyo"


def test_texnik_murakkab_elektr_asbob():
    for tavsif in ("drel", "perforator Bosch", "bolgarka", "шуруповёрт", "УШМ Makita"):
        n = Q.tekshir(tavsif, **TAM)
        _ok(n, "texnik_murakkab")
        assert "kafolat" in n.matn["uz"] and "11-band" in n.asos, tavsif


def test_nuqsonli_tovar_istisnodan_ustun():
    """Nuqson bo'lsa — kafolat muddati ichida albatta qabul qilinadi (metraj, kimyo, elektr asbob ham)."""
    for tavsif in ("perforator", "kabel", "sement", "maishiy kimyo"):
        n = Q.tekshir(tavsif, nuqson_bor=True)
        _ok(n, "nuqsonli")
        assert "albatta qabul qilamiz" in n.matn["uz"] and "kafolat talonini" in n.olib_kelish["uz"]


def test_muddat_otgan_va_ishlatilgan():
    n = Q.tekshir("eshik qulfi", sotilgan_usul="piece", **dict(TAM, kun_otgan=15))
    _ok(n, "muddat_otgan")
    assert "murojaat qilishingiz mumkin" in n.matn["uz"]              # rad etish emas — do'kon ko'rib chiqadi
    n = Q.tekshir("eshik qulfi", sotilgan_usul="piece", **dict(TAM, ishlatilgan=True))
    _ok(n, "ishlatilgan")


def test_qurilish_mollari_avtomatik_rad_etilmaydi():
    """"Hamma qurilish moli qaytarilmaydi" — noto'g'ri: sement, fanera, mix ... alohida baholanadi (10 kun qoidasi)."""
    for tavsif in ("sement M400 qop", "fanera list", "mix", "elektrod", "quruq aralashma", "гвозди"):
        n = Q.tekshir(tavsif, **TAM)
        _ok(n, "almashtirish_10_kun")
        assert n.toifa == "alohida" and "alohida ko'rib chiqiladi" in n.matn["uz"], tavsif


def test_savollar_tartibi():
    n = Q.tekshir("")
    assert not n.yakuniy and n.savol == "nima" and n.say("uz") == Q.SAVOLLAR["nima"]["uz"]
    assert Q.tekshir("eshik qulfi").savol == "nuqson"                      # avval nuqson (u hamma narsadan ustun)
    assert Q.tekshir("eshik qulfi", nuqson_bor=False).savol == "usul"      # metrajmi — aniqlash kerak
    assert Q.tekshir("kabel", nuqson_bor=False).yakuniy                    # kabel — usul so'ralmaydi
    assert Q.tekshir("eshik qulfi", nuqson_bor=False, sotilgan_usul="piece").savol == "ishlatilgan"
    assert Q.tekshir("eshik qulfi", nuqson_bor=False, sotilgan_usul="piece", ishlatilgan=False).savol == "qadoq"
    assert Q.tekshir("eshik qulfi", nuqson_bor=False, sotilgan_usul="piece", ishlatilgan=False,
                     qadoq_saqlangan=True).savol == "kun"
    n = Q.tekshir("eshik qulfi", nuqson_bor=False, sotilgan_usul="piece", ishlatilgan=False, qadoq_saqlangan=True,
                  kun_otgan=2)
    assert n.savol == "chek" and n.say("ru") == Q.SAVOLLAR["chek"]["ru"] and n.qoida == "aniqlanmadi"
    # katalogdagi sotilish usuli bor — usul so'ralmaydi
    assert Q.tekshir("qulf", mahsulot={"name": "Qulf", "sold_by": "piece"}, nuqson_bor=False).savol == "ishlatilgan"


def test_usul_kodlari():
    assert Q.usul_of("meter") == "meter" and Q.usul_of("metrlab") == "meter" and Q.usul_of("на метраж") == "meter"
    assert Q.usul_of("donalab") == "piece" and Q.usul_of("qopda") == "pack" and Q.usul_of("kg") == "weight"
    assert Q.usul_of("unknown") is None and Q.usul_of(None) is None
    d = Q.tekshir("kabel", **TAM).as_dict()
    assert d["qoida"] == "metraj" and d["matn"]["uz"] and set(d) >= {"qoida", "yakuniy", "asos", "olib_kelish"}


def test_qadoq_alohida_savol():
    """KOMPANIYA §8 (5): "ishlatilganmi" va "qadog'i, yorliqlari saqlanganmi" — ikki alohida savol; qadog'i ochilgan,
    lekin ishlatilmagan tovar "ishlatilgan" deb hisoblanmaydi."""
    assert "qadog" not in Q.SAVOLLAR["ishlatilgan"]["uz"].lower()
    assert "yorliq" in Q.SAVOLLAR["qadoq"]["uz"] and "ярлык" in Q.SAVOLLAR["qadoq"]["ru"]
    n = Q.tekshir("eshik qulfi", sotilgan_usul="piece", **dict(TAM, qadoq_saqlangan=False))
    _ok(n, "qadoq_saqlanmagan")
    assert "odatda almashtirilmaydi" in n.matn["uz"] and "qadoq_saqlanmagan" in Q.QOIDALAR
    assert Q.tekshir("eshik qulfi", sotilgan_usul="piece", **TAM).qoida == "almashtirish_10_kun"


def test_kalit_soz_butun_soz():
    """Prefiks emas, butun so'z: "matoviy bo'yoq" mato emas, aksessuar ("drel uchun parma") elektr asbob emas, kabel
    kanal kabel emas — bot oddiy mol uchun "qonun bo'yicha qaytarilmaydi" demasin (KOMPANIYA §8 Ehtiyot)."""
    for tavsif in ("matoviy bo'yoq", "matovaya kraska", "oq matoviy emulsiya", "drel uchun parma",
                   "perforator uchun bur", "nasos uchun shlang", "kabel kanal", "кабель-канал", "бур для перфоратора",
                   "стяжки для кабеля", "simkarta"):
        assert Q.toifa_of(tavsif) is None, tavsif
        assert Q.tekshir(tavsif, sotilgan_usul="piece", **TAM).qoida == "almashtirish_10_kun", tavsif
    for tavsif, toifa in (("kabellar", "metraj"), ("matoni", "metraj"), ("дрели", "texnik_murakkab"),
                          ("nasoslar", "texnik_murakkab"), ("dezinfeksiya vositasi", "maishiy_kimyo")):
        assert Q.toifa_of(tavsif) == toifa, tavsif
