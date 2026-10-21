"""
Katalog qidiruvi benchmarki va qo'lda tekshirish (dasturchi uchun; botga kirmaydi, tarmoqqa chiqmaydi).

  python tools_dev/katalog_bench.py                          5000 va 50 000 sintetik katalog: qurish, p50/p95/p99
  python tools_dev/katalog_bench.py --n 5000 --korsat 20     + 20 ta so'rov va topilgan mahsulotlar
  python tools_dev/katalog_bench.py --q "armatura o'n ikki" --q "труба пп двадцать"
  python tools_dev/katalog_bench.py --snapshot data/katalog.json      haqiqiy snapshot (faqat o'qiladi)
  python tools_dev/katalog_bench.py --n 50000 --loop         fonda qayta qurishda event loop kechikishi
  python tools_dev/katalog_bench.py --n 5000 --yoz _sinov/katalog_5000.json    sintetik snapshot faylga

Maqsad (QURILISH_REJASI.md §2): 5000 da p95 <= 5 ms, 50 000 da <= 15 ms. Chiqish kodi 1 — maqsaddan oshdi.
"""

import argparse
import asyncio
import gc
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sunop import katalog_snapshot as ks  # noqa: E402
from sunop.katalog import CatalogIndex  # noqa: E402
from tests import katalog_fixture as kf  # noqa: E402

def _target(n: int) -> float:
    return 5.0 if n <= 5000 else 15.0 if n <= 50000 else 15.0 * n / 50000


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(q * len(xs))) - 1))]


def measure(idx: CatalogIndex, queries: list[str], warm: list[str]) -> dict:
    for q in warm:
        idx.search(q)
    idx._cache_clear()
    gc.collect()
    gc.disable()
    try:
        times, found = [], 0
        for q in queries:
            s = time.perf_counter()
            hs = idx.search(q)
            times.append((time.perf_counter() - s) * 1000)
            found += bool(hs)
    finally:
        gc.enable()
    return {"p50": _pct(times, 0.5), "p95": _pct(times, 0.95), "p99": _pct(times, 0.99), "max": max(times),
            "found": found, "n_q": len(queries)}


def show(idx: CatalogIndex, queries: list[str]) -> None:
    for q in queries:
        hs = idx.search(q)
        print(f"  {q!r}")
        if not hs:
            print("      — topilmadi")
        for h in hs:
            p = h.product
            st = ", ".join(f"{k}:{v}" for k, v in (p.get("stock") or {}).items())
            print(f"      {h.score:.3f}  {p.get('id')}  {str(p.get('name'))[:60]}  | {p.get('price')} {p.get('currency') or ''}"
                  f" | {st} | {','.join(h.matched)}")


async def loop_lag(path: str) -> None:
    """Fonda yuklash/almashtirish paytida event loop qancha kechikadi (ovoz oqimi uchun muhim)."""
    store = ks.KatalogStore(alert=lambda *a: None)
    for label in ("birinchi yuklash", "almashtirish"):
        lags: list[float] = []
        stop = False

        async def ticker():
            while not stop:
                t = time.perf_counter()
                await asyncio.sleep(0.02)
                lags.append((time.perf_counter() - t - 0.02) * 1000)

        tk = asyncio.create_task(ticker())
        await asyncio.sleep(0.2)
        base = sorted(lags)
        t0 = time.perf_counter()
        if label == "birinchi yuklash":
            await store.start_watch(path, interval=3600)
        else:
            st = os.stat(path)
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
            await store.check_now()
        dt = time.perf_counter() - t0
        await asyncio.sleep(0.2)
        stop = True
        await tk
        busy = sorted(lags[len(base):]) or [0.0]
        print(f"  {label}: {dt:.2f} s | loop kechikishi (20 ms uyqu ustiga): tinch p50 {_pct(base, 0.5):.1f} ms, "
              f"qurish paytida p50 {_pct(busy, 0.5):.1f} / p95 {_pct(busy, 0.95):.1f} / max {busy[-1]:.1f} ms")
    await store.stop()


def main() -> int:
    ap = argparse.ArgumentParser(description="Katalog qidiruvi benchmarki")
    ap.add_argument("--n", type=int, nargs="*", default=None, help="sintetik katalog hajmi (standart: 5000 50000)")
    ap.add_argument("--seed", type=int, default=20261016)
    ap.add_argument("--queries", type=int, default=200)
    ap.add_argument("--snapshot", help="haqiqiy snapshot fayli (faqat o'qiladi)")
    ap.add_argument("--q", action="append", default=[], help="shu so'rov natijalarini ko'rsatish (bir necha marta)")
    ap.add_argument("--korsat", type=int, default=0, help="nechta benchmark so'rovini natijasi bilan ko'rsatish")
    ap.add_argument("--loop", action="store_true", help="fonda qayta qurishda event loop kechikishini o'lchash")
    ap.add_argument("--yoz", help="birinchi --n sintetik snapshot'ni shu faylga yozish (bor faylni almashtirmaydi)")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    rc = 0
    if a.snapshot:
        t0 = time.perf_counter()
        idx = ks.load(a.snapshot)
        if idx is None:
            print(f"  ❌ snapshot o'qilmadi: {a.snapshot}")
            return 1
        st = idx.stats()
        print(f"  snapshot: {st['products']} mahsulot ({st['active']} faol), {st['source']}, {st['generated_at']}, "
              f"yuklash+qurish {time.perf_counter() - t0:.2f} s, lug'at {st['tokens']}")
        snap = {"products": idx._prods}
        r = measure(idx, kf.bench_queries(snap, a.queries, seed=7), kf.bench_queries(snap, 100, seed=1))
        print(f"  p50 {r['p50']:.2f} ms  p95 {r['p95']:.2f} ms  p99 {r['p99']:.2f} ms  max {r['max']:.2f} ms  "
              f"topildi {r['found']}/{r['n_q']}")
        rc |= int(r["p95"] > _target(st["active"]))
        show(idx, a.q + kf.bench_queries(snap, a.korsat, seed=3))
        return rc

    sizes = a.n or [5000, 50000]
    for i, n in enumerate(sizes):
        t0 = time.perf_counter()
        snap = kf.generate(n, seed=a.seed)
        t1 = time.perf_counter()
        idx = CatalogIndex.from_snapshot(snap)
        t2 = time.perf_counter()
        r = measure(idx, kf.bench_queries(snap, a.queries, seed=7), kf.bench_queries(snap, 100, seed=1))
        tgt = _target(n)
        ok = r["p95"] <= tgt
        rc |= int(not ok)
        print(f"  {'✅' if ok else '❌'} {n} mahsulot: yaratish {t1 - t0:.2f} s, qurish {t2 - t1:.2f} s, "
              f"lug'at {idx.stats()['tokens']} | p50 {r['p50']:.2f}  p95 {r['p95']:.2f}  p99 {r['p99']:.2f}  "
              f"max {r['max']:.2f} ms (maqsad p95 <= {tgt:g}) | topildi {r['found']}/{r['n_q']}")
        if i == 0:
            show(idx, a.q + kf.bench_queries(snap, a.korsat, seed=3))
            if a.yoz:
                if os.path.exists(a.yoz):
                    print(f"  ⚠️ {a.yoz} bor — almashtirilmadi")
                else:
                    kf.write(a.yoz, snap)
                    print(f"  yozildi: {a.yoz}")
        if a.loop:
            path = os.path.join(tempfile.mkdtemp(prefix="katalog_bench_"), "katalog.json")
            kf.write(path, snap)
            asyncio.run(loop_lag(path))
    return rc


if __name__ == "__main__":
    sys.exit(main())
