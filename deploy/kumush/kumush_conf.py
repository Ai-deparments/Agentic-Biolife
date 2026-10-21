"""
KUMUSH NUR: .env tekshiruvi, Asterisk sozlamalarini shablondan yaratish va UMUMIY serverdagi to'qnashuvlarni topish.
Faqat stdlib: install.sh uni root sifatida TIZIM python3 bilan (-I) ishga tushiradi — kumush yoza oladigan venv emas.

Sun'ning sunop/asterisk_conf.py naqshi (u o'zgartirilmagan): mavjud sozlama o'chirilmaydi, asosiy pjsip.conf va
extensions.conf ga faqat bitta "#include" qatori qo'shiladi (buni install.sh qiladi). Farqlari:
  - nomlar kumush-* (kumush-in, kumush-kiruvchi, kumush-bot), FAQAT kiruvchi (chiquvchi kontekst yo'q);
  - transport yaratilmaydi — serverdagi mavjud (Sun/Adamari) transport ishlatiladi;
  - registratsiya (SIP_USUL=reg) yoki IP-auth (SIP_USUL=ip) varianti, identify softswitch IP bo'yicha;
  - boshqa kompaniyalar sozlamasi bilan to'qnashuv tekshiruvi (port, kontekst, ikki marta registratsiya, bitta IP).

    python3 -I kumush_conf.py tekshir --env .env [--etc /etc/asterisk] [--boshqa-env /opt/sunhightech/.env]
    python3 -I kumush_conf.py qiymat --env .env KALIT       # bitta SIRSIZ qiymat (standart bilan)
    python3 -I kumush_conf.py bormi --env .env KALIT        # bo'sh emasmi: exit 0/1, qiymat chiqmaydi
    python3 -I kumush_conf.py identify --env .env --etc /etc/asterisk    # on | off
    python3 -I kumush_conf.py sip-ips --env .env            # firewall uchun softswitch IP'lari
    python3 -I kumush_conf.py pjsip --env .env --out FAYL [--identify on|off] [--owner asterisk] [--mode 0400]
    python3 -I kumush_conf.py extensions --env .env --out FAYL
    python3 -I kumush_conf.py korsat --env .env             # ikkala fayl, parol ****** (dry-run uchun)
    python3 -I kumush_conf.py db-tayyorla --env .env --prelude FAYL [--dry-run]
    python3 -I kumush_conf.py zaxira-env --env .env --out /etc/kumushnur/backup.env   # root zaxira sozlamasi (0600)
    python3 -I kumush_conf.py mask --prelude FAYL < kirish  # psql chiqishidagi parolni ****** qiladi

Sir (parol, token, kalit, hash, chat ID, DATABASE_URL) hech qachon ekranga chiqmaydi.
"""

import argparse
import ipaddress
import os
import posixpath
import re
import secrets
import socket
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

HERE = Path(__file__).resolve().parent
TMPL_DIR = HERE / "asterisk"
APP_DEFAULT = "/opt/kumushnur"
CALLS_DIR_DEFAULT = "/var/lib/asterisk/calls_kumush"
OWN_FILES = ("pjsip_kumush.conf", "extensions_kumush.conf")
REG_NAME = "kumush-in"

DEFAULTS = {
    "BRIDGE_PORT": "9095",
    "CALLS_DIR": CALLS_DIR_DEFAULT,
    "DASHBOARD_HOST": "127.0.0.1",
    "DASHBOARD_PORT": "8095",
    "KATALOG_SNAPSHOT": "data/katalog.json",
    "SIP_USUL": "reg",
    "SIP_TRANSPORT": "transport-udp",
    "SIP_BYE_AUTH": "0",
    "SIP_RTP_TIMEOUT": "30",
    "SIP_LOG_BIRINCHI": "1",
    "DRAIN_TOTAL_SECS": "150",
    "KUMUSH_SYNC_SOURCE": "api",
    "KUMUSH_SPECS_YOQIQ": "0",
    "KUMUSH_BACKUP_KEEP_DAYS": "14",
    "KUMUSH_BACKUP_SHIFRSIZ": "0",
    "KUMUSH_KATALOG_MAX_SOAT": "3",
    "KUMUSH_MAX_CALLS": "10",
}
MAX_CALLS_RANGE = (1, 200)          # dialplan GROUP_COUNT chegarasi (docs/YUKLAMA_NATIJALARI.md)

# Umumiy serverda band (yoki band bo'lishi mumkin) portlar
RESERVED_PORTS = {
    22: "SSH", 80: "HTTP", 443: "HTTPS", 5060: "SIP", 5432: "PostgreSQL",
    8088: "Adamari dashboard", 9092: "Adamari", 9093: "Sun-Hightech (Adamari AISHA ham)",
    9094: "Sun WSS boshqaruv porti",
}
# Kalit qo'yilgan-u bo'sh qoldirilsa, dvigatel standart emas, "" ni oladi (load_dotenv bo'sh qiymatni ham yozadi):
# DATA_DIR="" -> baza ishchi papkaga tushadi, DASHBOARD_HOST="" -> hamma interfeysga ochilishi mumkin
NO_EMPTY = ("CALLS_DIR", "DATA_DIR", "DASHBOARD_HOST", "KATALOG_SNAPSHOT", "BRIDGE_HOST", "LOG_DIR",
            "VL_CACHE_DIR", "LIVE_CACHE_DIR")
SECRET_RE = re.compile(r"(PASS|PAROL|TOKEN|KEY|SECRET|HASH|_CHAT|DATABASE_URL|RECIPIENT|_MAP)")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
TRUE = ("1", "true", "yes", "ha")

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_USER = re.compile(r"^[A-Za-z0-9+._-]{1,64}$")
_DBPW = re.compile(r"^[A-Za-z0-9._~-]{16,128}$")
_AGE = re.compile(r"^age1[02-9ac-hj-np-z]{58}$")
_PLACEHOLDER = re.compile(r"\{\{([A-Z0-9_]+)\}\}")


# ─────────────────────────── .env ───────────────────────────

def parse_env(text: str) -> tuple[dict, list[str]]:
    """python-dotenv bilan bir xil oddiy qoidalar (KALIT=qiymat, qo'shtirnoq, ' #izoh'). Qaytaradi: (env, takrorlar).
    Takror kalit — xato: bot (load_dotenv) BIRINCHISINI, shell envget esa OXIRGISINI o'qiydi."""
    env: dict[str, str] = {}
    dups: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2).strip()
        if val[:1] in ("'", '"'):
            end = val.find(val[0], 1)
            val = val[1:end] if end > 0 else val[1:]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        if key in env and key not in dups:
            dups.append(key)
        env[key] = val
    return env, dups


def load_env(path) -> tuple[dict, list[str]]:
    return parse_env(Path(path).read_text(encoding="utf-8", errors="replace"))


def get(env: dict, key: str) -> str:
    v = (env.get(key) or "").strip()
    return v or DEFAULTS.get(key, "")


def truthy(v: str) -> bool:
    return (v or "").strip().lower() in TRUE


def is_secret(key: str) -> bool:
    return bool(SECRET_RE.search(key))


def match_list(env: dict) -> list[str]:
    raw = get(env, "SIP_MATCH")
    items = [x.strip() for x in raw.split(",") if x.strip()]
    if not items and get(env, "SIP_IN_SERVER"):
        items = [get(env, "SIP_IN_SERVER").split(":")[0]]
    return items


def sip_configured(env: dict) -> bool:
    return bool(get(env, "SIP_IN_SERVER") and get(env, "SIP_IN_USER"))


def _host_port_ok(v: str) -> bool:
    host, _, port = v.partition(":")
    if not _HOST.match(host):
        return False
    return not port or (port.isdigit() and 1 <= int(port) <= 65535)


def _match_ok(v: str) -> bool:
    try:
        ipaddress.ip_network(v, strict=False)
        return True
    except ValueError:
        return bool(_HOST.match(v))


def _pass_problem(v: str) -> str:
    if not v:
        return "bo'sh"
    if len(v) > 128:
        return "juda uzun (> 128)"
    if v != v.strip():
        return "boshida/oxirida bo'sh joy bor"
    if any(ord(c) < 32 or ord(c) == 127 for c in v):
        return "boshqaruv belgisi (yangi qator) bor"
    if "\\" in v:
        return "'\\' belgisi bor (Asterisk sozlamasida noto'g'ri o'qiladi) — Uztelecom'dan boshqa parol so'rang"
    return ""


def _port(env: dict, key: str, errors: list[str]) -> int | None:
    v = get(env, key)
    if not v.isdigit():
        errors.append(f"{key}={v!r} — son bo'lishi kerak")
        return None
    p = int(v)
    if not 1024 <= p <= 65535:
        errors.append(f"{key}={p} — 1024..65535 oralig'ida bo'lsin")
    elif p in RESERVED_PORTS:
        errors.append(f"{key}={p} band: {RESERVED_PORTS[p]} (Kumush: BRIDGE_PORT=9095, DASHBOARD_PORT=8095)")
    return p


def validate(env: dict, dups: list[str], app: str = APP_DEFAULT) -> tuple[list[str], list[str], list[str]]:
    """(xatolar, ogohlantirishlar, ma'lumot). Xato bo'lsa install.sh o'rnatmaydi. Matnlarda sir yo'q."""
    err: list[str] = []
    warn: list[str] = []
    info: list[str] = []
    for k in dups:
        err.append(f".env da {k} bir necha marta yozilgan — bittasini qoldiring (bot birinchisini, skriptlar "
                   f"oxirgisini o'qiydi)")
    for k in NO_EMPTY:
        if k in env and not env[k].strip():
            err.append(f"{k}= bo'sh — qatorni o'chiring yoki qiymat yozing (bo'sh qiymat standartni bekor qiladi)")

    # Ogohlantirishsiz o'rnatish yo'q (POYDEVOR oltin qoida 3): bot yoki SIP o'lsa hech kim bilmaydi
    if not get(env, "ALERT_TG_TOKEN") or not get(env, "ALERT_TG_CHAT"):
        err.append("ALERT_TG_TOKEN va ALERT_TG_CHAT bo'sh — Telegram ogohlantirishsiz o'rnatilmaydi "
                   "(POYDEVOR oltin qoida 3). ORNATISH.md, 3-qadam")
    if not get(env, "B2B_TG_TOKEN") or not get(env, "B2B_TG_CHAT"):
        warn.append("B2B_TG_TOKEN/B2B_TG_CHAT bo'sh — perechisleniye so'rovlari menejerga Telegram'da bormaydi "
                    "(faqat dashboard'da) [?] egasi tasdiqlaydi")
    if not get(env, "VOICELAB_API_KEY"):
        warn.append("VOICELAB_API_KEY bo'sh — bot qutqaruv rejimida (uzr + go'shak) ishlaydi")
    if get(env, "OPERATOR").lower() == "gemini":
        warn.append("OPERATOR=gemini — Kumush VoiceLab bilan sinalgan (OPERATOR=voicelab)")

    # Faqat kiruvchi: chiquvchi dialer, Odoo va jonli CRM o'chiq (QURILISH_REJASI.md §6)
    if truthy(get(env, "DIALER_YOQIQ")):
        err.append("DIALER_YOQIQ yoqilgan — Kumush boti faqat KIRUVCHI (DIALER_YOQIQ=0)")
    if truthy(get(env, "CRM_JONLI")):
        warn.append("CRM_JONLI yoqilgan — Kumush'da Odoo yo'q (CRM_JONLI=0)")
    if get(env, "ODOO_URL"):
        warn.append("ODOO_URL to'ldirilgan — Kumush'da Odoo ishlatilmaydi (bo'sh qoldiring)")

    bport = _port(env, "BRIDGE_PORT", err)
    dport = _port(env, "DASHBOARD_PORT", err)
    if bport and dport and bport == dport:
        err.append("BRIDGE_PORT va DASHBOARD_PORT bir xil")
    for k in ("BRIDGE_HOST", "DASHBOARD_HOST"):
        h = get(env, k)
        if h and h not in LOCAL_HOSTS:
            err.append(f"{k}={h} — faqat 127.0.0.1 (AudioSocket shifrsiz; dashboard SSH tunnel yoki nginx orqali)")
    try:
        max_calls(env)
    except ValueError as e:
        err.append(str(e))
    calls = get(env, "CALLS_DIR")
    if calls.rstrip("/") != CALLS_DIR_DEFAULT:
        err.append(f"CALLS_DIR={calls} — {CALLS_DIR_DEFAULT} bo'lishi shart (systemd ReadWritePaths va dialplan "
                   f"shu yo'lga; calls_sun / calls — Sun va Adamari'niki)")
    for k in ("DATA_DIR", "OX_EXCEL_DIR"):
        v = (env.get(k) or "").strip()
        # server yo'li (Linux): posixpath — Windows'da sinalganda ham bir xil natija
        if v and not (v.startswith("/") and posixpath.normpath(v).startswith(app.rstrip("/") + "/")):
            err.append(f"{k}={v} — {app}/ ichida bo'lishi shart (systemd izolyatsiyasi: servislar faqat shu "
                       f"papkaga yoza oladi)")
    try:
        drain = float(get(env, "DRAIN_TOTAL_SECS").replace(",", "."))
        if drain > 230:
            err.append(f"DRAIN_TOTAL_SECS={drain:g} — kumush-operator TimeoutStopSec=270 dan kamida 40 s kam "
                       f"bo'lsin (<= 230), aks holda SIGKILL drenaj o'rtasida tushadi")
    except ValueError:
        err.append("DRAIN_TOTAL_SECS son emas")

    # SIP (Uztelecom; varaqa kelguncha bo'sh bo'lishi mumkin)
    if not get(env, "SIP_IN_SERVER"):
        info.append("SIP_IN_SERVER bo'sh — Asterisk bosqichi o'tkaziladi (Uztelecom SIP varaqasi kelgach to'ldiring)")
    else:
        usul = get(env, "SIP_USUL").lower()
        if usul not in ("reg", "ip"):
            err.append(f"SIP_USUL={usul!r} — reg (registratsiya) yoki ip (IP-auth)")
        if not _host_port_ok(get(env, "SIP_IN_SERVER")):
            err.append("SIP_IN_SERVER noto'g'ri (host yoki host:port bo'lsin, masalan 10.20.30.40:5060)")
        if get(env, "SIP_IN_SERVER").split(":")[0].lower() == "vos.uztelecom.uz":
            err.append("SIP_IN_SERVER=vos.uztelecom.uz — bu SIP server emas, FreePhone portali "
                       "(TEXNIK_TOPILMALAR.md §1). Softswitch IP/host ni Uztelecom'dan oling")
        if not _USER.match(get(env, "SIP_IN_USER")):
            err.append("SIP_IN_USER bo'sh yoki noto'g'ri (faqat raqam/harf, + . _ -)")
        if get(env, "SIP_IN_AUTH_USER") and not _USER.match(get(env, "SIP_IN_AUTH_USER")):
            err.append("SIP_IN_AUTH_USER noto'g'ri")
        if get(env, "SIP_IN_DOMAIN") and not _HOST.match(get(env, "SIP_IN_DOMAIN")):
            err.append("SIP_IN_DOMAIN noto'g'ri (faqat host)")
        if usul == "reg":
            prob = _pass_problem(get(env, "SIP_IN_PASS"))
            if prob:
                err.append(f"SIP_IN_PASS: {prob} (SIP_USUL=reg da parol kerak)")
        for m in match_list(env):
            if not _match_ok(m):
                err.append(f"SIP_MATCH: noto'g'ri qiymat {m!r} (IP, IP/maska yoki host)")
        if not re.match(r"^[A-Za-z0-9_-]{1,64}$", get(env, "SIP_TRANSPORT")):
            err.append("SIP_TRANSPORT noto'g'ri bo'lim nomi")
        if not get(env, "SIP_RTP_TIMEOUT").isdigit():
            err.append("SIP_RTP_TIMEOUT son bo'lsin")
        if get(env, "SIP_BYE_AUTH") not in ("0", "1"):
            err.append("SIP_BYE_AUTH 0 yoki 1 bo'lsin")
        if usul == "ip" and truthy(get(env, "SIP_BYE_AUTH")):
            err.append("SIP_BYE_AUTH=1 faqat SIP_USUL=reg da (IP-auth da parol yo'q)")

    url = get(env, "DATABASE_URL")
    if not url or "<" in url:
        info.append("DATABASE_URL bo'sh/namuna — install.sh kumush_app uchun parol yaratib .env ga yozadi")
    else:
        prob = db_url_problem(url)
        if prob:
            err.append(f"DATABASE_URL: {prob}")

    src = get(env, "KUMUSH_SYNC_SOURCE").lower()
    if src not in ("api", "excel"):
        err.append("KUMUSH_SYNC_SOURCE api yoki excel bo'lsin")
    ox = get(env, "OX_BASE_URL")
    if ox and not re.match(r"^https://[A-Za-z0-9-]+\.ox-sys\.com/?$", ox):
        err.append("OX_BASE_URL https://<subdomen>.ox-sys.com ko'rinishida bo'lsin")
    if src == "api" and not (ox and get(env, "OX_API_TOKEN")):
        info.append("OX_BASE_URL/OX_API_TOKEN yo'q — kumush-sync.timer yoqilmaydi (token kelguncha Excel: "
                    "KUMUSH_SYNC_SOURCE=excel + OX_EXCEL_DIR)")
    if src == "excel" and not get(env, "OX_EXCEL_DIR"):
        info.append(f"KUMUSH_SYNC_SOURCE=excel: eksport fayllari {app}/data/ox_excel ga (OX_EXCEL_DIR standarti)")
    if not get(env, "DASHBOARD_USER") or not get(env, "DASHBOARD_PAROL_HASH"):
        warn.append("DASHBOARD_USER/DASHBOARD_PAROL_HASH bo'sh — dashboard ishga tushirilmaydi "
                    "(hash: venv/bin/python dashboard_run.py --parol-hash)")
    rcp = get(env, "KUMUSH_BACKUP_AGE_RECIPIENT")
    if not rcp:
        # zaxirada transkriptlar, mijoz raqamlari va murojaatlar bor; off-host nusxa shifrsiz bo'lmasin (POYDEVOR)
        if truthy(get(env, "KUMUSH_BACKUP_SHIFRSIZ")):
            warn.append("KUMUSH_BACKUP_SHIFRSIZ=1 — tungi zaxira SHIFRLANMAYDI (transkript va raqamlar ochiq; .env "
                        "zaxiraga kirmaydi). Tavsiya: age-keygen va KUMUSH_BACKUP_AGE_RECIPIENT")
        else:
            err.append("KUMUSH_BACKUP_AGE_RECIPIENT bo'sh — zaxira shifrlanmaydi: age-keygen bilan kalit yarating "
                       "(ORNATISH.md §9; ongli ravishda shifrsiz: KUMUSH_BACKUP_SHIFRSIZ=1)")
    elif not _AGE.match(rcp):
        err.append("KUMUSH_BACKUP_AGE_RECIPIENT noto'g'ri (age1... ochiq kalit: age-keygen chiqaradi)")
    if not get(env, "KUMUSH_BACKUP_KEEP_DAYS").isdigit():
        err.append("KUMUSH_BACKUP_KEEP_DAYS son bo'lsin")
    tg = get(env, "TG_API_URL")
    if tg and not tg.lower().startswith("https://"):
        err.append("TG_API_URL https:// bo'lishi shart (bot tokeni URL ichida ketadi)")
    return err, warn, info


def db_url_problem(url: str) -> str:
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        return "o'qib bo'lmadi"
    if p.scheme not in ("postgresql", "postgres"):
        return "postgresql:// bilan boshlansin"
    if (p.hostname or "") not in LOCAL_HOSTS:
        return "faqat lokal (127.0.0.1) — baza tashqariga ochilmaydi"
    if port not in (None, 5432):
        return "port 5432 bo'lsin"
    if unquote(p.username or "") != "kumush_app" or p.path.strip("/") != "kumush_nur":
        return "foydalanuvchi kumush_app, baza kumush_nur bo'lsin (postgres_setup.sql shularni yaratadi)"
    if not _DBPW.match(unquote(p.password or "")):
        return ("parol 16+ belgi va faqat harf/raqam . _ ~ - bo'lsin (yoki DATABASE_URL ni bo'shating — install.sh "
                "o'zi yaratadi)")
    return ""


# ─────────────────────────── Asterisk konfiguratsiyasini o'qish ───────────────────────────

def _strip_comment(line: str) -> str:
    """Asterisk: ';' izoh boshlanishi ('\\;' — oddiy belgi)."""
    out, i = [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line) and line[i + 1] == ";":
            out.append(";")
            i += 2
            continue
        if c == ";":
            break
        out.append(c)
        i += 1
    return "".join(out).strip()


def parse_sections(text: str) -> list[dict]:
    """[{name, opts: [(k, v)]}] — izohsiz qatorlar bo'yicha; '[nom](shablon)' -> nom."""
    sections: list[dict] = []
    cur = None
    for raw in text.splitlines():
        line = _strip_comment(raw)
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and "]" in line:
            cur = {"name": line[1:line.index("]")].strip(), "opts": []}
            sections.append(cur)
            continue
        if cur is not None and "=" in line:
            k, _, v = line.partition("=")
            cur["opts"].append((k.strip().rstrip(">").strip().lower(), v.strip().lstrip(">").strip()))
    return sections


def _opt(sec: dict, key: str) -> str:
    for k, v in sec["opts"]:
        if k == key:
            return v
    return ""


def _includes(path: Path, base: Path) -> list[Path]:
    found = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return found
    for raw in text.splitlines():
        m = re.match(r'^\s*#(?:try)?include\s+"?([^";]+?)"?\s*(?:;.*)?$', raw)
        if not m:
            continue
        inc = m.group(1).strip()
        p = Path(inc) if os.path.isabs(inc) else base / inc
        if "*" in inc or "?" in inc:
            found += sorted(p.parent.glob(p.name))
        else:
            found.append(p)
    return found


def foreign_files(etc: Path, kind: str) -> list[Path]:
    """Boshqa tizimlarning (Sun, Adamari ...) pjsip yoki extensions fayllari — biznikidan tashqari hammasi:
    asosiy fayl, uning #include'lari (rekursiv) va etc/<kind>*.conf."""
    seen: dict[str, Path] = {}
    queue = [etc / f"{kind}.conf"] + sorted(etc.glob(f"{kind}*.conf"))
    while queue:
        p = queue.pop(0)
        key = str(p.resolve()) if p.exists() else str(p)
        if key in seen or not p.is_file():
            continue
        seen[key] = p
        queue += _includes(p, etc)
    return [p for p in seen.values() if p.name not in OWN_FILES]


def _uri_host(uri: str) -> str:
    u = uri.strip().strip("<>")
    u = re.sub(r"^sips?:", "", u)
    u = u.split(";")[0]
    if "@" in u:
        u = u.split("@", 1)[1]
    if u.startswith("["):
        return u[1:u.index("]")] if "]" in u else u
    return u.split(":")[0].lower()


def _uri_user(uri: str) -> str:
    u = re.sub(r"^sips?:", "", uri.strip().strip("<>"))
    return u.split("@", 1)[0] if "@" in u else ""


def _resolve(host: str) -> set[str]:
    try:
        return {ai[4][0] for ai in socket.getaddrinfo(host, None, proto=socket.IPPROTO_UDP)}
    except (OSError, UnicodeError):
        return set()


def _ip_set(items, resolve: bool) -> tuple[set[str], list]:
    """(nomlar/IP'lar matni, ip_network ro'yxati)."""
    names, nets = set(), []
    for it in items:
        it = it.strip().lower()
        if not it:
            continue
        names.add(it)
        try:
            nets.append(ipaddress.ip_network(it, strict=False))
            continue
        except ValueError:
            pass
        if resolve:
            for ip in _resolve(it):
                names.add(ip)
                nets.append(ipaddress.ip_network(ip))
    return names, nets


def _overlap(a: tuple, b: tuple) -> set[str]:
    hits = a[0] & b[0]
    for na in a[1]:
        for nb in b[1]:
            if na.version == nb.version and na.overlaps(nb):
                hits.add(str(na))
    return hits


def check_asterisk(env: dict, etc, resolve: bool = False) -> dict:
    """Umumiy serverdagi Asterisk sozlamalari bilan to'qnashuvlar. {errors, warnings, identify: bool, transport}."""
    etc = Path(etc)
    err: list[str] = []
    warn: list[str] = []
    usul = get(env, "SIP_USUL").lower()
    port = get(env, "BRIDGE_PORT")
    tname = get(env, "SIP_TRANSPORT")
    pj = foreign_files(etc, "pjsip")
    ex = foreign_files(etc, "extensions")
    if not (etc / "pjsip.conf").is_file():
        err.append(f"{etc}/pjsip.conf yo'q — bu Sun/Adamari serveri emasmi? (Asterisk sozlanmagan)")
    if not (etc / "extensions.conf").is_file():
        err.append(f"{etc}/extensions.conf yo'q")

    transport_ok = False
    foreign_hosts: list[str] = []
    regs: list[tuple[str, str, str, str]] = []           # (fayl, bo'lim, user, host)
    auth_users: dict[str, str] = {}
    for f in pj:
        secs = parse_sections(f.read_text(encoding="utf-8", errors="replace"))
        for s in secs:
            typ = _opt(s, "type").lower()
            if s["name"].lower().startswith("kumush-"):
                err.append(f"{f.name}: [{s['name']}] — kumush-* nomi boshqa faylda band (eski qo'lda sozlama?)")
            if typ == "transport" and s["name"] == tname:
                transport_ok = True
            if typ == "auth":
                auth_users[s["name"]] = _opt(s, "username")
            for k in ("server_uri", "client_uri", "outbound_proxy"):
                if _opt(s, k):
                    foreign_hosts.append(_uri_host(_opt(s, k)))
            if typ == "aor":
                for k, v in s["opts"]:
                    if k == "contact":
                        foreign_hosts += [_uri_host(c) for c in v.split(",") if c.strip()]
            if typ == "identify":
                for k, v in s["opts"]:
                    if k == "match":
                        foreign_hosts += [x.strip() for x in v.split(",") if x.strip()]
        for s in secs:
            if _opt(s, "type").lower() == "registration":
                user = _uri_user(_opt(s, "client_uri")) or _opt(s, "contact_user")
                au = auth_users.get(_opt(s, "outbound_auth"), "")
                host = _uri_host(_opt(s, "server_uri") or _opt(s, "client_uri"))
                regs.append((f.name, s["name"], user, host))
                if au and au != user:
                    regs.append((f.name, s["name"], au, host))
    if sip_configured(env) and not transport_ok:
        err.append(f"[{tname}] transport topilmadi ({etc}/pjsip*.conf) — Kumush o'z transportini ochmaydi "
                   f"(5060 Sun/Adamari'niki). SIP_TRANSPORT ga mavjud transport nomini yozing")

    ctx_re = re.compile(r"^\s*\[\s*kumush-", re.I)
    # sarlavhadan tashqari havola: Dial(PJSIP/<n>@kumush-in), PJSIP/kumush-in/sip:..., Goto(kumush-bot,...),
    # endpoint=kumush-in — boshqa dialplan/trunk Kumush liniyasidan chiquvchi qo'ng'iroq qila olmasin
    ref_re = re.compile(r"kumush-(?:in|bot|kiruvchi)\b", re.I)
    for f in pj:
        for n, raw in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = _strip_comment(raw)
            if line and not ctx_re.match(line) and ref_re.search(line):
                err.append(f"{f.name}:{n}: boshqa PJSIP sozlamasi Kumush endpoint'iga havola qiladi — olib tashlang")
    port_re = re.compile(rf"((127\.0\.0\.1|localhost|\[::1\]):{port}\b)|(PORT\w*\s*=\s*{port}\b)", re.I)
    for f in ex:
        for n, raw in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = _strip_comment(raw)
            if not line:
                continue
            if ctx_re.match(line):
                err.append(f"{f.name}:{n}: kumush-* konteksti boshqa faylda band")
            elif ref_re.search(line):
                err.append(f"{f.name}:{n}: boshqa dialplan Kumush liniyasi/kontekstiga havola qiladi (masalan "
                           f"Dial(PJSIP/...@kumush-in)) — Kumush trunk'i faqat kiruvchi, olib tashlang")
            if port and port_re.search(line):
                err.append(f"{f.name}:{n}: boshqa dialplan bizning portga ({port}) yo'naltiradi — faqat Kumush "
                           f"dialplan'i {port} ga ulanishi kerak (legacy-host gate)")

    identify = True
    if sip_configured(env):
        host = get(env, "SIP_IN_SERVER").split(":")[0].lower()
        dom = (get(env, "SIP_IN_DOMAIN") or host).lower()
        users = {get(env, "SIP_IN_USER"), get(env, "SIP_IN_AUTH_USER") or get(env, "SIP_IN_USER")}
        for fname, sname, ruser, rhost in regs:
            if ruser and ruser in users:
                if rhost in (host, dom):
                    err.append(f"{fname}: [{sname}] shu SIP akkauntni ({ruser}@{rhost}) allaqachon ro'yxatdan "
                               f"o'tkazmoqda — bitta akkaunt ikki joyda ro'yxatdan o'tsa qo'ng'iroqlar adashadi")
                else:
                    warn.append(f"{fname}: [{sname}] xuddi shu login ({ruser}) boshqa serverda ({rhost}) — "
                                f"tekshiring")
        ours = _ip_set(match_list(env) + [host], resolve)
        theirs = _ip_set(foreign_hosts, resolve)
        hits = _overlap(ours, theirs)
        if hits:
            what = ", ".join(sorted(hits))
            if usul == "ip":
                err.append(f"Softswitch ({what}) boshqa trunk bilan umumiy — IP-auth (SIP_USUL=ip) da qo'ng'iroqlarni "
                           f"IP bo'yicha ajratib bo'lmaydi. SIP_USUL=reg (registratsiya) ishlating")
            else:
                identify = False
                warn.append(f"Softswitch ({what}) boshqa trunk bilan umumiy — identify (IP bo'yicha tanish) "
                            f"O'CHIRILDI, aks holda boshqa kompaniyaning qo'ng'irog'i Kumush botiga tushishi mumkin. "
                            f"Kiruvchi faqat registratsiya (line=yes) orqali tanladi")
    return {"errors": err, "warnings": warn, "identify": identify, "transport": transport_ok}


def check_other_envs(env: dict, paths) -> list[str]:
    """Sun/Adamari .env lari bilan port, CALLS_DIR va SIP akkaunt to'qnashuvi (faqat kerakli kalitlar o'qiladi)."""
    err = []
    mine_ports = {get(env, "BRIDGE_PORT"), get(env, "DASHBOARD_PORT")}
    mine_calls = get(env, "CALLS_DIR").rstrip("/")
    mine_acc = (get(env, "SIP_IN_USER"), get(env, "SIP_IN_SERVER").split(":")[0].lower())
    for p in paths:
        try:
            other, _ = load_env(p)
        except OSError:
            continue
        name = Path(p).parent.name or str(p)
        for k in ("BRIDGE_PORT", "AISHA_PORT", "DASHBOARD_PORT", "SIP_CONTROL_PORT"):
            v = (other.get(k) or "").strip()
            if v and v in mine_ports:
                err.append(f"{name}: {k}={v} — Kumush porti bilan bir xil")
        oc = (other.get("CALLS_DIR") or "").strip().rstrip("/")
        if oc and oc == mine_calls:
            err.append(f"{name}: CALLS_DIR bir xil ({oc})")
        for pre in ("SIP_IN", "SIP_OUT"):
            acc = ((other.get(f"{pre}_USER") or "").strip(),
                   (other.get(f"{pre}_SERVER") or other.get("SIP_IN_SERVER") or "").split(":")[0].strip().lower())
            if mine_acc[0] and acc == mine_acc:
                err.append(f"{name}: {pre}_USER — xuddi shu SIP akkaunt (bitta akkaunt ikki joyda bo'lmaydi)")
    return err


# ─────────────────────────── shablonlar ───────────────────────────

def _esc(v: str) -> str:
    """Asterisk .conf: ';' izoh boshlanishi — parolda bo'lsa '\\;'."""
    return v.replace(";", "\\;")


def sip_values(env: dict, mask: bool = False) -> dict:
    server = get(env, "SIP_IN_SERVER")
    host = server.split(":")[0]
    user = get(env, "SIP_IN_USER")
    pw = get(env, "SIP_IN_PASS")
    return {
        "SIP_SERVER": server, "SIP_DOMAIN": get(env, "SIP_IN_DOMAIN") or host, "SIP_USER": user,
        "SIP_AUTH_USER": get(env, "SIP_IN_AUTH_USER") or user,
        "SIP_PASS": ("******" if pw else "") if mask else _esc(pw),
        "SIP_MATCH": ",".join(match_list(env)), "TRANSPORT": get(env, "SIP_TRANSPORT"),
        "RTP_TIMEOUT": get(env, "SIP_RTP_TIMEOUT"),
        "SIP_USUL": get(env, "SIP_USUL").lower(),
    }


def render_template(text: str, values: dict, *, ip_mode: bool = False, identify: bool = True,
                    log: bool = False, bye_auth: bool = False) -> str:
    """Belgilar: '; >>> REG' ... '; <<< REG' — registratsiya varianti (ip rejimida izohga aylanadi);
    '; >>> REG_IDENTIFY' ... — registratsiya variantidagi identify (ip rejimida yoki to'qnashuvda izoh);
    ';IP; ' — IP-auth varianti qatorlari (faqat ip rejimida ochiladi); ';LOG; ' — birinchi qo'ng'iroqlar logi;
    ';BYE; ' — endpoint outbound_auth (faqat reg rejimida va SIP_BYE_AUTH=1)."""
    out: list[str] = []
    block = None
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw
        s = line.strip()
        if s.startswith("; >>> "):
            m = re.match(r"[A-Z_]+", s[6:])
            block = m.group(0) if m else None
        elif s.startswith("; <<< "):
            block = None
        elif line.startswith(";IP; ") or line == ";IP;":
            line = line[5:] if ip_mode else line
        elif line.startswith(";LOG; ") or line == ";LOG;":
            line = line[6:] if log else line
        elif line.startswith(";BYE; "):
            line = line[6:] if (bye_auth and not ip_mode) else line
        elif s and not s.startswith(";"):
            if block == "REG" and ip_mode:
                line = ";(reg) " + line
            elif block == "REG_IDENTIFY" and (ip_mode or not identify):
                line = ";(o'chiq) " + line
        out.append(line)
    text = "\n".join(out).rstrip("\n") + "\n"

    def repl(m):
        k = m.group(1)
        if k not in values:
            raise ValueError(f"shablonda noma'lum o'rinbosar: {{{{{k}}}}}")
        v = str(values[k])
        if "\n" in v or "\r" in v:
            raise ValueError(f"{k}: qiymatda yangi qator bor")
        return v

    text = _PLACEHOLDER.sub(repl, text)
    if "{{" in text or "}}" in text:
        raise ValueError("shablonda to'ldirilmagan o'rinbosar qoldi")
    return text


def render_pjsip(env: dict, identify: bool = True, mask: bool = False) -> str:
    if not sip_configured(env):
        raise ValueError(".env da SIP_IN_SERVER va SIP_IN_USER yo'q")
    tmpl = (TMPL_DIR / "pjsip_kumush.conf.tmpl").read_text(encoding="utf-8")
    return render_template(tmpl, sip_values(env, mask=mask), ip_mode=get(env, "SIP_USUL").lower() == "ip",
                           identify=identify, bye_auth=truthy(get(env, "SIP_BYE_AUTH")))


def max_calls(env: dict) -> int:
    """KUMUSH_MAX_CALLS: bir vaqtda botga ulanadigan qo'ng'iroqlar (qolganlari "band" iborasi + qayta qo'ng'iroq)."""
    v = get(env, "KUMUSH_MAX_CALLS")
    lo, hi = MAX_CALLS_RANGE
    if not v.isdigit() or not lo <= int(v) <= hi:
        raise ValueError(f"KUMUSH_MAX_CALLS={v!r} — {lo}..{hi} oralig'idagi butun son bo'lsin")
    return int(v)


def render_extensions(env: dict) -> str:
    tmpl = (TMPL_DIR / "extensions_kumush.conf.tmpl").read_text(encoding="utf-8")
    vals = {"CALLS_DIR": get(env, "CALLS_DIR").rstrip("/"), "BRIDGE_PORT": get(env, "BRIDGE_PORT"),
            "KUMUSH_MAX_CALLS": str(max_calls(env))}
    return render_template(tmpl, vals, log=truthy(get(env, "SIP_LOG_BIRINCHI")))


def active_lines(text: str) -> list[str]:
    return [ln for ln in (_strip_comment(x) for x in text.splitlines()) if ln]


# ─────────────────────────── fayl yozish ───────────────────────────

def write_file(path, text: str, mode: int = 0o600, owner: str | None = None) -> bool:
    """Birinchi baytidan yopiq (0600) vaqtinchalik fayl -> egasi/huquqi -> os.replace (atomar). O'zgarmagan bo'lsa
    yozilmaydi. Qaytaradi: o'zgardimi."""
    path = Path(path)
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            if hasattr(os, "chmod"):
                os.chmod(path, mode)
            _chown(path, owner)
            return False
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.unlink()
    except OSError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, data)
        if owner and hasattr(os, "fchown"):
            import pwd
            pw = pwd.getpwnam(owner)
            os.fchown(fd, pw.pw_uid, pw.pw_gid)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return True


def _chown(path: Path, owner: str | None) -> None:
    if owner and hasattr(os, "chown"):
        import pwd
        pw = pwd.getpwnam(owner)
        os.chown(path, pw.pw_uid, pw.pw_gid)


# ─────────────────────────── zaxira sozlamasi (root) ───────────────────────────

BACKUP_KEYS = ("KUMUSH_BACKUP_AGE_RECIPIENT", "KUMUSH_BACKUP_KEEP_DAYS", "KUMUSH_BACKUP_SHIFRSIZ")


def backup_env_text(env: dict) -> str:
    """/etc/kumushnur/backup.env (root:root 0600): backup.sh kumush yoza oladigan $APP/.env ga ishonmaydi (root
    "confused deputy" bo'lmasin — kumush o'z age kalitini qo'yib, root zaxirasini o'ziga shifrlata olmasin). Faqat
    tekshirilgan qiymatlar (age1..., son, 0/1)."""
    rcp = get(env, "KUMUSH_BACKUP_AGE_RECIPIENT")
    if rcp and not _AGE.match(rcp):
        raise ValueError("KUMUSH_BACKUP_AGE_RECIPIENT noto'g'ri (age1...)")
    keep = get(env, "KUMUSH_BACKUP_KEEP_DAYS")
    if not keep.isdigit():
        raise ValueError("KUMUSH_BACKUP_KEEP_DAYS son bo'lsin")
    shifrsiz = "1" if truthy(get(env, "KUMUSH_BACKUP_SHIFRSIZ")) else "0"
    return ("# KUMUSH NUR zaxira sozlamasi — install.sh SRC .env dan yozadi (qo'lda tahrir qilmang). root:root 0600\n"
            f"KUMUSH_BACKUP_AGE_RECIPIENT={rcp}\nKUMUSH_BACKUP_KEEP_DAYS={keep}\nKUMUSH_BACKUP_SHIFRSIZ={shifrsiz}\n")


# ─────────────────────────── PostgreSQL paroli ───────────────────────────

def db_prepare(env_path, prelude, dry: bool = False) -> str:
    """DATABASE_URL bo'sh/namuna bo'lsa — kumush_app uchun yangi parol yaratib .env ga yozadi (fayl huquqi saqlanadi).
    prelude: psql uchun '\\set kumush_parol ...' (0600) — parol buyruq qatoriga (ps) chiqmasin. Parol chiqmaydi."""
    path = Path(env_path)
    text = path.read_text(encoding="utf-8")
    env, _ = parse_env(text)
    url = (env.get("DATABASE_URL") or "").strip()
    if not url or "<" in url or ">" in url:
        pw = secrets.token_hex(24)
        line = f"DATABASE_URL=postgresql://kumush_app:{pw}@127.0.0.1:5432/kumush_nur"
        msg = "DATABASE_URL: kumush_app uchun yangi parol yaratildi va .env ga yozildi (ko'rsatilmaydi)"
        if dry:
            return "DATABASE_URL: yangi parol yaratiladi va .env ga yoziladi (dry-run: hech narsa yozilmadi)"
        pat = re.compile(r"^[ \t]*(?:export[ \t]+)?DATABASE_URL[ \t]*=.*$", re.M)
        new = pat.sub(lambda _m: line, text, count=1) if pat.search(text) else text.rstrip("\n") + "\n" + line + "\n"
        st = path.stat()
        write_file(path, new, mode=st.st_mode & 0o777 or 0o600)
        if hasattr(os, "chown"):
            os.chown(path, st.st_uid, st.st_gid)
    else:
        prob = db_url_problem(url)
        if prob:
            raise ValueError(f"DATABASE_URL: {prob}")
        pw = unquote(urlsplit(url).password or "")
        msg = "DATABASE_URL: mavjud parol ishlatiladi (rol paroli shunga moslanadi)"
    if prelude and not dry:
        write_file(prelude, f"\\set kumush_parol '{pw}'\n", 0o600)
    return msg


def _prelude_password(prelude) -> str:
    m = re.search(r"'([^']*)'", Path(prelude).read_text(encoding="utf-8"))
    return m.group(1) if m else ""


# ─────────────────────────── CLI ───────────────────────────

def _print_list(prefix: str, items) -> None:
    for x in items:
        print(f"  {prefix} {x}")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="KUMUSH NUR: .env tekshiruvi va Asterisk shablonlari")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tekshir")
    t.add_argument("--env", required=True)
    t.add_argument("--etc")
    t.add_argument("--app", default=APP_DEFAULT)
    t.add_argument("--boshqa-env", action="append", default=[])
    t.add_argument("--resolve", action="store_true", help="hostname'larni DNS orqali IP'ga (serverda)")
    for name in ("qiymat", "bormi"):
        p = sub.add_parser(name)
        p.add_argument("--env", required=True)
        p.add_argument("key")
    p = sub.add_parser("identify")
    p.add_argument("--env", required=True)
    p.add_argument("--etc", required=True)
    p.add_argument("--resolve", action="store_true")
    p = sub.add_parser("sip-ips")
    p.add_argument("--env", required=True)
    p = sub.add_parser("pjsip")
    p.add_argument("--env", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--identify", choices=("on", "off"), default="on")
    p.add_argument("--owner")
    p.add_argument("--mode", default="0600")
    p = sub.add_parser("extensions")
    p.add_argument("--env", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--owner")
    p.add_argument("--mode", default="0644")
    p = sub.add_parser("korsat")
    p.add_argument("--env", required=True)
    p.add_argument("--identify", choices=("on", "off"), default="on")
    p = sub.add_parser("db-tayyorla")
    p.add_argument("--env", required=True)
    p.add_argument("--prelude")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("mask")
    p.add_argument("--prelude", required=True)
    p = sub.add_parser("zaxira-env")
    p.add_argument("--env", required=True)
    p.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "mask":
        pw = _prelude_password(a.prelude)
        for line in sys.stdin:
            sys.stdout.write(line.replace(pw, "******") if pw else line)
        return 0

    env, dups = load_env(a.env)
    try:
        if a.cmd == "tekshir":
            err, warn, info = validate(env, dups, a.app)
            err += check_other_envs(env, a.boshqa_env)
            if a.etc and sip_configured(env):
                r = check_asterisk(env, a.etc, resolve=a.resolve)
                err += r["errors"]
                warn += r["warnings"]
                holat = "yoqiq" if r["identify"] else "o'chirildi (to'qnashuv)"
                info.append(f"identify (softswitch IP bo'yicha tanish): {holat}")
            _print_list("⛔", err)
            _print_list("⚠", warn)
            _print_list("·", info)
            if not err:
                print(f"  ✓ .env tekshiruvi o'tdi (port {get(env, 'BRIDGE_PORT')}, dashboard "
                      f"{get(env, 'DASHBOARD_HOST')}:{get(env, 'DASHBOARD_PORT')}, SIP: "
                      f"{get(env, 'SIP_USUL') if sip_configured(env) else 'sozlanmagan'})")
            return 1 if err else 0
        if a.cmd == "qiymat":
            if is_secret(a.key):
                print(f"  {a.key} — maxfiy qiymat, ko'rsatilmaydi (bormi buyrug'ini ishlating)", file=sys.stderr)
                return 2
            print(get(env, a.key))
            return 0
        if a.cmd == "bormi":
            return 0 if get(env, a.key) else 1
        if a.cmd == "identify":
            print("on" if check_asterisk(env, a.etc, resolve=a.resolve)["identify"] else "off")
            return 0
        if a.cmd == "sip-ips":
            for m in match_list(env):
                try:
                    print(ipaddress.ip_network(m, strict=False))
                except ValueError:
                    for ip in sorted(x for x in _resolve(m) if ":" not in x):
                        print(ip)
            return 0
        if a.cmd in ("pjsip", "extensions"):
            text = render_pjsip(env, identify=a.identify == "on") if a.cmd == "pjsip" else render_extensions(env)
            holat = "yangilandi" if write_file(a.out, text, int(a.mode, 8), a.owner) else "o'zgarmadi"
            print(f"  {Path(a.out).name}: {holat}")
            return 0
        if a.cmd == "korsat":
            if sip_configured(env):
                print(render_pjsip(env, identify=a.identify == "on", mask=True))
            print(render_extensions(env))
            return 0
        if a.cmd == "db-tayyorla":
            print("  " + db_prepare(a.env, a.prelude, a.dry_run))
            return 0
        if a.cmd == "zaxira-env":
            holat = "yangilandi" if write_file(a.out, backup_env_text(env), 0o600) else "o'zgarmadi"
            print(f"  {Path(a.out).name}: {holat} (root 0600)")
            return 0
    except (ValueError, KeyError) as e:
        print(f"  ⛔ {e}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
