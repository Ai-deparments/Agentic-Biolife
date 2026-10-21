"""
OX-system -> katalog bazasi -> data/katalog.json (bot snapshot'i, QURILISH_REJASI.md §1).

Har 30 daqiqada systemd timer ishga tushiradi (deploy/kumush/, OnCalendar); ichki jadvallagich yo'q. Egasi keyin
Airflow xohlasa — shu buyruqning o'zi DAG vazifasi bo'ladi (exit kod bilan).

  python sync_ox.py --source api                         OX API token: OX_BASE_URL, OX_API_TOKEN, OX_LOCATION_MAP
  python sync_ox.py --source excel [--file eksport.xlsx] fayl yoki OX_EXCEL_DIR dagi eng yangisi
  python sync_ox.py --source excel --dry-run             ma'lumot yozmaydi (yangi bazada faqat bo'sh jadvallar)
  python sync_ox.py --snapshot-only                      bazadan snapshot'ni qayta yozish (tarkib tasdiqlangandan keyin)
  qo'shimcha: --db sqlite:data/katalog.db | postgres     (postgres — DSN faqat .env dagi DATABASE_URL dan)
              --snapshot data/katalog.json               (standart KATALOG_SNAPSHOT)
              --force     kamayish himoyasini chetlab o'tish (katalog haqiqatan qisqargan bo'lsa, qo'lda)
              --partial   ro'yxat to'liq emas (masalan faqat qoldig'i borlar eksporti): faol emas qilinmaydi

Exit: 0 — muvaffaqiyat; 1 — xato (alert yuboriladi; bazadagi va snapshot'dagi eski ma'lumot saqlanadi).
POYDEVOR 7-oltin qoida: xato = nol bo'lmagan exit + alert; last_ok alohida; OX_STALE_SOAT (2) soatdan eski bo'lsa
"katalog eskirdi"; kamayish himoyasi (OX_SHRINK_MIN=0.6); faqat o'zgargan qatorlar, bitta tranzaksiyada.
Token, parol va DSN logga, alertga va sync_runs.error ga yozilmaydi.
"""

import argparse
import asyncio
import os
import sys
import time
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from oxsync import JOB  # noqa: E402
from oxsync.client import OxConfig, fetch_all, probe  # noqa: E402
from oxsync.db import ShrinkGuardError, open_db, redact  # noqa: E402
from oxsync.excel import ExcelError, newest_excel, read_excel  # noqa: E402
from oxsync.locations import DEFAULT_LOCATIONS, parse_location_map  # noqa: E402
from oxsync.snapshot import build_snapshot, refresh, write_snapshot  # noqa: E402

SOURCE_NAMES = {"api": "ox_api", "excel": "ox_excel"}
ALERT_KEY = "ox_sync"


def _load_env() -> None:
    """sunop/config.py bilan bir xil: sozlamalar.env, keyin .env (tizim o'zgaruvchilari ustun). Sinovda o'chiq."""
    if os.getenv("SUN_ENV_YUKLAMA", "1") == "0":
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(os.path.join(BASE_DIR, "sozlamalar.env"))
    load_dotenv(os.path.join(BASE_DIR, ".env"))


def _log(msg: str) -> None:
    print(f"  [OX] {msg}", flush=True)


def _alert(key: str, text: str, level: str = "warn") -> None:
    """sunop.alert bo'lsa Telegram + events.jsonl; bo'lmasa faqat stdout (journald). Hech qachon istisno ko'tarmaydi."""
    try:
        from sunop import alert
    except Exception:  # noqa: BLE001 — sunop yo'q yoki sozlamasi buzilgan: sinxron baribir xabar bersin
        print(f"  [ALERT:{level}] {text}", flush=True)
        return
    try:
        alert.send(key, text, level)
    except Exception as e:  # noqa: BLE001
        print(f"  [ALERT] yuborilmadi: {type(e).__name__}", flush=True)


def _event(kind: str, data: dict) -> None:
    try:
        from sunop import alert
        alert.event(kind, data)
    except Exception:  # noqa: BLE001
        pass


def _env(env, name: str, default: str = "") -> str:
    return str(env.get(name, default) or default).strip().strip('"').strip("'")


def _float(env, name: str, default: float) -> float:
    try:
        return float(_env(env, name, str(default)).replace(",", "."))
    except ValueError:
        return default


def _resolve(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(BASE_DIR, path)


def default_snapshot_path(env) -> str:
    p = _env(env, "KATALOG_SNAPSHOT")
    if p:
        return _resolve(p)
    data_dir = _env(env, "DATA_DIR") or os.path.join(BASE_DIR, "data")
    return os.path.join(_resolve(data_dir), "katalog.json")


def stale_message(state: dict | None, *, snapshot_path: str, max_age_h: float, now: datetime | None = None
                  ) -> str | None:
    """last_ok (yoki ma'lumot sanasi — Excel fayli vaqti) max_age_h dan eski bo'lsa matn, aks holda None."""
    now = now or datetime.now(timezone.utc)
    ref = None
    what = "oxirgi muvaffaqiyatli sinxron"
    if state:
        ref = state.get("last_ok")
        das = state.get("data_as_of")
        if das is not None and (ref is None or das < ref):
            ref, what = das, "OX ma'lumoti (eksport fayli) vaqti"
    if ref is None and os.path.exists(snapshot_path):
        ref = datetime.fromtimestamp(os.path.getmtime(snapshot_path), tz=timezone.utc)
        what = "snapshot fayli"
    if ref is None:
        return "katalog hali hech qachon muvaffaqiyatli sinxronlanmagan"
    age = now - ref
    if age > timedelta(hours=max_age_h):
        hours = age.total_seconds() / 3600
        return f"katalog eskirdi: {what} {hours:.1f} soat oldin ({ref.isoformat(timespec='minutes')})"
    return None


def _fetch(args, env, warnings: list):
    """Qaytaradi: (products, data_as_of, izoh)."""
    if args.source == "api":
        cfg = OxConfig.from_env(env)
        t0 = time.monotonic()
        res = asyncio.run(fetch_all(cfg))
        warnings += res.warnings
        note = (f"API: {len(res.products)} ta variatsiya, {res.requests} so'rov, {time.monotonic() - t0:.1f} s"
                + (f", OX jami {res.reported_total}" if res.reported_total is not None else ""))
        return res.products, datetime.now(timezone.utc), note
    path = args.file
    if not path:
        # sunop.config va install.sh bilan bir xil standart: <DATA_DIR>/ox_excel
        d = _env(env, "OX_EXCEL_DIR") or os.path.join(_env(env, "DATA_DIR") or os.path.join(BASE_DIR, "data"),
                                                      "ox_excel")
        path = newest_excel(_resolve(d), min_age_secs=_float(env, "OX_EXCEL_MIN_AGE", 60))
        if not path:
            raise ExcelError(f"OX_EXCEL_DIR da eksport fayli yo'q (.xlsx/.xlsm/.csv): {d}")
    res = read_excel(path, location_map=parse_location_map(_env(env, "OX_LOCATION_MAP")),
                     default_location=_env(env, "OX_EXCEL_LOCATION") or None)
    warnings += res.warnings
    cols = ", ".join(f"{h}->{c}" for h, c in res.columns.items() if c != "raw")
    note = (f"Excel: {os.path.basename(path)} [{res.sheet}], sarlavha {res.header_row}-qatorda, "
            f"{res.rows_read} qator -> {len(res.products)} mahsulot; ustunlar: {cols[:300]}")
    return res.products, res.file_mtime, note


def _parse_args(argv):
    ap = argparse.ArgumentParser(prog="sync_ox.py", description="OX -> katalog bazasi -> data/katalog.json")
    ap.add_argument("--source", choices=("api", "excel"))
    ap.add_argument("--file", help="Excel/CSV eksport fayli (bo'lmasa OX_EXCEL_DIR dagi eng yangisi)")
    ap.add_argument("--db", help="sqlite:<yo'l> yoki postgres (standart: DATABASE_URL bo'lsa postgres)")
    ap.add_argument("--snapshot", help="snapshot yo'li (standart KATALOG_SNAPSHOT yoki data/katalog.json)")
    ap.add_argument("--dry-run", action="store_true", help="ma'lumot va snapshot yozilmaydi, faqat hisobot")
    ap.add_argument("--force", action="store_true", help="kamayish himoyasini chetlab o'tish")
    ap.add_argument("--partial", action="store_true", help="ro'yxat to'liq emas: yo'qlari faol emas qilinmaydi")
    ap.add_argument("--snapshot-only", action="store_true", help="faqat bazadan snapshot'ni qayta yozish")
    ap.add_argument("--tekshir", action="store_true",
                    help="OX token bilan ulanishni tekshirish: lokatsiyalar, narx ro'yxatlari va namuna (hech narsa yozilmaydi)")
    args = ap.parse_args(argv)
    if args.tekshir:
        if args.source not in (None, "api"):
            ap.error("--tekshir faqat API uchun")
        args.source = "api"
        return args
    if not args.snapshot_only and not args.source:
        ap.error("--source api|excel kerak (yoki --snapshot-only)")
    if args.file and args.source != "excel":
        ap.error("--file faqat --source excel bilan")
    return args


def _tekshir(env, secrets) -> int:
    """--tekshir: OX ulanishini sinash va OX_LOCATION_MAP / OX_PRICE_LIST_RETAIL uchun id'larni ko'rsatish."""
    try:
        cfg = OxConfig.from_env(env)
        r = asyncio.run(probe(cfg))
    except Exception as e:  # noqa: BLE001
        _log(f"XATO: {redact(f'{type(e).__name__}: {e}', secrets)}")
        _log("Tekshiring: OX_BASE_URL (https://<subdomen>.ox-sys.com) va OX_API_TOKEN (OX: Sozlamalar -> Token kaliti)")
        return 1
    _log(f"OK: OX javob berdi ({r['requests']} so'rov). Variatsiyalar: birinchi sahifada {r['first_page']}, "
         f"OX aytgan jami: {r['reported_total'] if r['reported_total'] is not None else '?'}; "
         f"kategoriyalar {r['categories']}, brendlar {r['brands']}")
    _log("Lokatsiyalar (OX id -> nom) — OX_LOCATION_MAP uchun:")
    for k, v in sorted(r["ox_locations"].items(), key=lambda kv: kv[0]):
        _log(f"   {k}: {v}")
    if not r["ox_locations"]:
        _log("   (ro'yxat kelmadi — OX_PATH_LOCATIONS ni tekshiring)")
    _log("Narx ro'yxatlari (OX id -> nom) — OX_PRICE_LIST_RETAIL / OX_PRICE_LIST_WHOLESALE uchun:")
    for k, v in sorted(r["price_lists"].items(), key=lambda kv: kv[0]):
        _log(f"   {k}: {v}")
    for i, smp in enumerate(r["samples"], 1):
        _log(f"Namuna {i}: {smp['name']!r}, sku {smp['sku']}, birlik {smp['unit']}, narx {smp['price']} "
             f"{smp['currency'] or ''}, qoldiq (xaritada) {smp['stock']}, qoldiqdagi OX lokatsiya id'lari "
             f"{smp['stock_ox_ids']}")
        _log(f"   maydonlar: {', '.join(smp['keys'])}")
    for w in r["warnings"]:
        _log(f"⚠ {redact(w, secrets)}")
    _log("Keyingi qadam: .env ga " + 'OX_LOCATION_MAP={"hub": "<id>", "spoke2": "<id>"}' + " va kerak bo'lsa "
         "OX_PRICE_LIST_RETAIL=<id>, keyin: python sync_ox.py --source api --dry-run")
    return 0


def main(argv=None, env=None) -> int:
    args = _parse_args(argv)
    if env is None:
        _load_env()
        env = os.environ
    secrets = [_env(env, "OX_API_TOKEN"), _env(env, "DATABASE_URL")]
    if args.tekshir:
        return _tekshir(env, secrets)
    snap_path = _resolve(args.snapshot) if args.snapshot else default_snapshot_path(env)
    max_age_h = _float(env, "OX_STALE_SOAT", 2.0)
    source = SOURCE_NAMES.get(args.source or "", "")
    t0 = time.monotonic()
    db = None
    run_id = None
    prev_state = None
    try:
        db = open_db(args.db, env)
        db.init_schema()
        if args.snapshot_only:
            snap = refresh(db, snap_path)
            _log(f"snapshot qayta yozildi: {len(snap['products'])} mahsulot -> {snap_path}")
            return 0
        if not args.dry_run:
            db.ensure_locations(DEFAULT_LOCATIONS)
            prev_state = db.state(JOB)
            run_id = db.start_run(JOB, source)
        warnings: list[str] = []
        products, data_as_of, note = _fetch(args, env, warnings)
        _log(note)
        repeats = int(_float(env, "OX_SHRINK_TAKROR", 0))           # 0 — faqat --force (§4.3)
        try:
            res = db.apply(products, full=not args.partial, source=source, dry_run=args.dry_run, force=args.force,
                           min_ratio=_float(env, "OX_SHRINK_MIN", 0.6), accept_repeats=repeats)
        except ShrinkGuardError as e:
            for w in warnings:
                _log(f"⚠ {redact(w, secrets)}")
            if not args.dry_run:
                streak = db.record_shrink(JOB, e.new_active)
                tail = (f"shu son yana {repeats - streak} marta kelsa qabul qilinadi" if repeats > 0
                        else "takror bilan qabul qilish o'chiq")
                _log(f"kamayish himoyasi {streak}-marta ketma-ket ({tail}; yoki --force)")
            raise
        warnings += res.warnings
        for w in warnings:
            _log(f"⚠ {redact(w, secrets)}")
        summary = (f"{res.rows_in} qator: yangi {res.inserted}, o'zgargan {res.updated}, o'zgarmagan {res.unchanged}, "
                   f"faol emas qilindi {res.deactivated}; faol {res.prev_active} -> "
                   f"{'?' if args.partial else res.active_in}"
                   + (" (kamayish himoyasi chetlab o'tildi)" if res.forced else ""))
        if args.dry_run:
            _log(f"SINOV (--dry-run), hech narsa yozilmadi: {summary}")
            return 0
        snap = build_snapshot(db, source=source)
        size = write_snapshot(snap_path, snap)
        active = len(snap["products"])
        db.finish_run(run_id, JOB, ok=True, source=source, rows_in=res.rows_in, rows_changed=res.changed,
                      rows_deactivated=res.deactivated, data_as_of=data_as_of, active_count=active)
        _log(f"OK: {summary}; snapshot {active} mahsulot, {size // 1024} KB -> {snap_path} "
             f"({time.monotonic() - t0:.1f} s)")
        _event("ox_sync", {"ok": True, "source": source, "rows_in": res.rows_in, "changed": res.changed,
                           "deactivated": res.deactivated, "active": active})
        if prev_state and prev_state.get("last_error"):
            _alert(ALERT_KEY + "_ok", f"OX sinxroni tiklandi: {active} mahsulot ({source})", "ok")
        if res.forced:                     # yarmi o'chgan katalog — odam tekshirsin (crit, KATALOG_ARXITEKTURA §4.3)
            _alert(ALERT_KEY + "_shrink", f"OX sinxroni: katalog qisqardi va qabul qilindi "
                                          f"({res.prev_active} -> {res.active_in}); bot keyingi snapshot ham shu "
                                          f"hajmda bo'lsa uni oladi", "crit")
        msg = stale_message(db.state(JOB), snapshot_path=snap_path, max_age_h=max_age_h)
        if msg:
            _log(f"⚠ {msg}")
            _alert("katalog_eskirdi", f"{msg} (manba: {source})", "warn")
        return 0
    except Exception as e:  # noqa: BLE001 — har qanday xato: exit 1 + alert, eski ma'lumot joyida
        err = redact(f"{type(e).__name__}: {e}", secrets)
        _log(f"XATO: {err}")
        if args.dry_run:
            return 1
        if db is not None and run_id is not None:
            try:
                db.finish_run(run_id, JOB, ok=False, source=source, error=err)
            except Exception as e2:  # noqa: BLE001
                _log(f"sync_runs yozilmadi: {redact(type(e2).__name__ + ': ' + str(e2), secrets)}")
        _alert(ALERT_KEY, f"OX sinxroni xato ({source or 'snapshot'}): {err[:300]}", "warn")
        state = None
        if db is not None:
            try:
                state = db.state(JOB)
            except Exception:  # noqa: BLE001
                state = None
        msg = stale_message(state, snapshot_path=snap_path, max_age_h=max_age_h)
        if msg:
            _alert("katalog_eskirdi", f"{msg}; oxirgi xato: {err[:200]}", "crit")
        return 1
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
