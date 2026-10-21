"""
Tarkib ombori katalog bazasida (W3: oxsync.db — PgCatalogDB yoki SqliteCatalogDB, sql/001_katalog.sql jadvallari).

  DbSpecStore.connect()   — oxsync.db.open_db(): DATABASE_URL bo'lsa Postgres, bo'lmasa data/katalog.db (SQLite);
                            ulanmasa StoreError (jim JSON'ga o'tmaydi)
  spec_review_queue       — nomzodlar; extracted ustunida butun yozuv (ajratilgan faktlar, nomzodlar, sabablar)
  product_specs           — faktlar; kalit (ox_id, field, source); qiymat o'zgarsa yangi version qatori
  spec_sources            — manbalar.toml dagi manba (manufacturer, base_url), last_ok / last_error / robots_ok
  promote_approved()      — dashboard'da 'approved' qilingan, lekin fakti hali yozilmagan nomzodlar -> product_specs

Sahifa holati (ETag, sha256) — yig'uvchining o'z keshi: data/specs_state.json (bazada jadvali yo'q).
Snapshot (data/katalog.json) shu bazadan oxsync.snapshot.refresh() bilan quriladi (specs.store.rebuild_snapshot).
SQL '?' bilan yoziladi va baza belgisiga (PH) almashtiriladi — matnda boshqa '?' yoki '%' yo'q.
"""

import functools
import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from .store import (JsonSpecStore, SpecStore, StoreError, build_snapshot_specs, facts_from_queue_item, now_iso,
                    ox_id, page_value, product_id, rebuild_snapshot, same_value, snapshot_path)

log = logging.getLogger("specs.store_db")

PARSER_DB = {"jsonld": "jsonld", "table": "css", "pdf-link": "pdf"}
REQUIRED = ("_tx", "PH", "_json", "_ts", "_insert_id", "init_schema")
SUPERSEDED_BY = "avto:yangilandi"
QUEUE_COLS = "id, ox_id, candidate_url, extracted, confidence, status, created_at, reviewed_at, reviewed_by, note"


def _on_worker(fn):
    """Hamma baza ishi bitta ishchi oqimda (SQLite ulanishi o'zi ochilgan oqimga bog'langan; Postgres uchun ham
    tartibli). Async koddan asyncio.to_thread orqali chaqirish xavfsiz."""
    @functools.wraps(fn)
    def wrap(self, *a, **kw):
        if threading.get_ident() == self._worker_ident:
            return fn(self, *a, **kw)
        return self._pool.submit(fn, self, *a, **kw).result()
    return wrap


def catalog_db_class():
    """oxsync.db.CatalogDB (ImportError — paket yo'q)."""
    from oxsync import db as oxdb
    return getattr(oxdb, "CatalogDB", None)


def _dt(v) -> datetime | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(v) -> str:
    d = _dt(v)
    return d.astimezone().isoformat(timespec="seconds") if d else ""


def _loads(v) -> dict:
    if isinstance(v, dict):
        return dict(v)
    if isinstance(v, (str, bytes)) and v:
        try:
            d = json.loads(v)
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}
    return {}


class DbSpecStore(SpecStore):
    kind = "db"

    def __init__(self, db, state_dir: str | None = None):
        missing = [a for a in REQUIRED if not hasattr(db, a)]
        if missing:
            raise StoreError(f"oxsync.db CatalogDB API'si mos emas (yo'q: {', '.join(missing)})")
        self.db = db
        self._state = JsonSpecStore(state_dir)
        self._src_db_ids: dict[str, int] = {}
        try:
            db.close()                     # boshqa oqimda ochilgan ulanish — ishchi oqimda qaytadan ochiladi
        except Exception:
            pass
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="specs-db")
        self._worker_ident = self._pool.submit(threading.get_ident).result()
        self._closed = False

    @classmethod
    def connect(cls, state_dir: str | None = None) -> "DbSpecStore":
        store = None
        try:
            from oxsync.db import open_db
            store = cls(open_db(), state_dir)
            store.run(store.db.init_schema)
        except StoreError:
            raise
        except Exception as e:                       # xato matnida DSN (parol) bo'lishi mumkin — faqat turi
            if store is not None:
                store.close()
            raise StoreError(f"katalog bazasiga ulanmadi ({type(e).__name__})") from None
        return store

    def run(self, fn, *args, **kw):
        """Ixtiyoriy baza ishini (masalan oxsync.snapshot.refresh) shu omborning baza oqimida bajarish."""
        if threading.get_ident() == self._worker_ident:
            return fn(*args, **kw)
        return self._pool.submit(fn, *args, **kw).result()

    def _sql(self, text: str) -> str:
        return text if self.db.PH == "?" else text.replace("?", self.db.PH)

    def _x(self, cur, text: str, params=()):
        cur.execute(self._sql(text), params)
        return cur

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        close = getattr(self.db, "close", None)
        try:
            if callable(close):
                self.run(close)
        finally:
            self._pool.shutdown(wait=True)

    # ── yig'ish jurnali (W3 sync_runs / sync_state; job = specs:<manba>) ──
    @_on_worker
    def run_start(self, source_id: str) -> int | None:
        fn = getattr(self.db, "start_run", None)
        if not callable(fn):
            return None
        try:
            return fn(f"specs:{source_id}", source=source_id)
        except Exception as e:                       # jurnal — yordamchi; yig'ishni to'xtatmaydi
            log.warning("sync_runs yozilmadi: %s", type(e).__name__)
            return None

    @_on_worker
    def run_finish(self, run_id: int | None, source_id: str, report: dict) -> None:
        fn = getattr(self.db, "finish_run", None)
        if not callable(fn):
            return
        try:
            fn(run_id, f"specs:{source_id}", ok=bool(report.get("ok")), source=source_id,
               rows_in=int(report.get("pages") or 0),
               rows_changed=int(report.get("queued") or 0) + int(report.get("approved_facts") or 0),
               error=report.get("error") or None)
        except Exception as e:
            log.warning("sync_runs yakunlanmadi: %s", type(e).__name__)

    # ── manbalar ──
    @_on_worker
    def register_source(self, src) -> int | None:
        """manbalar.toml dagi manba -> spec_sources qatori (id). approved = enabled (egasi yoqqan)."""
        params = (src.manufacturer, src.base_url)
        with self.db._tx() as cur:
            row = self._x(cur, "SELECT id FROM spec_sources WHERE manufacturer = ? AND base_url = ?", params).fetchone()
            if row:
                sid = int(row[0])
                self._x(cur, "UPDATE spec_sources SET parser = ?, refresh_days = ?, approved = ? WHERE id = ?",
                        (PARSER_DB.get(src.parser, "jsonld"), src.refresh_days, bool(src.enabled), sid))
            else:
                sid = self.db._insert_id(cur, self._sql(
                    "INSERT INTO spec_sources (manufacturer, base_url, parser, refresh_days, approved) "
                    "VALUES (?, ?, ?, ?, ?)"), (*params, PARSER_DB.get(src.parser, "jsonld"), src.refresh_days,
                                                 bool(src.enabled)))
        self._src_db_ids[src.id] = sid
        return sid

    # ── navbat ──
    def _row(self, r) -> dict:
        e = _loads(r[3])
        e.update(id=str(r[0]), product_id=product_id(r[1]), url=r[2] or e.get("url", ""), confidence=r[4],
                 status=r[5], created_at=_iso(r[6]), decided_at=_iso(r[7]), decided_by=r[8] or "", note=r[9] or "")
        return e

    @_on_worker
    def queue_add(self, entry: dict) -> tuple[str, bool]:
        e = dict(entry)
        pid = product_id(e.get("product_id") or "")
        if not pid:
            raise StoreError("bazadagi navbatga mahsulotsiz nomzod yozilmaydi (ox_id NOT NULL)")
        e["product_id"] = pid
        oid, url, fh = ox_id(pid), e.get("url", ""), e.get("facts_hash", "")
        now = self.db._ts(datetime.now(timezone.utc))
        with self.db._tx() as cur:
            rows = self._x(cur, "SELECT id, status, extracted FROM spec_review_queue WHERE ox_id = ? AND "
                                "candidate_url = ? ORDER BY id", (oid, url)).fetchall()
            for rid, _status, ext in rows:
                ext = _loads(ext)
                if ext.get("facts_hash") == fh and ext.get("source_id") == e.get("source_id"):
                    return str(rid), False
            e.pop("id", None)
            e.pop("status", None)
            new_id = self.db._insert_id(cur, self._sql(
                "INSERT INTO spec_review_queue (ox_id, candidate_url, extracted, confidence, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)"), (oid, url, self.db._json(e), e.get("confidence"), "pending", now))
            for rid, status, _ext in rows:
                if status == "pending":
                    self._x(cur, "UPDATE spec_review_queue SET status = ?, reviewed_at = ?, reviewed_by = ?, note = ? "
                                 "WHERE id = ?", ("rejected", now, SUPERSEDED_BY, f"yangiroq nomzod #{new_id}", rid))
        return str(new_id), True

    @_on_worker
    def queue_list(self, status: str | None = "pending", limit: int | None = None) -> list[dict]:
        sql = f"SELECT {QUEUE_COLS} FROM spec_review_queue"
        params: tuple = ()
        if status is not None:
            sql += " WHERE status = ?"
            params = (status,)
        sql += " ORDER BY confidence DESC, id"
        with self.db._tx(write=False) as cur:
            rows = self._x(cur, sql, params).fetchall()
        out = [self._row(r) for r in rows]
        return out[:limit] if limit else out

    @_on_worker
    def queue_get(self, qid: str) -> dict | None:
        try:
            rid = int(qid)
        except (TypeError, ValueError):
            return None
        with self.db._tx(write=False) as cur:
            r = self._x(cur, f"SELECT {QUEUE_COLS} FROM spec_review_queue WHERE id = ?", (rid,)).fetchone()
        return self._row(r) if r else None

    @_on_worker
    def approve(self, qid: str, *, by: str, product_ids=None, fields=None, values=None, publish: bool = True) -> int:
        """Nomzodni tasdiqlash: faktlar product_specs ga (bitta tranzaksiyada) va publish=True bo'lsa snapshot qayta
        quriladi (dashboard'dan tasdiq darhol botga chiqsin; yig'uvchi oxirida bir marta quradi — publish=False)."""
        if not by:
            raise StoreError("kim tasdiqlagani (by) shart")
        try:
            rid = int(qid)
        except (TypeError, ValueError):
            raise StoreError(f"navbatda yo'q: {qid}") from None
        try:
            with self.db._tx() as cur:
                r = self._x(cur, f"SELECT {QUEUE_COLS} FROM spec_review_queue WHERE id = ?", (rid,)).fetchone()
                if not r:
                    raise StoreError(f"navbatda yo'q: {qid}")
                item = self._row(r)
                if item["status"] != "pending":
                    raise StoreError(f"{qid} allaqachon {item['status']}")
                n = self._write_facts(cur, item, by=by, product_ids=product_ids, fields=fields, values=values)
                self._x(cur, "UPDATE spec_review_queue SET status = ?, reviewed_at = ?, reviewed_by = ?, "
                             "extracted = ? WHERE id = ?", ("approved", self.db._ts(datetime.now(timezone.utc)), by,
                                                            self.db._json(self._entry_for_db(item)), rid))
        except StoreError:
            raise
        except Exception as e:                       # masalan FK: tanlangan mahsulot bazada yo'q
            raise StoreError(f"tasdiqlanmadi ({type(e).__name__}: {e})"[:300]) from None
        if publish:
            ok, msg = rebuild_snapshot(self)
            if not ok:                               # fayl hali yo'q (sync_ox yaratmagan) — ogohlantirish emas
                (log.warning if os.path.exists(snapshot_path()) else log.info)(
                    "snapshot qayta qurilmadi (keyingi sync_ox quradi): %s", msg)
        return n

    def _entry_for_db(self, item: dict) -> dict:
        e = {k: v for k, v in item.items() if k not in ("id", "status", "created_at", "decided_at", "decided_by",
                                                         "note")}
        e["facts_written"] = True
        return e

    def _write_facts(self, cur, item: dict, *, by: str, product_ids=None, fields=None, values=None) -> int:
        facts = facts_from_queue_item(item, by=by, product_ids=product_ids, fields=fields, values=values)
        item["approved_products"] = sorted({f["product_id"] for f in facts})
        item["approved_fields"] = sorted({f["field"] for f in facts})
        return self._upsert(cur, facts)

    @_on_worker
    def promote_approved(self) -> int:
        """Dashboard (yoki boshqa yo'l) 'approved' qilgan, fakti yozilmagan nomzodlar -> product_specs."""
        n = 0
        with self.db._tx() as cur:
            rows = self._x(cur, f"SELECT {QUEUE_COLS} FROM spec_review_queue WHERE status = ?",
                           ("approved",)).fetchall()
            for r in rows:
                item = self._row(r)
                if item.get("facts_written"):
                    continue
                n += self._write_facts(cur, item, by=item.get("decided_by") or "dashboard")
                self._x(cur, "UPDATE spec_review_queue SET extracted = ? WHERE id = ?",
                        (self.db._json(self._entry_for_db(item)), int(r[0])))
        return n

    @_on_worker
    def reject(self, qid: str, *, by: str, note: str = "") -> bool:
        try:
            rid = int(qid)
        except (TypeError, ValueError):
            return False
        with self.db._tx() as cur:
            cur = self._x(cur, "UPDATE spec_review_queue SET status = ?, reviewed_at = ?, reviewed_by = ?, note = ? "
                               "WHERE id = ? AND status = ?",
                          ("rejected", self.db._ts(datetime.now(timezone.utc)), by or "?", note, rid, "pending"))
            return (cur.rowcount or 0) > 0

    # ── faktlar ──
    def _upsert(self, cur, facts: list[dict]) -> int:
        n = 0
        for f in facts:
            oid = ox_id(f["product_id"])
            src_db = self._src_db_ids.get(f.get("source_id") or "") if f.get("source") == "site" else None
            row = self._x(cur, "SELECT id, value_uz, value_ru, version FROM product_specs WHERE ox_id = ? AND "
                               "field = ? AND source = ? ORDER BY version DESC, id DESC LIMIT 1",
                          (oid, f["field"], f["source"])).fetchone()
            approved_at = self.db._ts(_dt(f.get("approved_at")) or datetime.now(timezone.utc))
            fetched_at = self.db._ts(_dt(f.get("fetched_at")))
            if row and row[1] == f.get("value_uz") and row[2] == f.get("value_ru"):
                self._x(cur, "UPDATE product_specs SET approved = ?, approved_by = ?, approved_at = ?, stale = ?, "
                             "url = ?, fetched_at = ?, confidence = ?, source_id = ? WHERE id = ?",
                        (bool(f.get("approved")), f.get("approved_by"), approved_at, False, f.get("url"),
                         fetched_at, f.get("confidence"), src_db, int(row[0])))
            else:
                self._x(cur, "INSERT INTO product_specs (ox_id, field, value_uz, value_ru, source, source_id, url, "
                             "fetched_at, confidence, approved, approved_by, approved_at, stale, version, created_at) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (oid, f["field"], f.get("value_uz"), f.get("value_ru"), f["source"], src_db, f.get("url"),
                         fetched_at, f.get("confidence"), bool(f.get("approved")), f.get("approved_by"), approved_at,
                         False, (int(row[3] or 1) + 1) if row else 1, self.db._ts(datetime.now(timezone.utc))))
            n += 1
        return n

    @_on_worker
    def facts_upsert(self, facts: list[dict]) -> int:
        try:
            with self.db._tx() as cur:
                return self._upsert(cur, facts)
        except StoreError:
            raise
        except Exception as e:                       # masalan FK: mahsulot bazada yo'q
            raise StoreError(f"faktlar yozilmadi ({type(e).__name__}: {e})"[:300]) from None

    def _latest(self, cur, where: str, params) -> list[dict]:
        rows = self._x(cur, "SELECT id, ox_id, field, value_uz, value_ru, source, url, fetched_at, approved, stale, "
                            "version, approved_by, approved_at, confidence FROM product_specs WHERE " + where +
                       " ORDER BY ox_id, field, source, version DESC, id DESC", params).fetchall()
        keys = ("id", "ox_id", "field", "value_uz", "value_ru", "source", "url", "fetched_at", "approved", "stale",
                "version", "approved_by", "approved_at", "confidence")
        out, seen = [], set()
        for r in rows:
            d = dict(zip(keys, r))
            k = (d["ox_id"], d["field"], d["source"])
            if k in seen:
                continue
            seen.add(k)
            d["product_id"] = product_id(d["ox_id"])
            d["approved"], d["stale"] = bool(d["approved"]), bool(d["stale"])
            d["fetched_at"], d["approved_at"] = _iso(d["fetched_at"]), _iso(d["approved_at"])
            out.append(d)
        return out

    @_on_worker
    def facts_for(self, product: str) -> list[dict]:
        with self.db._tx(write=False) as cur:
            return self._latest(cur, "ox_id = ?", (ox_id(product),))

    @_on_worker
    def refresh_from_page(self, url: str, product_ids, fields: dict) -> dict:
        """JsonSpecStore.refresh_from_page bilan bir xil qoida (oxirgi versiya qatorlari bo'yicha)."""
        res = {"same": [], "stale": [], "restored": [], "changed": [], "new": []}
        fields = {k: page_value(v) for k, v in fields.items()}
        oids = sorted({ox_id(product_id(p)) for p in product_ids if p})
        now = self.db._ts(datetime.now(timezone.utc))
        with self.db._tx() as cur:
            have: dict[str, set[str]] = {}
            for oid in oids:
                for f in self._latest(cur, "ox_id = ? AND source = ? AND approved = ?", (oid, "site", True)):
                    fname = f["field"]
                    have.setdefault(fname, set()).add(oid)
                    if fname in fields:
                        if same_value(fields[fname], f):
                            if f["url"] == url and f["stale"]:
                                self._x(cur, "UPDATE product_specs SET stale = ?, fetched_at = ? WHERE id = ?",
                                        (False, now, f["id"]))
                                res["restored"].append(fname)
                            res["same"].append(fname)
                        else:
                            res["changed"].append(fname)
                    elif f["url"] == url and not f["stale"]:
                        self._x(cur, "UPDATE product_specs SET stale = ? WHERE id = ?", (True, f["id"]))
                        res["stale"].append(fname)
            res["new"] = [k for k in fields if not set(oids) <= have.get(k, set())]
        return {k: sorted(set(v)) for k, v in res.items()}

    @_on_worker
    def snapshot_specs(self) -> dict[str, list[dict]]:
        with self.db._tx(write=False) as cur:
            rows = self._latest(cur, "approved = ? AND stale = ?", (True, False))
        return build_snapshot_specs(rows)

    # ── holat (yig'uvchi keshi — JSON) ──
    def page_get(self, url: str) -> dict | None:
        return self._state.page_get(url)

    def page_set(self, url: str, data: dict) -> None:
        self._state.page_set(url, data)

    def source_get(self, source_id: str) -> dict:
        return self._state.source_get(source_id)

    def source_set(self, source_id: str, data: dict) -> None:
        self._state.source_set(source_id, data)
        if self._src_db_ids.get(source_id) is not None:
            self.run(self._source_set_db, source_id, data)

    def _source_set_db(self, source_id: str, data: dict) -> None:
        sid = self._src_db_ids[source_id]
        with self.db._tx() as cur:
            if data.get("last_ok"):
                self._x(cur, "UPDATE spec_sources SET last_ok = ? WHERE id = ?",
                        (self.db._ts(_dt(data["last_ok"])), sid))
            if "last_error" in data or "robots_ok" in data:
                self._x(cur, "UPDATE spec_sources SET last_error = ?, robots_ok = ? WHERE id = ?",
                        ((data.get("last_error") or None), data.get("robots_ok"), sid))

    @_on_worker
    def stats(self) -> dict:
        with self.db._tx(write=False) as cur:
            q = self._x(cur, "SELECT status, COUNT(*) FROM spec_review_queue GROUP BY status").fetchall()
            facts = self._latest(cur, "1 = 1", ())
        st = self._state.stats()
        return {"kind": f"db:{getattr(self.db, 'kind', '?')}", "navbat": {r[0]: int(r[1]) for r in q},
                "faktlar": len(facts), "tasdiqlangan": sum(1 for f in facts if f["approved"] and not f["stale"]),
                "eskirgan": sum(1 for f in facts if f["stale"]),
                "qolda": sum(1 for f in facts if f["source"] == "manual"), "sahifalar": st.get("sahifalar", 0),
                "yangilangan": now_iso()}
