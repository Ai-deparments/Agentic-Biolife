"""
Mahsulot tarkibini ishlab chiqaruvchi saytlaridan yig'ish va tasdiqlash (KATALOG_ARXITEKTURA.md §6).
Qo'ng'iroq yo'lida ishlamaydi: tunda taymer (02:00-05:00) yoki qo'lda. Bot faqat tasdiqlangan faktni aytadi.

    python specs_run.py manbalar                    # specs/manbalar.toml tekshiruvi va ro'yxat
    python specs_run.py yigish --dry-run            # reja: nima yig'iladi (tarmoqqa chiqmaydi, hech narsa yozmaydi)
    python specs_run.py yigish                      # vaqti kelgan (refresh_days) yoqilgan manbalar
    python specs_run.py yigish --manba ID --majburiy [--max-sahifa 20]
    python specs_run.py ajrat sahifa.html --url https://... [--parser table]   # oflayn: ajratish + bog'lash
    python specs_run.py navbat [--holat pending] [--limit 20]
    python specs_run.py tasdiqla ID --kim ISM [--mahsulot ox:1 ox:2] [--maydon tarkib material]
    python specs_run.py rad ID --kim ISM [--izoh "noto'g'ri mahsulot"]
    python specs_run.py qolda fayl.csv --kim ISM [--dry-run]   # ketmon, belkurak ... (namuna: specs/qolda_namuna.csv)
    python specs_run.py snapshot                    # tasdiqlangan faktlar bilan data/katalog.json qayta quriladi
    python specs_run.py holat

Chiqish kodi: 0 — hammasi yaxshi; 1 — xato (manba muvaffaqiyatsiz, navbat/fayl xatosi) — taymer OnFailure= alert
beradi (POYDEVOR 7-oltin qoida). Sir (.env) chop etilmaydi.
"""

import argparse
import asyncio
import json
import logging
import os
import sys

if os.getenv("SUN_ENV_YUKLAMA", "1") != "0":
    try:
        import sunop.config  # noqa: F401  — .env (DATABASE_URL, SPECS_KONTAKT, ALERT_*) Sun uslubida yuklanadi
    except Exception:
        pass

from specs import manbalar as M
from specs.crawl import crawl_source, plan
from specs.extract import extract
from specs.fetch import Fetcher
from specs.manual import import_csv
from specs.match import CatalogMatcher
from specs.store import (StoreError, _FileLock, data_dir, open_store, read_state_file, rebuild_snapshot,
                         snapshot_path)

log = logging.getLogger("specs_run")
RUN_LOCK_STALE_SECS = 4 * 3600


def _alert(kind: str, data: dict, level: str = "info", text: str = "") -> None:
    """sunop.alert (bo'lsa): hodisa jsonl ga, warn/crit Telegram'ga. Hech qachon xato ko'tarmaydi."""
    try:
        from sunop import alert
        alert.event(kind, data, level=level, text=text)
    except Exception:
        pass


def load_matcher(path: str | None = None) -> tuple[CatalogMatcher, str]:
    path = path or snapshot_path()
    try:
        with open(path, encoding="utf-8") as f:
            snap = json.load(f)
    except FileNotFoundError:
        return CatalogMatcher([]), f"katalog snapshot yo'q: {path} (avval sync_ox) — hech narsa bog'lanmaydi"
    except (OSError, ValueError) as e:
        return CatalogMatcher([]), f"katalog snapshot o'qilmadi: {e}"
    m = CatalogMatcher.from_snapshot(snap)
    return m, f"katalog: {len(m.products)} ta mahsulot ({snap.get('generated_at', '?')})"


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


# ── buyruqlar ────────────────────────────────────────────────────────────────────────────────────────────────────────
def cmd_manbalar(args) -> int:
    cfg = M.load(args.manbalar)
    print(f"  {cfg.path}: {len(cfg.sources)} ta manba, kontakt {'bor' if cfg.kontakt_ok else 'YOQ (namuna)'}")
    for s in cfg.sources:
        flags = ["yoqilgan" if s.enabled else "o'chiq", "NAMUNA" if s.placeholder else "",
                 "avto-tasdiq" if s.auto_approve else ""]
        print(f"  - {s.id:<20} {s.parser:<8} har {s.refresh_days} kun, {s.delay_secs:g} s, ≤{s.max_pages} sahifa  "
              f"{' '.join(f for f in flags if f)}  {s.base_url}")
        for w in s.warnings:
            print(f"      ⚠ {w}")
    return 0


def _selected(cfg: M.Config, ids: list[str] | None) -> list[M.Source]:
    if not ids:
        return list(cfg.sources)
    out = []
    for i in ids:
        s = cfg.get(i)
        if s is None:
            raise M.ManbaError(f"manba topilmadi: {i}")
        out.append(s)
    return out


def cmd_yigish(args) -> int:
    cfg = M.load(args.manbalar)
    sources = _selected(cfg, args.manba)
    if args.dry_run:
        state = read_state_file().get("sources", {})
        print("  DRY-RUN: tarmoqqa chiqilmaydi, hech narsa yozilmaydi")
        for s in sources:
            p = plan(s)
            last_ok = (state.get(s.id) or {}).get("last_ok")
            p["vaqti_keldi"] = M.due(s, last_ok)
            p["last_ok"] = last_ok
            if not s.enabled:
                p["holat"] = "o'chiq (enabled = false) — yig'ilmaydi"
            elif s.placeholder:
                p["holat"] = "namuna manzil — yig'ilmaydi"
            elif not p["vaqti_keldi"] and not args.majburiy:
                p["holat"] = f"vaqti kelmagan (har {s.refresh_days} kun)"
            else:
                p["holat"] = "yig'iladi"
            _print(p)
        if not cfg.kontakt_ok:
            print("  ⚠ [umumiy] kontakt (yoki SPECS_KONTAKT) namuna — haqiqiy yig'ish ishga tushmaydi")
        return 0
    if not cfg.kontakt_ok:
        print("  ❌ kontakt sozlanmagan: specs/manbalar.toml [umumiy] kontakt yoki .env SPECS_KONTAKT "
              "(sayt egasi kim yig'ayotganini bilsin)")
        return 1
    lock = _FileLock(os.path.join(data_dir(), "specs_run.lock"), timeout=1.0, stale=RUN_LOCK_STALE_SECS)
    try:
        lock.acquire()
    except StoreError:
        print("  ❌ boshqa yig'ish ishlab turibdi (data/specs_run.lock)")
        return 1
    try:
        return asyncio.run(_yigish(cfg, sources, args))
    finally:
        lock.release()


async def _yigish(cfg: M.Config, sources: list[M.Source], args) -> int:
    store = await asyncio.to_thread(open_store)
    try:
        promoted = await asyncio.to_thread(store.promote_approved)
        matcher, info = await asyncio.to_thread(load_matcher)
        print(f"  ombor: {store.kind}; {info}")
        failed, changed = 0, bool(promoted)
        for s in sources:
            if not s.enabled or s.placeholder:
                print(f"  - {s.id}: o'tkazildi ({'namuna' if s.placeholder else 'enabled = false'})")
                continue
            last_ok = (await asyncio.to_thread(store.source_get, s.id)).get("last_ok")
            if not args.majburiy and not M.due(s, last_ok):
                print(f"  - {s.id}: vaqti kelmagan (oxirgi muvaffaqiyat {last_ok})")
                continue
            async with Fetcher(kontakt=cfg.kontakt, max_bytes=cfg.max_bytes, timeout=cfg.timeout_secs,
                               max_redirects=cfg.max_redirects) as fetcher:
                rep = await crawl_source(s, store, matcher, fetcher, max_pages=args.max_sahifa)
            changed = changed or rep.snapshot_changed
            d = rep.to_dict()
            print(f"  {'✅' if rep.ok else '❌'} {s.id}: sahifa {rep.pages} (olingan {rep.fetched}, 304 "
                  f"{rep.not_modified}, xato {rep.errors}), mahsulot {rep.items}, navbatga {rep.queued}, "
                  f"avto {rep.auto_approved}, bog'lanmagan {rep.unmatched}, eskirgan {rep.stale_facts}"
                  f"{'  — ' + rep.error if rep.error else ''}")
            if rep.ok:
                _alert("specs_manba_ok", d)
            else:
                failed += 1
                _alert("specs_manba_xato", d, level="warn", text=f"Tarkib yig'ish: {s.id} — {rep.error}")
        if changed:
            ok, msg = await asyncio.to_thread(rebuild_snapshot, store)
            print(f"  snapshot: {'yangilandi ' if ok else 'yangilanmadi: '}{msg}")
        return 1 if failed else 0
    finally:
        store.close()


def cmd_ajrat(args) -> int:
    with open(args.fayl, "rb") as f:
        raw = f.read()
    from specs.fetch import decode_html
    page = extract(decode_html(raw), args.url, args.parser, args.til)
    matcher, info = load_matcher(args.katalog)
    print(f"  {info}; mahsulot: {len(page.items)}, havola: {len(page.links)}, hujjat: {len(page.datasheets)}")
    for it in page.items:
        d = it.to_dict()
        m = matcher.match(it)
        d["bog'lash"] = {"ambiguous": m.ambiguous, "nomzodlar": [c.to_dict() for c in m.candidates]}
        _print(d)
    return 0


def cmd_navbat(args) -> int:
    store = open_store()
    try:
        items = store.queue_list(args.holat if args.holat != "hammasi" else None, args.limit)
    finally:
        store.close()
    print(f"  navbat ({args.holat}): {len(items)}")
    for it in items:
        ext = it.get("extracted") or {}
        fields = ", ".join(f"{k}={(v.get('value') or '')[:40]}" for k, v in (ext.get("fields") or {}).items())
        print(f"  #{it['id']} {it.get('confidence') or 0:.2f} {it.get('product_id')} «{it.get('product_name', '')}» "
              f"<- «{ext.get('name', '')}» [{', '.join(it.get('reasons') or [])}]\n"
              f"      {it.get('url')}\n      {fields}")
    return 0


def cmd_tasdiqla(args) -> int:
    store = open_store()
    try:
        n = store.approve(args.id, by=args.kim, product_ids=args.mahsulot or None, fields=args.maydon or None,
                          publish=False)
        print(f"  ✅ #{args.id}: {n} ta fakt tasdiqlandi ({args.kim})")
        ok, msg = rebuild_snapshot(store)
        print(f"  snapshot: {'yangilandi ' if ok else 'yangilanmadi: '}{msg}")
    finally:
        store.close()
    return 0


def cmd_rad(args) -> int:
    store = open_store()
    try:
        ok = store.reject(args.id, by=args.kim, note=args.izoh or "")
    finally:
        store.close()
    print(f"  {'✅ rad etildi' if ok else '❌ topilmadi yoki pending emas'}: #{args.id}")
    return 0 if ok else 1


def cmd_qolda(args) -> int:
    matcher, info = load_matcher(args.katalog)
    store = None if args.dry_run else open_store()
    try:
        from specs.store import JsonSpecStore
        rep = import_csv(args.fayl, store or JsonSpecStore(), matcher, by=args.kim, dry_run=args.dry_run)
        print(f"  {info}\n  qatorlar: {rep.rows}, yozildi: {rep.written}{' (DRY-RUN)' if args.dry_run else ''}")
        for w in rep.warnings:
            print(f"  ⚠ {w}")
        for e in rep.errors:
            print(f"  ❌ {e}")
        if rep.errors:
            print("  hech narsa yozilmadi — xatolarni tuzatib qayta yuklang")
            return 1
        if store is not None and rep.written:
            ok, msg = rebuild_snapshot(store)
            print(f"  snapshot: {'yangilandi ' if ok else 'yangilanmadi: '}{msg}")
        return 0
    finally:
        if store is not None:
            store.close()


def cmd_snapshot(args) -> int:
    store = open_store()
    try:
        n = store.promote_approved()
        ok, msg = rebuild_snapshot(store)
    finally:
        store.close()
    print(f"  dashboard tasdiqlari: {n} fakt; snapshot: {'yangilandi ' if ok else 'yangilanmadi: '}{msg}")
    return 0 if ok else 1


def cmd_holat(args) -> int:
    store = open_store()
    try:
        _print(store.stats())
        state = read_state_file().get("sources", {})
    finally:
        store.close()
    for sid, st in state.items():
        print(f"  - {sid}: last_ok {st.get('last_ok')}, oxirgi urinish {st.get('last_attempt')}"
              f"{', xato: ' + st['last_error'] if st.get('last_error') else ''}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="specs_run.py", description="Mahsulot tarkibi: yig'ish va tasdiqlash")
    ap.add_argument("--manbalar", default=None, help="manbalar fayli (standart specs/manbalar.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("manbalar").set_defaults(fn=cmd_manbalar)
    p = sub.add_parser("yigish")
    p.add_argument("--manba", nargs="*", help="faqat shu manba(lar)")
    p.add_argument("--majburiy", action="store_true", help="refresh_days kutilmaydi")
    p.add_argument("--max-sahifa", type=int, default=None, dest="max_sahifa")
    p.add_argument("--dry-run", action="store_true", dest="dry_run")
    p.set_defaults(fn=cmd_yigish)
    p = sub.add_parser("ajrat")
    p.add_argument("fayl")
    p.add_argument("--url", required=True)
    p.add_argument("--parser", default="jsonld", choices=M.PARSERS)
    p.add_argument("--til", default="", choices=M.LANGS)
    p.add_argument("--katalog", default=None, help="snapshot yo'li (standart data/katalog.json)")
    p.set_defaults(fn=cmd_ajrat)
    p = sub.add_parser("navbat")
    p.add_argument("--holat", default="pending", choices=("pending", "approved", "rejected", "superseded", "hammasi"))
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(fn=cmd_navbat)
    p = sub.add_parser("tasdiqla")
    p.add_argument("id")
    p.add_argument("--kim", required=True)
    p.add_argument("--mahsulot", nargs="*")
    p.add_argument("--maydon", nargs="*")
    p.set_defaults(fn=cmd_tasdiqla)
    p = sub.add_parser("rad")
    p.add_argument("id")
    p.add_argument("--kim", required=True)
    p.add_argument("--izoh", default="")
    p.set_defaults(fn=cmd_rad)
    p = sub.add_parser("qolda")
    p.add_argument("fayl")
    p.add_argument("--kim", default="egasi")
    p.add_argument("--katalog", default=None)
    p.add_argument("--dry-run", action="store_true", dest="dry_run")
    p.set_defaults(fn=cmd_qolda)
    sub.add_parser("snapshot").set_defaults(fn=cmd_snapshot)
    sub.add_parser("holat").set_defaults(fn=cmd_holat)
    return ap


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except (M.ManbaError, StoreError) as e:
        print(f"  ❌ {e}")
        return 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.exit(main())
