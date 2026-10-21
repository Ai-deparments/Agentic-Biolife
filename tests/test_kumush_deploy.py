"""Kumush deploy (W6): .env tekshiruvi, PJSIP/dialplan shablonlari (faqat kiruvchi, Dial yo'q), umumiy serverdagi
to'qnashuvlar (Sun + Adamari), systemd unitlari, kumush_health o'rami, PostgreSQL skripti. Tarmoqsiz, haqiqiy
Asterisk/systemd/Postgres'siz — vaqtinchalik papkalar va soxta buyruqlar."""

import contextlib
import importlib.util
import io
import os
import re
import tempfile
import time
from pathlib import Path

import sun_health
from sunop.asterisk_conf import render_extensions as sun_render_extensions
from sunop.asterisk_conf import render_pjsip as sun_render_pjsip

ROOT = Path(__file__).resolve().parent.parent
KDIR = ROOT / "deploy" / "kumush"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"kumush_deploy_{name}", KDIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


KC = _load("kumush_conf")
KH = _load("kumush_health")
KA = _load("kumush_alert")

BASE = {
    "ALERT_TG_TOKEN": "sinov_token", "ALERT_TG_CHAT": "-100123", "B2B_TG_TOKEN": "t", "B2B_TG_CHAT": "1",
    "VOICELAB_API_KEY": "vlk_sinov", "DASHBOARD_USER": "admin", "DASHBOARD_PAROL_HASH": "scrypt$x",
    "KUMUSH_BACKUP_AGE_RECIPIENT": "age1" + "q" * 58,
}
SIP = dict(BASE, SIP_IN_SERVER="10.20.30.40:5060", SIP_IN_USER="5000808", SIP_IN_PASS="ab;cd")
FORBIDDEN_APPS = ("Dial", "Originate", "System", "TrySystem", "Queue", "Page", "ChanSpy", "ExtenSpy", "Pickup",
                  "Followme", "DISA", "Transfer", "BlindTransfer", "Bridge", "Stasis", "AGI", "EAGI")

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

[bot]
exten => s,1,Answer()
 same => n,AudioSocket(${UUID},127.0.0.1:9092)
"""
SUN_ENV = {"SIP_IN_SERVER": "sunhitech.utel.uz", "SIP_IN_USER": "101", "SIP_IN_PASS": "p1", "BRIDGE_PORT": "9093"}


def _shared_etc(extra_pjsip: str = "", extra_ext: str = "", transport: bool = True) -> Path:
    """Umumiy server: Adamari asosiy fayllari + Sun'ning include qilingan fayllari (Sun generatori bilan)."""
    d = Path(tempfile.mkdtemp(prefix="kumush_etc_"))
    pj = ADAMARI_PJSIP if transport else ADAMARI_PJSIP.replace("[transport-udp]", "[transport-boshqa]")
    (d / "pjsip.conf").write_text(pj + "\n#include pjsip_sun.conf\n" + extra_pjsip, encoding="utf-8")
    (d / "extensions.conf").write_text(ADAMARI_EXT + "\n#include extensions_sun.conf\n" + extra_ext, encoding="utf-8")
    (d / "pjsip_sun.conf").write_text(sun_render_pjsip(SUN_ENV, with_transport=False), encoding="utf-8")
    (d / "extensions_sun.conf").write_text(sun_render_extensions(SUN_ENV), encoding="utf-8")
    return d


def _sections(text: str) -> list[tuple[str, dict]]:
    return [(s["name"], dict(s["opts"])) for s in KC.parse_sections(text)]


def _contexts(text: str) -> dict[str, list[str]]:
    """dialplan: kontekst -> faol (izohsiz) qatorlar."""
    ctx: dict[str, list[str]] = {}
    cur = None
    for line in KC.active_lines(text):
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1]
            ctx[cur] = []
        elif cur:
            ctx[cur].append(line)
    return ctx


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


# ─────────────────────────── .env ───────────────────────────

def test_env_parse_va_takror():
    env, dups = KC.parse_env('A=1\r\nexport B="x y"\nC=z # izoh\nD=\'q#w\'\n# E=5\nA=2\nF=a#b\n')
    assert env["A"] == "2" and env["B"] == "x y" and env["C"] == "z" and env["D"] == "q#w" and env["F"] == "a#b"
    assert "E" not in env and dups == ["A"]
    err, _, _ = KC.validate(env, dups)
    assert any("A bir necha marta" in e for e in err)


def test_validate_namuna_va_xatolar():
    err, warn, info = KC.validate(dict(SIP), [])
    assert err == [], err
    assert any("SIP" not in i for i in info)

    def errs(**kw):
        return KC.validate(dict(SIP, **kw), [])[0]

    assert any("ALERT_TG" in e for e in errs(ALERT_TG_TOKEN=""))           # POYDEVOR oltin qoida 3
    assert any("ALERT_TG" in e for e in errs(ALERT_TG_CHAT=""))
    assert any("KIRUVCHI" in e for e in errs(DIALER_YOQIQ="1"))
    assert any("9093" in e and "Sun" in e for e in errs(BRIDGE_PORT="9093"))
    assert any("Adamari" in e for e in errs(BRIDGE_PORT="9092"))
    assert any("bir xil" in e for e in errs(DASHBOARD_PORT="9095"))
    assert any("127.0.0.1" in e for e in errs(DASHBOARD_HOST="0.0.0.0"))
    assert any("DATA_DIR= bo'sh" in e for e in errs(DATA_DIR=""))        # "" standartni bekor qiladi
    assert any("DATA_DIR" in e for e in errs(DATA_DIR="/var/lib/boshqa"))
    assert KC.validate(dict(SIP, DATA_DIR="/opt/kumushnur/data"), [])[0] == []
    assert any("calls_kumush" in e for e in errs(CALLS_DIR="/var/lib/asterisk/calls_sun"))
    assert any("FreePhone" in e for e in errs(SIP_IN_SERVER="vos.uztelecom.uz"))
    assert any("SIP_USUL" in e for e in errs(SIP_USUL="tcp"))
    assert any("SIP_IN_PASS" in e for e in errs(SIP_IN_PASS="a\\b"))
    assert any("SIP_IN_PASS" in e for e in errs(SIP_IN_PASS=""))
    assert KC.validate(dict(SIP, SIP_USUL="ip", SIP_IN_PASS=""), [])[0] == []   # IP-auth: parolsiz
    assert any("DRAIN" in e for e in errs(DRAIN_TOTAL_SECS="250"))
    assert any("lokal" in e for e in errs(DATABASE_URL="postgresql://kumush_app:" + "a" * 20 + "@10.0.0.5/kumush_nur"))
    assert any("kumush_app" in e for e in errs(DATABASE_URL="postgresql://postgres:" + "a" * 20 + "@127.0.0.1/kumush_nur"))
    assert KC.validate(dict(SIP, DATABASE_URL="postgresql://kumush_app:" + "a1" * 12 + "@127.0.0.1:5432/kumush_nur"),
                       [])[0] == []
    assert any("age1" in e for e in errs(KUMUSH_BACKUP_AGE_RECIPIENT="age1xyz"))
    # shifrsiz zaxira — xato (transkript va raqamlar); faqat ongli KUMUSH_BACKUP_SHIFRSIZ=1 bilan ogohlantirish
    assert any("KUMUSH_BACKUP_AGE_RECIPIENT" in e for e in errs(KUMUSH_BACKUP_AGE_RECIPIENT=""))
    e2, w2, _ = KC.validate(dict(SIP, KUMUSH_BACKUP_AGE_RECIPIENT="", KUMUSH_BACKUP_SHIFRSIZ="1"), [])
    assert e2 == [] and any("SHIFRLANMAYDI" in w for w in w2), (e2, w2)
    # Telegram tokeni URL ichida — faqat https
    assert any("TG_API_URL" in e for e in errs(TG_API_URL="http://api.telegram.org"))
    assert errs(TG_API_URL="https://api.telegram.org") == []
    assert any("SIP_BYE_AUTH" in e for e in errs(SIP_BYE_AUTH="ha"))
    assert any("SIP_BYE_AUTH" in e for e in errs(SIP_USUL="ip", SIP_IN_PASS="", SIP_BYE_AUTH="1"))
    assert any("ox-sys" in e for e in errs(OX_BASE_URL="http://kumush.example.com"))
    # SIP varaqasi hali yo'q — xato emas, Asterisk bosqichi o'tkaziladi
    assert KC.validate(dict(BASE), [])[0] == []


def test_qiymat_sirni_chiqarmaydi():
    d = Path(tempfile.mkdtemp())
    (d / ".env").write_text("ALERT_TG_TOKEN=juda_maxfiy\nSIP_IN_PASS=maxfiy_parol\nBRIDGE_PORT=9095\n", encoding="utf-8")
    for key in ("ALERT_TG_TOKEN", "SIP_IN_PASS", "DATABASE_URL", "OX_API_TOKEN", "DASHBOARD_PAROL_HASH", "B2B_TG_CHAT",
                "VOICELAB_API_KEY", "KUMUSH_BACKUP_AGE_RECIPIENT"):
        assert KC.is_secret(key), key
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            assert KC.main(["qiymat", "--env", str(d / ".env"), key]) == 2
        assert "maxfiy" not in out.getvalue() and "juda_maxfiy" not in err.getvalue() + out.getvalue()
    for key in ("BRIDGE_PORT", "CALLS_DIR", "SIP_USUL", "OX_EXCEL_DIR", "KUMUSH_BACKUP_KEEP_DAYS", "DASHBOARD_PORT"):
        assert not KC.is_secret(key), key
    assert KC.main(["bormi", "--env", str(d / ".env"), "SIP_IN_PASS"]) == 0
    assert KC.main(["bormi", "--env", str(d / ".env"), "B2B_TG_TOKEN"]) == 1


# ─────────────────────────── PJSIP ───────────────────────────

def test_pjsip_registratsiya_varianti():
    t = KC.render_pjsip(dict(SIP))
    act = KC.active_lines(t)
    secs = _sections(t)
    names = {n for n, _ in secs}
    assert names == {"kumush-in", "kumush-in-auth", "kumush-in-identify"}
    types = [o.get("type") for _, o in secs]
    assert types.count("registration") == 1 and "transport" not in types     # transport yaratilmaydi
    reg = next(o for n, o in secs if o.get("type") == "registration")
    for k, v in {"expiration": "300", "retry_interval": "30", "auth_rejection_permanent": "no", "line": "yes",
                 "endpoint": "kumush-in", "server_uri": "sip:10.20.30.40:5060", "client_uri": "sip:5000808@10.20.30.40",
                 "transport": "transport-udp", "max_retries": "10000"}.items():
        assert reg.get(k) == v, (k, reg.get(k))
    ep = next(o for n, o in secs if o.get("type") == "endpoint")
    for k, v in {"context": "kumush-kiruvchi", "allow": "alaw,ulaw", "disallow": "all", "dtmf_mode": "rfc4733",
                 "direct_media": "no", "rtp_symmetric": "yes", "rewrite_contact": "yes", "from_user": "5000808",
                 "from_domain": "10.20.30.40", "allow_transfer": "no", "rtp_timeout": "30",
                 "identify_by": "ip"}.items():
        assert ep.get(k) == v, (k, ep.get(k))
    # faqat kiruvchi — trunk darajasida: aor (contact) yo'q, endpoint outbound_auth standartda yo'q
    assert "aor" not in types and "aors" not in ep and "outbound_auth" not in ep, (types, ep)
    assert ";BYE; outbound_auth=kumush-in-auth" in t
    ep_bye = next(o for n, o in _sections(KC.render_pjsip(dict(SIP, SIP_BYE_AUTH="1"))) if o.get("type") == "endpoint")
    assert ep_bye["outbound_auth"] == "kumush-in-auth" and ep_bye["identify_by"] == "ip"
    ident = next(o for n, o in secs if o.get("type") == "identify")
    assert ident == {"type": "identify", "endpoint": "kumush-in", "match": "10.20.30.40"}
    assert "password=ab\\;cd" in t and "password=ab;cd" in act              # ';' izoh emas: Asterisk "ab;cd" ko'radi
    assert "{{" not in t and "}}" not in t
    # IP-auth varianti izoh sifatida faylda turadi
    assert ";IP; type=identify" in t and ";IP; [kumush-in]" in t
    masked = KC.render_pjsip(dict(SIP), mask=True)
    assert "ab;cd" not in masked and "ab\\;cd" not in masked and "password=******" in masked


def test_pjsip_ip_auth_varianti():
    t = KC.render_pjsip(dict(SIP, SIP_USUL="ip", SIP_IN_PASS="", SIP_MATCH="10.20.30.40, 10.20.30.0/28"))
    secs = _sections(t)
    types = [o.get("type") for _, o in secs]
    assert "registration" not in types and "auth" not in types
    assert types.count("endpoint") == 1 and types.count("aor") == 0 and types.count("identify") == 1
    ep = next(o for n, o in secs if o.get("type") == "endpoint")
    assert "outbound_auth" not in ep and ep["context"] == "kumush-kiruvchi" and ep["from_user"] == "5000808"
    assert ep["identify_by"] == "ip" and "aors" not in ep
    assert next(o for n, o in secs if o.get("type") == "identify")["match"] == "10.20.30.40,10.20.30.0/28"
    assert ";(reg) type=registration" in t                                   # reg varianti izohga aylandi


def test_pjsip_identify_ochirilishi():
    secs = _sections(KC.render_pjsip(dict(SIP), identify=False))
    assert "identify" not in [o.get("type") for _, o in secs]
    assert [o.get("type") for _, o in secs].count("registration") == 1


def test_shablon_himoyasi():
    try:
        KC.render_template("x={{YOQ}}", {})
        raise AssertionError("noma'lum o'rinbosar o'tib ketdi")
    except ValueError:
        pass
    try:
        KC.render_template("x={{A}}", {"A": "1\n[yomon]"})
        raise AssertionError("yangi qator o'tib ketdi")
    except ValueError:
        pass


# ─────────────────────────── dialplan ───────────────────────────

def test_dialplan_faqat_kiruvchi():
    t = KC.render_extensions(dict(SIP))
    ctx = _contexts(t)
    assert set(ctx) == {"kumush-kiruvchi", "kumush-bot"}
    joined = "\n".join(ctx["kumush-kiruvchi"])
    assert "exten => _X.,1," in joined and "exten => s,1," in joined and "exten => _+X.,1," in joined
    for lines in ctx.values():
        for line in lines:
            assert not line.lower().startswith("include"), line
            for app in FORBIDDEN_APPS:
                assert not re.search(rf"(^|[,=>\s]){app}\(", line, re.I), (app, line)
            for m in re.finditer(r"Goto\(([^,)]+)", line):
                assert m.group(1) == "kumush-bot", line
    bot = "\n".join(ctx["kumush-bot"])
    assert "AudioSocket(${CALL_UUID},127.0.0.1:9095)" in bot
    assert "Set(FILE(/var/lib/asterisk/calls_kumush/${CALL_UUID})=in|${FILTER(0-9+,${CALLERID(num)})}||)" in bot
    assert "exten => h,1,ExecIf($[\"${CALL_UUID}\" != \"\"]?Set(FILE(/var/lib/asterisk/calls_kumush/${CALL_UUID}.cause)" \
           "=${HANGUPCAUSE}))" in bot
    # Sun'ning sinalgan naqshi bilan bir xil (faqat papka va port boshqa)
    sun = sun_render_extensions({"BRIDGE_PORT": "9095", "CALLS_DIR": "/var/lib/asterisk/calls_kumush"})
    for piece in ("=in|${FILTER(0-9+,${CALLERID(num)})}||)", "${SHELL(cat /proc/sys/kernel/random/uuid | tr -d '\\n')}",
                  ".cause)=${HANGUPCAUSE}))"):
        assert piece in sun and piece in t, piece
    # birinchi qo'ng'iroqlar logi: EXTEN, To, CALLERID (oxirgi 4 xona yashirin)
    assert "Log(NOTICE,KUMUSH kiruvchi: EXTEN=${KUMUSH_DID} To=${PJSIP_HEADER(read,To)} CALLERID=${CALLERID(num):0:-4}****" \
           in bot
    off = _contexts(KC.render_extensions(dict(SIP, SIP_LOG_BIRINCHI="0")))
    assert not any("Log(" in x for x in off["kumush-bot"])
    other = KC.render_extensions(dict(SIP, BRIDGE_PORT="9195"))
    assert "127.0.0.1:9195" in other and "9095" not in other


def _extenlar(lines: list[str]) -> dict[str, list[str]]:
    """kontekst qatorlari -> extension: ilovalar ketma-ketligi ("exten => X,1,App" va "same => n,App")."""
    out: dict[str, list[str]] = {}
    cur = None
    for line in lines:
        m = re.match(r"exten\s*=>\s*([^,]+),[^,]+,(.*)$", line)
        if m:
            cur = m.group(1)
            out[cur] = [m.group(2)]
        elif cur and (m := re.match(r"same\s*=>\s*n,(.*)$", line)):
            out[cur].append(m.group(1))
    return out


def test_dialplan_bir_vaqtdagi_chegara():
    """KUMUSH_MAX_CALLS (standart 10): kanal guruhga qo'shilib sanaladi — Answer va AudioSocket'dan OLDIN. Oshgani
    botga ulanmaydi: guruhdan chiqadi, raqami CALLS_DIR/band-* fayliga (murojaat uchun), "band" iborasi (fayl yo'q
    bo'lsa band signali), go'shak. Dial/AudioSocket yo'q; .cause fayli yozilmaydi (CALL_UUID yo'q)."""
    ext = _extenlar(_contexts(KC.render_extensions(dict(SIP)))["kumush-bot"])
    s = ext["s"]
    grp = s.index("Set(GROUP(kumush)=kiruvchi)")
    chk = s.index("GotoIf($[${GROUP_COUNT(kiruvchi@kumush)} > 10]?band,1)")
    ans = s.index("Answer()")
    aso = next(i for i, x in enumerate(s) if x.startswith("AudioSocket("))
    assert grp < chk < ans < aso, s
    band = ext["band"]
    assert band[0] == "Set(GROUP(kumush)=)" and band[-1] == "Hangup()", band          # ibora paytida joy egallamaydi
    assert ("Set(FILE(/var/lib/asterisk/calls_kumush/band-${UNIQUEID})=band|${FILTER(0-9+,${CALLERID(num)})}||${EPOCH})"
            in band), band
    play = band.index("Playback(kumush/band)")
    assert band.index("Answer()") < play and band[play + 1] ==         'ExecIf($["${PLAYBACKSTATUS}" != "SUCCESS"]?Busy(3))', band
    assert not any(x.startswith(("AudioSocket", "Dial", "Goto(", "Log(")) or "CALL_UUID" in x for x in band), band
    # fayl formati bot tahlilchisiga mos (audiosocket.parse_call_info): raqam 2-maydonda
    from sunop.audiosocket import parse_call_info
    assert parse_call_info("band|998901234567||1760000000").phone == "998901234567"
    # .env qiymati dialplan'ga; noto'g'ri qiymat — validate xatosi va render ValueError
    ext25 = _extenlar(_contexts(KC.render_extensions(dict(SIP, KUMUSH_MAX_CALLS="25")))["kumush-bot"])
    assert "GotoIf($[${GROUP_COUNT(kiruvchi@kumush)} > 25]?band,1)" in ext25["s"]
    assert KC.max_calls({}) == 10 and KC.max_calls({"KUMUSH_MAX_CALLS": "200"}) == 200
    for bad in ("0", "201", "abc", "-5", "1e3", "10;Dial(PJSIP/1)", "7.5"):
        env = dict(SIP, KUMUSH_MAX_CALLS=bad)
        try:
            KC.render_extensions(env)
            raise AssertionError(f"noto'g'ri KUMUSH_MAX_CALLS o'tib ketdi: {bad!r}")
        except ValueError:
            pass
        assert any("KUMUSH_MAX_CALLS" in e for e in KC.validate(env, [])[0]), bad
    assert not any("KUMUSH_MAX_CALLS" in e for e in KC.validate(dict(SIP), [])[0])
    env, _ = KC.load_env(ROOT / ".env.example")
    assert env.get("KUMUSH_MAX_CALLS") == "10"


# ─────────────────────────── umumiy server ───────────────────────────

def test_umumiy_server_toqnashuvsiz():
    etc = _shared_etc()
    r = KC.check_asterisk(dict(SIP), etc)
    assert r["errors"] == [] and r["transport"] and r["identify"], r
    names = sorted(p.name for p in KC.foreign_files(etc, "pjsip"))
    assert names == ["pjsip.conf", "pjsip_sun.conf"]
    # Kumush fayllari keyin qo'shilsa ham "begona" hisoblanmaydi
    (etc / "pjsip_kumush.conf").write_text(KC.render_pjsip(dict(SIP)), encoding="utf-8")
    (etc / "extensions_kumush.conf").write_text(KC.render_extensions(dict(SIP)), encoding="utf-8")
    assert KC.check_asterisk(dict(SIP), etc)["errors"] == []


def test_umumiy_softswitch_identify_ochadi():
    env = dict(SIP, SIP_IN_SERVER="195.158.1.1")              # Adamari identify qilgan IP
    r = KC.check_asterisk(env, _shared_etc())
    assert r["errors"] == [] and r["identify"] is False and any("identify" in w for w in r["warnings"])
    r = KC.check_asterisk(dict(SIP, SIP_MATCH="cc233.utel.uz"), _shared_etc())   # Adamari server_uri hosti
    assert r["identify"] is False
    r = KC.check_asterisk(dict(env, SIP_USUL="ip", SIP_IN_PASS=""), _shared_etc())
    assert any("IP-auth" in e for e in r["errors"])


def test_ikki_joyda_registratsiya_va_port_kontekst():
    r = KC.check_asterisk(dict(SIP, SIP_IN_SERVER="sunhitech.utel.uz", SIP_IN_USER="101"), _shared_etc())
    assert any("ikki joyda" in e for e in r["errors"]), r
    r = KC.check_asterisk(dict(SIP), _shared_etc(extra_ext="\n[yomon]\nexten => s,1,AudioSocket(${U},127.0.0.1:9095)\n"))
    assert any("9095" in e for e in r["errors"])
    r = KC.check_asterisk(dict(SIP), _shared_etc(extra_ext="\n[globals]\nBOT_PORT=9095\n"))
    assert any("9095" in e for e in r["errors"])
    r = KC.check_asterisk(dict(SIP), _shared_etc(extra_pjsip="\n[kumush-in]\ntype=endpoint\n"))
    assert any("kumush-" in e for e in r["errors"])
    # boshqa dialplan / trunk Kumush liniyasidan chiquvchi qo'ng'iroq qila olmasin
    for ext in ("\n[sotuv]\nexten => _X.,1,Dial(PJSIP/${EXTEN}@kumush-in)\n",
                "\n[sotuv]\nexten => _X.,1,Dial(PJSIP/kumush-in/sip:${EXTEN}@10.20.30.40)\n",
                "\n[sotuv]\nexten => s,1,Goto(kumush-bot,s,1)\n"):
        r = KC.check_asterisk(dict(SIP), _shared_etc(extra_ext=ext))
        assert any("havola" in e for e in r["errors"]), (ext, r)
    r = KC.check_asterisk(dict(SIP), _shared_etc(extra_pjsip="\n[x-identify]\ntype=identify\nendpoint=kumush-in\n"))
    assert any("havola" in e for e in r["errors"]), r
    r = KC.check_asterisk(dict(SIP), _shared_etc(extra_ext="\n[kumush-kiruvchi]\nexten => s,1,Dial(PJSIP/1)\n"))
    assert any("kontekst" in e for e in r["errors"])
    r = KC.check_asterisk(dict(SIP), _shared_etc(transport=False))
    assert any("transport" in e for e in r["errors"])
    assert KC.check_asterisk(dict(SIP, SIP_TRANSPORT="transport-boshqa"), _shared_etc(transport=False))["errors"] == []
    # Sun dialplan'idagi 9093 va Adamari'ning 9092 — biznikiga to'qnashmaydi
    assert KC.check_asterisk(dict(SIP), _shared_etc())["errors"] == []


def test_boshqa_env_lar():
    d = Path(tempfile.mkdtemp())
    (d / "sun.env").write_text("BRIDGE_PORT=9093\nSIP_IN_USER=101\nSIP_IN_SERVER=sunhitech.utel.uz\n", encoding="utf-8")
    (d / "yomon.env").write_text("BRIDGE_PORT=9095\nCALLS_DIR=/var/lib/asterisk/calls_kumush\n", encoding="utf-8")
    assert KC.check_other_envs(dict(SIP), [str(d / "sun.env")]) == []
    e = KC.check_other_envs(dict(SIP), [str(d / "yomon.env")])
    assert any("BRIDGE_PORT" in x for x in e) and any("CALLS_DIR" in x for x in e)
    e = KC.check_other_envs(dict(SIP, SIP_IN_USER="101", SIP_IN_SERVER="sunhitech.utel.uz"), [str(d / "sun.env")])
    assert any("SIP akkaunt" in x for x in e)
    assert KC.check_other_envs(dict(SIP), [str(d / "yoq.env")]) == []


# ─────────────────────────── fayllar va PostgreSQL ───────────────────────────

def test_fayl_yozish_va_db_parol():
    d = Path(tempfile.mkdtemp())
    f = d / "pjsip_kumush.conf"
    assert KC.write_file(f, "a\n", 0o400) is True
    assert KC.write_file(f, "a\n", 0o400) is False
    if hasattr(os, "fchmod"):
        assert (f.stat().st_mode & 0o777) == 0o400
    envf = d / ".env"
    envf.write_text("ALERT_TG_TOKEN=x\nDATABASE_URL=postgresql://<user>:<PAROL>@127.0.0.1:5432/kumush_nur\nB=1\n",
                    encoding="utf-8")
    pre = d / "prelude.sql"
    assert "dry-run" in KC.db_prepare(envf, pre, dry=True) and not pre.exists()
    assert "<PAROL>" in envf.read_text(encoding="utf-8")
    msg = KC.db_prepare(envf, pre)
    text = envf.read_text(encoding="utf-8")
    m = re.search(r"^DATABASE_URL=postgresql://kumush_app:([0-9a-f]{48})@127\.0\.0\.1:5432/kumush_nur$", text, re.M)
    assert m and m.group(1) not in msg and text.count("DATABASE_URL=") == 1 and "B=1" in text
    assert pre.read_text(encoding="utf-8") == f"\\set kumush_parol '{m.group(1)}'\n"
    KC.db_prepare(envf, pre)                                   # ikkinchi marta: o'sha parol
    assert m.group(1) in envf.read_text(encoding="utf-8")
    envf.write_text("DATABASE_URL=postgresql://kumush_app:qisqa@127.0.0.1/kumush_nur\n", encoding="utf-8")
    try:
        KC.db_prepare(envf, pre)
        raise AssertionError("qisqa parol o'tib ketdi")
    except ValueError:
        pass


def test_postgres_setup_sql():
    sql = (KDIR / "postgres_setup.sql").read_text(encoding="utf-8")
    assert "NOSUPERUSER" in sql and "NOCREATEROLE" in sql and "NOCREATEDB" in sql
    assert ":'kumush_parol'" in sql and "\\unset kumush_parol" in sql
    assert not re.search(r"PASSWORD\s+'", sql)                 # parol faylda yo'q
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in sql
    assert "\\ir ../../sql/001_katalog.sql" in sql and "SET ROLE kumush_app" in sql
    assert (ROOT / "sql" / "001_katalog.sql").exists()          # \ir manzili haqiqiy faylga
    # W3 ning migratsiya jadvali bilan bir xil belgi (oxsync/db.py SCHEMA_VERSION)
    assert "schema_migrations WHERE version = '001_katalog'" in sql
    assert "REVOKE ALL ON DATABASE kumush_nur FROM PUBLIC" in sql
    assert "log_statement = 'none'" in sql


# ─────────────────────────── systemd ───────────────────────────

def test_systemd_unitlar():
    sd = KDIR / "systemd"
    files = sorted(p.name for p in sd.iterdir())
    assert all(f.startswith("kumush-") for f in files)
    for f in files:
        if f.endswith(".timer"):
            assert (sd / f.replace(".timer", ".service")).exists(), f
            u = _unit(sd / f)
            assert u.get("Timer.OnCalendar") and "Timer.OnBootSec" not in u and "Timer.OnUnitActiveSec" not in u, f
        text = (sd / f).read_text(encoding="utf-8")
        for line in text.splitlines():
            if not line.startswith("InaccessiblePaths"):
                assert "/opt/sunhightech" not in line and "sunop" not in line and "sun-operator" not in line, (f, line)
        u = _unit(sd / f)
        if f.endswith(".service") and "Service.User" in u:
            assert u["Service.User"] == ["kumush"] and u["Service.Group"] == ["kumush"], f
    # install.sh dagi ro'yxat fayllar bilan bir xil
    sh = (KDIR / "install.sh").read_text(encoding="utf-8")
    listed = set(re.findall(r"kumush-[a-z@-]+\.(?:service|timer)", sh.split("UNITS=(", 1)[1].split(")", 1)[0]))
    assert listed == set(files), listed ^ set(files)

    op = _unit(sd / "kumush-operator.service")
    assert op["Service.ExecStart"] == ["/opt/kumushnur/venv/bin/python sun_operator.py --sip --host 127.0.0.1"]
    assert op["Service.Restart"] == ["always"] and int(op["Service.OOMScoreAdjust"][0]) < 0
    env, _ = KC.load_env(ROOT / ".env.example")
    assert int(op["Service.TimeoutStopSec"][0]) >= float(KC.get(env, "DRAIN_TOTAL_SECS")) + 40
    assert "-/var/lib/asterisk/calls_kumush" in op["Service.ReadWritePaths"][0]
    assert op["Service.NoNewPrivileges"] == ["yes"] and op["Service.ProtectSystem"] == ["strict"]

    sync = _unit(sd / "kumush-sync.service")
    assert sync["Service.ExecStart"] == ["/opt/kumushnur/venv/bin/python sync_ox.py --source api"]
    assert sync["Service.Type"] == ["oneshot"] and sync["Unit.OnFailure"] == ["kumush-alert@%n.service"]
    st = _unit(sd / "kumush-sync.timer")
    assert st["Timer.OnCalendar"] == ["*-*-* *:00/30:00"] and st["Timer.Persistent"] == ["true"]
    assert _unit(sd / "kumush-specs.timer")["Timer.OnCalendar"] == ["*-*-* 03:00:00 Asia/Tashkent"]
    # specs_run.py da kichik buyruq majburiy (argparse required=True): "yigish" — davriy yig'ish
    assert _unit(sd / "kumush-specs.service")["Service.ExecStart"] == ["/opt/kumushnur/venv/bin/python specs_run.py yigish"]
    assert _unit(sd / "kumush-specs.service")["Unit.OnFailure"] == ["kumush-alert@%n.service"]
    assert _unit(sd / "kumush-backup.service")["Unit.OnFailure"] == ["kumush-alert@%n.service"]
    assert _unit(sd / "kumush-backup.timer")["Timer.Persistent"] == ["true"]
    hl = _unit(sd / "kumush-health.service")
    assert "Service.NoNewPrivileges" not in hl                 # sudo (restart) ishlashi uchun
    assert hl["Service.ExecStart"] == ["/opt/kumushnur/venv/bin/python /opt/kumushnur/deploy/kumush/kumush_health.py"]
    assert "Unit.OnFailure" not in _unit(sd / "kumush-alert@.service")
    dash = _unit(sd / "kumush-dashboard.service")
    assert "DASHBOARD_HOST=127.0.0.1" in dash["Service.Environment"]


def test_skriptlar_xavfsizligi():
    sh = (KDIR / "install.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in sh and "--dry-run" in sh
    assert "has ALERT_TG_TOKEN" in sh and "has ALERT_TG_CHAT" in sh
    code = [ln for ln in sh.splitlines() if not ln.lstrip().startswith("#")]
    assert not any(re.search(r"\bcat\s+\"?\$(ENVF|APP/\.env)", ln) for ln in code)     # .env ekranga chiqmaydi
    assert not any("restart asterisk" in ln for ln in code)
    assert sum('asterisk -rx "core reload"' in ln for ln in code) == 1                  # faqat --reload rejimida
    for name in ("kumush-watchdog.sh", "backup.sh"):
        text = (KDIR / name).read_text(encoding="utf-8")
        assert "set -euo pipefail" in text, name
        code = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
        assert not any(re.search(r"restart\s+asterisk", ln) for ln in code), name   # umumiy Asterisk restart yo'q
    bk = (KDIR / "backup.sh").read_text(encoding="utf-8")
    assert "age -r" in bk and "pg_dump -Fc" in bk and "mode=ro" in bk and "KEEP_DAYS" in bk
    tmpl = (KDIR / "asterisk" / "pjsip_kumush.conf.tmpl").read_text(encoding="utf-8")
    assert "BIR joyda" in tmpl                                 # bitta akkaunt — bitta registratsiya eslatmasi


def test_env_namuna():
    env, dups = KC.load_env(ROOT / ".env.example")
    assert dups == []
    for k, v in env.items():
        if KC.is_secret(k) and k not in ("OX_LOCATION_MAP",):
            assert v == "", f"namunada sir qiymati: {k}"
    for k in KC.NO_EMPTY:
        assert k not in env or env[k], f"namunada bo'sh {k}= (standartni bekor qiladi)"
    assert env["BRIDGE_PORT"] == "9095" and env["CALLS_DIR"] == "/var/lib/asterisk/calls_kumush"
    assert env["DASHBOARD_HOST"] == "127.0.0.1" and env["DASHBOARD_PORT"] == "8095" and env["DIALER_YOQIQ"] == "0"
    err, _, _ = KC.validate(dict(env, ALERT_TG_TOKEN="x", ALERT_TG_CHAT="1",
                                 KUMUSH_BACKUP_AGE_RECIPIENT="age1" + "q" * 58), [])
    assert err == [], err
    assert KC.validate(dict(env, ALERT_TG_TOKEN="x", ALERT_TG_CHAT="1"), [])[0], "age kaliti bo'sh — xato bo'lsin"
    # install.sh, backup.sh va kumush_conf o'qiydigan hamma kalit namunada bor (yoki izohda ko'rsatilgan)
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    keys = set(re.findall(r"\b(?:val|has) ([A-Z][A-Z0-9_]+)", (KDIR / "install.sh").read_text(encoding="utf-8")))
    keys |= set(re.findall(r"envget ([A-Z][A-Z0-9_]+)", (KDIR / "backup.sh").read_text(encoding="utf-8")))
    keys |= set(KC.DEFAULTS)
    for k in keys:
        assert re.search(rf"^#? ?{k}=", text, re.M), f"namunada yo'q: {k}"


# Kod o'qiydigan, lekin .env da sozlanmaydigan kalitlar: sinov rejimi, systemd beradigan va unit ichida qo'yiladiganlar
_ICHKI_KALITLAR = {"SUN_ENV_YUKLAMA", "MONITOR_EXIT_CODE", "MONITOR_EXIT_STATUS", "MONITOR_SERVICE_RESULT",
                   "KUMUSH_WATCHDOG_REG_FILE", "SUN_WATCHDOG_REG_FILE"}
_KALIT_RE = re.compile(r"(?<![\w.])(?:_s|_b|_i|_f|_p|_j|os\.getenv|getenv|os\.environ\.get|environ\.get|env\.get|"
                       r"_env_flag|s)\(\s*f?[\"']([A-Z][A-Z0-9_]{2,})[\"']")
_KALIT_RE2 = re.compile(r"(?<![\w.])(?:get|_env|_float|_int)\(\s*(?:env|e)\s*,\s*[\"']([A-Z][A-Z0-9_]{2,})[\"']")


def test_env_namuna_kod_oqiydigan_hamma_kalit():
    """KUMUSH integratsiya: bot (sunop), sync (oxsync, sync_ox), tarkib (specs), dashboard va deploy/kumush o'qiydigan
    HAR kalit yagona .env.example da bor (qiymat bilan yoki "# KALIT=standart" izohida). Sun'ning Kumush'da
    ishlatilmaydigan skriptlari (sun_wss, udp/ws sinov, sozlash_*) hisobga olinmaydi."""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    files = [p for d in ("sunop", "oxsync", "specs", "dashboard", "deploy/kumush") for p in (ROOT / d).rglob("*.py")]
    files += [ROOT / n for n in ("sun_operator.py", "sun_chat.py", "sun_health.py", "sync_ox.py", "specs_run.py",
                                 "dashboard_run.py")]
    keys: dict[str, str] = {}
    for p in files:
        src = p.read_text(encoding="utf-8")
        for m in list(_KALIT_RE.finditer(src)) + list(_KALIT_RE2.finditer(src)):
            keys.setdefault(m.group(1), p.name)
    keys.update({f"ODOO_{g}_{s}": "config.py" for g in ("BOSQICH", "JAMOA", "MASUL")
                 for s in ("B2C", "B2B", "B2G", "NOANIQ")})           # config.py da f-string bilan o'qiladi
    assert {"KATALOG_SNAPSHOT", "OX_PAGE_SIZE", "DASHBOARD_COOKIE_SECURE", "SPECS_KONTAKT"} <= set(keys), keys
    missing = sorted(f"{k} ({src})" for k, src in keys.items()
                     if k not in _ICHKI_KALITLAR and not re.search(rf"^#? ?{k}=", text, re.M))
    assert not missing, f".env.example da yo'q: {missing}"
    assert not (KDIR / "env.kumush.example").exists()                 # namuna bitta (ikkinchisi eskirib qolmasin)
    # install.sh kodni /opt/kumushnur ga ko'chirgach sinovlarni ishga tushiradi — namuna ham ko'chirilsin
    flt = (KDIR / "install.sh").read_text(encoding="utf-8").split("RSYNC_FILTER=(", 1)[1].split(")", 1)[0]
    assert flt.index("--include /.env.example") < flt.index("--exclude '/.env.*'"), flt


# ─────────────────────────── kumush_health va kumush_alert ───────────────────────────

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


def test_kumush_health_rejimi_va_tiklanishi():
    before = (sun_health.OPERATOR, sun_health.Health, sun_health.WATCHDOG_REG_FILE)
    with KH.kumush_rejimi():
        assert sun_health.OPERATOR == "kumush-operator" and sun_health.Health is KH.KumushHealth
        assert sun_health.WATCHDOG_REG_FILE.endswith("kumush-watchdog/registrations")
    assert (sun_health.OPERATOR, sun_health.Health, sun_health.WATCHDOG_REG_FILE) == before


def test_kumush_health_nomlar():
    calls = []

    def fake_run(cmd, timeout=15):
        calls.append(list(cmd))
        if cmd[:2] == ["systemctl", "is-active"]:
            return 0, "active\n"
        if cmd[:2] == ["systemctl", "is-enabled"]:
            return 0, "enabled\n"                              # sun-dialer ham "yoqilgan" bo'lsin
        if "NRestarts" in cmd:
            return 0, "2\n"
        return 0, ""

    with KH.kumush_rejimi(), _Patch(sun_health, run=fake_run):
        h = sun_health.Health(dry_run=False, allow_restart=True, now=1000.0)
        h.state = {"checks": {}}
        h.systemd = h.asterisk = True
        h.check_services()
        units = [c[-1] for c in calls if c[:2] in (["systemctl", "is-active"], ["systemctl", "is-enabled"])]
        assert "kumush-operator" in units and "asterisk" in units
        assert not any(u.startswith("sun-") for u in units), units      # Sun'ning dialer/wss iga qaramaydi
        calls.clear()
        h.restart_operator("sinov")
        assert any(c[-3:] == ["restart", "--no-block", "kumush-operator"] for c in calls), calls
        h.put("x", "crit", "journalctl -u sun-watchdog -n 20")
        assert h.results["x"]["text"] == "journalctl -u kumush-watchdog -n 20"
        h.put("y", "crit", "journalctl -u kumush-operator -n 50")
        assert h.results["y"]["text"] == "journalctl --namespace=kumush -u kumush-operator -n 50"
        old = dict(os.environ)
        try:
            os.environ.update({"SIP_IN_SERVER": "10.20.30.40", "SIP_IN_USER": "5000808", "SIP_USUL": "reg"})
            assert h.expected_registrations() == ["kumush-in"]
            os.environ["SIP_USUL"] = "ip"
            assert h.expected_registrations() == []
            os.environ["SIP_USUL"] = "reg"
            os.environ["SIP_IN_SERVER"] = ""
            assert h.expected_registrations() == []
        finally:
            os.environ.clear()
            os.environ.update(old)


def test_kumush_health_katalog():
    d = Path(tempfile.mkdtemp())
    snap = d / "katalog.json"
    with KH.kumush_rejimi():
        h = sun_health.Health(dry_run=True, allow_restart=False, now=time.time())
        h.state = {"checks": {}}
        h.systemd = True
        with _Patch(h, katalog_path=lambda: str(snap), svc_enabled=lambda unit: True):
            h.check_katalog()
            assert h.results["katalog"]["status"] == "warn" and "yo'q" in h.results["katalog"]["text"]
            snap.write_text("{}", encoding="utf-8")
            h.check_katalog()
            assert h.results["katalog"]["status"] == "ok"
            os.utime(snap, (time.time() - 5 * 3600, time.time() - 5 * 3600))
            h.check_katalog()
            assert h.results["katalog"]["status"] == "warn" and "eskirdi" in h.results["katalog"]["text"]
        with _Patch(h, svc_enabled=lambda unit: False):
            h.check_katalog()
            assert h.results["katalog"]["status"] == "ok"           # sinxron o'chiq — tekshirilmaydi


def test_kumush_alert_matni():
    t = KA.matn("kumush-sync.service", {"MONITOR_SERVICE_RESULT": "exit-code", "MONITOR_EXIT_STATUS": "1"})
    assert "kumush-sync.service" in t and "exit-code, 1" in t and "journalctl --namespace=kumush -u kumush-sync" in t
    assert "journalctl -u kumush-backup" in KA.matn("kumush-backup.service", {})       # backup — umumiy journal
    assert "OX" in t
    assert "kumush-?" in KA.matn("yomon; rm -rf /", {})
    assert "natija" not in KA.matn("kumush-backup.service", {})


# ─────────────────────────── tekshiruv tuzatishlari (TEKSHIRUV_NATIJALARI.md) ───────────────────────────

def test_zaxira_root_confused_deputy_emas():
    """backup.sh (root) kumush yoza oladigan .env ga ishonmaydi va kumush fayllarini KUMUSH sifatida o'qiydi: symlink
    bilan boshqa tenant sirlarini zaxiraga qo'shib yoki o'z age kalitini qo'yib bo'lmaydi; kalitsiz — zaxira yo'q."""
    bk = (KDIR / "backup.sh").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in bk.splitlines() if not ln.lstrip().startswith("#"))
    assert 'BENV="${KUMUSH_BACKUP_ENV:-/etc/kumushnur/backup.env}"' in code and 'DATA_DIR="$APP/data"' in code
    assert "envget DATA_DIR" not in code and 'cp -p "$ENVF"' not in code and 'cp -p "$SNAP"' not in code
    assert 'kumush cat "$ENVF"' in code and 'kumush cat "$KTMP"' in code and "kumush tar -C" in code
    assert "0 600" in code and "KUMUSH_BACKUP_SHIFRSIZ" in code and "exit 1" in code
    assert "tar -C \"$TMP\" -xf" not in code                  # root kumush tar'ini ochmaydi
    u = _unit(KDIR / "systemd" / "kumush-backup.service")
    assert u["Service.ProtectSystem"] == ["strict"] and u["Service.ProtectHome"] == ["yes"]
    assert u["Service.ReadWritePaths"] == ["/var/backups/kumushnur -/opt/kumushnur/data"]
    inacc = u["Service.InaccessiblePaths"][0]
    assert "-/opt/sunhightech" in inacc and "-/opt/adamari" in inacc and "-/etc/asterisk" in inacc
    sh = (KDIR / "install.sh").read_text(encoding="utf-8")
    assert "install -d -m 700 -o root -g root /var/backups/kumushnur /etc/kumushnur" in sh
    assert 'conf zaxira-env --env "$ENVF" --out /etc/kumushnur/backup.env' in sh
    # zaxira-env: faqat tekshirilgan uchta qiymat, sir yo'q
    t = KC.backup_env_text(dict(SIP))
    assert "KUMUSH_BACKUP_AGE_RECIPIENT=age1" in t and "KUMUSH_BACKUP_SHIFRSIZ=0" in t and "SIP_IN_PASS" not in t
    assert "ab;cd" not in t and "sinov_token" not in t
    try:
        KC.backup_env_text(dict(SIP, KUMUSH_BACKUP_AGE_RECIPIENT="age1yomon\nX=1"))
        raise AssertionError("noto'g'ri kalit o'tib ketdi")
    except ValueError:
        pass
    d = Path(tempfile.mkdtemp())
    (d / ".env").write_text("KUMUSH_BACKUP_AGE_RECIPIENT=age1" + "q" * 58 + "\nSIP_IN_PASS=maxfiy\n", encoding="utf-8")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert KC.main(["zaxira-env", "--env", str(d / ".env"), "--out", str(d / "backup.env")]) == 0
    assert "maxfiy" not in (d / "backup.env").read_text(encoding="utf-8") and "maxfiy" not in out.getvalue()


def test_journal_alohida_va_sandbox():
    """Bot logidagi raqam va suhbat — alohida journal (LogNamespace=kumush, 30 kun); bot o'z kodini va .env ni
    o'zgartira olmaydi; Asterisk spool/log hamma Kumush unitidan yashirin."""
    sd = KDIR / "systemd"
    for f in ("kumush-operator.service", "kumush-dashboard.service", "kumush-sync.service", "kumush-specs.service"):
        assert _unit(sd / f)["Service.LogNamespace"] == ["kumush"], f
    j = (KDIR / "journald@kumush.conf").read_text(encoding="utf-8")
    assert "MaxRetentionSec=30day" in j and "SystemMaxUse=500M" in j and "Storage=persistent" in j
    sh = (KDIR / "install.sh").read_text(encoding="utf-8")
    assert '"$KDIR/journald@kumush.conf" /etc/systemd/journald@kumush.conf' in sh
    assert "for g in adm systemd-journal" in sh and "asterisk.ctl" in sh and "/var/spool/asterisk/outgoing" in sh
    assert "journalctl --namespace=kumush -u kumush-operator" in sh
    op = _unit(sd / "kumush-operator.service")
    assert op["Service.ReadOnlyPaths"] == ["/opt/kumushnur"]
    rw = op["Service.ReadWritePaths"][0].split()
    assert "/opt/kumushnur" not in rw and "/opt/kumushnur/data" in rw and "/opt/kumushnur/tts_cache_voicelab" in rw
    assert "-/var/spool/asterisk" in op["Service.InaccessiblePaths"][0].split()
    assert "-/var/log/asterisk" in op["Service.InaccessiblePaths"][0].split()
    assert "PYTHONDONTWRITEBYTECODE=1" in op["Service.Environment"]
    # install.sh bot yozadigan har papkani yaratadi (aks holda unit ishga tushmaydi)
    for d in ("data", "timing_logs", "tts_cache_voicelab", "tts_cache_live"):
        assert f"/opt/kumushnur/{d}" in rw, d
    assert "for d in data timing_logs tts_cache_voicelab tts_cache_live; do" in sh
    assert _unit(sd / "kumush-dashboard.service")["Service.ReadWritePaths"] == ["/opt/kumushnur/data"]
    hl = _unit(sd / "kumush-health.service")["Service.InaccessiblePaths"][0].split()
    assert "-/var/spool/asterisk" in hl and "-/var/log/asterisk" in hl
    wd = _unit(sd / "kumush-watchdog.service")
    assert wd["Service.ProtectSystem"] == ["strict"] and wd["Service.RuntimeDirectory"] == ["kumush-watchdog"]
    assert wd["Service.RuntimeDirectoryPreserve"] == ["yes"]
    # rsync: manba huquqlari ko'chmaydi (sinov paytida ham kod boshqalarga yopiq)
    assert "RSYNC_CHMOD=(--chmod=Dg-w,o-rwx,Fg-w,o-rwx)" in sh and sh.count('"${RSYNC_CHMOD[@]}"') == 4


def test_postgres_scram():
    sql = (KDIR / "postgres_setup.sql").read_text(encoding="utf-8")
    assert sql.index("SET password_encryption = 'scram-sha-256'") < sql.index("CREATE ROLE kumush_app")
