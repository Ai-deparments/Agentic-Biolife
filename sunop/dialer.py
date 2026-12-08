"""
Chiquvchi qo'ng'iroqlar (ikkinchi kanal): Odoo'dagi yangi zayavkalarga bot o'zi qo'ng'iroq qiladi.

Tsikl (bitta chiquvchi liniya — bir vaqtda bitta qo'ng'iroq):
  1. har DIALER_YANGILASH_S da Odoo'dan lidlar (belgilangan bosqich / teg, oxirgi N kun, "qo'ng'iroq qilindi"
     tegisizlar) -> lokal navbat (jurnal.dial_jobs). Yoki DIALER_MANBA=csv — data/chiquvchi.csv.
  2. ish vaqti bo'lsa (DIALER_SOAT, DIALER_KUNLAR) — navbatdagi eng yangi zayavka: Asterisk call-file
     (/var/spool/asterisk/outgoing). Mijoz ko'tarsa dialplan (sun-chiquvchi) uni botga ulaydi (live.py).
  3. Natija: call-file arxivi (outgoing_done, "Status: Completed/Expired/Failed") + bot jurnali (shu ish bo'yicha
     suhbat bo'ldimi). Javob bo'lmasa — DIALER_ORALIQ_DAQIQA dan keyin qayta, DIALER_URINISH martagacha; oxirida
     Odoo'da "qo'ng'iroq qilindi" tegi va izoh. Suhbat bo'lsa lid Odoo'ga bot tomonidan yoziladi (tahlil.py).
To'xtatish: data/dialer_pauza faylini yarating (o'chirsangiz — davom etadi) yoki servisni to'xtating
(SIGTERM: davom etayotgan qo'ng'iroq natijasi STOP_GRACE_SECS gacha kutiladi, ish "terilmoqda" da qolmaydi).
"""

import csv
import json
import os
import re
import shutil
import socket
import threading
import time
from datetime import datetime, timedelta

from . import jurnal, odoo_sync
from .business import now_tashkent
from .config import (
    BRIDGE_HOST, BRIDGE_PORT, CALLERID, DATA_DIR, DIAL_FORMAT, DIALER_CSV, DIALER_JIRINGLASH_S, DIALER_KUNLAR,
    DIALER_QAYTA_CSV,
    DIALER_MANBA, DIALER_ORALIQ_DAQIQA, DIALER_PAUZA_S, DIALER_SOAT, DIALER_URINISH, DIALER_YANGILASH_S,
    DIALER_YOQIQ,
    MAX_CALL_SECS, OUTGOING_DIR, OUTGOING_DONE_DIR, SPOOL_TMP_DIR, out_endpoint,
)
from .text_utils import local9
from . import config as _config

# BIOLIFE: call-file Context va nomi prefiksi sozlanadi — umumiy /var/spool/asterisk/outgoing da Sun dialeri bilan
# aralashmasin (Sun config.py da bu nomlar yo'q — avvalgidek "sun-chiquvchi" / "sun_")
CALL_CONTEXT = getattr(_config, "DIALER_CONTEXT", "") or "sun-chiquvchi"
CALL_PREFIX = getattr(_config, "DIALER_PREFIKS", "") or "sun_"
PAUSE_FILE = os.path.join(DATA_DIR, "dialer_pauza")
# SIGTERM'dan keyin davom etayotgan qo'ng'iroq natijasini shuncha kutadi (sun-dialer.service TimeoutStopSec=180)
STOP_GRACE_SECS = 150
STOPPED = "to'xtatildi"
# BIOLIFE: bir vaqtda nechta chiquvchi qo'ng'iroq (har biri o'z oqimida, o'z call-file prefiksi bilan). Navbatdan ish
# olish (topish + "terilmoqda") qulf ostida — ikki oqim bitta ishni olmaydi
DIALER_PARALLEL = max(1, min(int(getattr(_config, "DIALER_PARALLEL", 1) or 1), 3))
_CLAIM_LOCK = threading.Lock()


def log(msg: str):
    print(f"  [{time.strftime('%H:%M:%S')}] [DIALER] {msg}", flush=True)


def parse_days(spec: str) -> set[int]:
    """'1-6' -> {1..6}; '1,2,3,5' -> {1,2,3,5}. 1 = dushanba, 7 = yakshanba."""
    days: set[int] = set()
    for part in (spec or "").replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            if a.isdigit() and b.isdigit():
                days.update(range(int(a), int(b) + 1))
        elif part.isdigit():
            days.add(int(part))
    return {d for d in days if 1 <= d <= 7} or set(range(1, 8))


def parse_hours(spec: str) -> tuple[int, int]:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$", spec or "")
    if not m:
        return 9 * 60, 20 * 60
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    return h1 * 60 + m1, h2 * 60 + m2


def within_hours(at: datetime, hours: str = DIALER_SOAT, days: str = DIALER_KUNLAR) -> bool:
    start, end = parse_hours(hours)
    minutes = at.hour * 60 + at.minute
    return at.isoweekday() in parse_days(days) and start <= minutes < end


def _env(name: str) -> str:
    return os.getenv(name, "").strip().strip('"').strip("'")


def default_callerid() -> str:
    """CALLERID bo'sh bo'lsa — chiquvchi SIP hisob raqami (SIP_OUT_USER, bo'lmasa SIP_IN_USER).
    "Anonymous" CallerID provayderdan 603 Decline oladi (POYDEVOR 2.9). Raqam bo'lmagan login ishlatilmaydi."""
    if CALLERID:
        return CALLERID
    for name in ("SIP_OUT_USER", "SIP_IN_USER"):
        user = _env(name)
        if re.fullmatch(r"\+?\d{2,15}", user):
            return f"<{user}>"
    return ""


def dial_format_warning(fmt: str = DIAL_FORMAT, server: str | None = None) -> str:
    """utel'da 998{raqam9} formati BOSHQA abonentga tushgan (POYDEVOR 2.9) — standart format utel bilan bo'lsa
    baland ogohlantirish (standart jimgina o'zgartirilmaydi)."""
    server = (_env("SIP_OUT_SERVER") or _env("SIP_IN_SERVER")) if server is None else server
    if "utel" in server.lower() and fmt.replace(" ", "") == "998{raqam9}":
        return (f"⚠⚠⚠ DIAL_FORMAT={fmt}, SIP server {server} (utel): bu format utel'da BOSHQA abonentga tushgan "
                f"(POYDEVOR 2.9)! O'z raqamingizga sinab ko'ring (sun_dialer.py --sinov) yoki .env da "
                f"DIAL_FORMAT={{raqam9}} qiling.")
    return ""


def dial_string(phone: str, fmt: str = DIAL_FORMAT) -> str:
    l9 = local9(phone)
    return fmt.format(raqam9=l9, raqam12="998" + l9) if l9 else ""


def callfile_text(job: dict, endpoint: str, ring: int = DIALER_JIRINGLASH_S, callerid: str | None = None,
                  fmt: str = DIAL_FORMAT) -> str:
    """callerid: None — CALLERID yoki SIP hisob raqami (default_callerid); "" — CallerID qatori yozilmaydi."""
    callerid = default_callerid() if callerid is None else callerid
    dial = dial_string(job["phone"], fmt)
    if not dial:
        raise ValueError(f"raqam noto'g'ri: {job['phone']}")
    lines = [f"Channel: PJSIP/{dial}@{endpoint}"]
    if callerid:
        lines.append(f"CallerID: {callerid}")
    lines += ["MaxRetries: 0", "RetryTime: 3600", f"WaitTime: {int(ring)}", f"Context: {CALL_CONTEXT}", "Extension: s",
              "Priority: 1", f"Setvar: SUN_PHONE={local9(job['phone'])}", f"Setvar: SUN_LEAD={job.get('lead_id') or 0}",
              f"Setvar: SUN_JOB={job['id']}", "Archive: yes"]
    return "\n".join(lines) + "\n"


def archive_status(path: str) -> str:
    """outgoing_done faylidagi oxirgi "Status:" qatori (Completed | Expired | Failed) yoki ''."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            found = re.findall(r"^Status:\s*(\w+)", f.read(), re.M)
        return found[-1] if found else ""
    except OSError:
        return ""


def bridge_alive(host: str = BRIDGE_HOST, port: int = BRIDGE_PORT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


class Dialer:
    def __init__(self, outgoing: str = OUTGOING_DIR, done: str = OUTGOING_DONE_DIR, tmp: str = SPOOL_TMP_DIR,
                 source: str = DIALER_MANBA, sleep=time.sleep, clock=now_tashkent, poll: float = 1.0,
                 mono=time.monotonic, slot: int = 0):
        self.outgoing, self.done, self.tmp, self.source = outgoing, done, tmp, source
        self.sleep, self.clock, self.poll, self.mono = sleep, clock, poll, mono
        self.last_refresh = 0.0
        self.errors_in_row = 0
        self.pause_until = 0.0
        self.stopping = False                    # SIGTERM/SIGINT keldi — yangi qo'ng'iroq yo'q
        self.stop_deadline = 0.0
        # BIOLIFE: parallel oqim raqami. 0 — asosiy (prefiks avvalgidek); 1, 2 — "<prefiks>s<N>_" (hex emas: asosiy
        # oqimning call-file'lari bilan aralashmaydi)
        self.slot = slot
        self.prefix = CALL_PREFIX if slot == 0 else f"{CALL_PREFIX}s{slot}_"
        self.siblings: list["Dialer"] = []

    def request_stop(self, grace: float = STOP_GRACE_SECS) -> None:
        """Signal ishlovchisidan chaqiriladi: davom etayotgan qo'ng'iroq natijasi grace soniyagacha kutiladi.
        Ikkinchi signal — darhol (ish baribir "qayta" ga qaytariladi)."""
        for s in self.siblings:
            s.request_stop(grace)
        if self.stopping:
            self.stop_deadline = self.mono()
            return
        self.stopping = True
        self.stop_deadline = self.mono() + grace

    def _stop_expired(self) -> bool:
        return self.stopping and self.mono() >= self.stop_deadline

    def _idle(self, secs: float) -> None:
        """Tsikl orasidagi kutish: to'xtatish so'ralsa ~1 s ichida chiqadi."""
        end = self.mono() + secs
        while not self.stopping and self.mono() < end:
            self.sleep(min(1.0, max(0.01, end - self.mono())))

    # ── Navbat ──
    def refresh(self) -> int:
        added = 0
        if self.source == "csv":
            rows = self._csv_rows()
        else:
            if not odoo_sync.configured():
                log("Odoo sozlanmagan (ODOO_URL, ODOO_API_KEY) — navbat bo'sh")
                return 0
            try:
                rows = odoo_sync.leads_to_call()
            except Exception as e:
                odoo_sync.reset()
                log(f"Odoo'dan lidlar olinmadi: {str(e)[:200]}")
                return 0
        for r in rows:
            if jurnal.add_job(r["phone"], r.get("name", ""), r.get("lead_id"), r.get("context")):
                added += 1
                log(f"navbatga: {r.get('name') or '-'} {r['phone']} (lid {r.get('lead_id') or '-'})")
        return added

    def _csv_rows(self) -> list[dict]:
        out = []
        # BIOLIFE: qo'lda yuklangan lidlar + har kuni biolife-qayta-mijoz yozadigan qaytgan mijozlar ro'yxati
        for path in (DIALER_CSV, DIALER_QAYTA_CSV):
            if not path or not os.path.exists(path):
                continue
            with open(path, encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    phone = local9(r.get("telefon") or r.get("phone") or "")
                    if phone:
                        ism = (r.get("ism") or r.get("name") or "").strip()
                        ctx = {"ism": ism.split()[0] if ism else "", "izoh": (r.get("izoh") or "")[:300]}
                        for k in ("manba", "sorov", "sana", "manzil"):
                            if (r.get(k) or "").strip():
                                ctx[k] = r[k].strip()[:120]
                        out.append({"phone": phone, "name": ism, "lead_id": None, "context": ctx})
        return out

    # ── Qo'ng'iroq ──
    def pending_files(self) -> list[str]:
        """Outgoing'da qolgan bizning call-file'lar: qo'ng'iroq hali davom etyapti yoki eski qoldiq."""
        try:
            names = [n for n in os.listdir(self.outgoing) if n.startswith(self.prefix) and n.endswith(".call")]
        except OSError:
            return []
        if self.slot == 0:                       # boshqa oqimlarning fayllari ("<prefiks>s1_...") — ularniki
            names = [n for n in names if not re.match(re.escape(CALL_PREFIX) + r"s\d+_", n)]
        return sorted(names)

    def place(self, job: dict) -> str:
        """Call-file'ni atomar joylaydi (tmp -> outgoing). Nomi har safar yangi (eski fayl ustiga yozilmasin)."""
        name = f"{self.prefix}{job['id']}_{int(job.get('attempts') or 0) + 1}_{int(time.time())}.call"
        text = callfile_text(job, out_endpoint())
        os.makedirs(self.tmp, exist_ok=True)
        tmp_path = os.path.join(self.tmp, name)
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
        # BIOLIFE: 0664 (avval 0644) — Asterisk (egasi emas) call-file'ga "StartRetry:"/"Status:" qatorlarini YOZADI
        # (pbx_spool.c); yoza olmasa dialer 15 s da "spooler ishlamayapti" deb faylni o'chirardi (mijoz telefoni hali
        # jiringlab turganda). Ruxsat deploy'dagi tmp_biolife default ACL (u:asterisk:rw) orqali — mask guruh bitidan
        os.chmod(tmp_path, 0o664)
        try:
            os.rename(tmp_path, os.path.join(self.outgoing, name))
        except OSError:                          # boshqa diskda — nusxa
            shutil.copy(tmp_path, os.path.join(self.outgoing, name))
            os.unlink(tmp_path)
        return name

    def _record_outcome(self, job: dict) -> str:
        rec = jurnal.call_by_job(job["id"])
        if rec is None:
            return ""
        return {"tugadi": "gaplashildi", "jim": "jim"}.get(rec["status"], "davom")

    @staticmethod
    def _started_by_asterisk(path: str) -> bool:
        """Asterisk urinishni boshlaganda call-file'ga "StartRetry:" qatorini qo'shadi."""
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return "StartRetry:" in f.read()
        except OSError:
            return True                          # fayl ko'chib ketdi — demak olingan

    def wait_result(self, job: dict, name: str) -> str:
        """gaplashildi | jim | uzildi | javobsiz | xato.
        Asterisk call-file'ni qo'ng'iroq TUGAGUNCHA outgoing'da ushlaydi, keyin arxivga "Status:" bilan ko'chiradi."""
        path = os.path.join(self.outgoing, name)
        started = self.mono()
        deadline = started + DIALER_JIRINGLASH_S + MAX_CALL_SECS + 120
        while os.path.exists(path) and self.mono() < deadline:
            if self._stop_expired():
                return STOPPED                   # call-file Asterisk'da qoladi; ish "qayta" ga qaytadi
            if self._record_outcome(job) in ("gaplashildi", "jim"):
                return self._record_outcome(job)
            if self.mono() - started > 15 and not self._started_by_asterisk(path):
                deadline = 0                     # Asterisk faylni 15 s da ham olmadi — spooler ishlamayapti
                break
            self.sleep(self.poll)
        if os.path.exists(path):                 # Asterisk faylni olmadi (o'chiq, huquq yo'q) — keyin portlamasin
            try:
                os.remove(path)
            except OSError:
                pass
            log("call-file'ni Asterisk olmadi — o'chirildi. Asterisk ishlayaptimi? (systemctl status asterisk)")
            return "xato"
        status = archive_status(os.path.join(self.done, name))
        if status == "Failed":
            return "xato"
        if status == "Expired":
            # Jiringlamasdan darhol tugadi — ko'pincha liniya/format xatosi (yoki band); urinish hisoblanmaydi
            return "xato" if self.mono() - started < 4 else "javobsiz"
        appear = self.mono() + 20
        end = self.mono() + MAX_CALL_SECS + 60
        while self.mono() < end:
            out = self._record_outcome(job)
            if out in ("gaplashildi", "jim"):
                return out
            if self._stop_expired():
                return STOPPED
            if not out and self.mono() > appear:
                return "uzildi" if status == "Completed" else "xato"
            self.sleep(self.poll * 2)
        return "uzildi"

    def handle(self, job: dict, outcome: str) -> None:
        if outcome == STOPPED:                   # servis to'xtatildi — urinish hisoblanmaydi, keyinroq qayta
            nxt = self.clock() + timedelta(minutes=30)
            jurnal.update_job(job["id"], status="qayta", last_result=outcome, next_at=jurnal.now_iso(nxt))
            log(f"{job['phone']}: servis to'xtatildi — natija kutib bo'lmadi, 30 daqiqadan keyin qayta (urinish "
                f"hisoblanmadi)")
            return
        if outcome == "xato":
            errors = int(job.get("errors") or 0) + 1
            self.errors_in_row += 1
            if self.errors_in_row >= 3:
                self.pause_until = self.mono() + 1800
                log("⚠ ketma-ket 3 ta tizim xatosi — 30 daqiqa tanaffus. Tekshiring: asterisk -rx \"pjsip show "
                    "registrations\", DIAL_FORMAT, /var/spool/asterisk/outgoing huquqlari")
            if errors >= 5:
                jurnal.update_job(job["id"], status="xato", errors=errors, last_result=outcome)
                log(f"{job['phone']}: 5 marta tizim xatosi — navbatdan chiqdi")
            else:
                nxt = self.clock() + timedelta(minutes=10)
                jurnal.update_job(job["id"], status="qayta", errors=errors, last_result=outcome,
                                  next_at=jurnal.now_iso(nxt))
                log(f"{job['phone']}: qo'ng'iroq ketmadi (tizim xatosi {errors}/5) — urinish hisoblanmadi")
            return
        self.errors_in_row = 0
        attempts = int(job.get("attempts") or 0) + 1
        if outcome == "gaplashildi":
            jurnal.update_job(job["id"], status="gaplashildi", attempts=attempts, last_result=outcome)
            log(f"{job['phone']}: gaplashildi — lid Odoo'ga bot yozadi")
            return
        # BIOLIFE: kompaniyaning bir nechta raqami (context.telefonlar) — birinchisi ko'tarmasa, darhol keyingisiga
        # (urinish hisoblanmaydi); hammasi javobsiz bo'lsa — keyingi urinish yana birinchisidan
        ctx = job.get("context") or {}
        phones = [p for p in (ctx.get("telefonlar") or []) if p]
        idx = int(ctx.get("tel_idx") or 0)
        if outcome == "javobsiz" and idx + 1 < len(phones):
            jurnal.update_job(job["id"], status="qayta", phone=phones[idx + 1], last_result=outcome,
                              context=json.dumps(dict(ctx, tel_idx=idx + 1), ensure_ascii=False),
                              next_at=jurnal.now_iso(self.clock()))
            log(f"{job['phone']}: javobsiz — kompaniyaning keyingi raqamiga ({idx + 2}/{len(phones)})")
            return
        birinchi = ({"phone": phones[0], "context": json.dumps(dict(ctx, tel_idx=0), ensure_ascii=False)}
                    if phones and idx else {})
        if attempts < DIALER_URINISH:
            nxt = self.clock() + timedelta(minutes=DIALER_ORALIQ_DAQIQA)
            jurnal.update_job(job["id"], status="qayta", attempts=attempts, last_result=outcome,
                              next_at=jurnal.now_iso(nxt), **birinchi)
            log(f"{job['phone']}: {outcome} ({attempts}/{DIALER_URINISH}) — {DIALER_ORALIQ_DAQIQA} daqiqadan keyin qayta")
            return
        jurnal.update_job(job["id"], status="javobsiz", attempts=attempts, last_result=outcome)
        log(f"{job['phone']}: {attempts} marta javob bo'lmadi — navbatdan chiqdi")
        if job.get("lead_id") and odoo_sync.configured():
            try:
                odoo_sync.mark_called(job["lead_id"], f"AI operator {attempts} marta qo'ng'iroq qildi — javob "
                                                      f"bo'lmadi (oxirgisi: {outcome}). Menejer qo'lda bog'lansin.",
                                      unanswered=True)
            except Exception as e:
                odoo_sync.reset()
                log(f"Odoo'ga belgi qo'yilmadi: {str(e)[:160]}")

    def _still_callable(self, job: dict) -> bool:
        """Terishdan oldin Odoo'da qayta tekshiruv: lid hali shu bosqichda/tegdami, bot unga tegmaganmi."""
        if not job.get("lead_id") or not odoo_sync.configured():
            return True
        try:
            return odoo_sync.lead_callable(int(job["lead_id"]))
        except Exception as e:
            odoo_sync.reset()
            log(f"lid {job['lead_id']} tekshirilmadi ({str(e)[:120]}) — keyinroq")
            return False

    def step(self) -> str:
        """Bitta aylanish. Qaytaradi: o'chiq | pauza | tanaffus | kutilmoqda | ish_vaqti_emas | bot_ishlamayapti |
        bosh | bekor | natija (gaplashildi, javobsiz, jim, uzildi, xato)."""
        if self.stopping:
            return STOPPED
        if not DIALER_YOQIQ:
            return "o'chiq"
        if os.path.exists(PAUSE_FILE):
            return "pauza"
        if self.mono() < self.pause_until:
            return "tanaffus"
        if self.pending_files():
            return "kutilmoqda"
        if self.slot == 0 and (self.mono() - self.last_refresh >= DIALER_YANGILASH_S or not self.last_refresh):
            self.last_refresh = self.mono()
            self.refresh()
        now = self.clock()
        if not within_hours(now):
            return "ish_vaqti_emas"
        with _CLAIM_LOCK:                           # parallel oqimlar bitta ishni ikki marta olmasin
            job = jurnal.next_due_job(now)
            if not job:
                return "bosh"
            if not bridge_alive():
                return "bot_ishlamayapti"
            if not self._still_callable(job):
                jurnal.update_job(job["id"], status="bekor", last_result="Odoo'da o'zgargan")
                log(f"{job['phone']}: lid Odoo'da o'zgargan (bosqich/teg) — qo'ng'iroq qilinmaydi")
                return "bekor"
            jurnal.update_job(job["id"], status="terilmoqda")
        try:
            name = self.place(job)
        except ValueError as e:                     # raqam noto'g'ri — hech qachon bo'lmaydi
            jurnal.update_job(job["id"], status="xato", last_result=str(e)[:200])
            log(f"{job['phone']}: {e}")
            return "bekor"
        except OSError as e:                        # huquq/disk — tizim xatosi, ish navbatda qoladi
            log(f"call-file yozilmadi ({job['phone']}): {e}")
            self.handle(job, "xato")
            return "xato"
        log(f"qo'ng'iroq: {job.get('name') or '-'} {job['phone']} (urinish {int(job.get('attempts') or 0) + 1})")
        outcome = self.wait_result(job, name)
        self.handle(job, outcome)
        return outcome

    def run_forever(self):
        n = jurnal.reset_stuck_jobs()
        if n:
            log(f"{n} ta to'xtab qolgan ish 30 daqiqadan keyin qayta navbatga qo'yildi")
        cid = default_callerid() or "yo'q"
        log(f"ishga tushdi: manba {self.source}, soat {DIALER_SOAT}, kunlar {DIALER_KUNLAR}, endpoint {out_endpoint()}, "
            f"format {DIAL_FORMAT}, CallerID {cid}, parallel {DIALER_PARALLEL}")
        warn = dial_format_warning()
        if warn:
            log(warn)
        if not default_callerid():
            log("⚠ CallerID yo'q (CALLERID bo'sh, SIP_OUT_USER/SIP_IN_USER raqam emas) — provayder 603 Decline "
                "qilishi mumkin")
        # BIOLIFE: qo'shimcha oqimlar (DIALER_PARALLEL); to'xtatish signali asosiy oqim orqali hammasiga yetadi
        threads = []
        for slot in range(1, DIALER_PARALLEL if self.slot == 0 else 1):
            s = Dialer(self.outgoing, self.done, self.tmp, self.source, self.sleep, self.clock, self.poll, self.mono,
                       slot=slot)
            self.siblings.append(s)
            t = threading.Thread(target=s._loop, name=f"dialer-{slot}", daemon=True)
            t.start()
            threads.append(t)
        self._loop()
        for t in threads:
            t.join(STOP_GRACE_SECS + 30)

    def _loop(self):
        messages = {
            "o'chiq": "DIALER_YOQIQ=1 emas — chiquvchi qo'ng'iroq o'chiq",
            "pauza": "pauza (data/dialer_pauza bor)", "ish_vaqti_emas": "ish vaqti emas — kutyapman",
            "tanaffus": "tizim xatolari sababli tanaffus",
            "kutilmoqda": "oldingi qo'ng'iroq fayli hali outgoing'da — kutyapman",
            "bot_ishlamayapti": f"bot ({BRIDGE_HOST}:{BRIDGE_PORT}) javob bermayapti — kutyapman",
            "xato": "xato — kutib qayta",
        }
        last_state = ""
        while not self.stopping:
            try:
                state = self.step()
            except Exception as e:
                state = "xato"
                log(f"xato: {e!r}")
            if self.stopping:
                break
            if state in messages or state == "bosh":
                if state != last_state and state in messages:
                    log(messages[state])
                last_state = state
                self._idle(10 if state == "kutilmoqda" else 30 if state == "bosh" else 60)
                continue
            last_state = state
            self._idle(DIALER_PAUZA_S)
        log("to'xtatildi")
