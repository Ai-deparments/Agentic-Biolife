"""
BIOLIFE: .env tekshiruvi, Asterisk sozlamalarini shablondan yaratish va UMUMIY serverdagi to'qnashuvlarni topish.
Faqat stdlib: install.sh uni root sifatida TIZIM python3 bilan (-I) ishga tushiradi — biolife yoza oladigan venv emas.

Kumush Nur deploy'ining naqshi (u esa Sun'ning sunop/asterisk_conf.py naqshi): mavjud sozlama
o'chirilmaydi, asosiy pjsip.conf va extensions.conf ga faqat bitta "#include" qatori qo'shiladi (buni install.sh
qiladi). Kumush'dan farqlari (QURILISH_REJASI.md §6-§8):
  - nomlar biolife-* (biolife-in, biolife-kiruvchi, biolife-bot, biolife-chiquvchi);
  - KIRUVCHI + CHIQUVCHI: trunk'da aor (contact + qualify) va outbound_auth bor; biolife-chiquvchi konteksti faqat
    dialer call-file'lari orqali (sun_dialer.py, DIALER_CONTEXT); kiruvchi kontekstdan tashqariga yagona yo'l —
    bosh operatorga jonli ulash (OPERATOR_ULASH=1, raqam .env dagi BOSH_OPERATOR_RAQAM bilan bir xil bo'lsagina);
  - har qo'ng'iroq yoziladi (MixMonitor -> YOZUV_DIR);
  - PostgreSQL, OX sinxroni va katalog yo'q.

    python3 -I biolife_conf.py tekshir --env .env [--etc /etc/asterisk] [--boshqa-env /opt/sunhightech/.env]
    python3 -I biolife_conf.py qiymat --env .env KALIT       # bitta SIRSIZ qiymat (standart bilan)
    python3 -I biolife_conf.py bormi --env .env KALIT        # bo'sh emasmi: exit 0/1, qiymat chiqmaydi
    python3 -I biolife_conf.py sip-tayyor --env .env         # SIP to'ldirilganmi (namuna emas): exit 0/1
    python3 -I biolife_conf.py identify --env .env --etc /etc/asterisk    # on | off
    python3 -I biolife_conf.py sip-ips --env .env            # firewall uchun softswitch IP'lari
    python3 -I biolife_conf.py pjsip --env .env --out FAYL [--identify on|off] [--owner asterisk] [--mode 0400]
    python3 -I biolife_conf.py extensions --env .env --out FAYL
    python3 -I biolife_conf.py korsat --env .env             # ikkala fayl, parol ****** (dry-run uchun)
    python3 -I biolife_conf.py zaxira-env --env .env --out /etc/biolife/backup.env   # root zaxira sozlamasi (0600)
    python3 -I biolife_conf.py tozalash-env --env .env --out FAYL   # biolife-yozuv-tozalash drop-in (muddat)

Sir (parol, token, kalit, hash, chat ID) hech qachon ekranga chiqmaydi.
"""

import argparse
import ipaddress
import os
import posixpath
import re
import socket
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TMPL_DIR = HERE / "asterisk"
APP_DEFAULT = "/opt/biolife"
CALLS_DIR_DEFAULT = "/var/lib/asterisk/calls_biolife"
YOZUV_DIR_DEFAULT = "/var/spool/asterisk/monitor/biolife"
OWN_FILES = ("pjsip_biolife.conf", "extensions_biolife.conf")
REG_NAME = "biolife-in"
DIALER_CONTEXT = "biolife-chiquvchi"
DIALER_PREFIKS = "biolife_"

DEFAULTS = {
    "BRIDGE_PORT": "9096",
    "CALLS_DIR": CALLS_DIR_DEFAULT,
    "DASHBOARD_HOST": "127.0.0.1",
    "DASHBOARD_PORT": "8096",
    "SIP_USUL": "reg",
    "SIP_TRANSPORT": "transport-udp",
    "SIP_RTP_TIMEOUT": "30",
    "SIP_LOG_BIRINCHI": "1",
    "DRAIN_TOTAL_SECS": "150",
    "BIOLIFE_BACKUP_KEEP_DAYS": "14",
    "BIOLIFE_BACKUP_SHIFRSIZ": "0",
    "BIOLIFE_MAX_CALLS": "3",
    "YOZUV_DIR": YOZUV_DIR_DEFAULT,
    "YOZUV_SAQLASH_KUN": "30",
    "OPERATOR_ULASH": "0",
    "OPERATOR_JIRINGLASH_S": "25",
    "DIALER_YOQIQ": "0",
    "DIALER_MANBA": "csv",
    "DIAL_FORMAT": "{raqam9}",
    "SIP_OUT_ENDPOINT": REG_NAME,
    "DIALER_CONTEXT": DIALER_CONTEXT,
    "DIALER_PREFIKS": DIALER_PREFIKS,
    "OUTGOING_DIR": "/var/spool/asterisk/outgoing",
    "OUTGOING_DONE_DIR": "/var/spool/asterisk/outgoing_done",
    "SPOOL_TMP_DIR": "/var/spool/asterisk/tmp_biolife",
}
# Qat'iy qiymatlar: systemd unitlari (ReadWritePaths), Asterisk huquqlari va dialplan shu yo'l/nomlarga yozilgan.
# Boshqasi — umumiy serverda Sun/Kumush'nikiga tushib qolish xavfi (masalan bo'sh DIALER_CONTEXT -> sun-chiquvchi)
FIXED = {
    "CALLS_DIR": CALLS_DIR_DEFAULT,
    "YOZUV_DIR": YOZUV_DIR_DEFAULT,
    "SIP_OUT_ENDPOINT": REG_NAME,
    "DIALER_CONTEXT": DIALER_CONTEXT,
    "DIALER_PREFIKS": DIALER_PREFIKS,
    "OUTGOING_DIR": "/var/spool/asterisk/outgoing",
    "OUTGOING_DONE_DIR": "/var/spool/asterisk/outgoing_done",
    "SPOOL_TMP_DIR": "/var/spool/asterisk/tmp_biolife",
}
MAX_CALLS_RANGE = (1, 30)           # dialplan GROUP_COUNT chegarasi; trunk 3 kanal (anketa)
YOZUV_KUN_RANGE = (1, 3650)
JIRINGLASH_RANGE = (5, 60)
# DIAL_FORMAT: ma'lum xavfsiz formatlar (xalqaro prefiks "00..." yoki boshqa qo'shimcha yo'q). utel'da faqat {raqam9}
DIAL_FORMATS = ("{raqam9}", "998{raqam9}", "+998{raqam9}", "{raqam12}", "+{raqam12}")

# Umumiy serverda band (yoki band bo'lishi mumkin) portlar
RESERVED_PORTS = {
    22: "SSH", 80: "HTTP", 443: "HTTPS", 5060: "SIP", 5432: "PostgreSQL",
    8088: "Adamari dashboard", 9092: "Adamari", 9093: "Sun-Hightech (Adamari AISHA ham)",
    9094: "Sun WSS boshqaruv porti", 9095: "Kumush Nur", 8095: "Kumush Nur dashboard",
}
# Kalit qo'yilgan-u bo'sh qoldirilsa, dvigatel standart emas, "" ni oladi (load_dotenv bo'sh qiymatni ham yozadi):
# DATA_DIR="" -> baza ishchi papkaga tushadi, DASHBOARD_HOST="" -> hamma interfeysga ochilishi mumkin,
# SIP_OUT_ENDPOINT="" -> dialer Sun qoidasi bilan "sun-in" trunk'idan, DIALER_CONTEXT="" -> "sun-chiquvchi" ga
NO_EMPTY = ("CALLS_DIR", "DATA_DIR", "DASHBOARD_HOST", "BRIDGE_HOST", "LOG_DIR", "VL_CACHE_DIR", "LIVE_CACHE_DIR",
            "YOZUV_DIR", "SIP_OUT_ENDPOINT", "DIALER_CONTEXT", "DIALER_PREFIKS", "DIAL_FORMAT", "OUTGOING_DIR",
            "OUTGOING_DONE_DIR", "SPOOL_TMP_DIR")
SECRET_RE = re.compile(r"(PASS|PAROL|TOKEN|KEY|SECRET|HASH|_CHAT|DATABASE_URL|RECIPIENT|_MAP)")
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
TRUE = ("1", "true", "yes", "ha")

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_USER = re.compile(r"^[A-Za-z0-9+._-]{1,64}$")
_AGE = re.compile(r"^age1[02-9ac-hj-np-z]{58}$")
_PLACEHOLDER = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
_CALLERID = re.compile(r'^\s*(?:"[A-Za-z0-9 ._-]{0,40}"\s*)?<?\+?(\d{3,15})>?\s*$')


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


def is_placeholder(v: str) -> bool:
    """.env.example dagi "<anketadagi SIP login>" kabi namuna qiymat."""
    return "<" in (v or "") or ">" in (v or "")


def match_list(env: dict) -> list[str]:
    raw = get(env, "SIP_MATCH")
    items = [x.strip() for x in raw.split(",") if x.strip()]
    if not items and get(env, "SIP_IN_SERVER"):
        items = [get(env, "SIP_IN_SERVER").split(":")[0]]
    return items


def sip_configured(env: dict) -> bool:
    """SIP_IN_SERVER va SIP_IN_USER to'ldirilgan va namuna emas (.env.example da server bor, login esa "<...>")."""
    user = get(env, "SIP_IN_USER")
    return bool(get(env, "SIP_IN_SERVER") and user and not is_placeholder(user))


def is_utel(env: dict) -> bool:
    host = get(env, "SIP_IN_SERVER").split(":")[0].lower()
    return host == "utel.uz" or host.endswith(".utel.uz")


def callerid_num(env: dict) -> str:
    """Chiquvchi va ulashdagi CallerID raqami: CALLERID ('"Biolife" <551234567>', '<551234567>' yoki '551234567'),
    bo'lmasa SIP_IN_USER (faqat raqam bo'lsa). "Anonymous" utel'dan 603 Decline oladi (POYDEVOR 2.9). '' — yo'q."""
    cid = get(env, "CALLERID")
    if cid:
        m = _CALLERID.match(cid)
        return m.group(1) if m else ""
    user = get(env, "SIP_IN_USER")
    return user if re.fullmatch(r"\d{3,15}", user) else ""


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
        errors.append(f"{key}={p} band: {RESERVED_PORTS[p]} (Biolife: BRIDGE_PORT=9096, DASHBOARD_PORT=8096)")
    return p


def _int_range(env: dict, key: str, lo: int, hi: int) -> int:
    v = get(env, key)
    if not v.isdigit() or not lo <= int(v) <= hi:
        raise ValueError(f"{key}={v!r} — {lo}..{hi} oralig'idagi butun son bo'lsin")
    return int(v)


def max_calls(env: dict) -> int:
    """BIOLIFE_MAX_CALLS: bir vaqtda botga ulanadigan qo'ng'iroqlar (qolganlari "band" iborasi)."""
    return _int_range(env, "BIOLIFE_MAX_CALLS", *MAX_CALLS_RANGE)


def kiruvchi_max(env: dict) -> int:
    """BIOLIFE_KIRUVCHI_MAX: bir vaqtda nechta KIRUVCHI qo'ng'iroq botga ulanadi (bo'sh — BIOLIFE_MAX_CALLS).
    Masalan 3 kanalli trunk'da 2: uchinchi liniya doim chiquvchi (dialer) uchun bo'sh turadi."""
    if not get(env, "BIOLIFE_KIRUVCHI_MAX"):
        return max_calls(env)
    return _int_range(env, "BIOLIFE_KIRUVCHI_MAX", 1, max_calls(env))


def yozuv_kun(env: dict) -> int:
    return _int_range(env, "YOZUV_SAQLASH_KUN", *YOZUV_KUN_RANGE)


def jiringlash(env: dict) -> int:
    return _int_range(env, "OPERATOR_JIRINGLASH_S", *JIRINGLASH_RANGE)


def operator_raqam(env: dict) -> str:
    """BOSH_OPERATOR_RAQAM: aniq 9 raqam (utel milliy formati). Boshqa belgi (bo'sh joy, +, 998...) — xato."""
    v = get(env, "BOSH_OPERATOR_RAQAM")
    if not re.fullmatch(r"\d{9}", v):
        raise ValueError("BOSH_OPERATOR_RAQAM aniq 9 raqam bo'lsin (utel milliy formati, masalan 901234567; 998 "
                         "siz va bo'sh joysiz — POYDEVOR 2.9)")
    return v


def dial_format_problem(env: dict) -> str:
    fmt = get(env, "DIAL_FORMAT").replace(" ", "")
    if fmt not in DIAL_FORMATS:
        return (f"DIAL_FORMAT={fmt!r} — faqat {', '.join(DIAL_FORMATS)} (xalqaro prefiks yoki boshqa qo'shimcha "
                f"bo'lmasin)")
    if is_utel(env) and fmt != "{raqam9}":
        return (f"DIAL_FORMAT={fmt} — utel'da faqat {{raqam9}} (9 raqam): 998... formati utel'da BOSHQA abonentga "
                f"tushgan (POYDEVOR 2.9). .env da DIAL_FORMAT={{raqam9}} qiling")
    return ""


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
                   "(POYDEVOR oltin qoida 3). ORNATISH.md, 3-bo'lim")
    if not get(env, "GURUH_TG_TOKEN") or not get(env, "GURUH_TG_CHAT"):
        warn.append("GURUH_TG_TOKEN/GURUH_TG_CHAT bo'sh — buyurtma va murojaatlar kompaniya Telegram guruhiga "
                    "bormaydi, faqat dashboard'da ko'rinadi [?] SAVOLLAR L3")
    if not get(env, "VOICELAB_API_KEY"):
        warn.append("VOICELAB_API_KEY bo'sh — bot qutqaruv rejimida (uzr + go'shak) ishlaydi")
    if get(env, "OPERATOR").lower() == "gemini":
        warn.append("OPERATOR=gemini — Biolife VoiceLab bilan quriladi (OPERATOR=voicelab)")

    # Odoo va jonli CRM yo'q: mijoz ma'lumoti boshqa tizimga ketmasin (QURILISH_REJASI.md)
    if truthy(get(env, "CRM_JONLI")):
        err.append("CRM_JONLI yoqilgan — Biolife'da Odoo yo'q (CRM_JONLI=0)")
    if get(env, "ODOO_URL"):
        err.append("ODOO_URL to'ldirilgan — Biolife'da Odoo ishlatilmaydi (bo'sh qoldiring)")
    for k in ("SIP_OUT_SERVER", "SIP_OUT_USER", "SIP_OUT_PASS"):
        if get(env, k):
            err.append(f"{k} to'ldirilgan — Biolife bitta utel akkaunti bilan ishlaydi (kiruvchi va chiquvchi "
                       f"SIP_IN_* orqali, endpoint biolife-in). Bo'sh qoldiring")

    bport = _port(env, "BRIDGE_PORT", err)
    dport = _port(env, "DASHBOARD_PORT", err)
    if bport and dport and bport == dport:
        err.append("BRIDGE_PORT va DASHBOARD_PORT bir xil")
    for k in ("BRIDGE_HOST", "DASHBOARD_HOST"):
        h = get(env, k)
        if h and h not in LOCAL_HOSTS:
            err.append(f"{k}={h} — faqat 127.0.0.1 (AudioSocket shifrsiz; dashboard SSH tunnel yoki nginx orqali)")
    for fn in (max_calls, kiruvchi_max, yozuv_kun, jiringlash):
        try:
            fn(env)
        except ValueError as e:
            err.append(str(e))
    try:
        if max_calls(env) > 3:
            info.append(f"BIOLIFE_MAX_CALLS={max_calls(env)} — utel trunk'i 3 kanal (anketa): oshgani provayderda "
                        f"band bo'ladi")
    except ValueError:
        pass
    for k, v in FIXED.items():
        cur = get(env, k).rstrip("/") if k.endswith("_DIR") else get(env, k)
        if cur != v:
            err.append(f"{k}={cur} — {v} bo'lishi shart (systemd unitlari, Asterisk huquqlari va dialplan shu "
                       f"qiymatga yozilgan; boshqasi umumiy serverda Sun/Kumush'nikiga tushishi mumkin)")
    if get(env, "DIALER_MANBA").lower() != "csv":
        err.append("DIALER_MANBA=csv bo'lsin (Odoo yo'q; navbatga dashboard yozadi, csv — qo'shimcha manba)")
    v = (env.get("DATA_DIR") or "").strip()
    # server yo'li (Linux): posixpath — Windows'da sinalganda ham bir xil natija
    if v and not (v.startswith("/") and posixpath.normpath(v).startswith(app.rstrip("/") + "/")):
        err.append(f"DATA_DIR={v} — {app}/ ichida bo'lishi shart (systemd izolyatsiyasi: servislar faqat shu "
                   f"papkaga yoza oladi)")
    try:
        drain = float(get(env, "DRAIN_TOTAL_SECS").replace(",", "."))
        if drain > 230:
            err.append(f"DRAIN_TOTAL_SECS={drain:g} — biolife-operator TimeoutStopSec=270 dan kamida 40 s kam "
                       f"bo'lsin (<= 230), aks holda SIGKILL drenaj o'rtasida tushadi")
    except ValueError:
        err.append("DRAIN_TOTAL_SECS son emas")
    if get(env, "SIP_BYE_AUTH"):
        info.append("SIP_BYE_AUTH Biolife'da ishlatilmaydi: endpoint'da outbound_auth doim bor (chiquvchi qo'ng'iroq)")

    # SIP (utel; anketadagi login .env ga yozilmaguncha bo'sh/namuna bo'lishi mumkin)
    sip = sip_configured(env)
    if not get(env, "SIP_IN_SERVER"):
        info.append("SIP_IN_SERVER bo'sh — Asterisk bosqichi o'tkaziladi")
    elif not sip:
        warn.append("SIP_IN_USER bo'sh yoki hali namuna (<...>) — Asterisk bosqichi o'tkaziladi. Anketadagi SIP "
                    "loginni .env ga yozing (SAVOLLAR T1-T3)")
    else:
        usul = get(env, "SIP_USUL").lower()
        if usul not in ("reg", "ip"):
            err.append(f"SIP_USUL={usul!r} — reg (registratsiya) yoki ip (IP-auth)")
        if not _host_port_ok(get(env, "SIP_IN_SERVER")):
            err.append("SIP_IN_SERVER noto'g'ri (host yoki host:port bo'lsin, masalan utc367.utel.uz)")
        if not _USER.match(get(env, "SIP_IN_USER")):
            err.append("SIP_IN_USER noto'g'ri (faqat raqam/harf, + . _ -)")
        au = get(env, "SIP_IN_AUTH_USER")
        if au and (is_placeholder(au) or not _USER.match(au)):
            err.append("SIP_IN_AUTH_USER noto'g'ri (e-mail emas: utel shaxsiy kabinet logini SIP auth emas — "
                       "SAVOLLAR T2; bo'sh = SIP_IN_USER)")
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

    # Chiquvchi (dialer) va bosh operatorga ulash — ikkalasi ham utel liniyasidan TASHQARIGA qo'ng'iroq
    prob = dial_format_problem(env)
    if prob:
        err.append(prob)
    if get(env, "CALLERID") and not callerid_num(env):
        err.append("CALLERID noto'g'ri — faqat raqam: 551234567, <551234567> yoki \"Biolife\" <551234567>")
    dialer = truthy(get(env, "DIALER_YOQIQ"))
    ulash = truthy(get(env, "OPERATOR_ULASH"))
    for name, on in (("DIALER_YOQIQ", dialer), ("OPERATOR_ULASH", ulash)):
        if not on:
            continue
        if not sip:
            err.append(f"{name}=1, lekin SIP (SIP_IN_SERVER, SIP_IN_USER) sozlanmagan — chiquvchi qo'ng'iroq "
                       f"bo'lmaydi")
        elif not callerid_num(env):
            err.append(f"{name}=1: CallerID raqami yo'q (CALLERID bo'sh va SIP_IN_USER raqam emas) — utel "
                       f"\"Anonymous\" ga 603 Decline qaytaradi (POYDEVOR 2.9). CALLERID=<raqam> yozing")
    if ulash:
        try:
            operator_raqam(env)
        except ValueError as e:
            err.append(f"OPERATOR_ULASH=1: {e}")
        warn.append("OPERATOR_ULASH=1 — TryExec(AudioSocket) dan keyin ulash Asterisk 20.6 da GIPOTEZA (POYDEVOR "
                    "2.5): ORNATISH.md 9-bo'limdagi tungi sinov o'tganini tasdiqlang")
    if dialer:
        info.append("DIALER_YOQIQ=1 — biolife-dialer Asterisk dialplan'ida biolife-chiquvchi yuklangandan keyin "
                    "ishga tushadi (install.sh yoki --reload)")

    if not get(env, "DASHBOARD_USER") or not get(env, "DASHBOARD_PAROL_HASH"):
        warn.append("DASHBOARD_USER/DASHBOARD_PAROL_HASH bo'sh — dashboard ishga tushirilmaydi "
                    "(hash: venv/bin/python dashboard_run.py --parol-hash)")
    lid = get(env, "LID_API_TOKEN")
    if lid and len(lid) < 32:
        err.append("LID_API_TOKEN 32 belgidan qisqa (python -c \"import secrets; print(secrets.token_urlsafe(32))\")")
    rcp = get(env, "BIOLIFE_BACKUP_AGE_RECIPIENT")
    if not rcp:
        # zaxirada buyurtmalar (raqam, manzil), transkriptlar va murojaatlar bor; shifrsiz bo'lmasin (POYDEVOR)
        if truthy(get(env, "BIOLIFE_BACKUP_SHIFRSIZ")):
            warn.append("BIOLIFE_BACKUP_SHIFRSIZ=1 — tungi zaxira SHIFRLANMAYDI (raqam, manzil, transkript ochiq; "
                        ".env zaxiraga kirmaydi). Tavsiya: age-keygen va BIOLIFE_BACKUP_AGE_RECIPIENT")
        else:
            err.append("BIOLIFE_BACKUP_AGE_RECIPIENT bo'sh — zaxira shifrlanmaydi: age-keygen bilan kalit yarating "
                       "(ORNATISH.md 12-bo'lim; ongli ravishda shifrsiz: BIOLIFE_BACKUP_SHIFRSIZ=1)")
    elif not _AGE.match(rcp):
        err.append("BIOLIFE_BACKUP_AGE_RECIPIENT noto'g'ri (age1... ochiq kalit: age-keygen chiqaradi)")
    if not get(env, "BIOLIFE_BACKUP_KEEP_DAYS").isdigit():
        err.append("BIOLIFE_BACKUP_KEEP_DAYS son bo'lsin")
    tg = get(env, "TG_API_URL")
    if tg and not tg.lower().startswith("https://"):
        err.append("TG_API_URL https:// bo'lishi shart (bot tokeni URL ichida ketadi)")
    return err, warn, info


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
    """Boshqa tizimlarning (Sun, Adamari, Kumush ...) pjsip yoki extensions fayllari — biznikidan tashqari hammasi:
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
            if s["name"].lower().startswith("biolife-"):
                err.append(f"{f.name}: [{s['name']}] — biolife-* nomi boshqa faylda band (eski qo'lda sozlama?)")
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
        err.append(f"[{tname}] transport topilmadi ({etc}/pjsip*.conf) — Biolife o'z transportini ochmaydi "
                   f"(5060 Sun/Adamari'niki). SIP_TRANSPORT ga mavjud transport nomini yozing")

    ctx_re = re.compile(r"^\s*\[\s*biolife-", re.I)
    # sarlavhadan tashqari havola: Dial(PJSIP/<n>@biolife-in), PJSIP/biolife-in/sip:..., Goto(biolife-bot,...),
    # Goto(biolife-chiquvchi,...), endpoint=biolife-in — boshqa dialplan/trunk Biolife liniyasidan qo'ng'iroq qila
    # olmasin va Biolife'ning chiquvchi kontekstiga (faqat dialer call-file'lari uchun) kira olmasin
    ref_re = re.compile(r"biolife-(?:in|bot|kiruvchi|chiquvchi)\b", re.I)
    for f in pj:
        for n, raw in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = _strip_comment(raw)
            if line and not ctx_re.match(line) and ref_re.search(line):
                err.append(f"{f.name}:{n}: boshqa PJSIP sozlamasi Biolife endpoint'iga havola qiladi — olib tashlang")
    port_re = re.compile(rf"((127\.0\.0\.1|localhost|\[::1\]):{port}\b)|(PORT\w*\s*=\s*{port}\b)", re.I)
    for f in ex:
        for n, raw in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = _strip_comment(raw)
            if not line:
                continue
            if ctx_re.match(line):
                err.append(f"{f.name}:{n}: biolife-* konteksti boshqa faylda band")
            elif ref_re.search(line):
                err.append(f"{f.name}:{n}: boshqa dialplan Biolife liniyasi/kontekstiga havola qiladi (masalan "
                           f"Dial(PJSIP/...@biolife-in) yoki Goto(biolife-chiquvchi,...)) — olib tashlang")
            if port and port_re.search(line):
                err.append(f"{f.name}:{n}: boshqa dialplan bizning portga ({port}) yo'naltiradi — faqat Biolife "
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
                            f"O'CHIRILDI, aks holda boshqa kompaniyaning qo'ng'irog'i Biolife botiga tushishi mumkin. "
                            f"Kiruvchi faqat registratsiya (line=yes) orqali tanlanadi")
    return {"errors": err, "warnings": warn, "identify": identify, "transport": transport_ok}


def check_other_envs(env: dict, paths) -> list[str]:
    """Sun/Adamari/Kumush .env lari bilan port, CALLS_DIR va SIP akkaunt to'qnashuvi (faqat kerakli kalitlar)."""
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
                err.append(f"{name}: {k}={v} — Biolife porti bilan bir xil")
        oc = (other.get("CALLS_DIR") or "").strip().rstrip("/")
        if oc and oc == mine_calls:
            err.append(f"{name}: CALLS_DIR bir xil ({oc})")
        for pre in ("SIP_IN", "SIP_OUT"):
            acc = ((other.get(f"{pre}_USER") or "").strip(),
                   (other.get(f"{pre}_SERVER") or other.get("SIP_IN_SERVER") or "").split(":")[0].strip().lower())
            if sip_configured(env) and acc == mine_acc:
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
                    flags: dict | None = None) -> str:
    """Belgilar: '; >>> REG' ... '; <<< REG' — registratsiya varianti (ip rejimida izohga aylanadi);
    '; >>> REG_IDENTIFY' ... — registratsiya variantidagi identify (ip rejimida yoki to'qnashuvda izoh);
    ';IP; ' — IP-auth varianti qatorlari (faqat ip rejimida ochiladi);
    ';NOM; ' — flags["NOM"] rost bo'lsa ochiladigan qatorlar (LOG — birinchi qo'ng'iroqlar logi, ULASH — bosh
    operatorga jonli ulash, ODDIY — ulashsiz sinalgan yo'l). Noma'lum ';NOM; ' izohligicha qoladi."""
    flags = flags or {}
    out: list[str] = []
    block = None
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw
        s = line.strip()
        m = re.match(r"^;([A-Z]+); ?", line)
        if s.startswith("; >>> "):
            mb = re.match(r"[A-Z_]+", s[6:])
            block = mb.group(0) if mb else None
        elif s.startswith("; <<< "):
            block = None
        elif m and m.group(1) == "IP":
            line = line[m.end():] if ip_mode else line
        elif m and m.group(1) in flags:
            line = line[m.end():] if flags[m.group(1)] else line
        elif s and not s.startswith(";"):
            if block == "REG" and ip_mode:
                line = ";(reg) " + line
            elif block == "REG_IDENTIFY" and (ip_mode or not identify):
                line = ";(o'chiq) " + line
        out.append(line)
    text = "\n".join(out).rstrip("\n") + "\n"

    def repl(mm):
        k = mm.group(1)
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
        raise ValueError(".env da SIP_IN_SERVER va SIP_IN_USER yo'q (yoki hali namuna)")
    tmpl = (TMPL_DIR / "pjsip_biolife.conf.tmpl").read_text(encoding="utf-8")
    return render_template(tmpl, sip_values(env, mask=mask), ip_mode=get(env, "SIP_USUL").lower() == "ip",
                           identify=identify)


def render_extensions(env: dict) -> str:
    """Dialplan. OPERATOR_ULASH=1 bo'lsagina TryExec + bosh operatorga Dial (raqam .env dagi qat'iy qiymat bilan
    solishtiriladi); aks holda Kumush'da sinalgan AudioSocket + Hangup."""
    ulash = truthy(get(env, "OPERATOR_ULASH"))
    tmpl = (TMPL_DIR / "extensions_biolife.conf.tmpl").read_text(encoding="utf-8")
    vals = {"CALLS_DIR": get(env, "CALLS_DIR").rstrip("/"), "BRIDGE_PORT": get(env, "BRIDGE_PORT"),
            "BIOLIFE_MAX_CALLS": str(max_calls(env)), "BIOLIFE_KIRUVCHI_MAX": str(kiruvchi_max(env)),
            "YOZUV_DIR": get(env, "YOZUV_DIR").rstrip("/"),
            "ENDPOINT": REG_NAME, "OPERATOR_JIRINGLASH_S": str(jiringlash(env)),
            "BOSH_OPERATOR_RAQAM": "", "CALLERID_NUM": callerid_num(env)}
    if not re.fullmatch(r"\d{4,5}", vals["BRIDGE_PORT"]):
        raise ValueError("BRIDGE_PORT son bo'lsin")
    for k in ("CALLS_DIR", "YOZUV_DIR"):
        if not re.fullmatch(r"/[A-Za-z0-9_/.-]+", vals[k]) or ".." in vals[k]:
            raise ValueError(f"{k} noto'g'ri yo'l")
    if ulash:
        vals["BOSH_OPERATOR_RAQAM"] = operator_raqam(env)
        if not vals["CALLERID_NUM"]:
            raise ValueError("OPERATOR_ULASH=1: CallerID raqami yo'q (CALLERID yoki raqamli SIP_IN_USER)")
    return render_template(tmpl, vals, flags={"LOG": truthy(get(env, "SIP_LOG_BIRINCHI")), "ULASH": ulash,
                                              "ODDIY": not ulash})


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


# ─────────────────────────── root fayllari (zaxira, yozuv tozalash) ───────────────────────────

BACKUP_KEYS = ("BIOLIFE_BACKUP_AGE_RECIPIENT", "BIOLIFE_BACKUP_KEEP_DAYS", "BIOLIFE_BACKUP_SHIFRSIZ")


def backup_env_text(env: dict) -> str:
    """/etc/biolife/backup.env (root:root 0600): backup.sh biolife yoza oladigan $APP/.env ga ishonmaydi (root
    "confused deputy" bo'lmasin — biolife o'z age kalitini qo'yib, root zaxirasini o'ziga shifrlata olmasin). Faqat
    tekshirilgan qiymatlar (age1..., son, 0/1)."""
    rcp = get(env, "BIOLIFE_BACKUP_AGE_RECIPIENT")
    if rcp and not _AGE.match(rcp):
        raise ValueError("BIOLIFE_BACKUP_AGE_RECIPIENT noto'g'ri (age1...)")
    keep = get(env, "BIOLIFE_BACKUP_KEEP_DAYS")
    if not keep.isdigit():
        raise ValueError("BIOLIFE_BACKUP_KEEP_DAYS son bo'lsin")
    shifrsiz = "1" if truthy(get(env, "BIOLIFE_BACKUP_SHIFRSIZ")) else "0"
    return ("# BIOLIFE zaxira sozlamasi — install.sh SRC .env dan yozadi (qo'lda tahrir qilmang). root:root 0600\n"
            f"BIOLIFE_BACKUP_AGE_RECIPIENT={rcp}\nBIOLIFE_BACKUP_KEEP_DAYS={keep}\nBIOLIFE_BACKUP_SHIFRSIZ={shifrsiz}\n")


def tozalash_dropin_text(env: dict) -> str:
    """biolife-yozuv-tozalash.service drop-in: yozuvlar saqlanish muddati daqiqada (find -mmin: aniq "N kundan eski",
    -mtime +N esa N+1 kun kutadi). Faqat tekshirilgan son."""
    kun = yozuv_kun(env)
    return ("# BIOLIFE: install.sh .env dagi YOZUV_SAQLASH_KUN dan yozadi (qo'lda tahrir qilmang)\n"
            f"[Service]\nEnvironment=YOZUV_SAQLASH_DAQIQA={kun * 1440}\n")


# ─────────────────────────── CLI ───────────────────────────

def _print_list(prefix: str, items) -> None:
    for x in items:
        print(f"  {prefix} {x}")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="BIOLIFE: .env tekshiruvi va Asterisk shablonlari")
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
    p = sub.add_parser("sip-tayyor")
    p.add_argument("--env", required=True)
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
    for name in ("zaxira-env", "tozalash-env"):
        p = sub.add_parser(name)
        p.add_argument("--env", required=True)
        p.add_argument("--out", required=True)
    a = ap.parse_args(argv)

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
                yoq = {True: "YOQIQ", False: "o'chiq"}
                print(f"  ✓ .env tekshiruvi o'tdi (port {get(env, 'BRIDGE_PORT')}, dashboard "
                      f"{get(env, 'DASHBOARD_HOST')}:{get(env, 'DASHBOARD_PORT')}, SIP: "
                      f"{get(env, 'SIP_USUL') if sip_configured(env) else 'sozlanmagan'}, chiquvchi: "
                      f"{yoq[truthy(get(env, 'DIALER_YOQIQ'))]}, ulash: {yoq[truthy(get(env, 'OPERATOR_ULASH'))]})")
            return 1 if err else 0
        if a.cmd == "qiymat":
            if is_secret(a.key):
                print(f"  {a.key} — maxfiy qiymat, ko'rsatilmaydi (bormi buyrug'ini ishlating)", file=sys.stderr)
                return 2
            print(get(env, a.key))
            return 0
        if a.cmd == "bormi":
            return 0 if get(env, a.key) else 1
        if a.cmd == "sip-tayyor":
            return 0 if sip_configured(env) else 1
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
        if a.cmd == "zaxira-env":
            holat = "yangilandi" if write_file(a.out, backup_env_text(env), 0o600) else "o'zgarmadi"
            print(f"  {Path(a.out).name}: {holat} (root 0600)")
            return 0
        if a.cmd == "tozalash-env":
            holat = "yangilandi" if write_file(a.out, tozalash_dropin_text(env), 0o644) else "o'zgarmadi"
            print(f"  {Path(a.out).name}: {holat} (yozuvlar {yozuv_kun(env)} kun saqlanadi)")
            return 0
    except (ValueError, KeyError) as e:
        print(f"  ⛔ {e}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
