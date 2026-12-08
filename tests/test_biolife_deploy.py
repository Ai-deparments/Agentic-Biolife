"""Biolife deploy (W3): .env tekshiruvi, PJSIP/dialplan shablonlari (kiruvchi + chiquvchi, yozuv, bosh operatorga
ulash faqat OPERATOR_ULASH=1 da), umumiy serverdagi to'qnashuvlar (Adamari + Sun + Kumush), systemd unitlari, dialer
faqat DIALER_YOQIQ=1 da, biolife_health o'rami, zaxira. Tarmoqsiz, haqiqiy Asterisk/systemd'siz — vaqtinchalik
papkalar va soxta buyruqlar."""

import contextlib
import importlib.util
import io
import os
import re
import tempfile
from pathlib import Path

import sun_health
from sunop.asterisk_conf import render_extensions as sun_render_extensions
from sunop.asterisk_conf import render_pjsip as sun_render_pjsip

ROOT = Path(__file__).resolve().parent.parent
BDIR = ROOT / "deploy" / "biolife"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"biolife_deploy_{name}", BDIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BC = _load("biolife_conf")
BH = _load("biolife_health")
BA = _load("biolife_alert")
OV = _load("ovoz_yasash")

BASE = {
    "ALERT_TG_TOKEN": "sinov_token", "ALERT_TG_CHAT": "-100123", "GURUH_TG_TOKEN": "t", "GURUH_TG_CHAT": "-1001",
    "VOICELAB_API_KEY": "vlk_sinov", "DASHBOARD_USER": "admin", "DASHBOARD_PAROL_HASH": "scrypt$x",
    "BIOLIFE_BACKUP_AGE_RECIPIENT": "age1" + "q" * 58,
}
SIP = dict(BASE, SIP_IN_SERVER="utc367.utel.uz", SIP_IN_USER="555140000", SIP_IN_PASS="ab;cd")
ULASH = dict(SIP, OPERATOR_ULASH="1", BOSH_OPERATOR_RAQAM="901234567")
FORBIDDEN_APPS = ("Dial", "TryExec", "Originate", "System", "TrySystem", "Queue", "Page", "ChanSpy", "ExtenSpy",
                  "Pickup", "Followme", "DISA", "Transfer", "BlindTransfer", "Bridge", "Stasis", "AGI", "EAGI")
OTHER_TENANT_PORTS = {9092, 9093, 9094, 9095, 8088, 8095}

ADAMARI_PJSIP = """; Adamari Call Center
[global]
type=global
user_agent=Adamari

[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5060

[provider]
type=registration
server_uri=sip:cc233.utel.uz
client_uri=sip:777@cc233.utel.uz
outbound_auth=provider-auth

[provider-auth]
type=auth
username=777
password=adamari_parol

[provider]
type=aor
contact=sip:cc233.utel.uz

[provider-identify]
type=identify
endpoint=provider
match=195.158.1.1

[provider]
type=endpoint
context=from-provider
"""
ADAMARI_EXT = """[general]
static=yes

[from-provider]
exten => _.,1,Goto(bot,s,1)

[chiquvchi]
exten => _X.,1,Dial(PJSIP/${EXTEN}@provider,45)

[bot]
exten => s,1,Answer()
 same => n,AudioSocket(${UUID},127.0.0.1:9092)
"""
KUMUSH_PJSIP = """; KUMUSH NUR
[kumush-in]
type=registration
outbound_auth=kumush-in-auth
server_uri=sip:10.20.30.40:5060
client_uri=sip:5000808@10.20.30.40
line=yes
endpoint=kumush-in

[kumush-in-auth]
type=auth
username=5000808
password=kumush_parol

[kumush-in]
type=endpoint
context=kumush-kiruvchi
identify_by=ip
"""
KUMUSH_EXT = """[kumush-kiruvchi]
exten => s,1,Goto(kumush-bot,s,1)

[kumush-bot]
exten => s,1,Answer()
 same => n,AudioSocket(${CALL_UUID},127.0.0.1:9095)
"""
SUN_ENV = {"SIP_IN_SERVER": "sunhitech.utel.uz", "SIP_IN_USER": "101", "SIP_IN_PASS": "p1", "BRIDGE_PORT": "9093"}


def _shared_etc(extra_pjsip: str = "", extra_ext: str = "", transport: bool = True) -> Path:
    """Umumiy server: Adamari asosiy fayllari + Sun (Sun generatori bilan) va Kumush'ning include qilingan fayllari."""
    d = Path(tempfile.mkdtemp(prefix="biolife_etc_"))
    pj = ADAMARI_PJSIP if transport else ADAMARI_PJSIP.replace("[transport-udp]", "[transport-boshqa]")
    (d / "pjsip.conf").write_text(pj + "\n#include pjsip_sun.conf\n#include pjsip_kumush.conf\n" + extra_pjsip,
                                  encoding="utf-8")
    (d / "extensions.conf").write_text(ADAMARI_EXT + "\n#include extensions_sun.conf\n#include extensions_kumush.conf\n"
                                       + extra_ext, encoding="utf-8")
    (d / "pjsip_sun.conf").write_text(sun_render_pjsip(SUN_ENV, with_transport=False), encoding="utf-8")
    (d / "extensions_sun.conf").write_text(sun_render_extensions(SUN_ENV), encoding="utf-8")
    (d / "pjsip_kumush.conf").write_text(KUMUSH_PJSIP, encoding="utf-8")
    (d / "extensions_kumush.conf").write_text(KUMUSH_EXT, encoding="utf-8")
    return d


def _sections(text: str) -> list[tuple[str, dict]]:
    return [(s["name"], dict(s["opts"])) for s in BC.parse_sections(text)]


def _contexts(text: str) -> dict[str, list[str]]:
    """dialplan: kontekst -> faol (izohsiz) qatorlar."""
    ctx: dict[str, list[str]] = {}
    cur = None
    for line in BC.active_lines(text):
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1]
            ctx[cur] = []
        elif cur:
            ctx[cur].append(line)
    return ctx


def _extenlar(lines: list[str]) -> dict[str, list[str]]:
    """kontekst qatorlari -> extension: ilovalar ketma-ketligi ("exten => X,1,App" va "same => n[(yorliq)],App")."""
    out: dict[str, list[str]] = {}
    cur = None
    for line in lines:
        m = re.match(r"exten\s*=>\s*([^,]+),[^,]+,(.*)$", line)
        if m:
            cur = m.group(1)
            out[cur] = [m.group(2)]
        elif cur and (m := re.match(r"same\s*=>\s*n(?:\([a-z]+\))?,(.*)$", line)):
            out[cur].append(m.group(1))
    return out


def _apps(line: str) -> set[str]:
    return {m.group(2) for m in re.finditer(r"(^|[,=>\s(?:])([A-Za-z]+)\(", line)}


def _unit(path: Path) -> dict[str, list[str]]:
    """systemd unit: "Bo'lim.Kalit" -> qiymatlar ro'yxati (takror kalitlar saqlanadi)."""
    out: dict[str, list[str]] = {}
    sec = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            sec = line.strip("[]")
            continue
        k, _, v = line.partition("=")
        out.setdefault(f"{sec}.{k.strip()}", []).append(v.strip())
    return out


def _sh_code(name: str) -> list[str]:
    return [ln for ln in (BDIR / name).read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#")]


def _raises(fn, *a, **k) -> bool:
    try:
        fn(*a, **k)
    except ValueError:
        return True
    return False


# ─────────────────────────── .env ───────────────────────────

def test_env_parse_va_takror():
    env, dups = BC.parse_env('A=1\r\nexport B="x y"\nC=z # izoh\nD=\'q#w\'\n# E=5\nA=2\nF=a#b\n')
    assert env["A"] == "2" and env["B"] == "x y" and env["C"] == "z" and env["D"] == "q#w" and env["F"] == "a#b"
    assert "E" not in env and dups == ["A"]
    err, _, _ = BC.validate(env, dups)
    assert any("A bir necha marta" in e for e in err)


def test_validate_namuna_va_xatolar():
    err, warn, info = BC.validate(dict(SIP), [])
    assert err == [], err

    def errs(**kw):
        return BC.validate(dict(SIP, **kw), [])[0]

    assert any("ALERT_TG" in e for e in errs(ALERT_TG_TOKEN=""))           # POYDEVOR oltin qoida 3
    assert any("ALERT_TG" in e for e in errs(ALERT_TG_CHAT=""))
    # kompaniya guruhi bo'sh — xato emas, ogohlantirish (buyurtmalar faqat dashboard'da)
    e2, w2, _ = BC.validate(dict(SIP, GURUH_TG_TOKEN=""), [])
    assert e2 == [] and any("GURUH_TG" in w and "dashboard" in w for w in w2), (e2, w2)
    # Odoo va jonli CRM — rad etiladi (mijoz ma'lumoti boshqa tizimga ketmasin)
    assert any("ODOO_URL" in e for e in errs(ODOO_URL="https://x.example.com"))
    assert any("CRM_JONLI" in e for e in errs(CRM_JONLI="1"))
    assert any("SIP_OUT_USER" in e for e in errs(SIP_OUT_USER="101"))
    assert any("9093" in e and "Sun" in e for e in errs(BRIDGE_PORT="9093"))
    assert any("Adamari" in e for e in errs(BRIDGE_PORT="9092"))
    assert any("Kumush" in e for e in errs(BRIDGE_PORT="9095"))
    assert any("Kumush" in e for e in errs(DASHBOARD_PORT="8095"))
    assert any("bir xil" in e for e in errs(DASHBOARD_PORT="9096"))
    assert any("127.0.0.1" in e for e in errs(DASHBOARD_HOST="0.0.0.0"))
    assert any("DATA_DIR= bo'sh" in e for e in errs(DATA_DIR=""))        # "" standartni bekor qiladi
    assert any("DATA_DIR" in e for e in errs(DATA_DIR="/var/lib/boshqa"))
    assert BC.validate(dict(SIP, DATA_DIR="/opt/biolife/data"), [])[0] == []
    assert any("calls_biolife" in e for e in errs(CALLS_DIR="/var/lib/asterisk/calls_sun"))
    # dialer kalitlari bo'sh bo'lsa dvigatel Sun qoidasiga qaytadi (sun-in trunk, sun-chiquvchi kontekst) — xato
    for k in ("SIP_OUT_ENDPOINT", "DIALER_CONTEXT", "DIALER_PREFIKS", "SPOOL_TMP_DIR", "YOZUV_DIR", "DIAL_FORMAT"):
        assert any(f"{k}= bo'sh" in e for e in errs(**{k: ""})), k
    for k, bad in (("SIP_OUT_ENDPOINT", "sun-in"), ("DIALER_CONTEXT", "sun-chiquvchi"), ("DIALER_PREFIKS", "sun_"),
                   ("SPOOL_TMP_DIR", "/var/spool/asterisk/tmp_sun"), ("YOZUV_DIR", "/tmp/yozuv"),
                   ("OUTGOING_DIR", "/tmp/out")):
        assert any(k in e and "shart" in e for e in errs(**{k: bad})), k
    assert any("DIALER_MANBA" in e for e in errs(DIALER_MANBA="odoo"))
    assert any("SIP_USUL" in e for e in errs(SIP_USUL="tcp"))
    assert any("SIP_IN_PASS" in e for e in errs(SIP_IN_PASS="a\\b"))
    assert any("SIP_IN_PASS" in e for e in errs(SIP_IN_PASS=""))
    assert any("SIP_IN_AUTH_USER" in e for e in errs(SIP_IN_AUTH_USER="biolife@mail.uz"))   # T2: e-mail emas
    assert BC.validate(dict(SIP, SIP_USUL="ip", SIP_IN_PASS=""), [])[0] == []   # IP-auth: parolsiz
    assert any("DRAIN" in e for e in errs(DRAIN_TOTAL_SECS="250"))
    assert any("age1" in e for e in errs(BIOLIFE_BACKUP_AGE_RECIPIENT="age1xyz"))
    # shifrsiz zaxira — xato (raqam, manzil, transkript); faqat ongli BIOLIFE_BACKUP_SHIFRSIZ=1 bilan ogohlantirish
    assert any("BIOLIFE_BACKUP_AGE_RECIPIENT" in e for e in errs(BIOLIFE_BACKUP_AGE_RECIPIENT=""))
    e2, w2, _ = BC.validate(dict(SIP, BIOLIFE_BACKUP_AGE_RECIPIENT="", BIOLIFE_BACKUP_SHIFRSIZ="1"), [])
    assert e2 == [] and any("SHIFRLANMAYDI" in w for w in w2), (e2, w2)
    assert any("TG_API_URL" in e for e in errs(TG_API_URL="http://api.telegram.org"))
    assert errs(TG_API_URL="https://api.telegram.org") == []
    assert any("LID_API_TOKEN" in e for e in errs(LID_API_TOKEN="qisqa"))
    assert errs(LID_API_TOKEN="x" * 43) == []
    assert any("YOZUV_SAQLASH_KUN" in e for e in errs(YOZUV_SAQLASH_KUN="0"))
    assert any("OPERATOR_JIRINGLASH_S" in e for e in errs(OPERATOR_JIRINGLASH_S="300"))
    # chiquvchi — SIP sozlangan bo'lsa ruxsat (Kumush'dan farqi)
    assert errs(DIALER_YOQIQ="1") == []
    # SIP hali yo'q yoki namuna (<...>) — xato emas, Asterisk bosqichi o'tkaziladi; namunada ogohlantirish
    assert BC.validate(dict(BASE), [])[0] == []
    e3, w3, _ = BC.validate(dict(BASE, SIP_IN_SERVER="utc367.utel.uz", SIP_IN_USER="<anketadagi SIP login>"), [])
    assert e3 == [] and any("namuna" in w for w in w3), (e3, w3)
    assert not BC.sip_configured({"SIP_IN_SERVER": "utc367.utel.uz", "SIP_IN_USER": "<login>"})
    # chiquvchi/ulash SIP'siz — xato
    assert any("DIALER_YOQIQ=1" in e for e in BC.validate(dict(BASE, DIALER_YOQIQ="1"), [])[0])
    assert any("OPERATOR_ULASH=1" in e for e in BC.validate(dict(BASE, OPERATOR_ULASH="1",
                                                                 BOSH_OPERATOR_RAQAM="901234567"), [])[0])


def test_qiymat_sirni_chiqarmaydi():
    d = Path(tempfile.mkdtemp())
    (d / ".env").write_text("ALERT_TG_TOKEN=juda_maxfiy\nSIP_IN_PASS=maxfiy_parol\nBRIDGE_PORT=9096\n", encoding="utf-8")
    for key in ("ALERT_TG_TOKEN", "SIP_IN_PASS", "GURUH_TG_TOKEN", "GURUH_TG_CHAT", "DASHBOARD_PAROL_HASH",
                "VOICELAB_API_KEY", "BIOLIFE_BACKUP_AGE_RECIPIENT", "LID_API_TOKEN"):
        assert BC.is_secret(key), key
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            assert BC.main(["qiymat", "--env", str(d / ".env"), key]) == 2
        assert "maxfiy" not in out.getvalue() and "juda_maxfiy" not in err.getvalue() + out.getvalue()
    for key in ("BRIDGE_PORT", "CALLS_DIR", "SIP_USUL", "BIOLIFE_BACKUP_KEEP_DAYS", "DASHBOARD_PORT", "DIALER_YOQIQ",
                "YOZUV_SAQLASH_KUN", "OPERATOR_ULASH"):
        assert not BC.is_secret(key), key
    assert BC.main(["bormi", "--env", str(d / ".env"), "SIP_IN_PASS"]) == 0
    assert BC.main(["bormi", "--env", str(d / ".env"), "GURUH_TG_TOKEN"]) == 1


# ─────────────────────────── PJSIP ───────────────────────────

def test_pjsip_registratsiya_va_chiquvchi():
    t = BC.render_pjsip(dict(SIP))
    act = BC.active_lines(t)
    secs = _sections(t)
    names = {n for n, _ in secs}
    assert names == {"biolife-in", "biolife-in-auth", "biolife-in-identify"}
    types = [o.get("type") for _, o in secs]
    assert types.count("registration") == 1 and types.count("aor") == 1 and "transport" not in types   # transport yo'q
    reg = next(o for n, o in secs if o.get("type") == "registration")
    for k, v in {"expiration": "300", "retry_interval": "30", "auth_rejection_permanent": "no", "line": "yes",
                 "endpoint": "biolife-in", "server_uri": "sip:utc367.utel.uz",
                 "client_uri": "sip:555140000@utc367.utel.uz", "transport": "transport-udp", "max_retries": "10000",
                 "outbound_auth": "biolife-in-auth"}.items():
        assert reg.get(k) == v, (k, reg.get(k))
    # chiquvchi: aor (qat'iy contact + qualify, tashqaridan REGISTER yo'q) va endpoint outbound_auth
    aor = next(o for n, o in secs if o.get("type") == "aor")
    assert aor == {"type": "aor", "contact": "sip:utc367.utel.uz", "qualify_frequency": "60", "max_contacts": "0"}, aor
    ep = next(o for n, o in secs if o.get("type") == "endpoint")
    for k, v in {"context": "biolife-kiruvchi", "allow": "alaw,ulaw", "disallow": "all", "dtmf_mode": "rfc4733",
                 "direct_media": "no", "rtp_symmetric": "yes", "rewrite_contact": "yes", "from_user": "555140000",
                 "from_domain": "utc367.utel.uz", "allow_transfer": "no", "allow_subscribe": "no", "rtp_timeout": "30",
                 "identify_by": "ip", "aors": "biolife-in", "outbound_auth": "biolife-in-auth"}.items():
        assert ep.get(k) == v, (k, ep.get(k))
    # endpoint callerid= kiruvchi qo'ng'iroqdagi mijoz raqamini almashtirib yuborardi — yo'q; auth= yo'q (registrar emas)
    assert "callerid" not in ep and "auth" not in ep, ep
    ident = next(o for n, o in secs if o.get("type") == "identify")
    assert ident == {"type": "identify", "endpoint": "biolife-in", "match": "utc367.utel.uz"}
    assert "password=ab\\;cd" in t and "password=ab;cd" in act              # ';' izoh emas: Asterisk "ab;cd" ko'radi
    assert "{{" not in t and "}}" not in t
    assert ";IP; type=identify" in t and ";IP; [biolife-in]" in t           # IP-auth varianti izoh sifatida
    masked = BC.render_pjsip(dict(SIP), mask=True)
    assert "ab;cd" not in masked and "ab\\;cd" not in masked and "password=******" in masked
    assert _raises(BC.render_pjsip, dict(BASE, SIP_IN_SERVER="utc367.utel.uz", SIP_IN_USER="<login>"))


def test_pjsip_ip_auth_varianti():
    t = BC.render_pjsip(dict(SIP, SIP_USUL="ip", SIP_IN_PASS="", SIP_MATCH="10.20.30.40, 10.20.30.0/28"))
    secs = _sections(t)
    types = [o.get("type") for _, o in secs]
    assert "registration" not in types and "auth" not in types
    assert types.count("endpoint") == 1 and types.count("aor") == 1 and types.count("identify") == 1
    ep = next(o for n, o in secs if o.get("type") == "endpoint")
    assert "outbound_auth" not in ep and ep["context"] == "biolife-kiruvchi" and ep["from_user"] == "555140000"
    assert ep["identify_by"] == "ip" and ep["aors"] == "biolife-in" and ep["allow_transfer"] == "no"
    assert next(o for n, o in secs if o.get("type") == "identify")["match"] == "10.20.30.40,10.20.30.0/28"
    assert ";(reg) type=registration" in t                                   # reg varianti izohga aylandi


def test_pjsip_identify_ochirilishi():
    secs = _sections(BC.render_pjsip(dict(SIP), identify=False))
    assert "identify" not in [o.get("type") for _, o in secs]
    assert [o.get("type") for _, o in secs].count("registration") == 1


def test_shablon_himoyasi():
    assert _raises(BC.render_template, "x={{YOQ}}", {})
    assert _raises(BC.render_template, "x={{A}}", {"A": "1\n[yomon]"})
    # noma'lum ;NOM; belgisi izohligicha qoladi, ma'lumi — flag bo'yicha
    t = BC.render_template(";ULASH; a=1\n;ODDIY; b=2\n;XYZ; c=3\n", {}, flags={"ULASH": True, "ODDIY": False})
    assert BC.active_lines(t) == ["a=1"], t


# ─────────────────────────── dialplan ───────────────────────────

def test_dialplan_oddiy_yol():
    """OPERATOR_ULASH=0 (standart): Kumush'da sinalgan AudioSocket + Hangup, Dial/TryExec umuman yo'q, yozuv bor."""
    t = BC.render_extensions(dict(SIP))
    ctx = _contexts(t)
    assert set(ctx) == {"biolife-kiruvchi", "biolife-bot", "biolife-chiquvchi"}
    joined = "\n".join(ctx["biolife-kiruvchi"])
    assert "exten => _X.,1," in joined and "exten => s,1," in joined and "exten => _+X.,1," in joined
    for lines in ctx.values():
        for line in lines:
            assert not line.lower().startswith("include"), line
            assert not (_apps(line) & set(FORBIDDEN_APPS)), line
            for m in re.finditer(r"Goto\(([^,)]+)", line):
                assert m.group(1) == "biolife-bot", line
    for name, mark in (("biolife-bot", "in|"), ("biolife-chiquvchi", "out|")):
        s = _extenlar(ctx[name])["s"]
        f = next(i for i, x in enumerate(s) if x.startswith("Set(FILE(/var/lib/asterisk/calls_biolife/${CALL_UUID})"))
        mm = s.index("MixMonitor(/var/spool/asterisk/monitor/biolife/${CALL_UUID}.wav)")
        aso = s.index("AudioSocket(${CALL_UUID},127.0.0.1:9096)")
        assert mark in s[f] and f < mm < aso and s[aso + 1] == "Hangup()" and s[-1] == "Hangup()", (name, s)
        assert sum(x.startswith("Set(CALL_UUID=") for x in s) == 1
    bot = "\n".join(ctx["biolife-bot"])
    assert "Set(FILE(/var/lib/asterisk/calls_biolife/${CALL_UUID})=in|${FILTER(0-9+,${CALLERID(num)})}||)" in bot
    for name in ("biolife-bot", "biolife-chiquvchi"):
        assert ("exten => h,1,ExecIf($[\"${CALL_UUID}\" != \"\"]?Set(FILE(/var/lib/asterisk/calls_biolife/"
                "${CALL_UUID}.cause)=${HANGUPCAUSE}))") in ctx[name], name
    # Sun'ning sinalgan naqshi bilan bir xil (faqat papka va port boshqa)
    sun = sun_render_extensions({"BRIDGE_PORT": "9096", "CALLS_DIR": "/var/lib/asterisk/calls_biolife"})
    for piece in ("=in|${FILTER(0-9+,${CALLERID(num)})}||)", "${SHELL(cat /proc/sys/kernel/random/uuid | tr -d '\\n')}",
                  ".cause)=${HANGUPCAUSE}))",
                  "Set(FILE(/var/lib/asterisk/calls_biolife/${CALL_UUID})=out|${FILTER(0-9,${SUN_PHONE})}|"
                  "${FILTER(0-9,${SUN_LEAD})}|${FILTER(0-9a-f,${SUN_JOB})})"):
        assert piece in sun and piece in t, piece
    # birinchi qo'ng'iroqlar logi: EXTEN, To, CALLERID (oxirgi 4 xona yashirin); chiquvchida raqam logga yozilmaydi
    assert ("Log(NOTICE,BIOLIFE kiruvchi: EXTEN=${BIOLIFE_DID} To=${PJSIP_HEADER(read,To)} "
            "CALLERID=${CALLERID(num):0:-4}****") in bot
    assert not any("SUN_PHONE" in x for x in ctx["biolife-chiquvchi"] if "NoOp(" in x or "Log(" in x)
    off = _contexts(BC.render_extensions(dict(SIP, SIP_LOG_BIRINCHI="0")))
    assert not any("Log(" in x for x in off["biolife-bot"])
    other = BC.render_extensions(dict(SIP, BRIDGE_PORT="9196"))
    assert "127.0.0.1:9196" in other and "9096" not in other


def test_dialplan_chiquvchi_faqat_call_file():
    """biolife-chiquvchi ga hech qanday kontekstdan Goto/include yo'q, faqat Extension s; dialer call-file'i aynan shu
    kontekstga va o'zgaruvchilarga mos; endpoint'ning konteksti kiruvchi."""
    for env in (dict(SIP), dict(ULASH)):
        t = BC.render_extensions(env)
        ctx = _contexts(t)
        for name, lines in ctx.items():
            for line in lines:
                assert "biolife-chiquvchi" not in line, (name, line)
        assert set(_extenlar(ctx["biolife-chiquvchi"])) == {"s", "h"}
    ep = next(o for n, o in _sections(BC.render_pjsip(dict(SIP))) if o.get("type") == "endpoint")
    assert ep["context"] == "biolife-kiruvchi"
    from sunop import dialer
    from sunop.audiosocket import parse_call_info
    assert dialer.CALL_CONTEXT == BC.DIALER_CONTEXT and dialer.CALL_PREFIX == BC.DIALER_PREFIKS
    cf = dialer.callfile_text({"phone": "998901234567", "id": "ab12", "lead_id": None}, "biolife-in", ring=40,
                              callerid="<555140000>", fmt="{raqam9}")
    assert "Channel: PJSIP/901234567@biolife-in" in cf and "Context: biolife-chiquvchi" in cf and "Extension: s" in cf
    for var in ("SUN_PHONE", "SUN_LEAD", "SUN_JOB"):
        assert f"Setvar: {var}=" in cf and "${" + var + "}" in BC.render_extensions(dict(SIP)), var
    info = parse_call_info("out|901234567|0|ab12")
    assert info.phone == "901234567"


def test_dialplan_ulash():
    """OPERATOR_ULASH=1: TryExec(AudioSocket) -> <uuid>.next (faqat raqam, aniq 9 xona, .env dagi raqam bilan bir xil)
    -> fayl o'chiriladi -> CallerID -> Dial(biolife-in, jiringlash) -> javob bo'lmasa operator_band -> Hangup."""
    t = BC.render_extensions(dict(ULASH))
    ctx = _contexts(t)
    calls = "/var/lib/asterisk/calls_biolife"
    for name in ("biolife-bot", "biolife-chiquvchi"):
        s = _extenlar(ctx[name])["s"]
        assert "AudioSocket(${CALL_UUID},127.0.0.1:9096)" not in s                       # oddiy yo'l yo'q
        i = s.index("TryExec(AudioSocket(${CALL_UUID},127.0.0.1:9096))")
        assert s.index("MixMonitor(/var/spool/asterisk/monitor/biolife/${CALL_UUID}.wav)") < i
        rest = s[i + 1:]
        assert rest == [
            'GotoIf($[${REGEX("^[0-9a-f-]{36}$" ${CALL_UUID})}]?:tugadi)',
            f"GotoIf($[${{STAT(e,{calls}/${{CALL_UUID}}.next)}}]?:tugadi)",
            f"Set(NEXT=${{FILTER(0-9,${{FILE({calls}/${{CALL_UUID}}.next,0,32)}})}})",
            f"Set(BIOLIFE_RM=${{SHELL(rm -f {calls}/${{CALL_UUID}}.next)}})",
            "GotoIf($[${LEN(${NEXT})} != 9]?tugadi)",
            'GotoIf($["${NEXT}" != "901234567"]?tugadi)',
            "Set(CALLERID(num)=555140000)",
            "Dial(PJSIP/${NEXT}@biolife-in,25)",
            'GotoIf($["${DIALSTATUS}" = "ANSWER"]?tugadi)',
            "Playback(biolife/operator_band)",
            "Hangup()",
        ], rest
        assert any(x.startswith("same => n(tugadi),Hangup()") for x in ctx[name])
    # Dial faqat shu ikki joyda; boshqa taqiqlangan ilova yo'q
    dials = [x for lines in ctx.values() for x in lines if "Dial(" in x]
    assert len(dials) == 2 and all(x.endswith("Dial(PJSIP/${NEXT}@biolife-in,25)") for x in dials), dials
    for lines in ctx.values():
        for line in lines:
            assert not (_apps(line) & (set(FORBIDDEN_APPS) - {"Dial", "TryExec"})), line
    # jiringlash vaqti va CallerID .env dan
    t2 = BC.render_extensions(dict(ULASH, OPERATOR_JIRINGLASH_S="40", CALLERID='"Biolife" <551234567>'))
    assert "Dial(PJSIP/${NEXT}@biolife-in,40)" in t2 and "Set(CALLERID(num)=551234567)" in t2
    # ulash o'chiq bo'lsa — ulash qatorlari faqat izoh
    off = BC.active_lines(BC.render_extensions(dict(SIP, BOSH_OPERATOR_RAQAM="901234567")))
    assert not any("TryExec" in x or "Dial(" in x or ".next" in x for x in off)
    # BOSH_OPERATOR_RAQAM aniq 9 raqam (998..., +, bo'sh joy, qisqa — rad), CallerID raqam bo'lishi shart
    for bad in ("", "90123456", "998901234567", "+998901234567", "90 123 45 67", "90123456a", "9012345678"):
        env = dict(ULASH, BOSH_OPERATOR_RAQAM=bad)
        assert _raises(BC.render_extensions, env), bad
        assert any("BOSH_OPERATOR_RAQAM" in e for e in BC.validate(env, [])[0]), bad
    assert BC.validate(dict(ULASH), [])[0] == []
    assert any("GIPOTEZA" in w for w in BC.validate(dict(ULASH), [])[1])
    nocid = dict(ULASH, SIP_IN_USER="biolife_login")
    assert _raises(BC.render_extensions, nocid)
    assert any("CallerID" in e and "603" in e for e in BC.validate(nocid, [])[0])


def test_dialplan_bir_vaqtdagi_chegara():
    """BIOLIFE_MAX_CALLS (standart 3 — utel trunk 3 kanal): kanal guruhga qo'shilib sanaladi — Answer va AudioSocket'dan
    OLDIN. Oshgani botga ulanmaydi va yozilmaydi: guruhdan chiqadi, raqami CALLS_DIR/band-* ga, "band" iborasi."""
    ext = _extenlar(_contexts(BC.render_extensions(dict(SIP)))["biolife-bot"])
    s = ext["s"]
    grp = s.index("Set(GROUP(biolife)=qongiroq)")
    chk = s.index("GotoIf($[${GROUP_COUNT(qongiroq@biolife)} > 3]?band,1)")
    ans = s.index("Answer()")
    aso = next(i for i, x in enumerate(s) if x.startswith("AudioSocket("))
    assert grp < chk < ans < aso, s
    band = ext["band"]
    assert band[0] == "Set(GROUP(biolife)=)" and band[-1] == "Hangup()", band
    assert ("Set(FILE(/var/lib/asterisk/calls_biolife/band-${UNIQUEID})=band|${FILTER(0-9+,${CALLERID(num)})}||${EPOCH})"
            in band), band
    play = band.index("Playback(biolife/band)")
    assert band.index("Answer()") < play and band[play + 1] == 'ExecIf($["${PLAYBACKSTATUS}" != "SUCCESS"]?Busy(3))'
    assert not any(x.startswith(("AudioSocket", "Dial", "Goto(", "Log(", "MixMonitor", "TryExec")) or "CALL_UUID" in x
                   for x in band), band
    # chiquvchi ham guruhda sanaladi, lekin uzilmaydi (mijoz ko'targan)
    out = _extenlar(_contexts(BC.render_extensions(dict(SIP)))["biolife-chiquvchi"])["s"]
    assert "Set(GROUP(biolife)=qongiroq)" in out and not any("GROUP_COUNT" in x for x in out)
    from sunop.audiosocket import parse_call_info
    assert parse_call_info("band|998901234567||1760000000").phone == "998901234567"
    ext30 = _extenlar(_contexts(BC.render_extensions(dict(SIP, BIOLIFE_MAX_CALLS="30")))["biolife-bot"])
    assert "GotoIf($[${GROUP_COUNT(qongiroq@biolife)} > 30]?band,1)" in ext30["s"]
    assert BC.max_calls({}) == 3 and BC.max_calls({"BIOLIFE_MAX_CALLS": "1"}) == 1
    for bad in ("0", "31", "200", "abc", "-5", "1e3", "3;Dial(PJSIP/1)", "2.5"):
        env = dict(SIP, BIOLIFE_MAX_CALLS=bad)
        assert _raises(BC.render_extensions, env), bad
        assert any("BIOLIFE_MAX_CALLS" in e for e in BC.validate(env, [])[0]), bad
    assert not any("BIOLIFE_MAX_CALLS" in e for e in BC.validate(dict(SIP), [])[0])
    assert any("3 kanal" in i for i in BC.validate(dict(SIP, BIOLIFE_MAX_CALLS="5"), [])[2])
    env, _ = BC.load_env(ROOT / ".env.example")
    assert env.get("BIOLIFE_MAX_CALLS") == "3"


def test_dial_format_utel():
    """POYDEVOR 2.9: utel'da 998{raqam9} BOSHQA abonentga tushgan — rad etiladi; faqat {raqam9}."""
    def errs(**kw):
        return BC.validate(dict(SIP, **kw), [])[0]

    assert errs(DIAL_FORMAT="{raqam9}") == []
    for bad in ("998{raqam9}", "+998{raqam9}", "{raqam12}", "998 {raqam9}"):
        e = errs(DIAL_FORMAT=bad)
        assert any("POYDEVOR 2.9" in x and "BOSHQA abonent" in x for x in e), (bad, e)
    # utel bo'lmagan provayderda 998 formati ruxsat, lekin xalqaro prefiks/boshqa qo'shimcha — hech qayerda
    other = dict(SIP, SIP_IN_SERVER="10.20.30.40")
    assert BC.validate(dict(other, DIAL_FORMAT="998{raqam9}"), [])[0] == []
    for bad in ("00{raqam12}", "810{raqam12}", "{raqam9}#", "9{raqam9}"):
        assert any("DIAL_FORMAT" in x for x in BC.validate(dict(other, DIAL_FORMAT=bad), [])[0]), bad
    assert BC.is_utel({"SIP_IN_SERVER": "utc367.utel.uz:5060"}) and not BC.is_utel({"SIP_IN_SERVER": "utel.uz.evil.com"})


def test_callerid():
    assert BC.callerid_num(dict(SIP)) == "555140000"
    for v, want in (('"Biolife" <551234567>', "551234567"), ("<551234567>", "551234567"), ("551234567", "551234567"),
                    ("+998551234567", "998551234567"), ("Anonymous", ""), ('"x" <abc>', ""), ("", "555140000")):
        assert BC.callerid_num(dict(SIP, CALLERID=v)) == want, v
    assert BC.callerid_num(dict(SIP, SIP_IN_USER="biolife_login")) == ""
    assert any("CALLERID" in e for e in BC.validate(dict(SIP, CALLERID="Anonymous"), [])[0])
    # chiquvchida CallerID'siz — 603 Decline (POYDEVOR 2.9)
    e = BC.validate(dict(SIP, SIP_IN_USER="biolife_login", DIALER_YOQIQ="1"), [])[0]
    assert any("603" in x for x in e), e
    assert BC.validate(dict(SIP, SIP_IN_USER="biolife_login", DIALER_YOQIQ="1", CALLERID="<555140000>"), [])[0] == []


# ─────────────────────────── umumiy server ───────────────────────────

def test_umumiy_server_toqnashuvsiz():
    etc = _shared_etc()
    r = BC.check_asterisk(dict(SIP), etc)
    assert r["errors"] == [] and r["transport"] and r["identify"], r
    names = sorted(p.name for p in BC.foreign_files(etc, "pjsip"))
    assert names == ["pjsip.conf", "pjsip_kumush.conf", "pjsip_sun.conf"]
    # Biolife fayllari keyin qo'shilsa ham "begona" hisoblanmaydi
    (etc / "pjsip_biolife.conf").write_text(BC.render_pjsip(dict(SIP)), encoding="utf-8")
    (etc / "extensions_biolife.conf").write_text(BC.render_extensions(dict(ULASH)), encoding="utf-8")
    assert BC.check_asterisk(dict(SIP), etc)["errors"] == []


def test_umumiy_softswitch_identify_ochadi():
    env = dict(SIP, SIP_MATCH="195.158.1.1")                  # Adamari identify qilgan IP
    r = BC.check_asterisk(env, _shared_etc())
    assert r["errors"] == [] and r["identify"] is False and any("identify" in w for w in r["warnings"])
    r = BC.check_asterisk(dict(SIP, SIP_MATCH="cc233.utel.uz"), _shared_etc())   # Adamari server_uri hosti
    assert r["identify"] is False
    r = BC.check_asterisk(dict(SIP, SIP_MATCH="10.20.30.40"), _shared_etc())     # Kumush softswitch'i
    assert r["identify"] is False
    r = BC.check_asterisk(dict(env, SIP_USUL="ip", SIP_IN_PASS=""), _shared_etc())
    assert any("IP-auth" in e for e in r["errors"])


def test_ikki_joyda_registratsiya_va_port_kontekst():
    r = BC.check_asterisk(dict(SIP, SIP_IN_SERVER="sunhitech.utel.uz", SIP_IN_USER="101"), _shared_etc())
    assert any("ikki joyda" in e for e in r["errors"]), r
    r = BC.check_asterisk(dict(SIP, SIP_IN_SERVER="cc233.utel.uz", SIP_IN_USER="777"), _shared_etc())
    assert any("ikki joyda" in e for e in r["errors"]), r                         # Adamari akkaunti
    r = BC.check_asterisk(dict(SIP), _shared_etc(extra_ext="\n[yomon]\nexten => s,1,AudioSocket(${U},127.0.0.1:9096)\n"))
    assert any("9096" in e for e in r["errors"])
    r = BC.check_asterisk(dict(SIP), _shared_etc(extra_ext="\n[globals]\nBOT_PORT=9096\n"))
    assert any("9096" in e for e in r["errors"])
    r = BC.check_asterisk(dict(SIP), _shared_etc(extra_pjsip="\n[biolife-in]\ntype=endpoint\n"))
    assert any("biolife-" in e for e in r["errors"])
    # boshqa dialplan / trunk Biolife liniyasidan qo'ng'iroq qila olmasin va chiquvchi kontekstiga kira olmasin
    for ext in ("\n[sotuv]\nexten => _X.,1,Dial(PJSIP/${EXTEN}@biolife-in)\n",
                "\n[sotuv]\nexten => _X.,1,Dial(PJSIP/biolife-in/sip:${EXTEN}@utc367.utel.uz)\n",
                "\n[sotuv]\nexten => s,1,Goto(biolife-bot,s,1)\n",
                "\n[sotuv]\nexten => s,1,Goto(biolife-chiquvchi,s,1)\n"):
        r = BC.check_asterisk(dict(SIP), _shared_etc(extra_ext=ext))
        assert any("havola" in e for e in r["errors"]), (ext, r)
    r = BC.check_asterisk(dict(SIP), _shared_etc(extra_pjsip="\n[x-identify]\ntype=identify\nendpoint=biolife-in\n"))
    assert any("havola" in e for e in r["errors"]), r
    r = BC.check_asterisk(dict(SIP), _shared_etc(extra_ext="\n[biolife-kiruvchi]\nexten => s,1,Dial(PJSIP/1)\n"))
    assert any("kontekst" in e for e in r["errors"])
    r = BC.check_asterisk(dict(SIP), _shared_etc(transport=False))
    assert any("transport" in e for e in r["errors"])
    assert BC.check_asterisk(dict(SIP, SIP_TRANSPORT="transport-boshqa"), _shared_etc(transport=False))["errors"] == []
    # Sun 9093, Adamari 9092, Kumush 9095 — biznikiga to'qnashmaydi
    assert BC.check_asterisk(dict(SIP), _shared_etc())["errors"] == []


def test_boshqa_env_lar():
    d = Path(tempfile.mkdtemp())
    (d / "sun.env").write_text("BRIDGE_PORT=9093\nSIP_IN_USER=101\nSIP_IN_SERVER=sunhitech.utel.uz\n", encoding="utf-8")
    (d / "kumush.env").write_text("BRIDGE_PORT=9095\nDASHBOARD_PORT=8095\nCALLS_DIR=/var/lib/asterisk/calls_kumush\n",
                                  encoding="utf-8")
    (d / "yomon.env").write_text("BRIDGE_PORT=9096\nCALLS_DIR=/var/lib/asterisk/calls_biolife\n", encoding="utf-8")
    assert BC.check_other_envs(dict(SIP), [str(d / "sun.env"), str(d / "kumush.env")]) == []
    e = BC.check_other_envs(dict(SIP), [str(d / "yomon.env")])
    assert any("BRIDGE_PORT" in x for x in e) and any("CALLS_DIR" in x for x in e)
    e = BC.check_other_envs(dict(SIP, SIP_IN_USER="101", SIP_IN_SERVER="sunhitech.utel.uz"), [str(d / "sun.env")])
    assert any("SIP akkaunt" in x for x in e)
    assert BC.check_other_envs(dict(SIP), [str(d / "yoq.env")]) == []


def test_portlar_boshqa_tenantlar():
    """9096/8096 — Adamari (9092/8088), Sun (9093/9094) va Kumush (9095/8095) bilan to'qnashmaydi; hammasi band."""
    assert OTHER_TENANT_PORTS <= set(BC.RESERVED_PORTS)
    env, _ = BC.load_env(ROOT / ".env.example")
    ports = {int(BC.get(env, "BRIDGE_PORT")), int(BC.get(env, "DASHBOARD_PORT"))}
    assert ports == {9096, 8096} and not ports & OTHER_TENANT_PORTS
    assert int(BC.DEFAULTS["BRIDGE_PORT"]) == 9096 and int(BC.DEFAULTS["DASHBOARD_PORT"]) == 8096
    for p in OTHER_TENANT_PORTS:
        assert any(str(p) in e for e in BC.validate(dict(SIP, BRIDGE_PORT=str(p)), [])[0]), p
    sh = (BDIR / "install.sh").read_text(encoding="utf-8")
    assert "for p in 9092 9093 9094 9095 8088 8095; do" in sh
    assert "9092|9093|9094|9095|9096|8088|8095|8096" in sh
    # dvigatel (sunop/config.py) standartlari deploy bilan bir xil
    src = (ROOT / "sunop" / "config.py").read_text(encoding="utf-8")
    for k in ("BRIDGE_PORT", "CALLS_DIR", "DASHBOARD_PORT", "BIOLIFE_MAX_CALLS", "YOZUV_DIR", "YOZUV_SAQLASH_KUN",
              "OPERATOR_JIRINGLASH_S", "DIALER_CONTEXT", "DIALER_PREFIKS", "SPOOL_TMP_DIR", "SIP_OUT_ENDPOINT",
              "DIAL_FORMAT", "OUTGOING_DIR", "OUTGOING_DONE_DIR"):
        m = re.search(rf'_[si]\("{k}", "([^"]*)"\)', src)
        assert m and m.group(1) == BC.DEFAULTS[k], (k, m and m.group(1))


# ─────────────────────────── fayllar ───────────────────────────

def test_fayl_yozish():
    d = Path(tempfile.mkdtemp())
    f = d / "pjsip_biolife.conf"
    assert BC.write_file(f, "a\n", 0o400) is True
    assert BC.write_file(f, "a\n", 0o400) is False
    if hasattr(os, "fchmod"):
        assert (f.stat().st_mode & 0o777) == 0o400
    out = io.StringIO()
    (d / ".env").write_text("SIP_IN_SERVER=utc367.utel.uz\nSIP_IN_USER=555140000\nSIP_IN_PASS=maxfiy\n", encoding="utf-8")
    with contextlib.redirect_stdout(out):
        assert BC.main(["korsat", "--env", str(d / ".env")]) == 0
        assert BC.main(["sip-tayyor", "--env", str(d / ".env")]) == 0
    assert "maxfiy" not in out.getvalue() and "password=******" in out.getvalue()
    (d / "n.env").write_text("SIP_IN_SERVER=utc367.utel.uz\nSIP_IN_USER=<anketadagi SIP login>\n", encoding="utf-8")
    assert BC.main(["sip-tayyor", "--env", str(d / "n.env")]) == 1


# ─────────────────────────── systemd ───────────────────────────

def test_systemd_unitlar():
    sd = BDIR / "systemd"
    files = sorted(p.name for p in sd.iterdir())
    assert all(f.startswith("biolife-") for f in files)
    assert not any(x in f for f in files for x in ("sync", "specs", "postgres"))          # Biolife'da yo'q
    for f in files:
        if f.endswith(".timer"):
            assert (sd / f.replace(".timer", ".service")).exists(), f
            u = _unit(sd / f)
            assert u.get("Timer.OnCalendar") and "Timer.OnBootSec" not in u and "Timer.OnUnitActiveSec" not in u, f
        text = (sd / f).read_text(encoding="utf-8")
        assert "postgresql" not in text.lower(), f
        for line in text.splitlines():
            if not line.startswith(("InaccessiblePaths", "#")):
                for other in ("/opt/sunhightech", "/opt/kumushnur", "sunop", "sun-operator", "kumush-"):
                    assert other not in line, (f, line)
        u = _unit(sd / f)
        if f.endswith(".service") and "Service.User" in u:
            want = "asterisk" if f == "biolife-yozuv-tozalash.service" else "biolife"
            assert u["Service.User"] == [want] and u["Service.Group"] == [want], f
        if f.endswith(".service") and "Service.InaccessiblePaths" in u:
            inacc = u["Service.InaccessiblePaths"][0].split()
            if f != "biolife-yozuv-tozalash.service":
                assert {"-/opt/sunhightech", "-/opt/adamari", "-/opt/kumushnur"} <= set(inacc), f
    # install.sh dagi ro'yxat fayllar bilan bir xil
    sh = (BDIR / "install.sh").read_text(encoding="utf-8")
    listed = set(re.findall(r"biolife-[a-z@-]+\.(?:service|timer)", sh.split("UNITS=(", 1)[1].split(")", 1)[0]))
    assert listed == set(files), listed ^ set(files)

    op = _unit(sd / "biolife-operator.service")
    assert op["Service.ExecStart"] == ["/opt/biolife/venv/bin/python sun_operator.py --sip --host 127.0.0.1"]
    assert op["Service.Restart"] == ["always"] and int(op["Service.OOMScoreAdjust"][0]) < 0
    env, _ = BC.load_env(ROOT / ".env.example")
    assert int(op["Service.TimeoutStopSec"][0]) >= float(BC.get(env, "DRAIN_TOTAL_SECS")) + 40
    assert "-/var/lib/asterisk/calls_biolife" in op["Service.ReadWritePaths"][0]
    assert op["Service.NoNewPrivileges"] == ["yes"] and op["Service.ProtectSystem"] == ["strict"]
    # dialer: Sun'ning sun-dialer.service modeli + operator darajasidagi izolyatsiya; 150 s drenajga joy
    dl = _unit(sd / "biolife-dialer.service")
    assert dl["Service.ExecStart"] == ["/opt/biolife/venv/bin/python sun_dialer.py"]
    assert dl["Service.WorkingDirectory"] == ["/opt/biolife"] and dl["Service.Restart"] == ["always"]
    assert int(dl["Service.TimeoutStopSec"][0]) >= 180
    for k in ("NoNewPrivileges", "ProtectHome", "PrivateTmp", "PrivateDevices", "RestrictSUIDSGID", "LockPersonality"):
        assert dl[f"Service.{k}"] == ["yes"], k
    assert dl["Service.ProtectSystem"] == ["strict"] and dl["Service.ProtectProc"] == ["invisible"]
    assert dl["Service.CapabilityBoundingSet"] == [""] and dl["Service.LogNamespace"] == ["biolife"]
    # tmp_biolife -> outgoing rename bitta mount ichida (alohida ReadWritePaths = EXDEV)
    rw = dl["Service.ReadWritePaths"][0].split()
    assert "/var/spool/asterisk" in rw and "/var/spool/asterisk/outgoing" not in rw and "/opt/biolife/data" in rw
    dinacc = dl["Service.InaccessiblePaths"][0].split()
    assert {"-/var/spool/asterisk/monitor", "-/var/spool/asterisk/tmp_sun", "-/etc/asterisk"} <= set(dinacc)
    assert _unit(sd / "biolife-backup.service")["Unit.OnFailure"] == ["biolife-alert@%n.service"]
    assert _unit(sd / "biolife-backup.timer")["Timer.Persistent"] == ["true"]
    hl = _unit(sd / "biolife-health.service")
    assert "Service.NoNewPrivileges" not in hl                 # sudo (restart) ishlashi uchun
    assert hl["Service.ExecStart"] == ["/opt/biolife/venv/bin/python /opt/biolife/deploy/biolife/biolife_health.py"]
    assert "Unit.OnFailure" not in _unit(sd / "biolife-alert@.service")
    dash = _unit(sd / "biolife-dashboard.service")
    assert "DASHBOARD_HOST=127.0.0.1" in dash["Service.Environment"]
    # timerlar boshqa tenantlar bilan bir soniyada emas (Sun :00, Kumush :30)
    assert _unit(sd / "biolife-health.timer")["Timer.OnCalendar"] == ["*:*:40"]


def test_dialer_faqat_yoqiq_bolsa():
    """biolife-dialer har doim o'rnatiladi, lekin enable/start faqat DIALER_YOQIQ=1 da (va biolife-chiquvchi Asterisk'da
    yuklangan bo'lsa); aks holda disable --now. Spool ACL ham faqat DIALER_YOQIQ=1 da, o'chiq bo'lsa olib tashlanadi."""
    sh = (BDIR / "install.sh").read_text(encoding="utf-8")
    code = "\n".join(_sh_code("install.sh"))
    assert "biolife-dialer.service" in sh.split("UNITS=(", 1)[1].split(")", 1)[0]
    assert 'yes_ "$(val DIALER_YOQIQ)" && DIALER=1' in code
    # enable faqat DIALER_YOQIQ=1 shoxlarida
    lines = code.splitlines()
    for i, ln in enumerate(lines):
        if re.search(r"systemctl enable biolife-dialer", ln):
            ctx = "\n".join(lines[max(0, i - 6):i])
            assert ('[ "$DIALER" = 1 ]' in ctx or 'yes_ "$(val DIALER_YOQIQ)"' in ctx) and "dialer_live" in ctx, ctx
    assert code.count("systemctl enable biolife-dialer") == 2                 # install va --reload
    assert "systemctl disable --now biolife-dialer" in code
    assert re.search(r'if \[ "\$DIALER" = 1 \]; then\n  spool_setup\nelse\n  spool_revoke', code)
    spool = code.split("spool_setup() {", 1)[1].split("\n}\n", 1)[0]
    assert 'setfacl -m "u:$U:rwx" "$OUTGOING"' in spool and 'setfacl -m "u:$U:r-x" "$OUTGOING_DONE"' in spool
    assert 'setfacl -m "d:u:asterisk:rw,d:m::rw" "$SPOOL_TMP"' in spool and "0700" in spool
    assert "stat -c %d" in spool                                              # bitta fayl tizimi (atomar rename)
    # biolife hech qachon sunspool guruhiga qo'shilmaydi (u calls_sun ni ham ochardi)
    assert not re.search(r"usermod\s+-aG\s+sunspool", code) and "gpasswd -d" in code
    # ajratish dialer'ni birinchi to'xtatadi va ACL'ni oladi
    det = code.split("detach() {", 1)[1].split("\n}\n", 1)[0]
    assert det.index("disable --now biolife-dialer") < det.index("spool_revoke") < det.index("#include")


def test_yozuv_va_tozalash():
    """MixMonitor ikkala yo'lda (dialplan testlarida); yozuvlar papkasi asterisk:biolife 2750 + default ACL other::---;
    tozalash: YOZUV_SAQLASH_KUN (drop-in, daqiqada), asterisk sifatida, xatoda alert; CALLS_DIR dagi .cause/.next/band-*."""
    sh = "\n".join(_sh_code("install.sh"))
    assert 'run install -d -o asterisk -g "$U" -m 2750 "$YOZUV_DIR"' in sh
    assert 'run setfacl -m "d:u::rw,d:g::r,d:o::---" "$YOZUV_DIR"' in sh
    assert 'run setfacl -m "d:u::rw,d:g::rw,d:o::---,d:u:asterisk:rw,d:m::rw" "$CALLS_DIR"' in sh   # .next ni Asterisk o'qisin
    assert 'conf tozalash-env --env "$ENVF" --out "$TOZALASH_DROPIN/10-muddat.conf"' in sh
    sd = BDIR / "systemd"
    yz = _unit(sd / "biolife-yozuv-tozalash.service")
    assert yz["Service.ExecStart"] == ["/usr/bin/find /var/spool/asterisk/monitor/biolife -mindepth 1 -maxdepth 1 "
                                       "-type f -mmin +${YOZUV_SAQLASH_DAQIQA} -delete"]          # "-" yo'q: xato = alert
    assert yz["Service.ReadWritePaths"] == ["/var/spool/asterisk/monitor/biolife"]
    assert yz["Unit.OnFailure"] == ["biolife-alert@%n.service"] and yz["Service.PrivateNetwork"] == ["yes"]
    assert yz["Service.Environment"] == ["YOZUV_SAQLASH_DAQIQA=43200"]                            # 30 kun
    tz = _unit(sd / "biolife-tozalash.service")
    assert tz["Unit.Wants"] == ["biolife-yozuv-tozalash.service"]
    assert ("-/usr/bin/find /var/lib/asterisk/calls_biolife -mindepth 1 -maxdepth 1 -type f -mmin +60 -delete"
            in tz["Service.ExecStart"])
    assert BC.tozalash_dropin_text(dict(SIP)).endswith("[Service]\nEnvironment=YOZUV_SAQLASH_DAQIQA=43200\n")
    assert "=10080\n" in BC.tozalash_dropin_text(dict(SIP, YOZUV_SAQLASH_KUN="7"))
    assert _raises(BC.tozalash_dropin_text, dict(SIP, YOZUV_SAQLASH_KUN="7\n[Service]"))
    # dashboard yozuvlarni faqat o'qiydi; bot va dialer ularni umuman ko'rmaydi
    dash = _unit(sd / "biolife-dashboard.service")
    assert dash["Service.TemporaryFileSystem"] == ["/var/spool/asterisk:ro"]
    assert dash["Service.BindReadOnlyPaths"] == ["-/var/spool/asterisk/monitor/biolife"]
    assert "-/var/spool/asterisk" in _unit(sd / "biolife-operator.service")["Service.InaccessiblePaths"][0].split()
    assert "-/var/spool/asterisk/monitor" in _unit(sd / "biolife-dialer.service")["Service.InaccessiblePaths"][0].split()
    env, _ = BC.load_env(ROOT / ".env.example")
    assert BC.get(env, "YOZUV_DIR") == "/var/spool/asterisk/monitor/biolife" and BC.yozuv_kun(env) == 30


def test_skriptlar_xavfsizligi():
    sh = (BDIR / "install.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in sh and "--dry-run" in sh
    for mode in ("--reload", "--tekshir", "--orqaga", "--ajratish"):
        assert f"    {mode})" in sh, mode
    assert "has ALERT_TG_TOKEN" in sh and "has ALERT_TG_CHAT" in sh
    assert "has GURUH_TG_TOKEN" in sh and "SIP_IN_USER hali namuna" in sh          # ogohlantirish (to'xtatmaydi)
    code = _sh_code("install.sh")
    assert not any(re.search(r"\bcat\s+\"?\$(ENVF|APP/\.env)", ln) for ln in code)     # .env ekranga chiqmaydi
    assert not any("restart asterisk" in ln for ln in code)
    assert sum('asterisk -rx "core reload"' in ln for ln in code) == 1                  # faqat --reload rejimida
    assert not any(re.search(r"postgres|psql|pg_dump|DATABASE_URL|sync_ox|specs_run", ln) for ln in code)
    joined = "\n".join(code)
    assert "BIOLIFE_MAJBUR" in joined and "BIOLIFE_SINOVSIZ" in joined and "eski kod qaytarildi" in joined
    assert "/root/zaxira" in joined and "biolife_$ts" in joined
    for name in ("biolife-watchdog.sh", "backup.sh"):
        text = (BDIR / name).read_text(encoding="utf-8")
        assert "set -euo pipefail" in text, name
        assert not any(re.search(r"restart\s+asterisk", ln) for ln in _sh_code(name)), name   # umumiy Asterisk restart yo'q
        assert "KUMUSH" not in text and "kumushnur" not in text, name
    wd = "\n".join(_sh_code("biolife-watchdog.sh"))
    assert "NAME=biolife-in" in wd and 'pjsip send register $NAME' in wd
    tmpl = (BDIR / "asterisk" / "pjsip_biolife.conf.tmpl").read_text(encoding="utf-8")
    assert "BIR joyda" in tmpl and "T3" in tmpl                     # bitta akkaunt — bitta registratsiya eslatmasi
    assert not (ROOT / "deploy" / "kumush").exists() and not (ROOT / "tests" / "test_kumush_deploy.py").exists()
    for p in BDIR.rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts:                # python kesh fayllari (.pyc) — matn emas
            t = p.read_text(encoding="utf-8")
            assert "KUMUSH_" not in t and "kumush_conf" not in t and "deploy/kumush" not in t, p.name


def test_env_namuna():
    env, dups = BC.load_env(ROOT / ".env.example")
    assert dups == []
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for k, v in env.items():
        if BC.is_secret(k):
            assert v == "", f"namunada sir qiymati: {k}"
    # haqiqiy sirga o'xshash qiymat yo'q (izohlarda ham): Telegram bot tokeni, age kaliti, VoiceLab kaliti, parol hash
    for pat in (r"\d{8,10}:[A-Za-z0-9_-]{30,}", r"age1[02-9ac-hj-np-z]{58}", r"vlk_[A-Za-z0-9]{8,}", r"scrypt\$\S{20,}"):
        assert not re.search(pat, text), pat
    assert BC.is_placeholder(env["SIP_IN_USER"]) and env.get("SIP_IN_PASS", "") == ""
    for k in BC.NO_EMPTY:
        assert k not in env or env[k], f"namunada bo'sh {k}= (standartni bekor qiladi)"
    assert env["BRIDGE_PORT"] == "9096" and env["CALLS_DIR"] == "/var/lib/asterisk/calls_biolife"
    assert env["DASHBOARD_HOST"] == "127.0.0.1" and env["DASHBOARD_PORT"] == "8096"
    assert env["DIALER_YOQIQ"] == "0" and env["OPERATOR_ULASH"] == "0"          # sinovgacha xavfsiz standart
    assert env["DIAL_FORMAT"] == "{raqam9}" and env["SIP_OUT_ENDPOINT"] == "biolife-in"
    assert env["SIP_IN_SERVER"] == "utc367.utel.uz"
    err, warn, _ = BC.validate(dict(env, ALERT_TG_TOKEN="x", ALERT_TG_CHAT="1",
                                    BIOLIFE_BACKUP_AGE_RECIPIENT="age1" + "q" * 58), [])
    assert err == [], err
    assert any("namuna" in w for w in warn)                                     # SIP login hali namuna
    assert BC.validate(dict(env, ALERT_TG_TOKEN="x", ALERT_TG_CHAT="1"), [])[0], "age kaliti bo'sh — xato bo'lsin"
    # install.sh, backup.sh va biolife_conf o'qiydigan hamma kalit namunada bor (yoki izohda ko'rsatilgan)
    keys = set(re.findall(r"\b(?:val|has) ([A-Z][A-Z0-9_]+)", (BDIR / "install.sh").read_text(encoding="utf-8")))
    keys |= set(re.findall(r"envget ([A-Z][A-Z0-9_]+)", (BDIR / "backup.sh").read_text(encoding="utf-8")))
    keys |= set(BC.DEFAULTS) | set(BC.BACKUP_KEYS)
    keys |= set(re.findall(r'get\(env, "([A-Z][A-Z0-9_]+)"\)', (BDIR / "biolife_conf.py").read_text(encoding="utf-8")))
    keys -= {"SIP_OUT_SERVER", "SIP_OUT_USER", "SIP_OUT_PASS", "SIP_BYE_AUTH", "ODOO_URL", "CRM_JONLI"} - set(
        re.findall(r"^#? ?([A-Z][A-Z0-9_]+)=", text, re.M))                     # rad etiladigan kalitlar (bo'lsa)
    assert {"BOSH_OPERATOR_RAQAM", "CALLERID", "YOZUV_SAQLASH_KUN", "GURUH_TG_TOKEN", "LID_API_TOKEN"} <= keys, keys
    for k in sorted(keys):
        assert re.search(rf"^#? ?{k}=", text, re.M), f"namunada yo'q: {k}"


# Kod o'qiydigan, lekin .env da sozlanmaydigan kalitlar: sinov rejimi, systemd beradigan va unit ichida qo'yiladiganlar
_ICHKI_KALITLAR = {"SUN_ENV_YUKLAMA", "MONITOR_EXIT_CODE", "MONITOR_EXIT_STATUS", "MONITOR_SERVICE_RESULT",
                   "BIOLIFE_WATCHDOG_REG_FILE", "SUN_WATCHDOG_REG_FILE",
                   "BIOLIFE_APP", "BIOLIFE_USER"}                      # biolife-qayta-mijoz.service Environment=
_KALIT_RE = re.compile(r"(?<![\w.])(?:_s|_b|_i|_f|_p|_j|os\.getenv|getenv|os\.environ\.get|environ\.get|env\.get|"
                       r"_env_flag|_env|s)\(\s*f?[\"']([A-Z][A-Z0-9_]{2,})[\"']")


def test_env_namuna_deploy_va_health_kalitlari():
    """deploy/biolife va u o'raydigan sun_health.py o'qiydigan HAR kalit yagona .env.example da bor (qiymat bilan
    yoki "# KALIT=standart" izohida). Bot/dashboard kalitlari — o'z ishchilarining testlarida."""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    files = sorted(BDIR.rglob("*.py")) + [ROOT / "sun_health.py"]
    keys: dict[str, str] = {}
    for p in files:
        for m in _KALIT_RE.finditer(p.read_text(encoding="utf-8")):
            keys.setdefault(m.group(1), p.name)
    assert {"SIP_IN_SERVER", "SIP_USUL"} <= set(keys), keys
    missing = sorted(f"{k} ({src})" for k, src in keys.items()
                     if k not in _ICHKI_KALITLAR and not re.search(rf"^#? ?{k}=", text, re.M))
    assert not missing, f".env.example da yo'q: {missing}"
    assert not (BDIR / "env.biolife.example").exists()                 # namuna bitta (ikkinchisi eskirib qolmasin)
    # install.sh kodni /opt/biolife ga ko'chirgach sinovlarni ishga tushiradi — namuna ham ko'chirilsin; anketa EMAS
    flt = (BDIR / "install.sh").read_text(encoding="utf-8").split("RSYNC_FILTER=(", 1)[1].split(")", 1)[0]
    assert flt.index("--include /.env.example") < flt.index("--exclude '/.env.*'"), flt
    assert "--exclude /manba" in flt and "'/deploy/biolife/***'" in flt


# ─────────────────────────── biolife_health va biolife_alert ───────────────────────────

class _Patch:
    def __init__(self, obj, **attrs):
        self.obj, self.attrs, self.old = obj, attrs, {}

    def __enter__(self):
        for k, v in self.attrs.items():
            self.old[k] = getattr(self.obj, k)
            setattr(self.obj, k, v)
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(self.obj, k, v)


def test_biolife_health_rejimi_va_tiklanishi():
    before = (sun_health.OPERATOR, sun_health.Health, sun_health.WATCHDOG_REG_FILE, dict(sun_health.SVC_TEXT))
    with BH.biolife_rejimi():
        assert sun_health.OPERATOR == "biolife-operator" and sun_health.Health is BH.BiolifeHealth
        assert sun_health.WATCHDOG_REG_FILE.endswith("biolife-watchdog/registrations")
    assert (sun_health.OPERATOR, sun_health.Health, sun_health.WATCHDOG_REG_FILE, dict(sun_health.SVC_TEXT)) == before


def test_biolife_health_nomlar():
    calls = []

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        if cmd[:2] == ["systemctl", "is-active"]:
            return 0, ("failed\n" if cmd[-1] == "biolife-dialer" else "active\n")
        if cmd[:2] == ["systemctl", "is-enabled"]:
            return 0, "enabled\n"
        if "NRestarts" in cmd:
            return 0, "2\n"
        return 0, ""

    with BH.biolife_rejimi(), _Patch(sun_health, run=fake_run):
        h = sun_health.Health(dry_run=False, allow_restart=True, now=1000.0)
        h.state = {"checks": {}}
        h.systemd = h.asterisk = True
        for _ in range(sun_health.SVC_FAILS_CRIT):
            h.check_services()
        units = [c[-1] for c in calls if c[:2] in (["systemctl", "is-active"], ["systemctl", "is-enabled"])]
        assert "biolife-operator" in units and "asterisk" in units and "biolife-dialer" in units
        assert not any(u.startswith("sun-") for u in units), units      # Sun'ning dialer/wss iga qaramaydi
        dial = next(v for k, v in h.results.items() if "dialer" in k)
        assert dial["status"] == "warn" and "biolife-dialer" in dial["text"] and "sun-dialer" not in dial["text"]
        assert "journalctl --namespace=biolife -u biolife-dialer" in dial["text"], dial
        calls.clear()
        h.restart_operator("sinov")
        assert any(c[-3:] == ["restart", "--no-block", "biolife-operator"] for c in calls), calls
        h.put("x", "crit", "journalctl -u sun-watchdog -n 20")
        assert h.results["x"]["text"] == "journalctl -u biolife-watchdog -n 20"
        h.put("y", "crit", "journalctl -u biolife-operator -n 50")
        assert h.results["y"]["text"] == "journalctl --namespace=biolife -u biolife-operator -n 50"
        old = dict(os.environ)
        try:
            os.environ.update({"SIP_IN_SERVER": "utc367.utel.uz", "SIP_IN_USER": "555140000", "SIP_USUL": "reg"})
            assert h.expected_registrations() == ["biolife-in"]
            os.environ["SIP_IN_USER"] = "<anketadagi SIP login>"
            assert h.expected_registrations() == []
            os.environ["SIP_IN_USER"] = "555140000"
            os.environ["SIP_USUL"] = "ip"
            assert h.expected_registrations() == []
            os.environ["SIP_USUL"] = "reg"
            os.environ["SIP_IN_SERVER"] = ""
            assert h.expected_registrations() == []
        finally:
            os.environ.clear()
            os.environ.update(old)


def test_biolife_alert_matni():
    t = BA.matn("biolife-yozuv-tozalash.service", {"MONITOR_SERVICE_RESULT": "exit-code", "MONITOR_EXIT_STATUS": "1"})
    assert "biolife-yozuv-tozalash.service" in t and "exit-code, 1" in t and "YOZUV_SAQLASH_KUN" in t
    assert "journalctl -u biolife-backup" in BA.matn("biolife-backup.service", {})       # backup — umumiy journal
    assert "journalctl --namespace=biolife -u biolife-dialer" in BA.matn("biolife-dialer.service", {})
    assert "biolife-?" in BA.matn("yomon; rm -rf /", {})
    assert "biolife-?" in BA.matn("kumush-backup.service", {})
    assert "natija" not in BA.matn("biolife-backup.service", {})


def test_ovoz_yasash():
    """band/operator_band iboralari va'da bermaydi ("o'zimiz qayta qo'ng'iroq qilamiz" yo'q — band-* ni hech kim
    o'qimaydi); fayl yozish tekshiriladi (tarmoqsiz)."""
    assert set(OV.IBORALAR) == {"band", "operator_band"}
    assert "qayta qo'ng'iroq qilamiz" not in OV.IBORALAR["band"]
    m = OV.iboralar(['band=Hozir hamma band.'])
    assert m["band"] == "Hozir hamma band." and m["operator_band"] == OV.IBORALAR["operator_band"]
    for bad in ("yomon=matn", "band=", "band"):
        assert _raises(OV.iboralar, [bad]), bad
    d = Path(tempfile.mkdtemp())
    OV.yoz(b"\x00\x01" * 24000, str(d / "band.sln24"))
    assert (d / "band.sln24").stat().st_size == 48000 and not (d / "band.sln24.tmp").exists()
    assert _raises(OV.yoz, b"\x00" * 100, str(d / "q.sln24")) and _raises(OV.yoz, b"\x00" * 24001, str(d / "t.sln24"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert OV.main([str(d), "--korsat"]) == 0
    assert "band:" in out.getvalue()
    sh = (BDIR / "install.sh").read_text(encoding="utf-8")
    assert '"$SOUNDS_DIR"/band.*' in sh and '"$SOUNDS_DIR"/operator_band.*' in sh


# ─────────────────────────── zaxira va izolyatsiya ───────────────────────────

def test_zaxira_root_confused_deputy_emas():
    """backup.sh (root) biolife yoza oladigan .env ga ishonmaydi va biolife fayllarini BIOLIFE sifatida o'qiydi: symlink
    bilan boshqa tenant sirlarini zaxiraga qo'shib yoki o'z age kalitini qo'yib bo'lmaydi; kalitsiz — zaxira yo'q.
    PostgreSQL yo'q; qo'ng'iroq yozuvlari zaxiraga kirmaydi."""
    code = "\n".join(_sh_code("backup.sh"))
    assert 'BENV="${BIOLIFE_BACKUP_ENV:-/etc/biolife/backup.env}"' in code and 'DATA_DIR="$APP/data"' in code
    assert 'DB="$DATA_DIR/biolife.db"' in code
    assert "envget DATA_DIR" not in code and 'cp -p "$ENVF"' not in code
    assert 'biolife cat "$ENVF"' in code and 'biolife cat "$BTMP"' in code and "biolife tar -C" in code
    assert "0 600" in code and "BIOLIFE_BACKUP_SHIFRSIZ" in code and "exit 1" in code
    assert "age -r" in code and "mode=ro" in code and "KEEP_DAYS" in code
    assert "pg_dump" not in code and "psql" not in code and "monitor" not in code
    assert "tar -C \"$TMP\" -xf" not in code                  # root biolife tar'ini ochmaydi
    u = _unit(BDIR / "systemd" / "biolife-backup.service")
    assert u["Service.ProtectSystem"] == ["strict"] and u["Service.ProtectHome"] == ["yes"]
    assert u["Service.ReadWritePaths"] == ["/var/backups/biolife -/opt/biolife/data"]
    inacc = u["Service.InaccessiblePaths"][0].split()
    assert {"-/opt/sunhightech", "-/opt/adamari", "-/opt/kumushnur", "-/etc/asterisk", "-/var/spool/asterisk"} <= set(inacc)
    sh = (BDIR / "install.sh").read_text(encoding="utf-8")
    assert "install -d -m 700 -o root -g root /var/backups/biolife /etc/biolife" in sh
    assert 'conf zaxira-env --env "$ENVF" --out /etc/biolife/backup.env' in sh
    t = BC.backup_env_text(dict(SIP))
    assert "BIOLIFE_BACKUP_AGE_RECIPIENT=age1" in t and "BIOLIFE_BACKUP_SHIFRSIZ=0" in t and "SIP_IN_PASS" not in t
    assert "ab;cd" not in t and "sinov_token" not in t
    assert _raises(BC.backup_env_text, dict(SIP, BIOLIFE_BACKUP_AGE_RECIPIENT="age1yomon\nX=1"))
    d = Path(tempfile.mkdtemp())
    (d / ".env").write_text("BIOLIFE_BACKUP_AGE_RECIPIENT=age1" + "q" * 58 + "\nSIP_IN_PASS=maxfiy\n", encoding="utf-8")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert BC.main(["zaxira-env", "--env", str(d / ".env"), "--out", str(d / "backup.env")]) == 0
    assert "maxfiy" not in (d / "backup.env").read_text(encoding="utf-8") and "maxfiy" not in out.getvalue()


def test_journal_alohida_va_sandbox():
    """Bot va dialer logidagi raqam, manzil va suhbat — alohida journal (LogNamespace=biolife, 30 kun); bot o'z kodini
    va .env ni o'zgartira olmaydi; Asterisk spool/log bot unitidan yashirin."""
    sd = BDIR / "systemd"
    for f in ("biolife-operator.service", "biolife-dashboard.service", "biolife-dialer.service"):
        assert _unit(sd / f)["Service.LogNamespace"] == ["biolife"], f
    j = (BDIR / "journald@biolife.conf").read_text(encoding="utf-8")
    assert "MaxRetentionSec=30day" in j and "SystemMaxUse=500M" in j and "Storage=persistent" in j
    sh = (BDIR / "install.sh").read_text(encoding="utf-8")
    assert '"$BDIR/journald@biolife.conf" /etc/systemd/journald@biolife.conf' in sh
    assert "for g in adm systemd-journal" in sh and "asterisk.ctl" in sh and "/var/spool/asterisk/outgoing" in sh
    assert "journalctl --namespace=biolife -u biolife-operator" in sh
    op = _unit(sd / "biolife-operator.service")
    assert op["Service.ReadOnlyPaths"] == ["/opt/biolife"]
    rw = op["Service.ReadWritePaths"][0].split()
    assert "/opt/biolife" not in rw and "/opt/biolife/data" in rw and "/opt/biolife/tts_cache_voicelab" in rw
    inacc = op["Service.InaccessiblePaths"][0].split()
    assert {"-/var/spool/asterisk", "-/var/log/asterisk", "-/var/lib/asterisk/calls_kumush",
            "-/var/lib/asterisk/calls_sun"} <= set(inacc)
    assert "PYTHONDONTWRITEBYTECODE=1" in op["Service.Environment"]
    for d in ("data", "timing_logs", "tts_cache_voicelab", "tts_cache_live"):
        assert f"/opt/biolife/{d}" in rw, d
    assert "for d in data timing_logs tts_cache_voicelab tts_cache_live; do" in sh
    assert _unit(sd / "biolife-dashboard.service")["Service.ReadWritePaths"] == ["/opt/biolife/data"]
    hl = _unit(sd / "biolife-health.service")["Service.InaccessiblePaths"][0].split()
    assert "-/var/spool/asterisk" in hl and "-/var/log/asterisk" in hl
    wd = _unit(sd / "biolife-watchdog.service")
    assert wd["Service.ProtectSystem"] == ["strict"] and wd["Service.RuntimeDirectory"] == ["biolife-watchdog"]
    assert wd["Service.RuntimeDirectoryPreserve"] == ["yes"]
    assert "RSYNC_CHMOD=(--chmod=Dg-w,o-rwx,Fg-w,o-rwx)" in sh and sh.count('"${RSYNC_CHMOD[@]}"') == 4
    # gate: Biolife yozuvlari va qo'ng'iroq papkasi boshqa tenantlarga yopiq ekani tekshiriladi
    gate = sh.split("gate_checks() {", 1)[1].split("\n}\n", 1)[0]
    assert '"$YOZUV_DIR"' in gate and "default:other::---" in gate and "/opt/kumushnur/.env" in gate
