"""Katalog qidiruvi benchmarki (QURILISH_REJASI.md §2): search p95 <= 5 ms (5000 mahsulot) va <= 15 ms (50 000).

Sintetik katalog (tests/katalog_fixture.py) quriladi, 100 ta boshqa so'rov bilan isitiladi, so'z keshi tozalanadi
(sovuq holat), keyin 200 ta aralash so'rov (uz/ru/kirill, so'z bilan son, xato yozuv, rang, filial, axlat, SKU)
o'lchanadi. Zaxira: p95 maqsadning 80 % idan oshmasligi kerak (shu mashinada ham, sekinroq serverda ham bemalol
o'tishi uchun). Bir martalik shovqin (boshqa jarayon CPU olgan) uchun bitta qayta o'lchash. Raqamlar chop etiladi.

"topildi" — qamrov (natija bo'shmi), sifat emas. Sifat alohida (kf.aniqlik_sorovlari: maqsad mahsulot ma'lum):
  aniqlik  — top-3 da maqsad toifasidagi mahsulot bor (>= 90 %);
  yolg'on  — o'lcham aytilgan, top-1 "size" belgisi bilan (bot "shu o'lcham bor" deydi), lekin unda o'sha son yo'q
             (0 ta: bot noto'g'ri o'lchamni so'ralgan deb aytmasligi kerak).
"""

import gc
import re
import time

from sunop.katalog import CatalogIndex
from tests import katalog_fixture as kf

ZAXIRA = 0.8                         # p95 <= maqsad * ZAXIRA
QUERIES = 200


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(q * len(xs))) - 1))]


def _measure(n: int, target_ms: float) -> dict:
    t0 = time.perf_counter()
    snap = kf.generate(n)
    t1 = time.perf_counter()
    idx = CatalogIndex.from_snapshot(snap)
    t2 = time.perf_counter()
    warm = kf.bench_queries(snap, 100, seed=1)
    qs = kf.bench_queries(snap, QUERIES, seed=7)
    for q in warm:
        idx.search(q)
    res = {}
    for attempt in (1, 2):
        idx._cache_clear()
        gc.collect()
        gc.disable()
        try:
            times, found = [], 0
            for q in qs:
                s = time.perf_counter()
                hs = idx.search(q)
                times.append((time.perf_counter() - s) * 1000)
                found += bool(hs)
        finally:
            gc.enable()
        res = {"n": n, "p50": _pct(times, 0.50), "p95": _pct(times, 0.95), "p99": _pct(times, 0.99),
               "max": max(times), "found": found, "gen_s": t1 - t0, "build_s": t2 - t1,
               "tokens": idx.stats()["tokens"], "attempt": attempt}
        print(f"  [BENCH] {n} mahsulot: p50 {res['p50']:.2f} ms, p95 {res['p95']:.2f} ms, p99 {res['p99']:.2f} ms, "
              f"max {res['max']:.2f} ms | maqsad p95 <= {target_ms} ms (zaxira bilan {target_ms * ZAXIRA:.1f}) | "
              f"topildi {found}/{len(qs)} | qurish {res['build_s']:.2f} s, lug'at {res['tokens']} ({attempt}-o'lchash)",
              flush=True)
        if res["p95"] <= target_ms * ZAXIRA:
            break
    res.update(_aniqlik(idx, snap))
    print(f"  [BENCH] {n} mahsulot sifati: toifa to'g'ri {res['aniq']}/{res['jami']}, o'lcham aytilgan "
          f"{res['olchamli']} (mos {res['olcham_mos']}, yolg'on {res['yolgon']})", flush=True)
    return res


def _aniqlik(idx, snap) -> dict:
    aniq = olchamli = mos = yolgon = 0
    qs = kf.aniqlik_sorovlari(snap, QUERIES)
    for q, p, sized in qs:
        hs = idx.search(q)
        aniq += any(h.product.get("category") == p["category"] for h in hs)
        if sized and hs and "size" in (hs[0].matched or ()):
            olchamli += 1
            top = hs[0].product
            text = f"{top.get('size_text') or ''} {top.get('name_uz') or top.get('name') or ''}"
            if re.search(rf"(?<![\d.]){kf._num_of(p.get('size_text'))}(?!\d)", text):
                mos += 1
            else:
                yolgon += 1
        elif sized:
            olchamli += 1
    return {"aniq": aniq, "jami": len(qs), "olchamli": olchamli, "olcham_mos": mos, "yolgon": yolgon}


def test_bench_5000():
    r = _measure(5000, 5.0)
    assert r["p95"] <= 5.0 * ZAXIRA, r
    assert r["found"] >= QUERIES * 0.85, r                     # qamrov: so'rovlarning ko'pchiligi natija beradi
    assert r["aniq"] >= r["jami"] * 0.9 and r["yolgon"] == 0, r   # sifat: to'g'ri toifa, yolg'on o'lcham yo'q
    assert r["build_s"] < 10, r


def test_bench_50000():
    r = _measure(50000, 15.0)
    assert r["p95"] <= 15.0 * ZAXIRA, r
    assert r["found"] >= QUERIES * 0.85, r
    assert r["aniq"] >= r["jami"] * 0.9 and r["yolgon"] == 0, r
    assert r["build_s"] < 60, r
