"""
Sintetik katalog (QURILISH_REJASI.md §1 formati) — sinovlar va tools_dev/katalog_bench.py uchun. Urug' (seed) bilan
deterministik: bir xil (n, seed) — bayt-baayt bir xil snapshot (dict/set tartibiga bog'liq emas).

  generate(n=5000, seed=...)   OX'dagi kabi nomlar: ruscha, o'zbekcha lotin va o'zbekcha kirill aralash; o'lcham, rang,
                               brend, birlik, sold_by (kabel va linoleum — metrlab), hub/spoke2 qoldig'i, ba'zilari
                               nofaol, ba'zilarida ixtiyoriy maydonlar yo'q. Boshida doimiy "langar" mahsulotlar
                               (armatura 10/12/14, PP quvur 20/25, sement M400/M500, kabel 3x2.5 ...)
  kichik_katalog()             ~40 ta qo'lda yozilgan mahsulot (aniq sinovlar uchun)
  bench_queries(snap, n, seed) aralash so'rovlar: uz/ru/kirill, so'z bilan son, xato yozuv, rang, filial, axlat, SKU
  write(path, snap)            atomar yozish (.tmp + os.replace), sync_ox kabi
"""

import json
import os
import random

from sunop.lang import number_to_russian
from sunop.nutq import number_to_uzbek

GENERATED_AT = "2026-10-16T12:00:00+05:00"
LOCATIONS = [
    {"code": "hub", "name_uz": "Markaziy omborxona va 1-do'kon", "name_ru": "Центральный склад и магазин №1",
     "address_uz": "Toshkent shahri, Yashnobod tumani, Cho'lpon ko'chasi, 15A-uy",
     "address_ru": "г. Ташкент, Яшнабадский район, ул. Чулпон, дом 15А", "hours": "08:00-21:00"},
    {"code": "spoke2", "name_uz": "2-sonli savdo shoxobchasi", "name_ru": "Магазин №2",
     "address_uz": "Toshkent shahri, Yashnobod tumani, Amir Temur MFY, Ohangaron shoh ko'chasi, 55/2-uy",
     "address_ru": "г. Ташкент, Яшнабадский район, МСГ Амир Темур, ул. Ахангарон шох, дом 55/2",
     "hours": "08:00-21:00"},
]

# (uz, ru m., ru f., ru n.)
COLORS = {
    "oq": ("белый", "белая", "белое"), "qora": ("черный", "черная", "черное"), "kulrang": ("серый", "серая", "серое"),
    "qizil": ("красный", "красная", "красное"), "yashil": ("зеленый", "зеленая", "зеленое"),
    "ko'k": ("синий", "синяя", "синее"), "sariq": ("желтый", "желтая", "желтое"),
    "jigarrang": ("коричневый", "коричневая", "коричневое"), "bej": ("бежевый", "бежевая", "бежевое"),
    "havorang": ("голубой", "голубая", "голубое"), "pushti": ("розовый", "розовая", "розовое"),
    "kumushrang": ("серебристый", "серебристая", "серебристое"), "shaffof": ("прозрачный", "прозрачная", "прозрачное"),
    "oltinrang": ("золотистый", "золотистая", "золотистое"),
}
_G = {"m": 0, "f": 1, "n": 2}


def _ru_col(c: str, g: str) -> str:
    return COLORS[c][_G[g]]


def _f(x) -> str:
    """12.0 -> '12', 2.5 -> '2.5' (nomda)."""
    return str(int(x)) if float(x) == int(x) else str(x)


def _price(rng: random.Random, lo: float, hi: float, step: int = 500) -> int:
    return max(step, int(round(rng.uniform(lo, hi) / step)) * step)


# ── Mahsulot turlari: (rng, o) -> dict(cat, ru, uz, brand, color, size_text, unit, sold_by, price) ──
def _pp_truba(r, o):
    d = o.get("d", r.choice([20, 25, 32, 40, 50, 63, 75, 90, 110]))
    pn = o.get("pn", r.choice([10, 16, 20, 25]))
    c = o.get("color", r.choice(["oq", "oq", "kulrang", "yashil"]))
    b = o.get("brand", r.choice(["Kalde", "Pilsa", "Firat", "Vesbo", "Ekoplastik", "Akfa", "Hakan"]))
    ru = r.choice([f"Труба ППР {d}мм PN{pn} {_ru_col(c, 'f')} {b}", f"Труба полипропиленовая {d} PN{pn} {_ru_col(c, 'f')}",
                   f"Труба PPR {d}x{_f(round(d / 6, 1))} PN{pn} {b}"])
    uz = f"PP quvur {d} mm PN{pn} {c} {b}"
    return dict(cat="Quvurlar", ru=ru, uz=uz, brand=b, color=c, size_text=f"{d} mm", unit="dona", sold_by="piece",
                price=_price(r, 3000 + d * 180, 6000 + d * 260), aliases=["polipropilen truba", "пп труба"])


def _pvx_kanal(r, o):
    d = o.get("d", r.choice([40, 50, 110, 160]))
    ln = r.choice([0.25, 0.5, 1, 2, 3])
    c = r.choice(["kulrang", "kulrang", "oq"])
    b = r.choice(["Akfa", "Ostendorf", "Pilsa", "Wavin"])
    return dict(cat="Kanalizatsiya", ru=f"Труба канализационная ПВХ {d}x{_f(ln)}м {_ru_col(c, 'f')} {b}",
                uz=f"Kanalizatsiya PVX quvuri {d} mm {_f(ln)} m {c} {b}", brand=b, color=c, size_text=f"{d} mm",
                unit="dona", sold_by="piece", price=_price(r, 8000 + d * 120 * ln, 15000 + d * 200 * ln))


_FITING = [("Угольник ППР 90°", "tirsak 90°"), ("Тройник ППР", "troynik"), ("Муфта ППР", "mufta"),
           ("Кран шаровой ППР", "sharli kran"), ("Заглушка ППР", "zaglushka"), ("Переходник ППР", "o'tkazgich")]


def _pp_fiting(r, o):
    t_ru, t_uz = r.choice(_FITING)
    d = r.choice([20, 25, 32, 40, 50, 63])
    c = r.choice(["oq", "oq", "kulrang"])
    b = r.choice(["Kalde", "Pilsa", "Firat", "Vesbo", "Hakan"])
    return dict(cat="Fitinglar", ru=f"{t_ru} {d}мм {_ru_col(c, 'm')} {b}", uz=f"PP {t_uz} {d} mm {c} {b}", brand=b,
                color=c, size_text=f"{d} mm", unit="dona", sold_by="piece", price=_price(r, 1000 + d * 30, 2000 + d * 90, 100))


def _metalloplastik(r, o):
    d = r.choice([16, 20, 26, 32])
    t = r.choice([2, 2.5, 3])
    b = r.choice(["Valtec", "Henco", "Oventrop"])
    return dict(cat="Quvurlar", ru=f"Труба металлопластиковая {d}x{_f(t)} {b}", uz=f"Metalloplastik quvur {d}x{_f(t)} {b}",
                brand=b, color="oq", size_text=f"{d} mm", unit="metr", sold_by="meter",
                price=_price(r, 6000 + d * 300, 9000 + d * 400))


def _armatura(r, o):
    d = o.get("d", r.choice([6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 28, 32]))
    cls = o.get("cls", r.choice(["A500C", "A500C", "A400", "A240"]))
    ln = r.choice([11.7, 11.7, 6, 12])
    b = r.choice(["Bekabad", "UzMetKombinat", "Qarmet", None])
    by = r.choice(["piece", "piece", "weight"])
    return dict(cat="Armatura va metall", ru=f"Арматура {cls.replace('A', 'А').replace('C', 'С')} {d}мм {_f(ln)}м",
                uz=f"Armatura {cls} {d} mm {_f(ln)} m", brand=b, color=None, size_text=f"{d} mm",
                unit="dona" if by == "piece" else "kg", sold_by=by,
                price=_price(r, 900 + d * d * 30, 1200 + d * d * 45, 100) if by == "piece" else _price(r, 9000, 12000, 100))


_SEMENT_B = ["Ахангаранцемент", "Кувасайцемент", "Кызылкумцемент", "Бекабадцемент", "Алмалыкцемент"]


def _sement(r, o):
    g = o.get("g", r.choice([400, 500]))
    kg = o.get("kg", r.choice([25, 50, 50]))
    add = r.choice(["Д0", "Д20"])
    b = o.get("brand", r.choice(_SEMENT_B))
    ru = r.choice([f"Цемент М{g} {add} {kg}кг {b}", f"Цемент ПЦ {g}-{add} {kg} кг ({b})"])
    uz = f"Sement M{g} {add.replace('Д', 'D')} {kg} kg qop {b}"
    return dict(cat="Sement va quruq aralashmalar", ru=ru, uz=uz, brand=b, color="kulrang", size_text=f"M{g}",
                unit="qop", sold_by="pack", price=_price(r, 35000 + kg * 600 + g * 20, 45000 + kg * 900 + g * 30))


_GISHT = [("Кирпич красный полнотелый", "Qizil g'isht to'liq", "qizil"),
          ("Кирпич облицовочный", "Qoplama g'isht", None), ("Кирпич силикатный", "Silikat g'isht", "oq"),
          ("Кирпич пустотелый", "G'isht teshikli", "qizil")]


def _gisht(r, o):
    ru, uz, c = r.choice(_GISHT)
    c = c or r.choice(["qizil", "sariq", "jigarrang", "oq"])
    m = r.choice(["М100", "М125", "М150"])
    return dict(cat="G'isht va bloklar", ru=f"{ru} {m} 250x120x65 {_ru_col(c, 'm')}", uz=f"{uz} {m.replace('М', 'M')} 250x120x65 {c}",
                brand=r.choice(["Toshkent g'isht zavodi", "Keramik", None]), color=c, size_text="250x120x65",
                unit="dona", sold_by="piece", price=_price(r, 900, 2500, 50))


def _gazoblok(r, o):
    dd = r.choice([400, 500, 600])
    w = r.choice([100, 150, 200, 250, 300])
    b = r.choice(["Aeroblok", "UzGazoblok", "Bonolit"])
    return dict(cat="G'isht va bloklar", ru=f"Газоблок D{dd} 600x300x{w} {b}", uz=f"Gazoblok D{dd} 600x300x{w} {b}", brand=b,
                color="oq", size_text=f"600x300x{w}", unit="dona", sold_by="piece", price=_price(r, 8000 + w * 40, 12000 + w * 60))


_KRASKA = [("Краска водоэмульсионная", "Suv emulsiyali bo'yoq"), ("Краска фасадная", "Fasad bo'yog'i"),
           ("Краска интерьерная", "Ichki bo'yoq"), ("Эмаль ПФ-115", "PF-115 emal bo'yoq"), ("Краска для пола", "Pol bo'yog'i")]


def _kraska(r, o):
    ru, uz = r.choice(_KRASKA)
    b = o.get("brand", r.choice(["Dulux", "Tikkurila", "Caparol", "Alpina", "Oreol", "Marshall", "Kalor"]))
    c = o.get("color", r.choice(list(COLORS)))
    v = o.get("v", r.choice([0.9, 2.5, 3, 5, 10, 15, 20]))
    return dict(cat="Bo'yoqlar", ru=f"{ru} {b} {_ru_col(c, 'f')} {_f(v)}л", uz=f"{uz} {b} {c} {_f(v)} l", brand=b, color=c,
                size_text=f"{_f(v)} l", unit="dona", sold_by="piece", price=_price(r, 15000 + v * 9000, 25000 + v * 16000))


def _gvozd(r, o):
    d = r.choice([1.8, 2, 2.5, 3, 3.5, 4, 5])
    ln = r.choice([25, 32, 40, 50, 70, 80, 100, 120, 150])
    t_ru, t_uz = r.choice([("строительный", "qurilish"), ("финишный", "finish"), ("толевый", "tol uchun")])
    return dict(cat="Mahkamlagichlar", ru=f"Гвоздь {t_ru} {_f(d)}x{ln}", uz=f"Mix {t_uz} {_f(d)}x{ln} mm", brand=None,
                color=None, size_text=f"{_f(d)}x{ln}", unit="kg", sold_by="weight", price=_price(r, 14000, 26000, 500))


def _samorez(r, o):
    t_ru, t_uz = r.choice([("по дереву", "yog'och uchun"), ("по металлу", "metall uchun"), ("кровельный", "tom uchun"),
                           ("по гипсокартону", "gipsokarton uchun")])
    d = r.choice([3.5, 3.9, 4.2, 4.8, 5.5])
    ln = r.choice([16, 25, 32, 41, 51, 70, 90])
    pk = r.choice(["piece", "pack", "weight"])
    return dict(cat="Mahkamlagichlar", ru=f"Саморез {t_ru} {_f(d)}x{ln}", uz=f"Shurup {t_uz} {_f(d)}x{ln}", brand=None,
                color=r.choice([None, "kumushrang", "qora"]), size_text=f"{_f(d)}x{ln}",
                unit={"piece": "dona", "pack": "komplekt", "weight": "kg"}[pk], sold_by=pk,
                price=_price(r, 50, 300, 10) if pk == "piece" else _price(r, 20000, 60000))


def _shpaklevka(r, o):
    t_ru, t_uz = r.choice([("финишная", "finish"), ("стартовая", "start"), ("полимерная", "polimer")])
    b = r.choice(["Knauf", "Ceresit", "Volma", "Bergauf", "Ilmax", "Weber"])
    kg = r.choice([5, 20, 25])
    ru = r.choice([f"Шпаклевка {t_ru} {b} {kg}кг", f"Шпатлевка {b} {t_ru} {kg} кг"])
    return dict(cat="Sement va quruq aralashmalar", ru=ru, uz=f"Shpaklyovka {t_uz} {b} {kg} kg", brand=b, color="oq",
                size_text=f"{kg} kg", unit="qop", sold_by="pack", price=_price(r, 20000 + kg * 1500, 30000 + kg * 2600))


def _shtukaturka(r, o):
    b = r.choice(["Knauf", "Volma", "Bergauf", "Ilmax"])
    kg = r.choice([25, 30])
    return dict(cat="Sement va quruq aralashmalar", ru=f"Штукатурка гипсовая {b} {kg}кг", uz=f"Gipsli suvoq {b} {kg} kg",
                brand=b, color="kulrang", size_text=f"{kg} kg", unit="qop", sold_by="pack", price=_price(r, 50000, 95000))


def _gipsokarton(r, o):
    t = r.choice([9.5, 12.5])
    t_ru, t_uz = r.choice([("стандартный", "oddiy"), ("влагостойкий", "namlikka chidamli"), ("огнестойкий", "olovga chidamli")])
    b = r.choice(["Knauf", "Volma", "Gyproc", "Магма"])
    return dict(cat="Gipsokarton va profil", ru=f"Гипсокартон {b} {t_ru} {_f(t)}мм 1200x2500",
                uz=f"Gipsokarton {b} {t_uz} {_f(t)} mm 1200x2500", brand=b, color=None, size_text=f"{_f(t)} mm",
                unit="dona", sold_by="piece", price=_price(r, 45000, 90000))


def _profil(r, o):
    t = r.choice(["CD 60x27", "UD 27x28", "CW 50x50", "UW 50x40", "CW 75x50", "UW 75x40"])
    ln = r.choice([3, 4])
    b = r.choice(["Knauf", "Албес", None])
    return dict(cat="Gipsokarton va profil", ru=f"Профиль {t} {ln}м" + (f" {b}" if b else ""),
                uz=f"Profil {t} {ln} m" + (f" {b}" if b else ""), brand=b, color="kumushrang", size_text=t.split()[1],
                unit="dona", sold_by="piece", price=_price(r, 12000, 35000))


_DECOR = [("Мрамор", "marmar"), ("Камень", "tosh"), ("Дерево", "yog'och"), ("Бетон", "beton"), ("Оникс", "oniks"),
          ("Травертин", "travertin"), ("Классик", "klassik"), ("Модерн", "modern"), ("Лофт", "loft")]


def _plitka(r, o):
    t_ru, t_uz = r.choice([("Плитка керамическая настенная", "Devor kafeli"), ("Плитка напольная", "Pol plitkasi"),
                           ("Керамогранит", "Keramogranit")])
    s = r.choice(["20x30", "25x40", "30x30", "30x60", "40x40", "60x60", "60x120"])
    d_ru, d_uz = r.choice(_DECOR)
    c = r.choice(["oq", "bej", "kulrang", "jigarrang", "qora", "ko'k"])
    b = r.choice(["Kerama Marazzi", "Cersanit", "Golden Tile", "Zeus", "Gracia", "UzKafel"])
    return dict(cat="Plitka va kafel", ru=f"{t_ru} {b} {d_ru} {s} {_ru_col(c, 'f')}", uz=f"{t_uz} {b} {d_uz} {s} {c}",
                brand=b, color=c, size_text=s, unit="m2", sold_by="pack", price=_price(r, 45000, 220000))


def _laminat(r, o):
    cls = r.choice([31, 32, 33, 34])
    t = r.choice([7, 8, 10, 12])
    d_ru, d_uz = r.choice([("Дуб", "eman"), ("Ясень", "shumtol"), ("Орех", "yong'oq"), ("Сосна", "qarag'ay"), ("Венге", "venge")])
    b = r.choice(["Kronospan", "Egger", "Tarkett", "Classen", "Kastamonu"])
    code = f"{r.choice('KEDFT')}{r.randint(100, 999)}"
    return dict(cat="Pol qoplamalari", ru=f"Ламинат {b} {d_ru} {code} {cls} класс {t}мм", uz=f"Laminat {b} {d_uz} {code} {cls}-sinf {t} mm",
                brand=b, color=None, size_text=f"{t} mm", unit="m2", sold_by="pack", price=_price(r, 60000, 180000))


def _linoleum(r, o):
    w = r.choice([1.5, 2, 2.5, 3, 3.5, 4])
    b = r.choice(["Tarkett", "Juteks", "IVC", "Grabo"])
    d_ru, d_uz = r.choice(_DECOR)
    return dict(cat="Pol qoplamalari", ru=f"Линолеум {b} {d_ru} {_f(w)}м", uz=f"Linoleum {b} {d_uz} {_f(w)} m", brand=b,
                color=r.choice([None, "jigarrang", "bej", "kulrang"]), size_text=f"{_f(w)} m", unit="metr",
                sold_by="meter", price=_price(r, 40000 * w, 90000 * w))


_KABEL = ["ВВГнг", "ВВГнг-LS", "ПВС", "ШВВП", "NYM", "АВВГ"]


def _kabel(r, o):
    t = o.get("t", r.choice(_KABEL))
    c = o.get("c", r.choice([2, 3, 3, 4, 5]))
    s = o.get("s", r.choice([0.75, 1, 1.5, 1.5, 2.5, 2.5, 4, 6, 10]))
    b = r.choice(["Uzkabel", "Ozkabel", "Navoiy kabel", "Elkab"])
    col = r.choice(["oq", "qora"]) if t in ("ПВС", "ШВВП") else None
    t_lat = {"ВВГнг": "VVGng", "ВВГнг-LS": "VVGng-LS", "ПВС": "PVS", "ШВВП": "ShVVP", "NYM": "NYM", "АВВГ": "AVVG"}[t]
    if t in ("ПВС", "ШВВП"):
        ru = f"Провод {t} {c}x{_f(s)} {_ru_col(col, 'm')} {b}"
        uz = f"Sim {t_lat} {c}x{_f(s)} {col} {b}"
    else:
        ru = f"Кабель {t} {c}х{_f(s)} {b}".replace(".", ",")
        uz = f"Kabel {t_lat} {c}x{_f(s)} {b}"
    buxta = o.get("buxta", r.random() < 0.15)
    if buxta:
        ru, uz = f"{ru} (бухта 100м)", f"{uz} (100 m rulon)"
    return dict(cat="Kabel va sim", ru=ru, uz=uz, brand=b, color=col, size_text=f"{c}x{_f(s)}",
                unit="rulon" if buxta else "metr", sold_by="piece" if buxta else "meter",
                price=_price(r, 1500 + c * s * 900, 2500 + c * s * 1300, 100) * (100 if buxta else 1))


_ELEKTR_B = ["Legrand", "Schneider", "Viko", "Lezard", "Makel", "ABB"]


def _rozetka(r, o):
    b = r.choice(_ELEKTR_B)
    ser = f"{r.choice(['Valena', 'Etika', 'Carmen', 'Mira', 'Atlas', 'Karre', 'Inspiria'])}"
    t_ru, t_uz = r.choice([("одинарная", "bitta"), ("двойная", "ikkitalik"), ("с заземлением", "yerga ulangan")])
    c = r.choice(["oq", "oq", "bej", "qora", "kumushrang"])
    return dict(cat="Elektr jihozlari", ru=f"Розетка {b} {ser} {t_ru} {_ru_col(c, 'f')}", uz=f"Rozetka {b} {ser} {t_uz} {c}",
                brand=b, color=c, size_text=None, unit="dona", sold_by="piece", price=_price(r, 15000, 90000))


def _vyklyuchatel(r, o):
    b = r.choice(_ELEKTR_B)
    k_ru, k_uz = r.choice([("одноклавишный", "bir klavishli"), ("двухклавишный", "ikki klavishli")])
    c = r.choice(["oq", "bej", "qora"])
    return dict(cat="Elektr jihozlari", ru=f"Выключатель {b} {k_ru} {_ru_col(c, 'm')}", uz=f"O'chirgich {b} {k_uz} {c}",
                brand=b, color=c, size_text=None, unit="dona", sold_by="piece", price=_price(r, 15000, 80000))


def _avtomat(r, o):
    b = r.choice(["ABB", "Schneider", "IEK", "EKF", "Legrand"])
    p = r.choice([1, 2, 3])
    a = r.choice([6, 10, 16, 20, 25, 32, 40, 63])
    return dict(cat="Elektr jihozlari", ru=f"Автоматический выключатель {b} {p}P {a}А", uz=f"Avtomat {b} {p}P {a} A",
                brand=b, color=None, size_text=f"{a} A", unit="dona", sold_by="piece", price=_price(r, 30000, 250000))


def _smesitel(r, o):
    t_ru, t_uz = r.choice([("для кухни", "oshxona uchun"), ("для ванной", "vanna uchun"), ("для раковины", "rakovina uchun")])
    b = r.choice(["Grohe", "Frap", "Haiba", "Gappo", "Ledeme", "Rossinka"])
    model = f"{b[0]}{r.randint(1000, 9999)}"
    c = r.choice(["kumushrang", "kumushrang", "qora", "oltinrang", "oq"])
    return dict(cat="Santexnika", ru=f"Смеситель {t_ru} {b} {model} {_ru_col(c, 'm')}", uz=f"Kran {t_uz} {b} {model} {c}",
                brand=b, color=c, size_text=None, unit="dona", sold_by="piece", price=_price(r, 150000, 1500000, 1000))


def _kran_sharovoy(r, o):
    i = o.get("i", r.choice(["1/2", "3/4", "1", "1 1/4"]))
    b = r.choice(["Valtec", "Bugatti", "Itap", "Tiemme"])
    return dict(cat="Santexnika", ru=f'Кран шаровой латунный {i}" {b}', uz=f"Sharli kran latun {i} dyuym {b}", brand=b,
                color=None, size_text=f'{i}"', unit="dona", sold_by="piece", price=_price(r, 40000, 260000))


_INSTR = [("Лопата штыковая", "Belkurak", None), ("Лопата совковая", "Kurak", None), ("Кетмень", "Ketmon", None),
          ("Молоток", "Bolg'a", "500 g"), ("Ножовка по дереву", "Arra yog'och uchun", "450 mm"), ("Кувалда", "Kuvalda", "5 kg"),
          ("Рулетка", "Ruletka", "5 m"), ("Уровень строительный", "Satx o'lchagich", "600 mm"), ("Шпатель", "Shpatel", "100 mm"),
          ("Мастерок", "Kelma", None), ("Валик малярный", "Valik", "180 mm"), ("Кисть малярная", "Cho'tka", "50 mm"),
          ("Тачка строительная", "Tachka", "90 l"), ("Ведро строительное", "Chelak", "12 l"), ("Перчатки рабочие", "Qo'lqop", None)]


def _instrument(r, o):
    ru, uz, s = o.get("t", r.choice(_INSTR))
    b = r.choice(["Зубр", "Stayer", "Matrix", "Gross", None, None])
    tail_ru = f" {s.replace(' mm', 'мм').replace(' m', 'м').replace(' kg', 'кг').replace(' g', 'г').replace(' l', 'л')}" if s else ""
    return dict(cat="Asboblar", ru=f"{ru}{tail_ru}" + (f" {b}" if b else ""), uz=f"{uz}" + (f" {s}" if s else "") + (f" {b}" if b else ""),
                brand=b, color=None, size_text=s, unit="dona", sold_by="piece", price=_price(r, 15000, 450000))


def _elektroinstrument(r, o):
    ru, uz = r.choice([("Дрель", "Drel"), ("Перфоратор", "Perforator"), ("Болгарка УШМ", "Bolgarka"),
                       ("Шуруповерт", "Shurupovert")])
    b = r.choice(["Bosch", "Makita", "DeWalt", "Интерскол", "Ресанта"])
    model = f"{r.choice(['GSB', 'HR', 'DWD', 'DU', 'GWS', 'TD'])}{r.randint(10, 999)}"
    w = r.choice([500, 650, 750, 850, 1010, 1200, 1500, 2200])
    return dict(cat="Elektr asboblar", ru=f"{ru} {b} {model} {w}Вт", uz=f"{uz} {b} {model} {w} W", brand=b, color=None,
                size_text=f"{w} W", unit="dona", sold_by="piece", price=_price(r, 300000, 3500000, 1000))


def _fanera(r, o):
    t = r.choice([4, 6, 8, 9, 10, 12, 15, 18, 21])
    g = r.choice(["ФК", "ФСФ"])
    return dict(cat="Yog'och va plitalar", ru=f"Фанера {g} {t}мм 1525x1525", uz=f"Fanera {g.replace('ФК', 'FK').replace('ФСФ', 'FSF')} {t} mm 1525x1525",
                brand=None, color=None, size_text=f"{t} mm", unit="dona", sold_by="piece", price=_price(r, 60000 + t * 9000, 90000 + t * 12000))


def _plita(r, o):
    t_ru, t_uz = r.choice([("ДСП", "DSP"), ("ЛДСП", "LDSP"), ("ОСБ-3", "OSB-3"), ("МДФ", "MDF"), ("ДВП", "DVP")])
    t = r.choice([3, 6, 9, 12, 16, 18])
    return dict(cat="Yog'och va plitalar", ru=f"Плита {t_ru} {t}мм 2440x1220", uz=f"{t_uz} plita {t} mm 2440x1220",
                brand=r.choice(["Kronospan", "Egger", None]), color=None, size_text=f"{t} mm", unit="dona", sold_by="piece",
                price=_price(r, 80000, 420000))


def _penoplast(r, o):
    dens = r.choice([15, 25, 35])
    t = r.choice([20, 30, 50, 100])
    return dict(cat="Issiqlik izolyatsiyasi", ru=f"Пенопласт ПСБ-С {dens} {t}мм 1000x1000", uz=f"Penoplast PSB-S {dens} {t} mm 1000x1000",
                brand=None, color="oq", size_text=f"{t} mm", unit="dona", sold_by="piece", price=_price(r, 8000 + t * 200, 12000 + t * 400))


def _minvata(r, o):
    b = r.choice(["Rockwool", "Knauf Insulation", "Ursa", "Izovol", "Технониколь"])
    t = r.choice([50, 100])
    return dict(cat="Issiqlik izolyatsiyasi", ru=f"Утеплитель минвата {b} {t}мм", uz=f"Minvata issiqlik izolyatsiyasi {b} {t} mm",
                brand=b, color=None, size_text=f"{t} mm", unit=r.choice(["rulon", "komplekt"]), sold_by="pack",
                price=_price(r, 150000, 450000))


def _kley(r, o):
    b = r.choice(["Ceresit", "Knauf", "Volma", "Bergauf", "Weber"])
    m = r.choice(["CM11", "CM14", "CM17", "Флизен", "Плюс"])
    kg = r.choice([5, 25])
    return dict(cat="Sement va quruq aralashmalar", ru=f"Клей для плитки {b} {m} {kg}кг", uz=f"Plitka yelimi {b} {m} {kg} kg",
                brand=b, color="kulrang", size_text=f"{kg} kg", unit="qop", sold_by="pack", price=_price(r, 30000 + kg * 1500, 45000 + kg * 3000))


def _germetik(r, o):
    b = r.choice(["Soudal", "Makroflex", "Tytan", "Penosil", "Ceresit"])
    c = r.choice(["shaffof", "oq", "qora"])
    return dict(cat="Germetik va ko'pik", ru=f"Герметик силиконовый {b} {_ru_col(c, 'm')} 280мл", uz=f"Silikon germetik {b} {c} 280 ml",
                brand=b, color=c, size_text="280 ml", unit="dona", sold_by="piece", price=_price(r, 25000, 75000))


def _pena(r, o):
    b = r.choice(["Soudal", "Makroflex", "Penosil", "Tytan", "Kudo"])
    ml = r.choice([500, 750, 1000])
    ru = r.choice([f"Пена монтажная {b} {ml}мл", f"Монтажная пена {b} профессиональная {ml} мл"])
    return dict(cat="Germetik va ko'pik", ru=ru, uz=f"Montaj ko'pigi {b} {ml} ml", brand=b, color=None, size_text=f"{ml} ml",
                unit="dona", sold_by="piece", price=_price(r, 40000, 110000))


def _elektrod(r, o):
    b = r.choice(["ESAB", "Монолит", "Ресанта", "Kobelco"])
    t = r.choice(["ОК-46", "МР-3", "УОНИ-13/55"])
    d = r.choice([2, 2.5, 3, 3.2, 4, 5])
    kg = r.choice([1, 2.5, 5])
    return dict(cat="Payvandlash", ru=f"Электрод {b} {t} {_f(d)}мм {_f(kg)}кг", uz=f"Elektrod {b} {t} {_f(d)} mm {_f(kg)} kg",
                brand=b, color=None, size_text=f"{_f(d)} mm", unit="komplekt", sold_by="pack", price=_price(r, 40000, 300000))


def _grunt(r, o):
    b = r.choice(["Ceresit", "Knauf", "Bergauf", "Oreol"])
    v = r.choice([5, 10])
    return dict(cat="Bo'yoqlar", ru=f"Грунтовка глубокого проникновения {b} {v}л", uz=f"Gruntovka chuqur singuvchi {b} {v} l",
                brand=b, color=None, size_text=f"{v} l", unit="dona", sold_by="piece", price=_price(r, 40000, 140000))


def _sochiluvchan(r, o):
    k = r.choice(["qum", "shagal", "ohak"])
    if k == "qum":
        kg = r.choice([25, 40, 50])
        return dict(cat="Sochiluvchan materiallar", ru=f"Песок мытый (мешок {kg}кг)", uz=f"Qum yuvilgan {kg} kg qop", brand=None,
                    color=None, size_text=f"{kg} kg", unit="qop", sold_by="pack", price=_price(r, 8000, 20000))
    if k == "shagal":
        fr = r.choice(["5-20", "20-40", "40-70"])
        return dict(cat="Sochiluvchan materiallar", ru=f"Щебень фракция {fr}мм", uz=f"Shag'al {fr} mm", brand=None, color=None,
                    size_text=None, unit="m3", sold_by="weight", price=_price(r, 150000, 300000, 1000))
    kg = r.choice([10, 20])
    return dict(cat="Sochiluvchan materiallar", ru=f"Известь гашеная {kg}кг", uz=f"Ohak {kg} kg", brand=None, color="oq",
                size_text=f"{kg} kg", unit="qop", sold_by="pack", price=_price(r, 15000, 40000))


def _mahkam(r, o):
    k = r.choice(["dyubel", "anker", "bolt"])
    if k == "dyubel":
        d, ln = r.choice([6, 8, 10, 12]), r.choice([30, 40, 50, 60, 80])
        return dict(cat="Mahkamlagichlar", ru=f"Дюбель {d}x{ln}", uz=f"Dyubel {d}x{ln}", brand=None, color=None,
                    size_text=f"{d}x{ln}", unit="dona", sold_by="piece", price=_price(r, 100, 900, 50))
    d, ln = r.choice([8, 10, 12]), r.choice([60, 80, 100, 120])
    nm_ru, nm_uz = ("Анкер-болт", "Anker bolt") if k == "anker" else ("Болт оцинкованный", "Bolt ruxlangan")
    return dict(cat="Mahkamlagichlar", ru=f"{nm_ru} M{d}x{ln}", uz=f"{nm_uz} M{d}x{ln}", brand=None, color=None,
                size_text=f"M{d}", unit="dona", sold_by="piece", price=_price(r, 1000, 9000, 100))


def _boshqa(r, o):
    k = r.randrange(6)
    if k == 0:
        b = r.choice(["Erismann", "Marburg", "Палитра"])
        d_ru, d_uz = r.choice(_DECOR)
        return dict(cat="Devor qoplamalari", ru=f"Обои виниловые {b} {d_ru} 1.06x10м", uz=f"Gulqog'oz vinil {b} {d_uz} 1.06x10 m",
                    brand=b, color=r.choice(["oq", "bej", "kulrang", "pushti"]), size_text="1.06x10", unit="rulon",
                    sold_by="piece", price=_price(r, 90000, 450000))
    if k == 1:
        m2 = r.choice([10, 15])
        return dict(cat="Tom yopish", ru=f"Рубероид РКП-350 {m2}м2", uz=f"Ruberoid RKP-350 {m2} m2", brand=None, color="qora",
                    size_text=f"{m2} m2", unit="rulon", sold_by="piece", price=_price(r, 60000, 120000))
    if k == 2:
        h, t = r.choice([8, 10, 20, 21]), r.choice([0.4, 0.45, 0.5])
        c = r.choice(["qizil", "ko'k", "yashil", "jigarrang", "kulrang"])
        return dict(cat="Tom yopish", ru=f"Профнастил С-{h} {_f(t)}мм {_ru_col(c, 'm')}", uz=f"Profnastil S-{h} {_f(t)} mm {c}",
                    brand=None, color=c, size_text=f"{_f(t)} mm", unit="m2", sold_by="meter", price=_price(r, 60000, 120000))
    if k == 3:
        d_ru, d_uz = r.choice(_DECOR)
        return dict(cat="Pol qoplamalari", ru=f"Плинтус ПВХ {d_ru} 2.5м", uz=f"Plintus PVX {d_uz} 2.5 m", brand=None,
                    color=r.choice(["bej", "jigarrang", "oq"]), size_text="2.5 m", unit="dona", sold_by="piece",
                    price=_price(r, 15000, 40000))
    if k == 4:
        mk = r.choice([80, 100, 150, 200])
        return dict(cat="Plyonka va lenta", ru=f"Пленка полиэтиленовая {mk}мкм 3x100м", uz=f"Polietilen plyonka {mk} mkm 3x100 m",
                    brand=None, color="shaffof", size_text="3x100", unit="rulon", sold_by="meter", price=_price(r, 150000, 400000))
    w = r.choice([25, 38, 48, 50])
    return dict(cat="Plyonka va lenta", ru=f"Скотч малярный {w}мм x 50м", uz=f"Malyar skotch {w} mm 50 m", brand=None,
                color="bej", size_text=f"{w} mm", unit="dona", sold_by="piece", price=_price(r, 8000, 25000))


# (vazn, generator)
TEMPLATES = [(6, _pp_truba), (3, _pvx_kanal), (6, _pp_fiting), (2, _metalloplastik), (5, _armatura), (3, _sement),
             (2, _gisht), (2, _gazoblok), (6, _kraska), (2, _gvozd), (3, _samorez), (3, _shpaklevka), (2, _shtukaturka),
             (2, _gipsokarton), (2, _profil), (5, _plitka), (2, _laminat), (2, _linoleum), (5, _kabel), (3, _rozetka),
             (2, _vyklyuchatel), (2, _avtomat), (3, _smesitel), (2, _kran_sharovoy), (3, _instrument),
             (2, _elektroinstrument), (2, _fanera), (2, _plita), (2, _penoplast), (2, _minvata), (2, _kley),
             (2, _germetik), (2, _pena), (2, _elektrod), (2, _grunt), (1, _sochiluvchan), (2, _mahkam), (3, _boshqa)]

# doimiy langar mahsulotlar (har katalogda, shu tartibda): (generator, parametrlar, nom uslubi)
ANCHORS = [(_armatura, {"d": 10, "cls": "A500C"}, "both"), (_armatura, {"d": 12, "cls": "A500C"}, "ru_only"),
           (_armatura, {"d": 14, "cls": "A500C"}, "both"), (_pp_truba, {"d": 20, "pn": 20, "color": "oq", "brand": "Kalde"}, "ru_only"),
           (_pp_truba, {"d": 25, "pn": 20, "color": "oq", "brand": "Kalde"}, "both"),
           (_pp_truba, {"d": 32, "pn": 20, "color": "kulrang", "brand": "Pilsa"}, "uz_cyr"),
           (_sement, {"g": 500, "kg": 50, "brand": "Ахангаранцемент"}, "both"), (_sement, {"g": 400, "kg": 50}, "ru_only"),
           (_kabel, {"t": "ВВГнг", "c": 3, "s": 2.5, "buxta": False}, "both"), (_kabel, {"t": "ВВГнг", "c": 3, "s": 1.5, "buxta": False}, "ru_only"),
           (_kraska, {"brand": "Dulux", "color": "oq", "v": 10}, "both"), (_kraska, {"brand": "Alpina", "color": "kulrang", "v": 5}, "uz_lat"),
           (_kran_sharovoy, {"i": "1/2"}, "both"), (_instrument, {"t": _INSTR[2]}, "uz_lat"), (_instrument, {"t": _INSTR[0]}, "ru_only")]

# ── o'zbek lotin -> kirill (uz_cyr uslubidagi nomlar uchun) ──
_L2C = [("o'", "ў"), ("g'", "ғ"), ("sh", "ш"), ("ch", "ч"), ("yo", "ё"), ("yu", "ю"), ("ya", "я"), ("ye", "е"),
        ("a", "а"), ("b", "б"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"), ("h", "ҳ"), ("i", "и"), ("j", "ж"),
        ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("q", "қ"), ("r", "р"), ("s", "с"),
        ("t", "т"), ("u", "у"), ("v", "в"), ("x", "х"), ("y", "й"), ("z", "з"), ("c", "ц"), ("w", "в")]


def uz_lat_to_cyr(text: str, keep: set[str] | frozenset = frozenset()) -> str:
    """Sodda o'girish (brend va kodlar o'zgarmaydi): "PP quvur 20 mm oq" -> "ПП қувур 20 мм оқ"."""
    out = []
    for word in text.split(" "):
        if word in keep or any(ch.isdigit() for ch in word) and any(ch.isalpha() for ch in word) and word.upper() == word:
            out.append(word)
            continue
        low, res, i = word.lower(), [], 0
        while i < len(low):
            for a, b in _L2C:
                if low.startswith(a, i):
                    res.append("э" if a == "e" and i == 0 else b)
                    i += len(a)
                    break
            else:
                res.append(low[i])
                i += 1
        s = "".join(res)
        out.append(s.upper() if word.isupper() and len(word) > 1 else (s[:1].upper() + s[1:] if word[:1].isupper() else s))
    return " ".join(out)


def _barcode(r: random.Random) -> str:
    digits = [4, 7, 8] + [r.randrange(10) for _ in range(9)]
    check = (10 - sum(d * (3 if i % 2 else 1) for i, d in enumerate(digits)) % 10) % 10
    return "".join(map(str, digits + [check]))


def _product(r: random.Random, num: int, gen, opts: dict, style: str | None, brands_keep: set[str]) -> dict:
    d = gen(r, opts)
    style = style or r.choices(["both", "ru_only", "uz_cyr", "uz_lat"], weights=[55, 20, 12, 13])[0]
    ru, uz = d["ru"], d["uz"]
    keep = brands_keep | ({d["brand"]} if d["brand"] else set())
    if style == "both":
        name, name_uz, name_ru = ru, uz, ru
    elif style == "ru_only":
        name, name_uz, name_ru = ru, None, None
    elif style == "uz_cyr":
        name, name_uz, name_ru = uz_lat_to_cyr(uz, keep), None, ru
    else:
        name, name_uz, name_ru = uz, uz, None
    pid = f"ox:{100000 + num}"
    hub = 0 if r.random() < 0.15 else r.randint(1, 500)
    stock = {"hub": hub}
    x = r.random()
    if x < 0.55:
        stock["spoke2"] = r.randint(1, 120)
    elif x < 0.9:
        stock["spoke2"] = 0
    p = {
        "id": pid, "sku": f"{d['cat'][:2].upper().replace(chr(39), '')}-{10000 + num}",
        "barcode": _barcode(r) if r.random() < 0.9 else None,
        "name": name, "name_uz": name_uz, "name_ru": name_ru, "category": d["cat"], "brand": d["brand"],
        "manufacturer": d["brand"], "color": d["color"], "size_text": d["size_text"], "unit": d["unit"],
        "sold_by": d["sold_by"], "price": d["price"],
        "price_wholesale": int(d["price"] * 0.92) if r.random() < 0.3 else None, "currency": "UZS",
        "active": r.random() >= 0.03, "stock": stock,
        "aliases": list(d.get("aliases", [])) if r.random() < 0.4 else [],
        "specs": [],
    }
    if r.random() < 0.05:
        p["specs"] = [{"field": "mamlakat", "value_uz": "O'zbekiston", "value_ru": "Узбекистан", "source": "manual",
                       "url": None, "fetched_at": GENERATED_AT}]
    if r.random() < 0.04:            # ixtiyoriy maydonlari yo'q (OX eksportidagi kabi)
        for k in ("barcode", "manufacturer", "price_wholesale", "aliases", "specs", "size_text"):
            p.pop(k, None)
    return p


def generate(n: int = 5000, seed: int = 20261016) -> dict:
    """n ta mahsulotli snapshot (langarlar + tasodifiy, urug' bilan deterministik)."""
    r = random.Random(seed)
    weights = [w for w, _ in TEMPLATES]
    gens = [g for _, g in TEMPLATES]
    brands_keep: set[str] = set()
    products = []
    for i, (gen, opts, style) in enumerate(ANCHORS[:n]):
        products.append(_product(r, i, gen, opts, style, brands_keep))
        products[-1]["active"] = True
        products[-1]["stock"] = {"hub": 50 + i, "spoke2": 0 if i % 3 == 0 else 7 + i}
    for i in range(len(products), n):
        gen = r.choices(gens, weights=weights)[0]
        products.append(_product(r, i, gen, {}, None, brands_keep))
    return {"version": 1, "generated_at": GENERATED_AT, "source": "fixture", "locations": [dict(x) for x in LOCATIONS],
            "products": products}


def write(path: str, snap: dict) -> None:
    """Atomar yozish: .tmp + os.replace (bot hech qachon yarim faylni o'qimaydi)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False)
    os.replace(tmp, path)


# ── Kichik qo'lda yozilgan katalog (aniq kutilgan natijalar uchun) ──
def _p(pid, name, *, name_uz=None, name_ru=None, cat="", brand=None, color=None, size=None, unit="dona",
       sold_by="piece", price=10000, stock=None, active=True, aliases=None, sku=None, barcode=None):
    return {"id": pid, "sku": sku or f"S-{pid[3:]}", "barcode": barcode, "name": name, "name_uz": name_uz,
            "name_ru": name_ru, "category": cat, "brand": brand, "manufacturer": brand, "color": color,
            "size_text": size, "unit": unit, "sold_by": sold_by, "price": price, "price_wholesale": None,
            "currency": "UZS", "active": active, "stock": stock if stock is not None else {"hub": 10, "spoke2": 5},
            "aliases": aliases or [], "specs": []}


def kichik_katalog() -> dict:
    P = _p
    products = [
        P("ox:1001", "Арматура А500С 10мм 11.7м", name_uz="Armatura A500C 10 mm 11.7 m", cat="Armatura va metall", size="10 mm"),
        P("ox:1002", "Арматура А500С 12мм 11.7м", cat="Armatura va metall", size="12 mm"),
        P("ox:1003", "Арматура А500С 14мм 11.7м", name_uz="Armatura A500C 14 mm 11.7 m", cat="Armatura va metall", size="14 mm"),
        P("ox:1004", "Труба ППР 20мм PN20 белая", cat="Quvurlar", brand="Kalde", color="белый", size="20 mm",
          stock={"hub": 340, "spoke2": 0}),
        P("ox:1005", "Труба ППР 25мм PN20 белая", name_uz="PP quvur 25 mm PN20 oq", cat="Quvurlar", brand="Kalde",
          color="oq", size="25 mm", stock={"hub": 120, "spoke2": 25}),
        P("ox:1006", "Труба ППР 20мм PN20 серая", name_uz="PP quvur 20 mm PN20 kulrang", cat="Quvurlar", brand="Pilsa",
          color="kulrang", size="20 mm", stock={"hub": 0, "spoke2": 14}),
        P("ox:1007", "Угольник ППР 90° 20мм белый", name_uz="PP tirsak 20 mm oq", cat="Quvurlar", brand="Kalde",
          color="oq", size="20 mm"),
        P("ox:1008", "Цемент М500 Д0 50кг Ахангаранцемент", name_uz="Sement M500 D0 50 kg qop", cat="Sement",
          brand="Ахангаранцемент", color="kulrang", size="M500", unit="qop", sold_by="pack", price=78000),
        P("ox:1009", "Цемент М400 Д20 50кг Кувасайцемент", name_uz="Sement M400 D20 50 kg qop", cat="Sement",
          brand="Кувасайцемент", color="kulrang", size="M400", unit="qop", sold_by="pack", price=68000),
        P("ox:1010", "Кирпич красный полнотелый М150", name_uz="Qizil g'isht M150", cat="G'isht", color="qizil",
          size="250x120x65"),
        P("ox:1011", "Кабель ВВГнг 3х2,5", name_uz="Kabel VVGng 3x2.5", cat="Kabel va sim", brand="Uzkabel",
          size="3x2.5", unit="metr", sold_by="meter", price=9500),
        P("ox:1012", "Кабель ВВГнг 3х1,5", name_uz="Kabel VVGng 3x1.5", cat="Kabel va sim", brand="Uzkabel",
          size="3x1.5", unit="metr", sold_by="meter", price=6500),
        P("ox:1013", "Краска водоэмульсионная Dulux белая 10л", name_uz="Suv emulsiyali bo'yoq Dulux oq 10 l",
          cat="Bo'yoqlar", brand="Dulux", color="oq", size="10 l", stock={"hub": 4, "spoke2": 0}),
        P("ox:1014", "Краска фасадная Alpina серая 5л", name_uz="Fasad bo'yog'i Alpina kulrang 5 l", cat="Bo'yoqlar",
          brand="Alpina", color="kulrang", size="5 l", stock={"hub": 0, "spoke2": 3}),
        P("ox:1015", "Эмаль ПФ-115 красная 2.5кг", name_uz="PF-115 emal qizil 2.5 kg", cat="Bo'yoqlar", color="qizil",
          size="2.5 kg"),
        P("ox:1016", "Гвоздь строительный 3x70", name_uz="Mix qurilish 3x70 mm", cat="Mahkamlagichlar", size="3x70",
          unit="kg", sold_by="weight"),
        P("ox:1017", "Саморез по дереву 4.2x51", name_uz="Shurup yog'och uchun 4.2x51", cat="Mahkamlagichlar", size="4.2x51"),
        P("ox:1018", "Шпаклевка финишная Knauf 25кг", cat="Quruq aralashmalar", brand="Knauf", color="oq", size="25 kg",
          unit="qop", sold_by="pack"),
        P("ox:1019", "Гипсокартон Knauf 12.5мм 1200x2500", name_uz="Gipsokarton Knauf 12.5 mm", cat="Gipsokarton",
          brand="Knauf", size="12.5 mm"),
        P("ox:1020", "Плитка керамическая настенная 25x40 белая", name_uz="Devor kafeli 25x40 oq", cat="Plitka",
          color="oq", size="25x40", unit="m2", sold_by="pack"),
        P("ox:1021", "Розетка Legrand Valena белая", name_uz="Rozetka Legrand Valena oq", cat="Elektr", brand="Legrand",
          color="oq"),
        P("ox:1022", "Смеситель для кухни Frap F4052", name_uz="Oshxona krani Frap F4052", cat="Santexnika", brand="Frap",
          color="kumushrang"),
        P("ox:1023", "Кетмень", name_uz="Ketmon", cat="Asboblar"),
        P("ox:1024", "Лопата штыковая", cat="Asboblar"),
        P("ox:1025", "Фанера ФК 10мм 1525x1525", name_uz="Fanera FK 10 mm", cat="Yog'och", size="10 mm"),
        P("ox:1026", "Пенопласт ПСБ-С 25 50мм", name_uz="Penoplast 50 mm", cat="Izolyatsiya", color="oq", size="50 mm"),
        P("ox:1027", "Клей для плитки Ceresit CM11 25кг", name_uz="Plitka yelimi Ceresit CM11 25 kg",
          cat="Quruq aralashmalar", brand="Ceresit", size="25 kg", unit="qop", sold_by="pack"),
        P("ox:1028", "Герметик силиконовый Soudal прозрачный 280мл", name_uz="Silikon germetik Soudal shaffof",
          cat="Germetik", brand="Soudal", color="shaffof", size="280 ml"),
        P("ox:1029", "Пена монтажная Makroflex 750мл", name_uz="Montaj ko'pigi Makroflex 750 ml", cat="Germetik",
          brand="Makroflex", size="750 ml"),
        P("ox:1030", "Электрод ESAB ОК-46 3мм 5кг", name_uz="Elektrod ESAB OK-46 3 mm 5 kg", cat="Payvandlash",
          brand="ESAB", size="3 mm", unit="komplekt", sold_by="pack"),
        P("ox:1031", "Линолеум Tarkett Дуб 3м", name_uz="Linoleum Tarkett eman 3 m", cat="Pol", brand="Tarkett",
          size="3 m", unit="metr", sold_by="meter"),
        P("ox:1032", 'Кран шаровой латунный 1/2" Valtec', name_uz="Sharli kran latun 1/2 dyuym Valtec",
          cat="Santexnika", brand="Valtec", size='1/2"'),
        P("ox:1033", "Профиль CD 60x27 3м", name_uz="Profil CD 60x27 3 m", cat="Gipsokarton", size="60x27"),
        P("ox:1034", "Утеплитель минвата Rockwool 50мм", name_uz="Minvata Rockwool 50 mm", cat="Izolyatsiya",
          brand="Rockwool", size="50 mm", unit="komplekt", sold_by="pack"),
        P("ox:1035", "Қувур ПВХ канализация 110 мм кулранг", name_ru="Труба канализационная ПВХ 110мм серая",
          cat="Kanalizatsiya", color="kulrang", size="110 mm"),
        P("ox:1036", "Ламинат Kronospan Дуб 32 класс 8мм", cat="Pol", brand="Kronospan", size="8 mm", unit="m2",
          sold_by="pack"),
        P("ox:1037", "Ведро строительное 12л", name_uz="Chelak 12 l", cat="Asboblar", size="12 l"),
        P("ox:1038", "Труба ППР 20мм PN20 белая (снята)", cat="Quvurlar", brand="Kalde", color="oq", size="20 mm",
          active=False),
        P("ox:1039", "Молоток 500г", name_uz="Bolg'a 500 g", cat="Asboblar", size="500 g", sku="MT-500",
          barcode="4780000000017"),
        P("ox:1040", "Газоблок D500 600x300x200", name_uz="Gazoblok D500 600x300x200", cat="G'isht",
          size="600x300x200", stock={"hub": 0, "spoke2": 0}),
    ]
    return {"version": 1, "generated_at": GENERATED_AT, "source": "fixture", "locations": [dict(x) for x in LOCATIONS],
            "products": products}


# ── Benchmark so'rovlari ──
_TYPE_WORDS = {
    "Quvurlar": (["quvur", "pp quvur", "plastik truba", "truba pp"], ["труба", "труба ппр", "трубу пп"]),
    "Kanalizatsiya": (["kanalizatsiya quvuri", "pvx truba"], ["труба канализационная", "канализация пвх"]),
    "Fitinglar": (["tirsak pp", "troynik", "mufta pp"], ["угольник ппр", "тройник", "муфта"]),
    "Armatura va metall": (["armatura", "temir armatura"], ["арматура", "арматуру"]),
    "Sement va quruq aralashmalar": (["sement", "shpaklyovka", "plitka yelimi", "suvoq"], ["цемент", "шпаклевка", "клей для плитки"]),
    "G'isht va bloklar": (["g'isht", "gazoblok", "qizil g'isht"], ["кирпич", "газоблок"]),
    "Bo'yoqlar": (["bo'yoq", "kraska", "emal"], ["краска", "эмаль", "грунтовка"]),
    "Mahkamlagichlar": (["mix", "shurup", "dyubel"], ["гвозди", "саморез", "дюбель"]),
    "Gipsokarton va profil": (["gipsokarton", "profil"], ["гипсокартон", "профиль"]),
    "Plitka va kafel": (["kafel", "plitka", "keramogranit"], ["плитка", "кафель", "керамогранит"]),
    "Pol qoplamalari": (["laminat", "linoleum"], ["ламинат", "линолеум"]),
    "Kabel va sim": (["kabel", "elektr sim", "sim"], ["кабель", "провод"]),
    "Elektr jihozlari": (["rozetka", "o'chirgich", "avtomat"], ["розетка", "выключатель", "автомат"]),
    "Santexnika": (["kran", "smesitel", "sharli kran"], ["смеситель", "кран шаровой"]),
    "Asboblar": (["belkurak", "ketmon", "bolg'a", "ruletka"], ["лопата", "кетмень", "молоток"]),
    "Elektr asboblar": (["drel", "perforator", "bolgarka"], ["дрель", "перфоратор", "болгарка"]),
    "Yog'och va plitalar": (["fanera", "dsp", "osb"], ["фанера", "дсп", "плита осб"]),
    "Issiqlik izolyatsiyasi": (["penoplast", "minvata", "uteplitel"], ["пенопласт", "утеплитель"]),
    "Germetik va ko'pik": (["germetik", "montaj ko'pigi", "pena"], ["герметик", "монтажная пена"]),
    "Payvandlash": (["elektrod"], ["электроды", "электрод"]),
    "Sochiluvchan materiallar": (["qum", "shag'al", "ohak"], ["песок", "щебень"]),
    "Devor qoplamalari": (["oboi", "gulqog'oz"], ["обои"]),
    "Tom yopish": (["ruberoid", "profnastil"], ["рубероид", "профнастил"]),
    "Plyonka va lenta": (["plyonka", "skotch"], ["пленка", "скотч"]),
}
_GARBAGE = ["salom qalaysiz", "asdkjh qwezx", "rahmat kerak emas", "алло алло", "bormi", "ммм ну это самое",
            "xo'p mayli", "zzzz qqqq", "ha ha", "ну короче"]
_LOCS = ["Cho'lpondagi do'konda", "Ohangarondagi do'konda", "omborda", "во втором магазине", "на складе", "2-do'konda"]
_COLS_UZ = ["oq", "kulrang", "qizil", "qora", "ko'k", "yashil"]
_COLS_RU = ["белая", "серая", "красная", "черная", "синяя", "зеленая"]


def _typo(r: random.Random, w: str) -> str:
    if len(w) < 5:
        return w
    i = r.randrange(1, len(w) - 1)
    k = r.randrange(3)
    if k == 0:
        return w[:i] + w[i + 1:]
    if k == 1:
        return w[:i] + r.choice("aeiou") + w[i + 1:]
    return w[:i] + w[i + 1] + w[i] + w[i + 2:] if i + 2 <= len(w) else w


def _num_of(size_text) -> int | None:
    import re
    m = re.search(r"\d+", size_text or "")
    return int(m.group(0)) if m else None


def bench_queries(snap: dict, n: int = 200, seed: int = 7) -> list[str]:
    """Aralash so'rovlar (deterministik): uz lotin / ru / uz kirill, so'z bilan son, xato yozuv, rang, filial,
    umumiy so'z, axlat va SKU."""
    r = random.Random(seed)
    prods = [p for p in snap["products"] if p.get("active", True)]
    out: list[str] = []
    while len(out) < n:
        k = r.random()
        if k < 0.05:
            out.append(r.choice(_GARBAGE))
            continue
        p = r.choice(prods)
        if k < 0.08 and p.get("sku"):
            out.append(p["sku"])
            continue
        uz_words, ru_words = _TYPE_WORDS.get(p.get("category"), (["mahsulot"], ["товар"]))
        num = _num_of(p.get("size_text"))
        st = p.get("size_text") or ""
        if k < 0.38:
            q = r.choice(uz_words)
            if num and r.random() < 0.8:
                q += " " + (st if st.startswith("M") else number_to_uzbek(num))
        elif k < 0.62:
            q = r.choice(ru_words)
            if num and r.random() < 0.8:
                q += " " + (st.replace("M", "М") if st.startswith("M") else number_to_russian(num))
        elif k < 0.72:
            q = uz_lat_to_cyr(r.choice(uz_words) + (f" {number_to_uzbek(num)}" if num else ""))
        elif k < 0.82:
            q = _typo(r, r.choice(uz_words + ru_words)) + (f" {num}" if num else "")
        elif k < 0.92:
            if r.random() < 0.5:
                q = f"{r.choice(_LOCS)} {r.choice(_COLS_UZ)} {r.choice(uz_words)} bormi"
            else:
                q = f"у вас есть {r.choice(_COLS_RU)} {r.choice(ru_words)} {r.choice(_LOCS[3:])}"
        else:
            q = r.choice(uz_words + ru_words)
        out.append(q)
    return out


def aniqlik_sorovlari(snap: dict, n: int = 200, seed: int = 13) -> list[tuple[str, dict, bool]]:
    """Aniqlik o'lchovi uchun (so'rov, maqsad mahsulot, o'lcham aytilganmi): mahsulot turi (uz lotin / ru / uz kirill)
    va ko'pincha o'lchami. To'g'ri javob — top-3 da shu toifadagi (o'lcham aytilgan bo'lsa — shu o'lchamdagi) mahsulot.
    bench_queries "nimadir topildimi"ni (qamrov) o'lchaydi, bu esa — to'g'ri topildimi."""
    r = random.Random(seed)
    prods = [p for p in snap["products"] if p.get("active", True) and p.get("category") in _TYPE_WORDS]
    out: list[tuple[str, dict, bool]] = []
    while len(out) < n:
        p = r.choice(prods)
        uz_words, ru_words = _TYPE_WORDS[p["category"]]
        num = _num_of(p.get("size_text"))
        st = p.get("size_text") or ""
        sized = bool(num) and r.random() < 0.7
        k = r.random()
        if k < 0.45:
            q = r.choice(uz_words) + ((" " + (st if st.startswith("M") else number_to_uzbek(num))) if sized else "")
        elif k < 0.85:
            q = r.choice(ru_words) + ((" " + (st.replace("M", "М") if st.startswith("M") else number_to_russian(num)))
                                      if sized else "")
        else:
            q = uz_lat_to_cyr(r.choice(uz_words) + (f" {number_to_uzbek(num)}" if sized else ""))
        out.append((q, p, sized))
    return out
