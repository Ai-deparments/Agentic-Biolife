"""sunop/katalog.py va sunop/katalog_snapshot.py (W2): normallashtirish, sinonimlar, STT xatolari, atributlar,
filial, bo'sh/axlat so'rov, determinizm, oqimlar, snapshot xatolari va kuzatuvchi. Tarmoq yo'q, faqat RAM va vaqtinchalik
fayllar. Benchmark — alohida modul: tests/test_katalog_bench.py."""

import asyncio
import json
import os
import random
import tempfile
import threading
import time

from sunop import katalog
from sunop.katalog import CatalogIndex, extract_attrs, normalize
from sunop import katalog_snapshot as ks
from tests import katalog_fixture as kf

_CACHE: dict = {}


def _small() -> CatalogIndex:
    if "small" not in _CACHE:
        _CACHE["small"] = CatalogIndex.from_snapshot(kf.kichik_katalog())
    return _CACHE["small"]


def _big() -> CatalogIndex:
    if "big" not in _CACHE:
        _CACHE["big"] = CatalogIndex.from_snapshot(kf.generate(5000))
    return _CACHE["big"]


def _top(idx, q, **kw):
    hs = idx.search(q, **kw)
    assert hs, f"natija yo'q: {q!r}"
    return hs[0]


def _ids(hs):
    return [h.product["id"] for h in hs]


def _tmpdir() -> str:
    return tempfile.mkdtemp(prefix="katalog_sinov_")


# ── normalize ──
def test_normalize_kirill_va_apostrof():
    cases = {
        "Труба ПП 20мм белая": "truba pp 20 mm belaya",
        "Қувур ўн икки миллиметр": "quvur 12 mm",
        "ҒИШТ": "g'isht",
        "Шпаклёвка": "shpaklyovka",
        "щебень": "sheben",
        "цемент": "tsement",
        "ЮЖНЫЙ": "yujniy",
        "Ёлка подъезд": "yolka podyezd",
        "елим": "yelim",
        "тоьрт": "4",                               # STT: ў o'rniga "оь"
        "oʻn ikki": "12", "o‘n ikki": "12", "o’n ikki": "12", "o`n ikki": "12", "o´n ikki": "12", "oʼn ikki": "12",
        "gʻisht": "g'isht", "G‘ISHT": "g'isht", "bo`yoq": "bo'yoq",
        "Kraska, (oq)!!! 10-l.": "kraska oq 10 l",
        "": "", "   ": "", "!!! ???": "",
    }
    for src, want in cases.items():
        assert normalize(src) == want, (src, normalize(src), want)
    assert normalize(None) == "" and normalize(123) == ""


def test_normalize_sonlar():
    cases = {
        "armatura o'n ikki": "armatura 12", "on ikki": "12", "yigirma besh": "25", "o'ttiz ikki": "32",
        "besh yuz": "500", "ikki yuz ellik": "250", "ikki ming": "2000", "ming besh yuz": "1500",
        "bir yarim": "1.5", "ikki yarim": "2.5", "2 yarim": "2.5", "yuz o'n": "110",
        "двадцать": "20", "двадцать пять": "25", "двенадцать": "12", "сто десять": "110", "пятьсот": "500",
        "полтора": "1.5", "два с половиной": "2.5", "одна тысяча пятьсот": "1500", "двадцатка": "20",
        "двенадцатая арматура": "12 armatura", "трубу двадцатку": "trubu 20",
        "uchga ikki yarim": "3x2.5", "двадцать на двадцать": "20x20", "20 x 20": "20x20", "3 ga 2.5": "3x2.5",
        "yigirmalik truba": "20 truba", "o'n ikkilik": "12", "ikkinchi do'kon": "2 do'kon", "второй магазин": "2 magazin",
        "o'nta qop": "10 dona qop", "beshta": "5 dona",
        "bir narsa kerak": "bir narsa kerak", "birga": "birga", "один": "odin", "bir metr": "1 m",
        "пятисотка цемент": "500 tsement", "цемент пятисотый": "tsement 500", "кран на пол дюйма": "kran na 1/2 inch",
        "три четверти дюйма": "3/4 inch", "besh yuzlik sement": "500 sement",
    }
    for src, want in cases.items():
        assert normalize(src) == want, (src, normalize(src), want)


def test_normalize_birliklar():
    cases = {
        "20 millimetr": "20 mm", "20мм": "20 mm", "20 мм": "20 mm", "20 millimetrli": "20 mm",
        "5 santimetr": "5 cm", "5 см": "5 cm", "3 metr": "3 m", "3 м": "3 m", "3 метра": "3 m",
        "50 kilogramm": "50 kg", "50кг": "50 kg", "50 kilo": "50 kg", "10 litr": "10 l", "10л": "10 l",
        "12 kvadrat metr": "12 m2", "12 м2": "12 m2", "12 м²": "12 m2", "квадратный метр": "m2", "12 kvadrat": "12 m2",
        "2 kub qum": "2 m3 qum", "3 м3": "3 m3", "kvadrat truba": "kvadrat truba",
        'Кран 1/2"': "kran 1/2 inch", "3/4 дюйма": "3/4 inch", "1 dyuym": "1 inch", "yarim dyuym": "1/2 inch",
        "полдюйма": "1/2 inch", "bir yarim dyuym": "1.5 inch",
        "мешок цемента": "qop tsementa", "рулон": "rulon", "10 шт": "10 dona", "5 qop": "5 qop",
        "M500": "m500", "м500": "m500", "цемент м 500": "tsement m500", "sement em besh yuz": "sement m500",
        "PN 20": "pn20", "кабель 3х2,5": "kabel 3x2.5", "3*2.5": "3x2.5", "2,50": "2.5", "Ø110": "d110",
    }
    for src, want in cases.items():
        assert normalize(src) == want, (src, normalize(src), want)


# ── extract_attrs ──
def test_extract_attrs():
    a = extract_attrs("armatura o'n ikki mm Cho'lpondagi do'konda bormi")
    assert a["size"] == "12 mm" and a["location"] == "hub" and a["color"] is None, a
    a = extract_attrs("Ohangarondagi do'konda oq bo'yoq bormi")
    assert a["location"] == "spoke2" and a["color"] == "oq" and a["size"] is None, a
    assert extract_attrs("белая краска 10 литров во втором магазине") == {
        "size": "10 l", "sizes": ["10 l"], "color": "oq", "brand": None, "location": "spoke2"}
    a = extract_attrs("kabel uchga ikki yarim 50 metr")
    assert a["size"] == "3x2.5" and a["sizes"] == ["3x2.5", "50 m"], a
    assert extract_attrs("sement m500 50 kg")["size"] == "M500"
    assert extract_attrs("цемент пятьсот")["size"] == "500"
    assert extract_attrs("profil 20x20")["size"] == "20x20"
    assert extract_attrs("кран шаровой полдюйма")["size"] == "1/2 inch"
    assert extract_attrs('kran 3/4"')["size"] == "3/4 inch"
    assert extract_attrs("o'nta qop sement")["size"] is None             # soni — o'lcham emas
    for w, c in (("серая", "kulrang"), ("kul rang", "kulrang"), ("чёрный", "qora"), ("синюю", "kok"),
                 ("ko'k", "kok"), ("qizil", "qizil"), ("прозрачный", "shaffof")):
        assert extract_attrs(f"germetik {w}")["color"] == c, (w, extract_attrs(f"germetik {w}"))
    for t, loc in (("omborxonada bormi", "hub"), ("на складе есть", "hub"), ("Чулпон", "hub"), ("1-do'kon", "hub"),
                   ("Amir Temurdagi", "spoke2"), ("Амир Темур", "spoke2"), ("2-do'konda", "spoke2"),
                   ("ikkinchi filialda", "spoke2"), ("Ахангаронский магазин", "spoke2"), ("sement", None)):
        assert extract_attrs(t)["location"] == loc, (t, extract_attrs(t))
    a = extract_attrs("20 мм Kalde труба", brands=["Kalde", "Knauf"])
    assert a["brand"] == "Kalde" and a["size"] == "20 mm", a
    assert extract_attrs("кнауф шпаклевка", brands=["Knauf"])["brand"] == "Knauf"   # kirill yozuv -> brend
    assert extract_attrs("") == {"size": None, "sizes": [], "color": None, "brand": None, "location": None}


# ── sinonimlar ──
def test_sinonim_lugati():
    assert katalog.sinonim_soni() >= 150
    assert len(katalog.SINONIMLAR) >= 60
    assert not katalog._SYN.conflicts, katalog._SYN.conflicts[:5]       # bitta so'z ikki guruhda emas
    g = katalog.sinonimlar("кирпич")
    assert g[0] == "gisht" and "kirpich" in g, g
    assert katalog.sinonimlar("монтажная пена")[0] == "montajkopik"
    assert katalog.sinonimlar("trubalar")[0] == "quvur"                  # qo'shimcha bilan ham
    assert katalog.sinonimlar("qwertyuiop") == ()


def test_sinonim_topadi():
    idx = _small()
    want = {
        "kirpich": "ox:1010", "кирпич": "ox:1010", "g'isht": "ox:1010", "gisht": "ox:1010",
        "yelim plitka": "ox:1027", "клей для плитки": "ox:1027", "pena": "ox:1029", "montaj ko'pigi": "ox:1029",
        "монтажная пена": "ox:1029", "samorez": "ox:1017", "саморез": "ox:1017", "shurup": "ox:1017",
        "кетмень": "ox:1023", "ketmon": "ox:1023", "лопата": "ox:1024", "belkurak": "ox:1024",
        "gvozd": "ox:1016", "гвоздь": "ox:1016", "mix": "ox:1016", "kafel": "ox:1020", "кафель": "ox:1020",
        "GKL": "ox:1019", "гкл": "ox:1019", "gipsokarton": "ox:1019", "semen": "ox:1008", "germetik": "ox:1028",
        "silikon": "ox:1028", "elektrod": "ox:1030", "линолеум": "ox:1031", "penoplast": "ox:1026",
        "uteplitel minvata": "ox:1034", "fanera": "ox:1025", "chelak": "ox:1037", "ведро": "ox:1037",
        "bolg'a": "ox:1039", "молоток": "ox:1039", "gazoblok": "ox:1040", "газобетон": "ox:1040",
        "shpatlevka": "ox:1018", "шпаклёвка": "ox:1018", "smesitel": "ox:1022", "rozetka": "ox:1021",
    }
    for q, pid in want.items():
        assert pid in _ids(idx.search(q)), (q, [(h.product["name"], h.score) for h in idx.search(q)])
    # sim / provod / кабель — kabel
    for q in ("provod", "elektr sim", "кабель", "kabel"):
        assert {"ox:1011", "ox:1012"} <= set(_ids(idx.search(q, limit=5))), q
    # snapshot'dagi aliases va qo'shimcha "synonyms" ham ishlaydi
    snap = kf.kichik_katalog()
    snap["products"][22]["aliases"] = ["chopqi"]
    snap["synonyms"] = {"belkurak": ["qazgich"]}
    idx2 = CatalogIndex.from_snapshot(snap)
    assert _top(idx2, "chopqi").product["id"] == "ox:1023"
    assert _top(idx2, "qazgich").product["id"] == "ox:1024"
    assert not idx.search("qazgich")                                   # umumiy lug'at o'zgarmadi


def test_stt_xatolari():
    idx = _small()
    h = _top(idx, "armatura o'n ikki")
    assert h.product["id"] == "ox:1002" and "size" in h.matched, h
    assert _top(idx, "арматуру двенадцать").product["id"] == "ox:1002"
    assert _top(idx, "armatra 12").product["id"] == "ox:1002"           # xato eshitilgan so'z
    hs = idx.search("труба пп двадцать")
    assert {h.product["id"] for h in hs} == {"ox:1004", "ox:1006"}, _ids(hs)
    h = _top(idx, "sement m500")
    assert h.product["id"] == "ox:1008" and "size" in h.matched
    assert _top(idx, "цемент м500").product["id"] == "ox:1008"
    assert _top(idx, "sement em besh yuz").product["id"] == "ox:1008"
    assert _top(idx, "sement 400").product["id"] == "ox:1009"
    # o'zbekcha kirill so'rov — faqat ruscha nomli mahsulot (ox:1004 da name_uz yo'q)
    hs = idx.search("қувур пп йигирма оқ")
    assert hs[0].product["id"] == "ox:1004" and "color" in hs[0].matched, _ids(hs)
    # ruscha so'rov — o'zbekcha kirill nomli mahsulot (ox:1035)
    assert _top(idx, "канализационная труба 110").product["id"] == "ox:1035"
    assert _top(idx, "kabel uchga ikki yarim").product["id"] == "ox:1011"
    assert _top(idx, "кабель три на полтора").product["id"] == "ox:1012"
    assert _top(idx, "kran yarim dyuym").product["id"] == "ox:1032"
    assert _top(idx, "shpaklevka").product["id"] == "ox:1018"
    assert _top(idx, "linolium").product["id"] == "ox:1031"
    assert _top(idx, "germatik").product["id"] == "ox:1028"


def test_atribut_filtr():
    idx = _small()
    # o'lcham (alohida parametr) — faqat moslari
    hs = idx.search("pp truba", size="25")
    assert _ids(hs) == ["ox:1005"], _ids(hs)
    hs = idx.search("armatura", size="14 mm")
    assert _ids(hs) == ["ox:1003"] and "size" in hs[0].matched
    # yo'q o'lcham — eng yaqinlari, "size" belgisiz (bot "13 yo'q, 12 va 14 bor" deydi)
    hs = idx.search("armatura 13")
    assert set(_ids(hs)) == {"ox:1002", "ox:1003", "ox:1001"} and all("size" not in h.matched for h in hs)
    assert set(_ids(hs[:2])) == {"ox:1002", "ox:1003"}, _ids(hs)          # 12 va 14 — 10 dan oldin
    # rang
    hs = idx.search("pp quvur 20", color="серый")
    assert _ids(hs) == ["ox:1006"] and "color" in hs[0].matched, _ids(hs)
    hs = idx.search("oq bo'yoq")
    assert _ids(hs) == ["ox:1013"], _ids(hs)
    assert _ids(idx.search("белая краска")) == ["ox:1013"]
    hs = idx.search("bo'yoq", limit=5)
    assert len(hs) == 3                                                 # rangsiz so'rov — hammasi
    # brend
    h = _top(idx, "Kalde truba 20")
    assert h.product["id"] == "ox:1004" and "brand" in h.matched
    assert _top(idx, "Pilsa truba 20").product["id"] == "ox:1006"
    # metr (kabel uzunligi) — miqdor: kesim mos kelsa "size" belgisi qoladi
    h = _top(idx, "kabel 3x2.5 50 metr")
    assert h.product["id"] == "ox:1011" and "size" in h.matched, h
    # so'ralgan o'lcham yo'q: o'lchamsiz mahsulot ham, eng yaqin o'lchamli ham qaytadi
    assert {"ox:1022", "ox:1032"} <= set(_ids(idx.search("кран три четверти дюйма")))
    # artikul va shtrix-kod
    assert idx.search("MT-500")[0].matched == ("sku",)
    assert idx.search("4780000000017")[0].product["id"] == "ox:1039"
    # nofaol mahsulot qidiruvda yo'q, get() da bor
    assert "ox:1038" not in _ids(idx.search("truba pp 20 oq", limit=10))
    assert idx.get("ox:1038")["active"] is False


def test_filial():
    idx = _small()
    # ox:1004 (oq) faqat hub'da, ox:1006 (kulrang) faqat spoke2'da
    hs = idx.search("pp truba 20", location="spoke2")
    assert hs[0].product["id"] == "ox:1006" and "location" in hs[0].matched, [(h.product["id"], h.matched) for h in hs]
    hs = idx.search("pp truba 20", location="hub")
    assert hs[0].product["id"] == "ox:1004" and "location" in hs[0].matched
    # matndagi filial so'zi
    hs = idx.search("Ohangarondagi do'konda pp truba 20 bormi")
    assert hs[0].product["id"] == "ox:1006", _ids(hs)
    hs = idx.search("Cho'lpondagi omborda pp truba 20 bormi")
    assert hs[0].product["id"] == "ox:1004", _ids(hs)
    # u yerda tugagan bo'lsa ham o'chirilmaydi (bot boshqa joyni taklif qiladi), lekin "location" belgisi yo'q
    hs = idx.search("Dulux bo'yoq", location="spoke2")
    assert hs and hs[0].product["id"] == "ox:1013" and "location" not in hs[0].matched
    assert hs[0].product["stock"]["hub"] > 0
    # filial so'zi qidiruv so'zi emas: faqat filial — natija yo'q
    assert idx.search("Cho'lpondagi do'kon") == []
    # noma'lum filial kodi — e'tiborsiz
    assert idx.search("pp truba 20", location="mars")
    assert {x["code"] for x in idx.locations()} == {"hub", "spoke2"}


def test_bosh_va_axlat():
    idx = _small()
    for q in ("", "   ", "!!!", "...", "salom", "bormi", "asdkjh qwezx", "zzzz qqqq", "rahmat kerak emas",
              "алло алло", "ну короче", "20 mm", "oq", "M500", "Cho'lpon", None, 12345, ["sement"]):
        assert idx.search(q) == [], (q, idx.search(q))
    assert idx.search("sement", limit=0) == []
    assert idx.search("sement", limit="x")                              # noto'g'ri limit — standart 3
    empty = CatalogIndex.from_snapshot({"version": 1, "products": []})
    assert empty.search("sement") == [] and empty.stats()["products"] == 0 and empty.get("x") is None
    assert CatalogIndex.from_snapshot(None).search("sement") == []


def test_ball_va_determinizm():
    idx = _small()
    for q in ("truba", "bo'yoq", "kabel", "armatura", "sement", "kran"):
        hs = idx.search(q, limit=10)
        assert hs and all(0.0 <= h.score <= 1.0 for h in hs), q
        assert [h.score for h in hs] == sorted((h.score for h in hs), reverse=True)
        assert len(idx.search(q, limit=2)) <= 2
        assert idx.search(q, limit=10) == hs                           # takror — bir xil
    # mahsulotlar tartibi boshqacha bo'lsa ham natija bir xil
    snap = kf.kichik_katalog()
    random.Random(3).shuffle(snap["products"])
    idx2 = CatalogIndex.from_snapshot(snap)
    for q in ("truba 20", "bo'yoq", "kabel", "armatura", "sement", "plitka", "kran"):
        assert _ids(idx.search(q, limit=10)) == _ids(idx2.search(q, limit=10)), q
        assert [h.score for h in idx.search(q, limit=10)] == [h.score for h in idx2.search(q, limit=10)]


def test_get_locations_stats():
    idx = _small()
    p = idx.get("ox:1008")
    assert p["name"].startswith("Цемент М500") and p["price"] == 78000
    assert idx.get("ox:9999") is None and idx.get(None) is None
    st = idx.stats()
    assert st["products"] == 40 and st["active"] == 39 and st["source"] == "fixture"
    assert st["generated_at"] == kf.GENERATED_AT and st["version"] == 1 and st["locations"] == ["hub", "spoke2"]
    locs = idx.locations()
    locs[0]["code"] = "buzildi"                                         # nusxa — indeks o'zgarmaydi
    assert idx.locations()[0]["code"] == "hub"
    # locations bo'lmasa — qoldiq kalitlaridan
    snap = kf.kichik_katalog()
    del snap["locations"]
    assert {x["code"] for x in CatalogIndex.from_snapshot(snap).locations()} == {"hub", "spoke2"}
    assert len(idx) == 39
    assert idx.extract_attrs("knauf gipsokarton")["brand"] == "Knauf"


def test_buzuq_mahsulotlar_va_ixtiyoriy_maydonlar():
    snap = {"version": 1, "products": [
        {"id": "ox:1", "name": "Цемент М500 50кг"},                                # faqat majburiylar
        {"id": "ox:2", "name": "Кирпич", "stock": {"hub": "12", "spoke2": None}, "aliases": "bu ro'yxat emas",
         "price": "abc", "color": 5, "brand": ["x"], "size_text": 20},
        {"id": "ox:1", "name": "takror"}, {"name": "id yo'q"}, {"id": "", "name": "bo'sh id"}, "satr", None, 7,
        {"id": "ox:3"}, {"id": "ox:4", "name": None, "name_uz": "Ketmon"},
        {"id": "ox:5", "name": "Arra", "stock": "yo'q", "active": False},
    ]}
    idx = CatalogIndex.from_snapshot(snap)
    st = idx.stats()
    assert st["products"] == 4 and st["active"] == 3 and st["duplicates"] == 1 and st["skipped"] == 6, st
    assert _top(idx, "sement").product["id"] == "ox:1"
    h = _top(idx, "kirpich", location="hub")
    assert h.product["id"] == "ox:2" and "location" in h.matched
    assert _top(idx, "ketmon").product["id"] == "ox:4"


def test_oqimlar():
    idx = _big()
    qs = kf.bench_queries({"products": idx._prods}, n=120, seed=11)
    want = [_ids(idx.search(q, limit=5)) for q in qs]
    errors: list = []
    got: dict[int, list] = {}

    def worker(k):
        try:
            got[k] = [_ids(idx.search(q, limit=5)) for q in qs]
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    ts = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors, errors
    assert all(v == want for v in got.values())


# ── sintetik katalog ──
def test_fixture_deterministik():
    a, b = kf.generate(300, seed=5), kf.generate(300, seed=5)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert json.dumps(a) != json.dumps(kf.generate(300, seed=6))
    snap = kf.generate(5000)
    ps = snap["products"]
    assert len(ps) == 5000 and len({p["id"] for p in ps}) == 5000 and snap["version"] == 1
    assert {x["code"] for x in snap["locations"]} == {"hub", "spoke2"}
    meter = [p for p in ps if p["sold_by"] == "meter"]
    assert any(p["category"] == "Kabel va sim" for p in meter)
    assert any(p["category"] == "Pol qoplamalari" and "inol" in p["name"] for p in meter)
    assert {"piece", "pack", "weight", "meter"} <= {p["sold_by"] for p in ps}
    assert {"dona", "metr", "kg", "qop", "m2", "rulon"} <= {p["unit"] for p in ps}
    assert all(set(p["stock"]) <= {"hub", "spoke2"} for p in ps)
    assert any(p["stock"].get("spoke2") == 0 for p in ps) and any("spoke2" not in p["stock"] for p in ps)
    assert any(not p["active"] for p in ps)
    assert any(p.get("name_uz") is None and p.get("name_ru") is None for p in ps)              # faqat ruscha nom
    assert any(any("Ѐ" <= ch <= "ӿ" for ch in p["name"]) and p.get("name_uz") is None for p in ps)
    assert any("barcode" not in p for p in ps)                                                 # ixtiyoriy maydon yo'q
    # langar mahsulotlar har doim bor
    assert ps[1]["name"].startswith("Арматура А500С 12мм") and ps[1]["name_uz"] is None
    assert len(kf.bench_queries(snap, n=200)) == 200


def test_fixture_qidiruv_5000():
    idx = _big()

    def has_size(p, num):
        return str(num) in (p.get("size_text") or "") or f"{num}мм" in p["name"] or f" {num} " in f" {p['name']} "

    h = _top(idx, "armatura o'n ikki")
    assert h.product["category"] == "Armatura va metall" and has_size(h.product, 12) and "size" in h.matched, h
    h = _top(idx, "труба пп двадцать")
    assert h.product["category"] == "Quvurlar" and h.product["size_text"] == "20 mm", h.product
    h = _top(idx, "sement m500")
    assert h.product["category"].startswith("Sement") and h.product["size_text"] == "M500", h.product
    h = _top(idx, "арматура 14 мм")
    assert h.product["category"] == "Armatura va metall" and h.product["size_text"] == "14 mm"
    h = _top(idx, "кабель ввгнг три на два с половиной")
    assert h.product["category"] == "Kabel va sim" and h.product["size_text"] == "3x2.5", h.product
    h = _top(idx, "қувур пп йигирма беш")
    assert h.product["category"] == "Quvurlar" and h.product["size_text"] == "25 mm", h.product
    for q, cat in (("ketmon", "Asboblar"), ("kafel", "Plitka va kafel"), ("laminat", "Pol qoplamalari"),
                   ("montaj ko'pigi", "Germetik va ko'pik"), ("gipsokarton", "Gipsokarton va profil"),
                   ("perforator", "Elektr asboblar"), ("rozetka", "Elektr jihozlari"), ("elektrod", "Payvandlash"),
                   ("shpaklyovka", "Sement va quruq aralashmalar"), ("kirpich", "G'isht va bloklar")):
        h = _top(idx, q)
        assert h.product["category"] == cat, (q, h.product["name"], h.product["category"])
    hs = idx.search("Ohangarondagi do'konda oq bo'yoq bormi", limit=3)
    assert hs and all(h.product["category"] == "Bo'yoqlar" for h in hs)
    assert all(h.product["stock"].get("spoke2", 0) > 0 and h.product["color"] == "oq" for h in hs), \
        [(h.product["name"], h.product["stock"], h.matched) for h in hs]
    assert idx.search("asdkjh qwezx") == [] and idx.search("salom qalaysiz") == []


# ── snapshot fayli ──
def test_snapshot_load_xatolar():
    d = _tmpdir()
    good = os.path.join(d, "katalog.json")
    kf.write(good, kf.kichik_katalog())
    idx = ks.load(good)
    assert isinstance(idx, CatalogIndex) and idx.stats()["products"] == 40
    assert _top(idx, "sement m500").product["id"] == "ox:1008"

    def bad(name, content: bytes | str):
        p = os.path.join(d, name)
        with open(p, "wb") as f:
            f.write(content.encode("utf-8") if isinstance(content, str) else content)
        return p

    assert ks.load(os.path.join(d, "yoq.json")) is None
    assert ks.load(bad("buzuq.json", '{"version": 1, "products": [{"id": "ox:1", "name": "x"}')) is None
    assert ks.load(bad("bosh.json", "")) is None
    assert ks.load(bad("v2.json", json.dumps({"version": 2, "products": []}))) is None
    assert ks.load(bad("v_str.json", json.dumps({"version": "1", "products": []}))) is None
    assert ks.load(bad("v_yoq.json", json.dumps({"products": []}))) is None
    assert ks.load(bad("v_true.json", json.dumps({"version": True, "products": []}))) is None
    assert ks.load(bad("prod.json", json.dumps({"version": 1, "products": {"a": 1}}))) is None
    assert ks.load(bad("loc.json", json.dumps({"version": 1, "products": [], "locations": "hub"}))) is None
    assert ks.load(bad("list.json", "[1, 2, 3]")) is None
    assert ks.load(bad("binar.json", b"\xff\xfe\x00garbage")) is None
    assert ks.load(bad("ortiqcha.json", '{"version": 1, "products": []} []')) is None
    assert ks.load(d) is None                                           # papka
    assert ks.load(None) is None and ks.read_snapshot(None) is None
    assert ks.KatalogStore().load_now(None) is False
    # BOM, ixtiyoriy maydonlarsiz, "products" oxirida — ishlaydi
    p = bad("bom.json", "﻿" + json.dumps({"products": [{"id": "ox:7", "name": "Кетмень"}], "version": 1}))
    idx = ks.load(p)
    assert idx is not None and _top(idx, "ketmon").product["id"] == "ox:7" and idx.stats()["generated_at"] is None


def test_json_oqi_json_loads_bilan_bir_xil():
    snap = kf.generate(400, seed=9)
    for text in (json.dumps(snap, ensure_ascii=False), json.dumps(snap, indent=2), json.dumps(snap, separators=(",", ":")),
                 '{ "version" : 1 , "products" : [ ] }', '{}', '{"products": [1, "a", null, {"x": [1, 2]}], "a": {"products": 5}}'):
        assert ks._json_oqi(text) == json.loads(text)
    for text in ('{"version": 1,}', '{"products": [1,]}', '{"a" 1}', '{"products": [1 2]}', "{", '{"a": 1} x'):
        try:
            ks._json_oqi(text)
        except ValueError:
            pass
        else:
            raise AssertionError(text)


def test_store_kuzatuvchi():
    d = _tmpdir()
    path = os.path.join(d, "katalog.json")
    alerts: list = []
    store = ks.KatalogStore(alert=lambda kind, text, level, data: alerts.append((kind, level)))

    def bump(p):                       # mtime aniq o'zgarsin (fayl tizimi aniqligi)
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

    async def run():
        assert store.current() is None
        # fayl yo'q — crit alert, indeks yo'q
        task = await store.start_watch(path, interval=0.02)
        assert store.current() is None and alerts[-1] == ("katalog_yoq", "crit")
        snap = kf.kichik_katalog()
        kf.write(path, snap)
        for _ in range(200):
            if store.current() is not None:
                break
            await asyncio.sleep(0.01)
        first = store.current()
        assert first is not None and first.stats()["products"] == 40
        # yangi snapshot — fonda qayta quriladi va almashtiriladi
        snap["products"].append(dict(snap["products"][0], id="ox:2001", name="Арматура А500С 16мм 11.7м",
                                     name_uz=None, size_text="16 mm"))
        kf.write(path, snap)
        bump(path)
        for _ in range(200):
            if store.current() is not first:
                break
            await asyncio.sleep(0.01)
        second = store.current()
        assert second is not first and second.get("ox:2001") is not None
        assert _top(second, "armatura 16").product["id"] == "ox:2001"
        assert first.get("ox:2001") is None                           # eski indeks o'zgarmagan
        # buzuq fayl — eski indeks qoladi, warn alert; takror tekshiruvda qayta urinmaydi
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"version": 1, "products": [')
        bump(path)
        for _ in range(200):
            if any(k == "katalog_yangilanmadi" for k, _ in alerts):
                break
            await asyncio.sleep(0.01)
        assert store.current() is second and ("katalog_yangilanmadi", "warn") in alerts
        n_alerts = len(alerts)
        await asyncio.sleep(0.1)
        assert len(alerts) == n_alerts
        # keskin qisqargan katalog — almashtirilmaydi
        tiny = kf.kichik_katalog()
        tiny["products"] = tiny["products"][:5]
        kf.write(path, tiny)
        bump(path)
        for _ in range(200):
            if any(k == "katalog_qisqardi" for k, _ in alerts):
                break
            await asyncio.sleep(0.01)
        assert store.current() is second
        # tuzalgan fayl — almashtiriladi va "ok" alert
        kf.write(path, snap)
        bump(path)
        for _ in range(200):
            if store.current() is not second:
                break
            await asyncio.sleep(0.01)
        assert store.current() is not second and ("katalog_tiklandi", "ok") in alerts
        # qo'ng'iroq yo'li: kuzatuvchi ishlayotganda event loop bloklanmaydi
        t0 = time.perf_counter()
        await asyncio.sleep(0)
        assert time.perf_counter() - t0 < 0.5
        assert not task.done()
        await store.stop()
        assert task.done()

    asyncio.run(run())
    # load_now (sinxron) va check_now
    s2 = ks.KatalogStore()
    assert s2.load_now(path) and s2.current().get("ox:2001") is not None
    assert asyncio.run(s2.check_now()) is False                       # o'zgarmagan
    assert ks.KatalogStore().load_now(os.path.join(d, "yoq.json")) is False


def test_store_standart_alert_xavfsiz():
    """alert berilmasa sunop.alert ishlatiladi (sinovda Telegram yo'q — faqat events.jsonl); istisno chiqmaydi."""
    from sunop import alert
    d = _tmpdir()
    path = os.path.join(d, "katalog.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write("buzuq")
    orig = alert.tg_configured
    alert.tg_configured = lambda: False                # OS muhitida token bo'lsa ham Telegram'ga urinmasin
    try:
        store = ks.KatalogStore()
        assert store.load_now(path) is False and store.current() is None
    finally:
        alert.tg_configured = orig


def test_store_qisqarish_tasdiqlansa_qabul():
    """Keskin qisqargan snapshot birinchi marta rad etiladi; keyingi (yangi) snapshot ham shu hajmda bo'lsa — sync
    qisqarishni tasdiqlagan (--force): qabul qilinadi. Aks holda qolgan mahsulotlar narxi restartgacha eskirardi."""
    d = _tmpdir()
    path = os.path.join(d, "katalog.json")
    alerts: list = []
    store = ks.KatalogStore(alert=lambda kind, text, level, data: alerts.append((kind, level, text)))
    snap = kf.kichik_katalog()
    kf.write(path, snap)
    assert store.load_now(path)
    full = store.current()

    def bump(p):
        st = os.stat(p)
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

    tiny = kf.kichik_katalog()
    tiny["products"] = tiny["products"][:5]
    kf.write(path, tiny)
    bump(path)
    assert asyncio.run(store.check_now()) is False and store.current() is full
    assert alerts[-1][0] == "katalog_qisqardi" and "qayta ishga tushiring" in alerts[-1][2]
    assert asyncio.run(store.check_now()) is False                  # o'sha fayl — qayta urinmaydi
    tiny["products"][0] = dict(tiny["products"][0], price=12345)   # sync yana yozdi (yangi narx, o'sha hajm)
    kf.write(path, tiny)
    bump(path)
    bump(path)
    assert asyncio.run(store.check_now()) is True
    cur = store.current()
    assert cur is not full and cur.stats()["products"] == 5
    assert ("katalog_qisqardi_qabul", "warn") in [(k, lvl) for k, lvl, _ in alerts], alerts
    assert cur.get(tiny["products"][0]["id"])["price"] == 12345
