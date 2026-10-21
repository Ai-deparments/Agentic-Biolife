"""
Lokal jurnal (SQLite, data/sun.db): har qo'ng'iroq va chiquvchi qo'ng'iroqlar navbati.

Asosiy CRM — Odoo. Bu jurnal: suhbat matni, kechikish, AI tahlil, Odoo'ga yozildimi (yozilmasa — qayta urinish),
va sun_dialer.py navbati. Operator va dialer ikki jarayon — WAL rejimi.
"""

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .config import DB_PATH

TASHKENT_TZ = timezone(timedelta(hours=5))

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id              TEXT PRIMARY KEY,
    direction       TEXT DEFAULT 'in',        -- in | out
    started_at      TEXT NOT NULL,
    ended_at        TEXT,
    duration_s      REAL DEFAULT 0,
    phone           TEXT DEFAULT '',
    lead_id         INTEGER,                  -- chiquvchida: qaysi Odoo lidiga qo'ng'iroq qilindi
    job_id          TEXT DEFAULT '',
    persona         TEXT DEFAULT '',
    status          TEXT DEFAULT 'jarayonda', -- jarayonda | tugadi | jim | xato (tizim nosozligi, mijoz aybi emas)
    turns           TEXT DEFAULT '[]',
    lead_data       TEXT DEFAULT '{}',        -- lid_saqla tool yig'gan ma'lumot
    calc            TEXT DEFAULT '{}',        -- oxirgi hisobla natijasi
    analysis        TEXT,                     -- AI tahlil (tahlil.py)
    latency_p50_ms  REAL,
    barge_ins       INTEGER DEFAULT 0,
    odoo_status     TEXT DEFAULT '',          -- kutmoqda | yozildi | xato | odoo_yoq | kerak_emas
    odoo_lead_id    INTEGER,
    odoo_error      TEXT DEFAULT '',
    odoo_attempts   INTEGER DEFAULT 0,
    odoo_next_at    TEXT                      -- xato bo'lsa keyingi urinish (orqaga chekinish bilan)
);
CREATE INDEX IF NOT EXISTS calls_started ON calls(started_at);
CREATE INDEX IF NOT EXISTS calls_job ON calls(job_id);
CREATE TABLE IF NOT EXISTS dial_jobs (
    id          TEXT PRIMARY KEY,
    lead_id     INTEGER,
    phone       TEXT NOT NULL,
    name        TEXT DEFAULT '',
    context     TEXT DEFAULT '{}',            -- botga: mijoz ismi, so'rovi, manbasi (Odoo'dan)
    status      TEXT DEFAULT 'navbatda',      -- navbatda | qayta | terilmoqda | gaplashildi | javobsiz | xato
    attempts    INTEGER DEFAULT 0,
    next_at     TEXT,
    last_result TEXT DEFAULT '',
    call_id     TEXT DEFAULT '',
    errors      INTEGER DEFAULT 0,            -- tizim xatolari (qo'ng'iroq umuman ketmadi) — urinish hisoblanmaydi
    created_at  TEXT,
    updated_at  TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS dial_jobs_lead ON dial_jobs(lead_id) WHERE lead_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS dial_jobs_due ON dial_jobs(status, next_at);
"""

ACTIVE_JOB = ("navbatda", "qayta", "terilmoqda")
# Faqat qo'shuvchi migratsiyalar (ADD COLUMN); orqaga qaytarish: eski kod yangi ustunlarni e'tiborsiz qoldiradi
# (INSERT'lar ustunlarni nomlab yozadi), shuning uchun "down" — hech narsa qilmaslik (POYDEVOR 7.3)
_MIGRATIONS = {"calls": [("odoo_next_at", "TEXT"), ("ended_by", "TEXT DEFAULT ''"), ("end_detail", "TEXT DEFAULT ''"),
                         ("metrics", "TEXT DEFAULT '{}'"), ("lang", "TEXT DEFAULT ''")],
               "dial_jobs": [("errors", "INTEGER DEFAULT 0")]}
ODOO_MAX_ATTEMPTS = 40          # orqaga chekinish bilan ~3 kun
_migrated: set[str] = set()     # jarayonda DB yo'liga bir marta (har ulanishda emas)


def _migrate(con, path: str) -> None:
    if path in _migrated:
        return
    con.executescript(SCHEMA)
    for table, cols in _MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                try:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                except sqlite3.OperationalError as e:        # ikki jarayon birga: "duplicate column" — poyga, xato emas
                    if "duplicate column" not in str(e).lower():
                        raise
    _migrated.add(path)


@contextmanager
def connect(path: str | None = None, timeout: float = 15):
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    con = sqlite3.connect(path, timeout=timeout)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        _migrate(con, path)
        yield con
        con.commit()
    finally:
        con.close()


@contextmanager
def ro_connect(path: str | None = None, timeout: float = 1.0):
    """Faqat o'qish (sun_holat, health, qo'ng'iroq yo'lidagi tez o'qish): sxema yozmaydi, yozish qulfini olmaydi."""
    path = path or DB_PATH
    if not os.path.exists(path):
        yield None
        return
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
    con.row_factory = sqlite3.Row
    try:
        yield con
    finally:
        con.close()


def now_iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now(TASHKENT_TZ)).astimezone(TASHKENT_TZ).isoformat(timespec="seconds")


def _loads(text, default):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k, default in (("turns", []), ("lead_data", {}), ("calc", {}), ("analysis", None), ("context", {}),
                       ("metrics", {})):
        if k in d:
            d[k] = _loads(d[k], default)
    return d


# ── Qo'ng'iroqlar ──
def start_call(call_id: str, direction: str, phone: str, lead_id: int | None, job_id: str, persona: str,
               path: str | None = None) -> None:
    with connect(path) as con:
        con.execute("INSERT OR IGNORE INTO calls (id, direction, started_at, phone, lead_id, job_id, persona, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'jarayonda')",
                    (call_id, direction, now_iso(), phone or "", lead_id, job_id or "", persona or ""))


def call_status(rec: dict) -> str:
    """tugadi | jim | xato. Tizim nosozligi (qutqaruv, provayder xatosi, ovoz umuman chiqmagan) — "xato": mijoz
    "jim" deb yozilmaydi (POYDEVOR 11.1 #7)."""
    if rec.get("system_failure"):
        return "xato"
    return "tugadi" if any(t.get("user_text") for t in rec.get("turns") or []) else "jim"


def finish_call(rec: dict, path: str | None = None) -> None:
    turns = rec.get("turns") or []
    with connect(path) as con:
        con.execute("INSERT OR IGNORE INTO calls (id, started_at) VALUES (?, ?)", (rec["id"], now_iso()))
        con.execute(
            "UPDATE calls SET direction=?, ended_at=?, duration_s=?, phone=?, lead_id=?, job_id=?, persona=?, "
            "status=?, turns=?, lead_data=?, calc=?, latency_p50_ms=?, barge_ins=?, odoo_status=?, ended_by=?, "
            "end_detail=?, metrics=?, lang=? WHERE id=?",
            (rec.get("direction", "in"), now_iso(), float(rec.get("duration_s") or 0), rec.get("phone") or "",
             rec.get("lead_id"), rec.get("job_id") or "", rec.get("persona") or "", call_status(rec),
             json.dumps(turns, ensure_ascii=False), json.dumps(rec.get("lead_data") or {}, ensure_ascii=False),
             json.dumps(rec.get("calc") or {}, ensure_ascii=False), rec.get("latency_p50_ms"),
             int(rec.get("barge_ins") or 0), rec.get("odoo_status", "kutmoqda"), rec.get("ended_by") or "",
             (rec.get("end_detail") or "")[:200], json.dumps(rec.get("metrics") or {}, ensure_ascii=False),
             rec.get("lang") or "", rec["id"]))


def last_lang(phone: str, days: int = 180, path: str | None = None) -> str:
    """Shu raqam bilan oxirgi suhbat tili (uz/ru/en) yoki "" — boshlang'ich til (POYDEVOR 9.3)."""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())[-9:]
    if len(digits) < 9:
        return ""
    since = now_iso(datetime.now(TASHKENT_TZ) - timedelta(days=days))
    try:
        with ro_connect(path) as con:
            if con is None:
                return ""
            row = con.execute("SELECT lang FROM calls WHERE phone LIKE ? AND started_at >= ? AND lang != '' "
                              "ORDER BY started_at DESC LIMIT 1", (f"%{digits}", since)).fetchone()
            return (row["lang"] if row else "") or ""
    except sqlite3.Error:
        return ""


def get_call(call_id: str, path: str | None = None) -> dict | None:
    with connect(path) as con:
        return _row(con.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone())


def call_by_job(job_id: str, path: str | None = None) -> dict | None:
    if not job_id:
        return None
    with connect(path) as con:
        return _row(con.execute("SELECT * FROM calls WHERE job_id=? ORDER BY started_at DESC LIMIT 1",
                                (job_id,)).fetchone())


def save_analysis(call_id: str, analysis: dict, path: str | None = None) -> None:
    with connect(path) as con:
        con.execute("UPDATE calls SET analysis=? WHERE id=?", (json.dumps(analysis, ensure_ascii=False), call_id))


def set_odoo(call_id: str, status: str, lead_id: int | None = None, error: str = "", path: str | None = None):
    """xato: keyingi urinish 5 daq, 10, 20 ... 6 soatgacha (Odoo uzoq o'chiq bo'lsa ham ma'lumot yo'qolmasin)."""
    with connect(path) as con:
        row = con.execute("SELECT odoo_attempts FROM calls WHERE id=?", (call_id,)).fetchone()
        attempts = (row["odoo_attempts"] if row else 0) + (1 if status == "xato" else 0)
        nxt = None
        if status == "xato":
            nxt = now_iso(datetime.now(TASHKENT_TZ) + timedelta(minutes=min(360, 5 * 2 ** min(attempts - 1, 7))))
        con.execute("UPDATE calls SET odoo_status=?, odoo_lead_id=COALESCE(?, odoo_lead_id), odoo_error=?, "
                    "odoo_attempts=?, odoo_next_at=? WHERE id=?",
                    (status, lead_id, (error or "")[:500], attempts, nxt, call_id))


def pending_odoo(limit: int = 20, max_attempts: int = ODOO_MAX_ATTEMPTS, path: str | None = None) -> list[dict]:
    """Odoo'ga yozilmay qolganlar. "kutmoqda" — faqat 10 daqiqadan eski (yangisini fon vazifasi hali yozyapti,
    ikki marta yozilib dublikat bo'lmasin); "xato" — vaqti kelganlari."""
    now = now_iso()
    cutoff = now_iso(datetime.now(TASHKENT_TZ) - timedelta(minutes=10))
    with connect(path) as con:
        rows = con.execute("SELECT * FROM calls WHERE status IN ('tugadi', 'jim', 'xato') AND odoo_attempts < ? AND "
                           "((odoo_status='xato' AND (odoo_next_at IS NULL OR odoo_next_at <= ?)) OR "
                           "(odoo_status='kutmoqda' AND ended_at <= ?)) ORDER BY started_at LIMIT ?",
                           (max_attempts, now, cutoff, limit)).fetchall()
    return [_row(r) for r in rows]


def odoo_failed_for_good(path: str | None = None) -> int:
    with connect(path) as con:
        return con.execute("SELECT COUNT(*) FROM calls WHERE odoo_status='xato' AND odoo_attempts >= ?",
                           (ODOO_MAX_ATTEMPTS,)).fetchone()[0]


def update_lead_data(call_id: str, lead: dict, calc: dict, path: str | None = None) -> None:
    """lid_saqla har chaqirilganda — servis to'xtab qolsa ham ma'lumot yo'qolmasin."""
    with connect(path) as con:
        con.execute("UPDATE calls SET lead_data=?, calc=? WHERE id=?",
                    (json.dumps(lead or {}, ensure_ascii=False), json.dumps(calc or {}, ensure_ascii=False), call_id))


def recover_stuck_calls(older_than_min: int = 20, path: str | None = None) -> int:
    """Servis qo'ng'iroq o'rtasida to'xtagan bo'lsa: "jarayonda" qolganlar yopiladi, lid_saqla bo'lgan bo'lsa Odoo'ga."""
    cutoff = now_iso(datetime.now(TASHKENT_TZ) - timedelta(minutes=older_than_min))
    with connect(path) as con:
        cur = con.execute("UPDATE calls SET status='xato', ended_by='uzildi', end_detail='servis to`xtadi', "
                          "ended_at=?, odoo_status='kutmoqda' WHERE status='jarayonda' AND started_at <= ?",
                          (now_iso(), cutoff))
        return cur.rowcount


def pending_analysis(limit: int = 20, path: str | None = None) -> list[dict]:
    with connect(path) as con:
        rows = con.execute("SELECT * FROM calls WHERE status='tugadi' AND analysis IS NULL "
                           "ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
    return [_row(r) for r in rows]


def recent_calls(days: int = 1, path: str | None = None) -> list[dict]:
    since = now_iso(datetime.now(TASHKENT_TZ) - timedelta(days=days))
    with ro_connect(path) as con:
        if con is None:
            return []
        rows = con.execute("SELECT * FROM calls WHERE started_at >= ? ORDER BY started_at DESC", (since,)).fetchall()
    return [_row(r) for r in rows]


# ── Chiquvchi navbat ──
def phone_seen(phone9: str, days: int = 30, path: str | None = None) -> str:
    """Bu raqam bilan ish bo'lganmi: '' | 'navbatda_bor' | 'yaqinda_gaplashilgan'."""
    with connect(path) as con:
        if con.execute("SELECT 1 FROM dial_jobs WHERE phone=?", (phone9,)).fetchone():
            return "navbatda_bor"
        since = now_iso(datetime.now(TASHKENT_TZ) - timedelta(days=days))
        if con.execute("SELECT 1 FROM calls WHERE phone LIKE ? AND started_at >= ? AND status != 'jim'",
                       (f"%{phone9}", since)).fetchone():
            return "yaqinda_gaplashilgan"
    return ""


def add_job(phone: str, name: str = "", lead_id: int | None = None, context: dict | None = None,
            path: str | None = None, recent_days: int = 30) -> str | None:
    """Yangi ish. Qo'shilmaydi (None): shu lid yoki shu raqam avval navbatda bo'lgan (bir odamga ikki marta
    avtomatik qo'ng'iroq yo'q, rad etganlarga ham) yoki bu raqam oxirgi 30 kunda o'zi qo'ng'iroq qilib gaplashgan."""
    with connect(path) as con:
        if lead_id is not None and con.execute("SELECT 1 FROM dial_jobs WHERE lead_id=?", (lead_id,)).fetchone():
            return None
    if phone_seen(phone, recent_days, path):
        return None
    with connect(path) as con:
        job_id = uuid.uuid4().hex
        ts = now_iso()
        con.execute("INSERT INTO dial_jobs (id, lead_id, phone, name, context, status, next_at, created_at, "
                    "updated_at) VALUES (?, ?, ?, ?, ?, 'navbatda', ?, ?, ?)",
                    (job_id, lead_id, phone, name or "", json.dumps(context or {}, ensure_ascii=False), ts, ts, ts))
        return job_id


def get_job(job_id: str, path: str | None = None) -> dict | None:
    with connect(path) as con:
        return _row(con.execute("SELECT * FROM dial_jobs WHERE id=?", (job_id,)).fetchone())


def next_due_job(at: datetime | None = None, path: str | None = None) -> dict | None:
    """Vaqti kelgan eng yangi ish (zayavka qancha yangi bo'lsa, qo'ng'iroq shuncha foydali)."""
    with connect(path) as con:
        return _row(con.execute("SELECT * FROM dial_jobs WHERE status IN ('navbatda', 'qayta') AND next_at <= ? "
                                "ORDER BY attempts ASC, created_at DESC LIMIT 1", (now_iso(at),)).fetchone())


def update_job(job_id: str, path: str | None = None, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = now_iso()
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect(path) as con:
        con.execute(f"UPDATE dial_jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def reset_stuck_jobs(delay_min: int = 30, path: str | None = None) -> int:
    """Dialer qo'ng'iroq paytida to'xtagan: ish qayta navbatga, lekin darhol emas (mijozga ketma-ket ikki qo'ng'iroq
    bo'lmasin)."""
    nxt = now_iso(datetime.now(TASHKENT_TZ) + timedelta(minutes=delay_min))
    with connect(path) as con:
        cur = con.execute("UPDATE dial_jobs SET status='qayta', next_at=?, updated_at=? WHERE status='terilmoqda'",
                          (nxt, now_iso()))
        return cur.rowcount


def jobs_summary(path: str | None = None) -> dict:
    with connect(path) as con:
        rows = con.execute("SELECT status, COUNT(*) AS n FROM dial_jobs GROUP BY status").fetchall()
    return {r["status"]: r["n"] for r in rows}
