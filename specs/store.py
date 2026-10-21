"""
Tarkib ma'lumotlari ombori: tasdiqlash navbati, faktlar (product_specs), sahifa va manba holati.

  open_store()  — SPECS_STORE=auto|db|json (standart auto):
                  auto: DATABASE_URL bor va oxsync.db.CatalogDB import bo'lsa — DbSpecStore (Postgres, W3),
                        aks holda JsonSpecStore (data/specs_queue.json, specs_facts.json, specs_state.json);
                  DATABASE_URL bor-u, baza ulanmasa — XATO (jim JSON'ga o'tish ma'lumotni ikkiga bo'lib yuboradi).
  JsonSpecStore — fayllar atomar yoziladi (.tmp + os.replace), jarayonlararo qulf (data/specs.lock).

Holatlar dashboard bilan bir xil (sql/001_katalog.sql): navbat — pending | approved | rejected (+ superseded:
o'sha sahifadan yangiroq nomzod keldi); fakt — approved, stale (saytdan yo'qolgan: o'chirilmaydi, botga chiqmaydi).
Mahsulot id — snapshot'dagi kabi "ox:<id>" (bazada ox_id = "<id>").

Bot uchun: snapshot_specs() -> {product_id: [{"field","value_uz","value_ru","source","url","fetched_at"}]} —
faqat approved, stale emas, kamida bitta tilda qiymati bor; bir maydonda qo'lda kiritilgani saytnikidan ustun.
"""

import hashlib
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from . import FIELDS

log = logging.getLogger("specs.store")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUSES = ("pending", "approved", "rejected", "superseded")
HISTORY_KEEP = 5


class StoreError(RuntimeError):
    """Ombor ishlamaydi yoki fayl buzilgan — job xato bilan tugaydi (POYDEVOR 7-oltin qoida)."""


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def data_dir() -> str:
    d = os.getenv("DATA_DIR", "").strip().strip('"').strip("'") or os.path.join(BASE_DIR, "data")
    return d if os.path.isabs(d) else os.path.join(BASE_DIR, d)    # sunop.config bilan bir xil (nisbiy — loyihaga)


def snapshot_path() -> str:
    p = os.getenv("KATALOG_SNAPSHOT", "").strip()
    if not p:
        return os.path.join(data_dir(), "katalog.json")
    return p if os.path.isabs(p) else os.path.join(BASE_DIR, p)


def ox_id(product_id: str) -> str:
    pid = str(product_id or "")
    return pid[3:] if pid.startswith("ox:") else pid


def product_id(value: str) -> str:
    v = str(value or "").strip()
    return v if not v or v.startswith("ox:") else f"ox:{v}"


def queue_id(source_id: str, url: str, product: str, facts_hash: str) -> str:
    h = hashlib.sha1(f"{source_id}|{url}|{product}|{facts_hash}".encode("utf-8")).hexdigest()
    return "q" + h[:12]


def write_json_atomic(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=False)
        f.flush()
        os.fsync(f.fileno())
    for attempt in range(20):                            # Windows: o'quvchi faylni ochib turgan bo'lishi mumkin
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


class _FileLock:
    """Jarayonlararo oddiy qulf (O_EXCL). 120 s dan eski qulf — o'lgan jarayonniki, olib tashlanadi."""

    def __init__(self, path: str, timeout: float = 30.0, stale: float = 120.0):
        self.path, self.timeout, self.stale = path, timeout, stale
        self._fd: int | None = None

    def acquire(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        t0 = time.monotonic()
        while True:
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self._fd, f"{os.getpid()} {time.time():.0f}".encode())
                return
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.remove(self.path)
                        continue
                except OSError:
                    continue
                if time.monotonic() - t0 > self.timeout:
                    raise StoreError(f"qulf band: {self.path}") from None
                time.sleep(0.05)

    def release(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None
                try:
                    os.remove(self.path)
                except OSError:
                    pass


class SpecStore:
    """Umumiy API (JSON va baza bir xil). Hamma metod sinxron: async koddan asyncio.to_thread bilan."""

    kind = "base"

    def register_source(self, src) -> int | None:
        """Manbani omborga tanitish (bazada spec_sources qatori). JSON'da kerak emas."""
        return None

    def promote_approved(self) -> int:
        """Boshqa yo'l bilan (dashboard) tasdiqlangan nomzodlarning faktlarini yozish. JSON'da approve() o'zi yozadi."""
        return 0

    def close(self) -> None:
        pass

    def run_start(self, source_id: str) -> int | None:
        """Yig'ish boshlandi (bazada sync_runs, job = specs:<id>). JSON'da holat faylining o'zi yetarli."""
        return None

    def run_finish(self, run_id: int | None, source_id: str, report: dict) -> None:
        """Yig'ish natijasi: ok bo'lsa sync_state.last_ok, aks holda last_error (POYDEVOR 7-oltin qoida)."""
        return None

    # ── navbat ──
    def queue_add(self, entry: dict) -> tuple[str, bool]:
        raise NotImplementedError

    def queue_list(self, status: str | None = "pending", limit: int | None = None) -> list[dict]:
        raise NotImplementedError

    def queue_get(self, qid: str) -> dict | None:
        raise NotImplementedError

    def approve(self, qid: str, *, by: str, product_ids=None, fields=None, values=None, publish: bool = True) -> int:
        """Faktlarni tasdiqlash; publish — snapshot'ni darhol qayta qurish (bazali omborda)."""
        raise NotImplementedError

    def reject(self, qid: str, *, by: str, note: str = "") -> bool:
        raise NotImplementedError

    # ── faktlar ──
    def facts_upsert(self, facts: list[dict]) -> int:
        raise NotImplementedError

    def facts_for(self, product: str) -> list[dict]:
        raise NotImplementedError

    def refresh_from_page(self, url: str, product_ids, fields: dict) -> dict:
        raise NotImplementedError

    def snapshot_specs(self) -> dict[str, list[dict]]:
        raise NotImplementedError

    # ── holat (yig'uvchi keshi: ETag, sha256, last_ok) ──
    def page_get(self, url: str) -> dict | None:
        raise NotImplementedError

    def page_set(self, url: str, data: dict) -> None:
        raise NotImplementedError

    def source_get(self, source_id: str) -> dict:
        raise NotImplementedError

    def source_set(self, source_id: str, data: dict) -> None:
        raise NotImplementedError

    def stats(self) -> dict:
        raise NotImplementedError


def page_value(v) -> dict:
    """refresh_from_page kirishi: satr (asl matn) yoki {"value", "value_uz", "value_ru"}."""
    if isinstance(v, dict):
        return {"value": v.get("value"), "value_uz": v.get("value_uz"), "value_ru": v.get("value_ru")}
    return {"value": v, "value_uz": None, "value_ru": None}


def same_value(new: dict, stored: dict) -> bool:
    """Sahifadagi qiymat tasdiqlangani bilan bir xilmi. Bazada asl matn saqlanmaydi (faqat uz/ru), tasdiqlovchi
    tarjima qo'shgan bo'lishi mumkin — shuning uchun ikki yo'l: uz/ru juftligi teng yoki asl matn ulardan biri."""
    if (new.get("value_uz") or new.get("value_ru")) and \
            (new.get("value_uz"), new.get("value_ru")) == (stored.get("value_uz"), stored.get("value_ru")):
        return True
    v = new.get("value")
    return bool(v) and v in (stored.get("value"), stored.get("value_uz"), stored.get("value_ru"))


def _fact_key(f: dict) -> tuple[str, str, str]:
    return (f.get("product_id", ""), f.get("field", ""), f.get("source", ""))


def _snapshot_entry(f: dict) -> dict:
    return {"field": f["field"], "value_uz": f.get("value_uz"), "value_ru": f.get("value_ru"),
            "source": f.get("source"), "url": f.get("url") or "", "fetched_at": f.get("fetched_at") or ""}


def facts_from_queue_item(item: dict, *, by: str, product_ids=None, fields=None, values=None) -> list[dict]:
    """Navbat elementidan tasdiqlangan faktlar (har mahsulot x maydon). values — tasdiqlovchi tuzatgan matn:
    {"tarkib": {"value_uz": "...", "value_ru": "..."}} (masalan tarjima qo'shdi)."""
    ext = item.get("extracted") or {}
    ext_fields = ext.get("fields") or {}
    pids = [product_id(p) for p in (product_ids or [item.get("product_id")]) if p]
    if not pids:
        raise StoreError(f"{item.get('id')}: mahsulot tanlanmagan (bog'lanish topilmadi) — product_ids bering")
    chosen = [f for f in (fields or ext_fields.keys()) if f in ext_fields and f in FIELDS]
    ts = now_iso()
    out = []
    for pid in pids:
        for fname in chosen:
            fv = ext_fields[fname]
            fix = (values or {}).get(fname) or {}
            out.append({
                "product_id": pid, "field": fname,
                "value": fv.get("value"), "lang": fv.get("lang"), "label": fv.get("label"),
                "value_uz": fix.get("value_uz", fv.get("value_uz")),
                "value_ru": fix.get("value_ru", fv.get("value_ru")),
                "source": "site", "source_id": item.get("source_id"), "url": item.get("url"),
                "fetched_at": item.get("fetched_at") or ts, "confidence": item.get("confidence"),
                "approved": True, "approved_by": by, "approved_at": ts, "stale": False, "queue_id": item.get("id"),
            })
    return out


class JsonSpecStore(SpecStore):
    kind = "json"

    def __init__(self, directory: str | None = None):
        self.dir = directory or data_dir()
        self.paths = {"queue": os.path.join(self.dir, "specs_queue.json"),
                      "facts": os.path.join(self.dir, "specs_facts.json"),
                      "state": os.path.join(self.dir, "specs_state.json")}
        self._lock = _FileLock(os.path.join(self.dir, "specs.lock"))
        self._rlock = threading.RLock()
        self._depth = 0
        self._docs: dict[str, dict] = {}
        self._dirty: set[str] = set()

    # ── tranzaksiya ──
    @contextmanager
    def tx(self):
        """Bir nechta o'zgarish — bitta qulf va bitta yozish (xato bo'lsa hech narsa yozilmaydi)."""
        with self._rlock:
            if self._depth == 0:
                self._lock.acquire()
                self._docs, self._dirty = {}, set()
            self._depth += 1
            ok = False
            try:
                yield self
                ok = True
            finally:
                self._depth -= 1
                if self._depth == 0:
                    try:
                        if ok:
                            for name in sorted(self._dirty):
                                write_json_atomic(self.paths[name], self._docs[name])
                    finally:
                        self._docs, self._dirty = {}, set()
                        self._lock.release()

    def _doc(self, name: str, write: bool = False) -> dict:
        if name not in self._docs:
            path = self.paths[name]
            try:
                with open(path, encoding="utf-8") as f:
                    doc = json.load(f)
                if not isinstance(doc, dict):
                    raise ValueError("obyekt emas")
            except FileNotFoundError:
                doc = {}
            except (OSError, ValueError) as e:
                raise StoreError(f"{path} o'qilmadi ({e}) — fayl buzilgan, qo'lda tekshiring") from None
            doc.setdefault("version", 1)
            doc.setdefault({"queue": "items", "facts": "facts"}.get(name, "pages"),
                           [] if name in ("queue", "facts") else {})
            if name == "state":
                doc.setdefault("sources", {})
            self._docs[name] = doc
        if write:
            self._dirty.add(name)
        return self._docs[name]

    # ── navbat ──
    def queue_add(self, entry: dict) -> tuple[str, bool]:
        """Yangi nomzod. Xuddi shu (manba, url, mahsulot, faktlar) bor bo'lsa — takrorlanmaydi (last_seen_at
        yangilanadi). O'sha sahifadan eski 'pending' nomzod bo'lsa — 'superseded'."""
        e = dict(entry)
        e["product_id"] = product_id(e.get("product_id") or "") or None
        qid = e.get("id") or queue_id(e.get("source_id", ""), e.get("url", ""), e.get("product_id") or "",
                                      e.get("facts_hash", ""))
        ts = now_iso()
        with self.tx():
            items = self._doc("queue", write=True)["items"]
            for it in items:
                if it.get("id") == qid:
                    it["last_seen_at"] = ts
                    return qid, False
            for it in items:
                if (it.get("status") == "pending" and it.get("url") == e.get("url")
                        and it.get("source_id") == e.get("source_id")
                        and (it.get("product_id") == e.get("product_id") or not e.get("product_id"))):
                    it["status"], it["replaced_by"], it["decided_at"] = "superseded", qid, ts
            e.update(id=qid, status="pending", created_at=ts, last_seen_at=ts, decided_by="", decided_at="")
            items.append(e)
        return qid, True

    def queue_list(self, status: str | None = "pending", limit: int | None = None) -> list[dict]:
        with self.tx():
            items = [dict(i) for i in self._doc("queue")["items"] if status is None or i.get("status") == status]
        items.sort(key=lambda i: (-(i.get("confidence") or 0), i.get("created_at") or ""))
        return items[:limit] if limit else items

    def queue_get(self, qid: str) -> dict | None:
        with self.tx():
            return next((dict(i) for i in self._doc("queue")["items"] if i.get("id") == qid), None)

    def approve(self, qid: str, *, by: str, product_ids=None, fields=None, values=None, publish: bool = True) -> int:
        """publish JSON'da ta'sirsiz: snapshot faqat katalog bazasidan quriladi."""
        if not by:
            raise StoreError("kim tasdiqlagani (by) shart")
        with self.tx():
            items = self._doc("queue", write=True)["items"]
            it = next((i for i in items if i.get("id") == qid), None)
            if it is None:
                raise StoreError(f"navbatda yo'q: {qid}")
            if it.get("status") != "pending":
                raise StoreError(f"{qid} allaqachon {it.get('status')}")
            facts = facts_from_queue_item(it, by=by, product_ids=product_ids, fields=fields, values=values)
            n = self.facts_upsert(facts)
            it.update(status="approved", decided_by=by, decided_at=now_iso(),
                      approved_products=sorted({f["product_id"] for f in facts}),
                      approved_fields=sorted({f["field"] for f in facts}))
        return n

    def reject(self, qid: str, *, by: str, note: str = "") -> bool:
        with self.tx():
            it = next((i for i in self._doc("queue", write=True)["items"] if i.get("id") == qid), None)
            if it is None or it.get("status") != "pending":
                return False
            it.update(status="rejected", decided_by=by or "?", decided_at=now_iso(), note=note)
        return True

    # ── faktlar ──
    def facts_upsert(self, facts: list[dict]) -> int:
        """Kalit (mahsulot, maydon, manba turi). Qiymat o'zgarsa — eski versiya history'ga, version += 1."""
        n = 0
        with self.tx():
            rows = self._doc("facts", write=True)["facts"]
            index = {_fact_key(r): r for r in rows}
            for f in facts:
                f = dict(f)
                f["product_id"] = product_id(f.get("product_id"))
                if not f["product_id"] or f.get("field") not in FIELDS or f.get("source") not in ("site", "manual"):
                    raise StoreError(f"noto'g'ri fakt: {f.get('product_id')!r} {f.get('field')!r} {f.get('source')!r}")
                old = index.get(_fact_key(f))
                if old is None:
                    f.setdefault("version", 1)
                    f.setdefault("history", [])
                    f.setdefault("created_at", now_iso())
                    rows.append(f)
                    index[_fact_key(f)] = f
                    n += 1
                    continue
                same = all(old.get(k) == f.get(k) for k in ("value_uz", "value_ru", "value"))
                if not same:
                    hist = old.get("history") or []
                    hist.insert(0, {k: old.get(k) for k in ("value", "value_uz", "value_ru", "url", "approved_at",
                                                            "approved_by", "version")})
                    f["history"] = hist[:HISTORY_KEEP]
                    f["version"] = int(old.get("version") or 1) + 1
                else:
                    f["history"] = old.get("history") or []
                    f["version"] = old.get("version") or 1
                f["created_at"] = old.get("created_at") or now_iso()
                old.clear()
                old.update(f)
                n += 1
        return n

    def facts_for(self, product: str) -> list[dict]:
        pid = product_id(product)
        with self.tx():
            return [dict(f) for f in self._doc("facts")["facts"] if f.get("product_id") == pid]

    def refresh_from_page(self, url: str, product_ids, fields: dict) -> dict:
        """Qayta yig'ilgan sahifa faktlarini mahsulotning tasdiqlangan sayt faktlari bilan solishtirish:
        same — qiymat o'sha; restored — stale edi, sahifada qaytdi (yana botga chiqadi); changed — qiymat boshqa
        (qaysi url'dan bo'lsa ham; eski tasdiqlangani qoladi, yangisi navbatga); stale — SHU url'dan tasdiqlangan,
        sahifada endi yo'q, HOZIR eskirgan deb belgilandi (o'chirilmaydi, botga chiqmaydi); new — mahsulotda hali
        sayt fakti yo'q maydonlar. stale/restored bo'sh bo'lmasa — snapshot qayta qurilishi kerak."""
        pids = {product_id(p) for p in product_ids if p}
        fields = {k: page_value(v) for k, v in fields.items()}
        res = {"same": [], "stale": [], "restored": [], "changed": [], "new": []}
        ts = now_iso()
        with self.tx():
            rows = self._doc("facts", write=True)["facts"]
            have: dict[str, set[str]] = {}
            for f in rows:
                if f.get("source") != "site" or f.get("product_id") not in pids or not f.get("approved"):
                    continue
                fname = f["field"]
                have.setdefault(fname, set()).add(f["product_id"])
                if fname in fields:
                    if same_value(fields[fname], f):
                        if f.get("url") == url:
                            if f.get("stale"):
                                res["restored"].append(fname)
                            f.update(stale=False, checked_at=ts)
                        res["same"].append(fname)
                    else:
                        res["changed"].append(fname)
                elif f.get("url") == url and not f.get("stale"):
                    f.update(stale=True, stale_at=ts)
                    res["stale"].append(fname)
            res["new"] = [k for k in fields if not pids <= have.get(k, set())]
        return {k: sorted(set(v)) for k, v in res.items()}

    def snapshot_specs(self) -> dict[str, list[dict]]:
        with self.tx():
            rows = [dict(f) for f in self._doc("facts")["facts"]]
        return build_snapshot_specs(rows)

    # ── holat ──
    def page_get(self, url: str) -> dict | None:
        with self.tx():
            p = self._doc("state")["pages"].get(url)
            return dict(p) if p else None

    def page_set(self, url: str, data: dict) -> None:
        with self.tx():
            pages = self._doc("state", write=True)["pages"]
            cur = pages.get(url) or {}
            cur.update(data)
            pages[url] = cur

    def source_get(self, source_id: str) -> dict:
        with self.tx():
            return dict(self._doc("state")["sources"].get(source_id) or {})

    def source_set(self, source_id: str, data: dict) -> None:
        with self.tx():
            srcs = self._doc("state", write=True)["sources"]
            cur = srcs.get(source_id) or {}
            cur.update(data)
            srcs[source_id] = cur

    def stats(self) -> dict:
        with self.tx():
            items = self._doc("queue")["items"]
            facts = self._doc("facts")["facts"]
            pages = self._doc("state")["pages"]
        by_status: dict[str, int] = {}
        for i in items:
            by_status[i.get("status", "?")] = by_status.get(i.get("status", "?"), 0) + 1
        return {"kind": self.kind, "navbat": by_status, "faktlar": len(facts),
                "tasdiqlangan": sum(1 for f in facts if f.get("approved") and not f.get("stale")),
                "eskirgan": sum(1 for f in facts if f.get("stale")),
                "qolda": sum(1 for f in facts if f.get("source") == "manual"), "sahifalar": len(pages)}


def build_snapshot_specs(rows: list[dict]) -> dict[str, list[dict]]:
    """Faktlar -> snapshot "specs" (QURILISH_REJASI.md §1). Botga faqat tasdiqlangan, eskirmagan, matni bor fakt."""
    best: dict[tuple[str, str], dict] = {}
    for f in rows:
        if not f.get("approved") or f.get("stale") or f.get("field") not in FIELDS:
            continue
        if not (f.get("value_uz") or f.get("value_ru")):
            continue                                     # faqat inglizcha/noma'lum til — tarjima kutilmoqda
        key = (f.get("product_id", ""), f["field"])
        cur = best.get(key)
        if cur is None or (f.get("source") == "manual" and cur.get("source") != "manual"):
            best[key] = f
    out: dict[str, list[dict]] = {}
    order = {name: i for i, name in enumerate(FIELDS)}
    for (pid, _fname), f in sorted(best.items(), key=lambda kv: (kv[0][0], order[kv[0][1]])):
        out.setdefault(pid, []).append(_snapshot_entry(f))
    return out


def open_store(mode: str | None = None, directory: str | None = None) -> SpecStore:
    """SPECS_STORE=auto|db|json. auto: oxsync.db bor bo'lsa — katalog bazasi (DATABASE_URL -> Postgres, bo'lmasa
    data/katalog.db SQLite: sync_ox va snapshot ham shu bazadan), oxsync yo'q bo'lsa — JSON fayllar."""
    mode = (mode or os.getenv("SPECS_STORE", "auto")).strip().lower() or "auto"
    if mode not in ("auto", "db", "json"):
        raise StoreError(f"SPECS_STORE={mode!r}: faqat auto/db/json")
    if mode == "json":
        return JsonSpecStore(directory)
    try:
        from .store_db import DbSpecStore, catalog_db_class
        cls = catalog_db_class()
    except ImportError as e:
        cls, why = None, f"oxsync.db mavjud emas ({e.__class__.__name__})"
    else:
        why = "" if cls is not None else "oxsync.db.CatalogDB topilmadi"
    if cls is None:
        if mode == "db":
            raise StoreError(f"SPECS_STORE=db, lekin {why}")
        log.warning("tarkib ombori: JSON (%s) — snapshot'ga faktlar bazasiz chiqmaydi", why)
        return JsonSpecStore(directory)
    return DbSpecStore.connect(state_dir=directory)     # ulanmasa — StoreError (jim JSON'ga o'tmaydi)


def read_state_file(directory: str | None = None) -> dict:
    """specs_state.json ni qulfsiz, faqat o'qish (dry-run: hech narsa yaratilmaydi). Yo'q/buzilgan — {}."""
    path = os.path.join(directory or data_dir(), "specs_state.json")
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def rebuild_snapshot(store: SpecStore, path: str | None = None) -> tuple[bool, str]:
    """Tasdiqlangan faktlar botga chiqsin: oxsync.snapshot.refresh(db, data/katalog.json) (QURILISH_REJASI §1).
    Snapshot faylini birinchi marta sync_ox yaratadi; fayl yo'q bo'lsa — qurilmaydi (bo'sh katalog yozilmasin)."""
    path = path or snapshot_path()
    if store.kind != "db":
        return False, ("JSON ombor: snapshot faqat katalog bazasidan quriladi (oxsync) — faktlar "
                       "data/specs_facts.json da")
    if not os.path.exists(path):
        return False, f"snapshot hali yo'q ({path}) — avval sync_ox ishlasin"
    try:
        from oxsync import snapshot as oxsnap
        run = getattr(store, "run", None)
        if callable(run):
            run(oxsnap.refresh, store.db, path)            # bazaning o'z oqimida (SQLite)
        else:
            oxsnap.refresh(store.db, path)
    except ImportError:
        return False, "oxsync.snapshot mavjud emas"
    except Exception as e:
        return False, f"snapshot qurilmadi ({type(e).__name__}: {e})"[:300]
    return True, path
