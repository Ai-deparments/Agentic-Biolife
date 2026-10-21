"""
SUN-HIGHTECH: jarayondan tashqaridagi ko'z (POYDEVOR 3.8, 3.9 #10). Har daqiqada sunop sifatida (deploy/sun-health.timer),
bot jarayonidan TASHQARIDA ishlaydi — bot qotsa ham ishlayveradi. Faqat sunop.config va sunop.alert ni import qiladi
(numpy va boshqa og'ir modullarsiz).

Tekshiruvlar (har biri alohida kalit; crit har 1800 s takrorlanadi, tiklansa bir marta "ok"):
  port        127.0.0.1:BRIDGE_PORT ga TCP — 2 marta ketma-ket yopiq = crit
  heartbeat   data/heartbeat 15 s dan eski, port esa ochiq = event loop qotgan: crit + sun-operator restart
  svc_*       systemctl is-active: sun-operator, asterisk (crit, 2 marta ketma-ket); sun-dialer, sun-wss (yoqilgan bo'lsa, warn)
  crashloop   sun-operator NRestarts 10 daqiqada > 3 = crit
  sip_*       asterisk "pjsip show registrations": sun-in/sun-out "Registered" emas 270 s dan ko'p = crit
              (avval sun-watchdog tuzatishga ulgursin)
  ram, disk   bo'sh RAM < 200 MB yoki disk > 90% = warn
  provider    events.jsonl: provider_down dan keyin provider_up yo'q > 45 s = crit; "rescue" hodisalari forward
Natija: data/health.json (umumiy holat), data/health_state.json (hisoblagichlar).
Root kerak emas: restart — /etc/sudoers.d/sun-health dagi aniq buyruqlar (sudo -n), SIP holati — sun-watchdog
(root) yozadigan /run/sun-watchdog/registrations (sunop asterisk guruhida emas).

    python sun_health.py                 # oddiy ishga tushirish (timer)
    python sun_health.py --dry-run       # faqat ko'rsatadi: alert yo'q, restart yo'q, holat saqlanmaydi
    python sun_health.py --no-restart    # restart qilmaydi (yoki .env: HEALTH_RESTART=0)
    python sun_health.py --sinov "matn"  # Telegram'ga sinov xabari (ALERT_TG_TOKEN / ALERT_TG_CHAT tekshiruvi)
"""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sunop import alert, config  # noqa: E402

STATE_PATH = os.path.join(config.DATA_DIR, "health_state.json")
SUMMARY_PATH = os.path.join(config.DATA_DIR, "health.json")
OPERATOR = "sun-operator"

PORT_FAILS_CRIT = 2
SVC_FAILS_CRIT = 2
HEARTBEAT_MAX_AGE = 15.0
RESTART_COOLDOWN = 300.0         # sun-operator'ni health ko'pi bilan 5 daqiqada bir restart qiladi
SIP_GRACE = 270.0                # watchdog (3 daqiqa + restart) birinchi bo'lib tuzatishga ulgursin
PROVIDER_GRACE = 45.0
PROVIDER_WINDOW = 6 * 3600       # shu oynadagi provider_down/up hodisalari ko'riladi
CRASHLOOP_RESTARTS = 3
CRASHLOOP_WINDOW = 600.0
RAM_MIN_MB = 200
DISK_MAX_PCT = 90
CRIT_REPEAT = 1800.0
WARN_REPEAT = 6 * 3600.0
CMD_TIMEOUT = 15
WATCHDOG_REG_FILE = os.getenv("SUN_WATCHDOG_REG_FILE", "/run/sun-watchdog/registrations")
WATCHDOG_STALE = 180.0

SVC_TEXT = {"sun-operator": "AI operator (sun-operator)", "asterisk": "Asterisk", "sun-dialer": "chiquvchi dialer",
            "sun-wss": "WebSocket ko'prigi (sun-wss)"}


# ─────────────────────────── yordamchilar ───────────────────────────

def _env_flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().strip('"').strip("'").lower() in ("1", "true", "yes", "ha")


def _is_root() -> bool:
    return os.name == "posix" and os.geteuid() == 0


def SUDO() -> list[str]:  # noqa: N802
    """sunop sifatida: faqat /etc/sudoers.d/sun-health ruxsat bergan aniq buyruqlar (deploy/sozla.sh yozadi)."""
    return [] if _is_root() or os.name != "posix" else ["sudo", "-n"]


def run(cmd: list[str], timeout: float = CMD_TIMEOUT) -> tuple[int, str]:
    """(rc, stdout). Buyruq yo'q / timeout — rc 127 / 124."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
        return p.returncode, p.stdout or ""
    except FileNotFoundError:
        return 127, ""
    except subprocess.TimeoutExpired:
        return 124, ""
    except OSError:
        return 126, ""


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_json(path: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


def port_open(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def event_ts(rec: dict) -> float | None:
    """events.jsonl dagi "ts" (mahalliy vaqt, alert.py formati) -> epoch."""
    try:
        return time.mktime(time.strptime(str(rec["ts"])[:19], "%Y-%m-%dT%H:%M:%S"))
    except (KeyError, ValueError, TypeError, OverflowError):
        return None


def event_name(rec: dict) -> str:
    """alert.event() warn/crit darajada "alert" yozuvi (key=kind) qiladi, info darajada — kind o'zi."""
    return str(rec.get("key") if rec.get("kind") == "alert" else rec.get("kind") or "")


# ─────────────────────────── tekshiruvlar ───────────────────────────

class Health:
    def __init__(self, dry_run: bool, allow_restart: bool, now: float | None = None):
        self.dry = dry_run
        self.allow_restart = allow_restart and not dry_run
        self.now = time.time() if now is None else now
        self.state = load_state()
        self.state.setdefault("checks", {})
        self.results: dict[str, dict] = {}       # key -> {status, text}
        self.actions: list[str] = []
        self.systemd = have("systemctl")
        self.asterisk = have("asterisk")

    # natija yozish
    def put(self, key: str, status: str, text: str) -> None:
        self.results[key] = {"status": status, "text": text}

    def counter(self, name: str, bad: bool) -> int:
        c = self.state.setdefault("counters", {})
        c[name] = (int(c.get(name) or 0) + 1) if bad else 0
        return c[name]

    def svc_state(self, unit: str) -> str:
        return run(["systemctl", "is-active", unit])[1].strip() or "unknown"

    def svc_enabled(self, unit: str) -> bool:
        return run(["systemctl", "is-enabled", unit])[1].strip() in ("enabled", "enabled-runtime")

    # 1, 2) port va heartbeat
    def check_port_and_heartbeat(self) -> None:
        host, port = config.BRIDGE_HOST or "127.0.0.1", config.BRIDGE_PORT
        is_open = port_open(host, port)
        fails = self.counter("port", not is_open)
        if is_open:
            self.put("port", "ok", f"bot porti {host}:{port} ochiq")
        elif fails >= PORT_FAILS_CRIT:
            self.put("port", "crit", f"Bot porti {host}:{port} yopiq ({fails} daqiqa ketma-ket) — qo'ng'iroqlar "
                                     f"botga yetmayapti. journalctl -u {OPERATOR} -n 50")
        else:
            self.put("port", "ok", f"bot porti yopiq ({fails}/{PORT_FAILS_CRIT}) — kutilmoqda")

        age = alert.heartbeat_age()
        if not is_open:
            self.put("heartbeat", "ok", "port yopiq — heartbeat tekshirilmadi")
            return
        if age is None:
            # fayl umuman yo'q (eski bot versiyasi) — restart QILINMAYDI, faqat ma'lumot
            self.put("heartbeat", "ok", "heartbeat fayli yo'q (bot yozmayapti) — tekshirilmadi")
            return
        if age <= HEARTBEAT_MAX_AGE:
            self.put("heartbeat", "ok", f"heartbeat {age:.0f} s oldin")
            return
        up = self.operator_uptime()
        if up is not None and age > up + 30:
            # fayl oldingi jarayondan qolgan: hozirgisi heartbeat yozmaydi (masalan OPERATOR=gemini) yoki endi
            # ishga tushdi — restart-loop bo'lmasin
            self.put("heartbeat", "ok", f"heartbeat {age:.0f} s eski, lekin {OPERATOR} {up:.0f} s oldin ishga "
                                        f"tushgan — bu jarayon heartbeat yozmayapti, tekshirilmadi")
            return
        self.put("heartbeat", "crit", f"Bot qotib qoldi: port ochiq, lekin heartbeat {age:.0f} s eski "
                                      f"(event loop ishlamayapti) — qo'ng'iroqlar jim o'tadi")
        self.restart_operator(f"heartbeat {age:.0f} s eski")

    def operator_uptime(self) -> float | None:
        """sun-operator necha soniyadan beri active (CLOCK_MONOTONIC bo'yicha); noma'lum — None."""
        if not self.systemd or not hasattr(time, "clock_gettime"):
            return None
        _, out = run(["systemctl", "show", "-p", "ActiveEnterTimestampMonotonic", "--value", OPERATOR])
        try:
            usec = int(out.strip())
        except ValueError:
            return None
        if usec <= 0:
            return None
        return time.clock_gettime(time.CLOCK_MONOTONIC) - usec / 1e6

    # Eslatma: actions ichida "[" bilan boshlanganlari faqat log (Telegram'ga ketmaydi)
    def restart_operator(self, why: str) -> None:
        if not self.systemd:
            self.actions.append(f"[restart kerak edi, lekin systemctl yo'q] {why}")
            return
        if not self.allow_restart:
            self.actions.append(f"[restart o'tkazildi: {'dry-run' if self.dry else 'HEALTH_RESTART=0'}] {why}")
            return
        last = float(self.state.get("last_restart") or 0)
        active = self.svc_state(OPERATOR)
        if active == "deactivating" and self.now - last >= 60:
            # oldingi restart to'xtatishda osilib qoldi (qotgan loop SIGTERM'ni ishlamaydi) — majburan
            run(SUDO() + ["systemctl", "kill", "--signal=SIGKILL", OPERATOR])
            self.actions.append(f"{OPERATOR} to'xtamadi — SIGKILL ({why})")
            return
        if self.now - last < RESTART_COOLDOWN:
            self.actions.append(f"[restart cooldown: {int(RESTART_COOLDOWN - (self.now - last))} s qoldi] {why}")
            return
        rc, _ = run(SUDO() + ["systemctl", "restart", "--no-block", OPERATOR])
        self.state["last_restart"] = self.now
        self.actions.append(f"systemctl restart {OPERATOR} (rc={rc}): {why}")

    # 3) servislar va crash-loop
    def check_services(self) -> None:
        if not self.systemd:
            self.put("svc", "ok", "systemctl yo'q (Windows/sinov) — servislar tekshirilmadi")
            return
        for unit, must in ((OPERATOR, True), ("asterisk", True), ("sun-dialer", False), ("sun-wss", False)):
            if unit == "asterisk" and not self.asterisk:
                continue
            if not must and not self.svc_enabled(unit):
                continue
            st = self.svc_state(unit)
            fails = self.counter(f"svc_{unit}", st != "active")
            key = f"svc_{unit}"
            if st == "active":
                self.put(key, "ok", f"{unit}: active")
            elif fails >= SVC_FAILS_CRIT:
                level = "crit" if must else "warn"
                self.put(key, level, f"{SVC_TEXT.get(unit, unit)} ishlamayapti ({st}, {fails} daqiqa). "
                                     f"systemctl status {unit}; journalctl -u {unit} -n 50")
            else:
                self.put(key, "ok", f"{unit}: {st} ({fails}/{SVC_FAILS_CRIT})")
        rc, out = run(["systemctl", "show", "-p", "NRestarts", "--value", OPERATOR])
        try:
            n = int(out.strip())
        except ValueError:
            return
        hist = [h for h in self.state.get("nrestarts", []) if self.now - h[0] <= CRASHLOOP_WINDOW + 60]
        if hist and n < hist[-1][1]:             # hisoblagich nolga qaytdi (qo'lda restart)
            hist = []
        hist.append([self.now, n])
        self.state["nrestarts"] = hist
        window = [h for h in hist if self.now - h[0] <= CRASHLOOP_WINDOW]
        delta = n - min(h[1] for h in window)
        if delta > CRASHLOOP_RESTARTS:
            self.put("crashloop", "crit", f"{OPERATOR} crash-loop: 10 daqiqada {delta} marta qayta ishga tushdi. "
                                          f"journalctl -u {OPERATOR} -n 80")
        else:
            self.put("crashloop", "ok", f"NRestarts={n} (10 daqiqada +{delta})")

    # 4) SIP registratsiya
    def expected_registrations(self) -> list[str]:
        if not os.getenv("SIP_IN_SERVER", "").strip() or not os.getenv("SIP_IN_USER", "").strip():
            return []                            # SIP Asterisk orqali emas (masalan faqat sun-wss)
        names = ["sun-in"]
        out = config.out_endpoint()
        if out.startswith("sun-") and out not in names:
            names.append(out)
        return names

    def registrations(self) -> tuple[tuple[int, str] | None, str]:
        """((rc, "pjsip show registrations" matni) | None, sabab). Root bo'lsa — Asterisk CLI; aks holda (sunop
        asterisk guruhida emas) sun-watchdog har daqiqa yozadigan /run/sun-watchdog/registrations."""
        if self.asterisk and _is_root():
            return run(["asterisk", "-rx", "pjsip show registrations"]), ""
        try:
            age = self.now - os.path.getmtime(WATCHDOG_REG_FILE)
            with open(WATCHDOG_REG_FILE, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return None, f"{WATCHDOG_REG_FILE} yo'q (sun-watchdog o'rnatilmagan yoki ishlamayapti)"
        if age > WATCHDOG_STALE:
            return None, (f"sun-watchdog {int(age)} s dan beri ishlamayapti ({WATCHDOG_REG_FILE} eski) — SIP "
                          f"avtomatik tiklanmaydi. systemctl status sun-watchdog.timer")
        return ((0 if text.startswith("cli=ok") else 1), text), ""

    def check_sip(self) -> None:
        names = self.expected_registrations()
        if not names:
            self.put("sip", "ok", "SIP_IN_SERVER/SIP_IN_USER yo'q — registratsiya tekshirilmadi")
            return
        src, why_unknown = self.registrations()
        unknown = self.counter("sip_unknown", src is None and self.systemd)
        if src is None:
            if not self.systemd:
                self.put("sip", "ok", "asterisk/watchdog yo'q (Windows/sinov) — registratsiya tekshirilmadi")
            elif unknown >= 3:                   # boot'dan keyin watchdog hali ishlamagan bo'lishi mumkin
                self.put("sip_watchdog", "warn", f"SIP holati noma'lum: {why_unknown}")
            else:
                self.put("sip_watchdog", "ok", f"SIP holati noma'lum ({unknown}/3): {why_unknown}")
            return
        self.put("sip_watchdog", "ok", "SIP holati o'qildi")
        rc, out = src
        status = {}
        for line in out.splitlines():
            tok = line.strip().split()
            if not tok:
                continue
            name = tok[0].split("/", 1)[0]
            if name in names:
                status[name] = bool(re.search(r"\sRegistered(\s|$)", line))
        bad_since = self.state.setdefault("sip_bad_since", {})
        for name in names:
            ok = status.get(name, False)
            key = f"sip_{name}"
            if ok:
                bad_since.pop(name, None)
                self.put(key, "ok", f"{name}: Registered")
                continue
            since = float(bad_since.setdefault(name, self.now))
            dur = self.now - since
            why = "Asterisk CLI javob bermadi" if rc != 0 else ("ro'yxatda yo'q" if name not in status
                                                                else "Registered emas")
            if dur >= SIP_GRACE:
                self.put(key, "crit", f"SIP {name} ro'yxatdan o'tmagan {int(dur // 60)} daqiqadan beri ({why}) — "
                                      f"kiruvchi qo'ng'iroqlar kelmaydi. asterisk -rx \"pjsip show registrations\"; "
                                      f"sun-watchdog jurnali: journalctl -u sun-watchdog -n 20")
            else:
                self.put(key, "ok", f"{name}: {why} ({int(dur)}/{int(SIP_GRACE)} s)")

    # 5) resurslar
    def check_resources(self) -> None:
        try:
            with open("/proc/meminfo") as f:
                mem = {ln.split(":")[0]: int(ln.split()[1]) for ln in f if ":" in ln and ln.split()[1].isdigit()}
            avail_mb = mem.get("MemAvailable", mem.get("MemFree", 0)) // 1024
            if avail_mb < RAM_MIN_MB:
                self.put("ram", "warn", f"Bo'sh xotira kam: {avail_mb} MB (< {RAM_MIN_MB} MB)")
            else:
                self.put("ram", "ok", f"bo'sh RAM {avail_mb} MB")
        except OSError:
            self.put("ram", "ok", "/proc/meminfo yo'q — RAM tekshirilmadi")
        paths = sorted({"/" if os.name == "posix" else os.path.abspath(os.sep), config.DATA_DIR})
        worst = (0.0, "")
        for p in paths:
            try:
                u = shutil.disk_usage(p if os.path.exists(p) else os.path.dirname(p) or ".")
                pct = 100.0 * u.used / u.total if u.total else 0.0
                worst = max(worst, (pct, p))
            except OSError:
                continue
        if worst[0] > DISK_MAX_PCT:
            self.put("disk", "warn", f"Disk deyarli to'la: {worst[1]} {worst[0]:.0f}% (> {DISK_MAX_PCT}%)")
        else:
            self.put("disk", "ok", f"disk {worst[0]:.0f}% ({worst[1]})")

    # 6) provayder hodisalari va qutqaruv
    def check_events(self) -> list[tuple[str, str]]:
        """Qaytaradi: forward qilinadigan (key, text) — qutqaruv hodisalari."""
        events = alert.recent_events(PROVIDER_WINDOW)
        last_down = last_up = None
        down_rec: dict = {}
        forwards = []
        seen = set(self.state.get("rescue_seen", []))
        keep = []
        for rec in events:
            name, ts = event_name(rec), event_ts(rec)
            if ts is None:
                continue
            if name == "provider_down" and (last_down is None or ts >= last_down):
                last_down, down_rec = ts, rec
            elif name == "provider_up" and (last_up is None or ts >= last_up):
                last_up = ts
            elif rec.get("kind") == "rescue":    # info darajadagi qutqaruv (Telegram'ga bot o'zi yubormagan)
                ident = f"{rec.get('ts')}|{rec.get('call_id', '')}"
                if self.now - ts <= 7200:
                    keep.append(ident)
                if ident not in seen and self.now - ts <= 900:
                    extra = {k: v for k, v in rec.items() if k not in ("ts", "kind", "level", "call_id")}
                    txt = rec.get("text") or json.dumps(extra, ensure_ascii=False)[:300]
                    forwards.append(("rescue", f"Qutqaruv: qo'ng'iroq {rec.get('call_id') or '-'} — {txt}"))
        self.state["rescue_seen"] = keep[-500:]
        if last_down is not None and (last_up is None or last_up < last_down):
            dur = self.now - last_down
            what = down_rec.get("provider") or down_rec.get("text") or "VoiceLab"
            if dur > PROVIDER_GRACE:
                self.put("provider", "crit", f"AI provayder ishlamayapti ({what}) {int(dur // 60)} daqiqa "
                                             f"{int(dur % 60)} s dan beri — qo'ng'iroqlar qutqaruv rejimida")
            else:
                self.put("provider", "ok", f"provider_down {int(dur)} s oldin ({int(PROVIDER_GRACE)} s kutiladi)")
        else:
            self.put("provider", "ok", "provayder hodisalari: muammo yo'q")
        return forwards

    # ─────── alert va holat ───────
    def dispatch(self, forwards: list[tuple[str, str]]) -> list[str]:
        sent = []
        checks = self.state["checks"]
        for key, r in self.results.items():
            prev = checks.get(key, {})
            pstatus, status = prev.get("status", "ok"), r["status"]
            entry = {"status": status, "since": prev.get("since", self.now) if pstatus == status else self.now,
                     "last_sent": prev.get("last_sent", 0)}
            if status in ("crit", "warn"):
                repeat = CRIT_REPEAT if status == "crit" else WARN_REPEAT
                if pstatus != status or self.now - float(prev.get("last_sent") or 0) >= repeat:
                    sent.append(self.send(key, r["text"], status))
                    entry["last_sent"] = self.now
            elif pstatus in ("crit", "warn"):
                dur = int(self.now - float(prev.get("since") or self.now))
                sent.append(self.send(key, f"Tiklandi: {r['text']} (muammo {dur // 60} daqiqa davom etdi)", "ok"))
                entry["last_sent"] = 0
            checks[key] = entry
        for key in [k for k in checks if k not in self.results]:
            checks.pop(key)                      # tekshiruv endi qo'llanmaydi (masalan servis o'chirildi) — jimgina
        for key, text in forwards:
            sent.append(self.send(key, text, "warn"))
        for a in self.actions:
            if not a.startswith("["):
                sent.append(self.send("health_action", f"sun_health: {a}", "warn"))
        return sent

    def send(self, key: str, text: str, level: str) -> str:
        if self.dry:
            return f"[dry-run, yuborilmadi] {level} {key}: {text}"
        alert.send(f"health_{key}", text, level, interval=0)   # takrorlash oralig'ini health o'zi boshqaradi
        return f"{level} {key}: {text}"

    def summary(self) -> dict:
        worst = "ok"
        for r in self.results.values():
            if r["status"] == "crit" or (r["status"] == "warn" and worst == "ok"):
                worst = r["status"]
        return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.now)), "status": worst,
                "checks": self.results, "actions": self.actions, "telegram": alert.tg_configured(),
                "version": _version()}


def _version() -> str:
    try:
        with open(os.path.join(config.BASE_DIR, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _fix_owner(paths: list[str]) -> None:
    """Root sifatida yaratilgan fayllar bot (sunop) ham yoza oladigan bo'lsin — egasi data papkasiniki."""
    if os.name != "posix" or os.geteuid() != 0:
        return
    try:
        st = os.stat(config.DATA_DIR)
    except OSError:
        return
    for p in paths:
        try:
            if os.path.exists(p):
                os.chown(p, st.st_uid, st.st_gid)
        except OSError:
            pass


def _wait_alert_threads(timeout: float = 15.0) -> None:
    """alert.send Telegram'ga alohida (daemon) oqimda yuboradi — oneshot jarayon chiqishidan oldin kutamiz."""
    end = time.monotonic() + timeout
    for t in threading.enumerate():
        if t is not threading.main_thread():
            t.join(max(0.0, end - time.monotonic()))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SUN-HIGHTECH sog'liq tekshiruvi (har daqiqa, sun-health.timer)")
    ap.add_argument("--dry-run", action="store_true", help="faqat ko'rsatish: alert, restart, holat yozish yo'q")
    ap.add_argument("--restart", action="store_true", help="heartbeat eski bo'lsa restart (standart: HEALTH_RESTART=1)")
    ap.add_argument("--no-restart", action="store_true", help="hech qachon restart qilmaslik")
    ap.add_argument("--sinov", metavar="MATN", help="Telegram'ga sinov xabari yuborish")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if a.sinov is not None:
        if not alert.tg_configured():
            print("  ⚠ ALERT_TG_TOKEN / ALERT_TG_CHAT .env da yo'q — xabar faqat data/events.jsonl ga yoziladi")
        ok = alert.send("health_sinov", f"Sinov xabari: {a.sinov or 'sun_health ishlayapti'}", "info", interval=0)
        _wait_alert_threads()
        _fix_owner([alert.EVENTS_PATH])
        print("  Telegram'ga yuborildi (kelganini tekshiring)" if ok else "  Telegram'ga yuborilmadi")
        return 0 if ok else 1

    allow = (a.restart or _env_flag("HEALTH_RESTART", "1")) and not a.no_restart
    h = Health(dry_run=a.dry_run, allow_restart=allow)
    for check in (h.check_port_and_heartbeat, h.check_services, h.check_sip, h.check_resources):
        try:
            check()
        except Exception as e:  # noqa: BLE001 — bitta tekshiruv xatosi qolganini to'xtatmasin
            h.put(check.__name__, "warn", f"tekshiruv xatosi: {type(e).__name__}: {str(e)[:160]}")
    try:
        forwards = h.check_events()
    except Exception as e:  # noqa: BLE001
        forwards = []
        h.put("events", "warn", f"hodisalar o'qilmadi: {type(e).__name__}: {str(e)[:160]}")
    sent = h.dispatch(forwards)
    summary = h.summary()

    if a.dry_run:
        print(f"  sun_health (dry-run) — umumiy holat: {summary['status'].upper()}"
              f"   Telegram: {'sozlangan' if summary['telegram'] else 'SOZLANMAGAN'}")
        for key, r in h.results.items():
            print(f"    {r['status']:<4}  {key:<18} {r['text']}")
        for x in h.actions + sent:
            print(f"    -> {x}")
        return 0
    h.state["last_run"] = h.now
    save_json(STATE_PATH, h.state)
    save_json(SUMMARY_PATH, summary)
    _wait_alert_threads()
    _fix_owner([STATE_PATH, SUMMARY_PATH, alert.EVENTS_PATH, alert.EVENTS_PATH + ".1", alert.STATE_PATH])
    for x in sent + h.actions:
        print(f"  {x}")
    if summary["status"] != "ok":
        print(f"  holat: {summary['status']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 — health o'zi buzilsa ham xabar bersin
        traceback.print_exc()
        try:
            alert.send("health_xato", f"sun_health.py o'zi xato berdi: {type(exc).__name__}: {str(exc)[:200]}",
                       "warn", interval=3600)
            _wait_alert_threads()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(1)
