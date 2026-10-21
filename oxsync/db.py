"""
Katalog bazasi: CatalogDB interfeysi va ikki amalga oshirish (bir xil mantiqiy sxema, bir xil SQL).

  PgCatalogDB(dsn)        asosiy: PostgreSQL + sql/001_katalog.sql (psycopg 3); dashboard va specs ham shu bazada
  SqliteCatalogDB(path)   sinovlar va Postgres'siz zaxira (bitta yozuvchi; pg_trgm indekslarisiz)
  open_db("sqlite:data/katalog.db" | "postgres")   "postgres" — DSN faqat DATABASE_URL dan (parol buyruq qatorida
                                                    va jarayonlar ro'yxatida ko'rinmasin)

apply(products, full=True) — BITTA tranzaksiya:
  - faqat yangi yoki row_hash o'zgargan qatorlar yoziladi (qoldig'i bilan birga), o'zgarmaganiga tegilmaydi;
  - to'liq ro'yxatda yo'q mahsulotlar active = false (o'chirilmaydi: tarkib va sinonimlar saqlanadi);
  - KAMAYISH HIMOYASI: yangi faol son oldingisining 60 % idan kam bo'lsa hech narsa yozilmaydi -> ShrinkGuardError
    (POYDEVOR 7-oltin qoida). Xuddi shu kichik son ketma-ket 3 marta kelsa (10 % ichida) qabul qilinadi (Adamari
    tajribasi: katalog haqiqatan qisqargan) yoki force=True (sync_ox.py --force);
  - bo'sh to'liq ro'yxat — har doim xato (force bilan ham).
start_run / finish_run — sync_runs va sync_state (last_ok alohida: xato uni surmaydi).
read_catalog() — snapshot.py uchun hamma kerakli qatorlar bitta izchil o'qishda.

Bu modul qo'ng'iroq yo'lida ishlatilmaydi (bloklovchi I/O mumkin): faqat sync_ox, specs, dashboard.
"""

import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import JOB
from .models import parse_dt, tidy

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PG_SCHEMA_PATH = os.path.join(BASE_DIR, "sql", "001_katalog.sql")
SCHEMA_VERSION = "001_katalog"
PG_LOCK_KEY = "kumush_ox_sync"
SHRINK_MIN_RATIO = 0.6
SHRINK_ACCEPT_REPEATS = 0          # 0 — takror bilan avto-qabul yo'q: faqat --force (KATALOG_ARXITEKTURA §4.3)
SHRINK_REPEAT_TOLERANCE = 0.1


class SyncError(Exception):
    """Sinxron to'xtatildi; bazadagi ma'lumot o'zgarmadi."""


class ShrinkGuardError(SyncError):
    def __init__(self, new_active: int, prev_active: int, ratio: float = SHRINK_MIN_RATIO):
        self.new_active, self.prev_active, self.ratio = new_active, prev_active, ratio
        super().__init__(f"kamayish himoyasi: yangi ro'yxatda {new_active} ta faol mahsulot, oldin {prev_active} ta "
                         f"({ratio:.0%} dan kam) — eski ma'lumot saqlandi")


class SyncBusyError(SyncError):
    """Boshqa sinxron ishlab turibdi (Postgres advisory lock)."""


class _DryRun(Exception):
    pass


@dataclass
class ApplyResult:
    rows_in: int = 0                # kelgan qatorlar (takrorlar bilan)
    active_in: int = 0              # kelgan faol mahsulotlar (takrorsiz)
    prev_active: int = 0
    inserted: int = 0
    updated: int = 0                # shu jumladan qayta faollashganlar
    reactivated: int = 0
    unchanged: int = 0
    deactivated: int = 0
    duplicates: int = 0
    skipped_stock: int = 0          # noma'lum joy kodi
    dry_run: bool = False
    forced: bool = False            # kamayish himoyasi chetlab o'tildi (--force yoki OX_SHRINK_TAKROR marta takror)
    warnings: list = field(default_factory=list)

    @property
    def changed(self) -> int:
        return self.inserted + self.updated + self.deactivated


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


_REDACT = [
    (re.compile(r"(://[^:/@\s]+:)[^@\s]+@"), r"\1***@"),                 # postgresql://user:PAROL@host
    (re.compile(r"(?i)(password|parol|passwd|pwd)\s*=\s*\S+"), r"\1=***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-~+/=]+"), r"\1***"),
]


def redact(msg, secrets=()) -> str:
    """Xato matnidan parol/token olib tashlanadi (log, alert, sync_runs.error uchun)."""
    s = str(msg)
    for sec in secrets:
        if sec and len(str(sec)) >= 4:
            s = s.replace(str(sec), "***")
    for rx, rep in _REDACT:
        s = rx.sub(rep, s)
    return s[:1000]


# ── SQLite: sql/001_katalog.sql bilan bir xil jadval va ustunlar (sinov tekshiradi) ──
SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version          TEXT PRIMARY KEY,
    applied_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS locations (
    id               INTEGER PRIMARY KEY,
    code             TEXT NOT NULL UNIQUE,
    name_uz          TEXT,
    name_ru          TEXT,
    address_uz       TEXT,
    address_ru       TEXT,
    landmark         TEXT,
    hours            TEXT,
    lat              REAL,
    lon              REAL
);
CREATE TABLE IF NOT EXISTS products (
    ox_id            TEXT PRIMARY KEY,
    sku              TEXT,
    barcode          TEXT,
    name_raw         TEXT NOT NULL,
    name_uz          TEXT,
    name_ru          TEXT,
    category         TEXT,
    brand            TEXT,
    manufacturer     TEXT,
    color            TEXT,
    size_text        TEXT,
    unit             TEXT,
    sold_by          TEXT NOT NULL DEFAULT 'unknown' CHECK (sold_by IN ('piece', 'pack', 'weight', 'meter', 'unknown')),
    price            REAL,
    price_wholesale  REAL,
    currency         TEXT NOT NULL DEFAULT 'UZS',
    active           INTEGER NOT NULL DEFAULT 1,
    ox_updated_at    TEXT,
    row_hash         TEXT NOT NULL,
    synced_at        TEXT NOT NULL,
    source           TEXT,
    raw              TEXT
);
CREATE TABLE IF NOT EXISTS stock (
    ox_id            TEXT NOT NULL REFERENCES products (ox_id) ON DELETE CASCADE,
    location_id      INTEGER NOT NULL REFERENCES locations (id),
    qty              REAL NOT NULL DEFAULT 0,
    reserved         REAL,
    synced_at        TEXT NOT NULL,
    PRIMARY KEY (ox_id, location_id)
);
CREATE TABLE IF NOT EXISTS product_aliases (
    id               INTEGER PRIMARY KEY,
    ox_id            TEXT NOT NULL REFERENCES products (ox_id) ON DELETE CASCADE,
    alias            TEXT NOT NULL,
    lang             TEXT,
    source           TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'translit', 'stt_miss', 'slang')),
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')),
    UNIQUE (ox_id, alias)
);
CREATE TABLE IF NOT EXISTS spec_sources (
    id               INTEGER PRIMARY KEY,
    manufacturer     TEXT NOT NULL,
    base_url         TEXT NOT NULL,
    parser           TEXT NOT NULL DEFAULT 'jsonld' CHECK (parser IN ('jsonld', 'css', 'pdf')),
    refresh_days     INTEGER NOT NULL DEFAULT 2,
    robots_ok        INTEGER,
    approved         INTEGER NOT NULL DEFAULT 0,
    last_ok          TEXT,
    last_error       TEXT,
    UNIQUE (manufacturer, base_url)
);
CREATE TABLE IF NOT EXISTS product_specs (
    id               INTEGER PRIMARY KEY,
    ox_id            TEXT NOT NULL REFERENCES products (ox_id) ON DELETE CASCADE,
    field            TEXT NOT NULL,
    value_uz         TEXT,
    value_ru         TEXT,
    source           TEXT NOT NULL CHECK (source IN ('site', 'manual')),
    source_id        INTEGER REFERENCES spec_sources (id) ON DELETE SET NULL,
    url              TEXT,
    fetched_at       TEXT,
    confidence       REAL,
    approved         INTEGER NOT NULL DEFAULT 0,
    approved_by      TEXT,
    approved_at      TEXT,
    stale            INTEGER NOT NULL DEFAULT 0,
    version          INTEGER NOT NULL DEFAULT 1,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'))
);
CREATE TABLE IF NOT EXISTS spec_review_queue (
    id               INTEGER PRIMARY KEY,
    ox_id            TEXT NOT NULL REFERENCES products (ox_id) ON DELETE CASCADE,
    candidate_url    TEXT,
    extracted        TEXT,
    confidence       REAL,
    status           TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')),
    reviewed_at      TEXT,
    reviewed_by      TEXT,
    note             TEXT
);
CREATE TABLE IF NOT EXISTS sync_runs (
    id               INTEGER PRIMARY KEY,
    job              TEXT NOT NULL,
    source           TEXT,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    ok               INTEGER,
    rows_in          INTEGER,
    rows_changed     INTEGER,
    rows_deactivated INTEGER,
    error            TEXT
);
CREATE TABLE IF NOT EXISTS sync_state (
    job              TEXT PRIMARY KEY,
    last_ok          TEXT,
    last_attempt     TEXT,
    last_error       TEXT,
    last_source      TEXT,
    data_as_of       TEXT,
    active_count     INTEGER,
    shrink_streak    INTEGER NOT NULL DEFAULT 0,
    shrink_count     INTEGER
);
CREATE INDEX IF NOT EXISTS products_category_idx ON products (category);
CREATE INDEX IF NOT EXISTS products_brand_idx ON products (brand);
CREATE INDEX IF NOT EXISTS products_active_idx ON products (active);
CREATE INDEX IF NOT EXISTS products_sku_idx ON products (sku);
CREATE INDEX IF NOT EXISTS products_barcode_idx ON products (barcode);
CREATE INDEX IF NOT EXISTS stock_location_idx ON stock (location_id);
CREATE INDEX IF NOT EXISTS product_aliases_ox_idx ON product_aliases (ox_id);
CREATE INDEX IF NOT EXISTS product_specs_ox_idx ON product_specs (ox_id) WHERE approved = 1;
CREATE INDEX IF NOT EXISTS spec_review_queue_status_idx ON spec_review_queue (status);
CREATE INDEX IF NOT EXISTS sync_runs_job_idx ON sync_runs (job, started_at DESC);
"""

# ── Umumiy SQL ("?" — SQLite; Postgres uchun "%s" ga almashtiriladi). Matnda boshqa "?" va "%" yo'q. ──
SQL = {
    "insert_location": (
        "INSERT INTO locations (code, name_uz, name_ru, address_uz, address_ru, landmark, hours, lat, lon) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (code) DO NOTHING"),
    "location_ids": "SELECT code, id FROM locations",
    "active_count": "SELECT count(*) FROM products WHERE active = ?",
    "existing": "SELECT ox_id, row_hash, active FROM products",
    "upsert_product": (
        "INSERT INTO products (ox_id, sku, barcode, name_raw, name_uz, name_ru, category, brand, manufacturer, color, "
        "size_text, unit, sold_by, price, price_wholesale, currency, active, ox_updated_at, row_hash, synced_at, "
        "source, raw) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (ox_id) DO UPDATE SET sku = excluded.sku, barcode = excluded.barcode, "
        "name_raw = excluded.name_raw, name_uz = COALESCE(excluded.name_uz, products.name_uz), "
        "name_ru = COALESCE(excluded.name_ru, products.name_ru), category = excluded.category, "
        "brand = excluded.brand, manufacturer = COALESCE(excluded.manufacturer, products.manufacturer), "
        "color = excluded.color, size_text = excluded.size_text, unit = excluded.unit, sold_by = excluded.sold_by, "
        "price = excluded.price, price_wholesale = excluded.price_wholesale, currency = excluded.currency, "
        "active = excluded.active, ox_updated_at = excluded.ox_updated_at, row_hash = excluded.row_hash, "
        "synced_at = excluded.synced_at, source = excluded.source, raw = excluded.raw"),
    "delete_stock": "DELETE FROM stock WHERE ox_id = ?",
    "insert_stock": "INSERT INTO stock (ox_id, location_id, qty, reserved, synced_at) VALUES (?, ?, ?, ?, ?)",
    "deactivate": "UPDATE products SET active = ?, synced_at = ? WHERE ox_id = ?",
    "run_start": "INSERT INTO sync_runs (job, source, started_at) VALUES (?, ?, ?)",
    "run_finish": (
        "UPDATE sync_runs SET finished_at = ?, ok = ?, rows_in = ?, rows_changed = ?, rows_deactivated = ?, error = ? "
        "WHERE id = ?"),
    "state_get": (
        "SELECT job, last_ok, last_attempt, last_error, last_source, data_as_of, active_count, shrink_streak, "
        "shrink_count FROM sync_state WHERE job = ?"),
    "state_ensure": "INSERT INTO sync_state (job, shrink_streak) VALUES (?, 0) ON CONFLICT (job) DO NOTHING",
    "state_ok": (
        "UPDATE sync_state SET last_ok = ?, last_attempt = ?, last_error = NULL, last_source = ?, data_as_of = ?, "
        "active_count = ?, shrink_streak = 0, shrink_count = NULL WHERE job = ?"),
    "state_fail": "UPDATE sync_state SET last_attempt = ?, last_error = ? WHERE job = ?",
    "state_shrink": "UPDATE sync_state SET shrink_streak = ?, shrink_count = ? WHERE job = ?",
    "runs": (
        "SELECT id, job, source, started_at, finished_at, ok, rows_in, rows_changed, rows_deactivated, error "
        "FROM sync_runs WHERE job = ? ORDER BY id DESC LIMIT ?"),
    "cat_locations": "SELECT id, code, name_uz, name_ru, address_uz, address_ru, landmark, hours FROM locations "
                     "ORDER BY id",
    "cat_products": (
        "SELECT ox_id, sku, barcode, name_raw, name_uz, name_ru, category, brand, manufacturer, color, size_text, "
        "unit, sold_by, price, price_wholesale, currency FROM products WHERE active = ? ORDER BY ox_id"),
    "cat_stock": (
        "SELECT s.ox_id, l.code, s.qty FROM stock s JOIN locations l ON l.id = s.location_id "
        "JOIN products p ON p.ox_id = s.ox_id WHERE p.active = ?"),
    "cat_aliases": (
        "SELECT a.ox_id, a.alias FROM product_aliases a JOIN products p ON p.ox_id = a.ox_id WHERE p.active = ? "
        "ORDER BY a.ox_id, a.id"),
    "cat_specs": (
        "SELECT s.ox_id, s.field, s.value_uz, s.value_ru, s.source, s.url, s.fetched_at, s.version, s.id "
        "FROM product_specs s JOIN products p ON p.ox_id = s.ox_id "
        "WHERE p.active = ? AND s.approved = ? AND s.stale = ? ORDER BY s.ox_id, s.field, s.id"),
}


class CatalogDB:
    """Umumiy mantiq. Dialektga xos joylar: _connect, _tx, _ts, _json, _lock, _notify, _insert_id, init_schema."""

    kind = "base"
    PH = "?"

    def __init__(self):
        self._conn = None

    # ── dialekt ilgaklari ──
    def _connect(self):
        raise NotImplementedError

    @contextmanager
    def _tx(self, write: bool = True):
        raise NotImplementedError
        yield None

    def init_schema(self) -> None:
        raise NotImplementedError

    def _ts(self, dt: datetime | None):
        return dt

    def _json(self, obj):
        return obj

    def _lock(self, cur) -> None:
        pass

    def _notify(self, cur, payload: str) -> None:
        pass

    def _insert_id(self, cur, sql: str, params) -> int:
        raise NotImplementedError

    def q(self, name: str) -> str:
        sql = SQL[name]
        return sql if self.PH == "?" else sql.replace("?", self.PH)

    @staticmethod
    def _dt(v) -> datetime | None:
        return parse_dt(v) if v is not None else None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    # ── joylar ──
    def ensure_locations(self, locations: list[dict]) -> int:
        """Standart joylarni yozadi (bor kodga tegmaydi: keyin manba baza). Qaytaradi: nechta yangi."""
        with self._tx() as cur:
            before = len(self._location_ids(cur))
            cur.executemany(self.q("insert_location"), [
                (loc["code"], loc.get("name_uz"), loc.get("name_ru"), loc.get("address_uz"), loc.get("address_ru"),
                 loc.get("landmark"), loc.get("hours"), loc.get("lat"), loc.get("lon")) for loc in locations])
            return len(self._location_ids(cur)) - before

    def _location_ids(self, cur) -> dict[str, int]:
        cur.execute(self.q("location_ids"))
        return {code: int(i) for code, i in cur.fetchall()}

    def location_codes(self) -> list[str]:
        with self._tx(write=False) as cur:
            return sorted(self._location_ids(cur))

    def active_count(self) -> int:
        with self._tx(write=False) as cur:
            cur.execute(self.q("active_count"), (True,))
            return int(cur.fetchone()[0])

    # ── asosiy: sinxron natijasini yozish ──
    def _product_params(self, p, h: str, now, source: str):
        return (p.ox_id, p.sku, p.barcode, p.name, p.name_uz, p.name_ru, p.category, p.brand, p.manufacturer,
                p.color, p.size_text, p.unit, p.sold_by, p.price, p.price_wholesale, p.currency, bool(p.active),
                self._ts(p.ox_updated_at), h, now, source or None, self._json(p.raw or {}))

    def _shrink_repeat_ok(self, cur, job: str, count: int, repeats: int) -> bool:
        if repeats <= 0:
            return False
        cur.execute(self.q("state_get"), (job,))
        row = cur.fetchone()
        if not row:
            return False
        streak, last = int(row[7] or 0), row[8]
        if last is None or streak < repeats - 1:
            return False
        return abs(count - int(last)) <= SHRINK_REPEAT_TOLERANCE * max(1, int(last))

    def apply(self, products: list, *, full: bool = True, source: str = "", dry_run: bool = False,
              force: bool = False, min_ratio: float = SHRINK_MIN_RATIO, job: str = JOB,
              accept_repeats: int = SHRINK_ACCEPT_REPEATS) -> ApplyResult:
        res = ApplyResult(dry_run=dry_run, rows_in=len(products))
        uniq: dict = {}
        for p in products:
            if p.ox_id in uniq:
                res.duplicates += 1
            uniq[p.ox_id] = p                       # oxirgisi qoladi
        res.active_in = sum(1 for p in uniq.values() if p.active)
        if full and res.active_in == 0:
            raise SyncError("bo'sh ro'yxat keldi: hech narsa yozilmadi (OX javobi yoki fayl tekshirilsin)")
        now = _utcnow()
        ts = self._ts(now)
        try:
            with self._tx() as cur:
                self._lock(cur)
                loc_ids = self._location_ids(cur)
                cur.execute(self.q("existing"))
                existing = {r[0]: (r[1], bool(r[2])) for r in cur.fetchall()}
                res.prev_active = sum(1 for _, a in existing.values() if a)
                if full and res.prev_active and res.active_in < min_ratio * res.prev_active:
                    if force:
                        res.forced = True
                    elif self._shrink_repeat_ok(cur, job, res.active_in, accept_repeats):
                        res.forced = True
                        res.warnings.append(f"kamayish {accept_repeats} marta takrorlandi — yangi ro'yxat qabul "
                                            f"qilindi ({res.active_in} / {res.prev_active})")
                    else:
                        raise ShrinkGuardError(res.active_in, res.prev_active, min_ratio)
                upserts, stock_rows, changed_ids = [], [], []
                unknown_codes: set = set()
                for p in uniq.values():
                    h = p.row_hash()
                    old = existing.get(p.ox_id)
                    if old is None:
                        res.inserted += 1
                    elif old[0] != h or old[1] != bool(p.active):
                        res.updated += 1
                        if p.active and not old[1]:
                            res.reactivated += 1
                    else:
                        res.unchanged += 1
                        continue
                    upserts.append(self._product_params(p, h, ts, source))
                    changed_ids.append((p.ox_id,))
                    for code, qty in p.stock.items():
                        lid = loc_ids.get(code)
                        if lid is None:
                            res.skipped_stock += 1
                            unknown_codes.add(code)
                            continue
                        stock_rows.append((p.ox_id, lid, qty, p.reserved.get(code), ts))
                deact = [(False, ts, oid) for oid, (_, a) in existing.items() if a and oid not in uniq] if full else []
                res.deactivated = len(deact)
                if unknown_codes:
                    res.warnings.append(f"joylar jadvalida yo'q kodlar (qoldiq yozilmadi): {sorted(unknown_codes)}")
                if dry_run:
                    raise _DryRun()
                if upserts:
                    cur.executemany(self.q("upsert_product"), upserts)
                    cur.executemany(self.q("delete_stock"), changed_ids)
                if stock_rows:
                    cur.executemany(self.q("insert_stock"), stock_rows)
                if deact:
                    cur.executemany(self.q("deactivate"), deact)
                if res.changed:
                    self._notify(cur, f"{source}:{res.changed}")
        except _DryRun:
            pass
        return res

    # ── sync_runs / sync_state ──
    def start_run(self, job: str = JOB, source: str = "") -> int:
        with self._tx() as cur:
            cur.execute(self.q("state_ensure"), (job,))
            return self._insert_id(cur, self.q("run_start"), (job, source or None, self._ts(_utcnow())))

    def finish_run(self, run_id: int | None, job: str = JOB, *, ok: bool, source: str = "", rows_in: int = 0,
                   rows_changed: int = 0, rows_deactivated: int = 0, error: str | None = None,
                   data_as_of: datetime | None = None, active_count: int | None = None) -> None:
        now = self._ts(_utcnow())
        with self._tx() as cur:
            if run_id is not None:
                cur.execute(self.q("run_finish"), (now, bool(ok), rows_in, rows_changed, rows_deactivated,
                                                   (error or None) and str(error)[:1000], run_id))
            cur.execute(self.q("state_ensure"), (job,))
            if ok:
                cur.execute(self.q("state_ok"), (now, now, source or None, self._ts(data_as_of) or now,
                                                 active_count, job))
            else:
                cur.execute(self.q("state_fail"), (now, (error or "xato")[:1000], job))

    def record_shrink(self, job: str, count: int) -> int:
        """Kamayish himoyasi ishladi: takror hisoblagich (10 % ichida bir xil son bo'lsa +1, aks holda 1)."""
        with self._tx() as cur:
            cur.execute(self.q("state_ensure"), (job,))
            cur.execute(self.q("state_get"), (job,))
            row = cur.fetchone()
            streak, last = int(row[7] or 0), row[8]
            if last is not None and abs(count - int(last)) <= SHRINK_REPEAT_TOLERANCE * max(1, int(last)):
                streak += 1
            else:
                streak = 1
            cur.execute(self.q("state_shrink"), (streak, count, job))
            return streak

    def state(self, job: str = JOB) -> dict | None:
        with self._tx(write=False) as cur:
            cur.execute(self.q("state_get"), (job,))
            row = cur.fetchone()
        if not row:
            return None
        return {"job": row[0], "last_ok": self._dt(row[1]), "last_attempt": self._dt(row[2]), "last_error": row[3],
                "last_source": row[4], "data_as_of": self._dt(row[5]), "active_count": row[6],
                "shrink_streak": int(row[7] or 0), "shrink_count": row[8]}

    def runs(self, job: str = JOB, limit: int = 20) -> list[dict]:
        with self._tx(write=False) as cur:
            cur.execute(self.q("runs"), (job, limit))
            rows = cur.fetchall()
        keys = ("id", "job", "source", "started_at", "finished_at", "ok", "rows_in", "rows_changed",
                "rows_deactivated", "error")
        out = []
        for r in rows:
            d = dict(zip(keys, r))
            d["ok"] = None if d["ok"] is None else bool(d["ok"])
            d["started_at"], d["finished_at"] = self._dt(d["started_at"]), self._dt(d["finished_at"])
            out.append(d)
        return out

    # ── snapshot uchun o'qish ──
    def read_catalog(self) -> dict:
        """Faol mahsulotlar, qoldiq, sinonimlar, tasdiqlangan (eskirmagan) faktlar va joylar — bitta izchil o'qish."""
        with self._tx(write=False) as cur:
            cur.execute(self.q("cat_locations"))
            locations = [dict(zip(("id", "code", "name_uz", "name_ru", "address_uz", "address_ru", "landmark",
                                   "hours"), r)) for r in cur.fetchall()]
            cur.execute(self.q("cat_products"), (True,))
            pkeys = ("ox_id", "sku", "barcode", "name_raw", "name_uz", "name_ru", "category", "brand",
                     "manufacturer", "color", "size_text", "unit", "sold_by", "price", "price_wholesale", "currency")
            products = [dict(zip(pkeys, r)) for r in cur.fetchall()]
            cur.execute(self.q("cat_stock"), (True,))
            stock = [(r[0], r[1], tidy(r[2])) for r in cur.fetchall()]
            cur.execute(self.q("cat_aliases"), (True,))
            aliases = [(r[0], r[1]) for r in cur.fetchall()]
            cur.execute(self.q("cat_specs"), (True, True, False))
            skeys = ("ox_id", "field", "value_uz", "value_ru", "source", "url", "fetched_at", "version", "id")
            specs = [dict(zip(skeys, r)) for r in cur.fetchall()]
        for p in products:
            p["price"], p["price_wholesale"] = tidy(p["price"]), tidy(p["price_wholesale"])
        for s in specs:
            s["fetched_at"] = self._dt(s["fetched_at"])
        return {"locations": locations, "products": products, "stock": stock, "aliases": aliases, "specs": specs}


class SqliteCatalogDB(CatalogDB):
    kind = "sqlite"
    PH = "?"

    def __init__(self, path: str):
        super().__init__()
        self.path = path

    def _connect(self):
        if self._conn is None:
            d = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(d, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            except sqlite3.DatabaseError:
                pass
            self._conn = conn
        return self._conn

    @contextmanager
    def _tx(self, write: bool = True):
        conn = self._connect()
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield cur
        except BaseException:
            cur.execute("ROLLBACK")
            raise
        else:
            cur.execute("COMMIT")
        finally:
            cur.close()

    def init_schema(self) -> None:
        conn = self._connect()
        conn.executescript(SQLITE_SCHEMA)
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?) ON CONFLICT (version) "
                     "DO NOTHING", (SCHEMA_VERSION, _utcnow().isoformat()))

    def _ts(self, dt):
        if dt is None:
            return None
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")

    def _json(self, obj):
        import json
        return json.dumps(obj, ensure_ascii=False, default=str)

    def _insert_id(self, cur, sql, params) -> int:
        cur.execute(sql, params)
        return int(cur.lastrowid)


class PgCatalogDB(CatalogDB):
    """PostgreSQL. Ulanish dangasa (birinchi so'rovda), psycopg ham shu yerda import qilinadi."""

    kind = "postgres"
    PH = "%s"

    def __init__(self, dsn: str, *, connect_timeout: int = 10, schema_path: str = PG_SCHEMA_PATH):
        super().__init__()
        self.dsn = dsn
        self.connect_timeout = connect_timeout
        self.schema_path = schema_path

    def __repr__(self) -> str:
        return f"PgCatalogDB({redact(self.dsn)!r})"

    def _connect(self):
        if self._conn is None:
            import psycopg
            self._conn = psycopg.connect(self.dsn, autocommit=True, connect_timeout=self.connect_timeout,
                                         application_name="kumush_sync_ox")
        return self._conn

    @contextmanager
    def _tx(self, write: bool = True):
        conn = self._connect()
        with conn.transaction():
            with conn.cursor() as cur:
                if not write:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                yield cur

    def schema_sql(self) -> str:
        with open(self.schema_path, encoding="utf-8") as f:
            return f.read()

    def init_schema(self) -> None:
        conn = self._connect()
        row = conn.execute("SELECT to_regclass('public.schema_migrations') IS NOT NULL").fetchone()
        if row and row[0]:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE version = %s", (SCHEMA_VERSION,)).fetchone():
                return
        conn.execute(self.schema_sql())          # parametrsiz: bir nechta buyruq bir so'rovda (BEGIN ... COMMIT)

    def _json(self, obj):
        from psycopg.types.json import Jsonb
        return Jsonb(obj)

    def _lock(self, cur) -> None:
        cur.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s))", (PG_LOCK_KEY,))
        if not cur.fetchone()[0]:
            raise SyncBusyError("boshqa sinxron ishlab turibdi (advisory lock band)")

    def _notify(self, cur, payload: str) -> None:
        cur.execute("SELECT pg_notify('catalog_changed', %s)", (payload[:200],))

    def _insert_id(self, cur, sql, params) -> int:
        cur.execute(sql + " RETURNING id", params)
        return int(cur.fetchone()[0])


def default_sqlite_path(env=None) -> str:
    env = os.environ if env is None else env
    data_dir = (env.get("DATA_DIR") or "").strip().strip('"').strip("'") or os.path.join(BASE_DIR, "data")
    if not os.path.isabs(data_dir):              # sunop.config bilan bir xil: nisbiy yo'l — loyiha papkasiga nisbatan
        data_dir = os.path.join(BASE_DIR, data_dir)
    return os.path.join(data_dir, "katalog.db")


def open_db(spec: str | None = None, env=None) -> CatalogDB:
    """'sqlite:<yo'l>' | 'postgres' (DATABASE_URL) | None (DATABASE_URL bo'lsa postgres, bo'lmasa sqlite zaxira)."""
    env = os.environ if env is None else env
    s = (spec or "").strip()
    dsn = (env.get("DATABASE_URL") or "").strip().strip('"').strip("'")
    if not s:
        s = "postgres" if dsn else f"sqlite:{default_sqlite_path(env)}"
    low = s.lower()
    if low.startswith(("postgres://", "postgresql://")):
        raise SyncError("DSN buyruq qatorida berilmaydi (parol ko'rinadi): .env dagi DATABASE_URL va --db postgres")
    if low in ("postgres", "postgresql", "pg"):
        if not dsn:
            raise SyncError("DATABASE_URL bo'sh (.env): postgresql://<user>:<parol>@127.0.0.1:5432/kumush_nur")
        return PgCatalogDB(dsn)
    if low.startswith("sqlite:"):
        path = s[len("sqlite:"):].strip()
        if not path:
            raise SyncError("sqlite yo'li bo'sh: --db sqlite:data/katalog.db")
        return SqliteCatalogDB(path)
    raise SyncError(f"--db tushunilmadi: {s!r} (sqlite:<yo'l> yoki postgres)")
