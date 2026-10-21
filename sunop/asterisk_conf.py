"""
Asterisk sozlamalarini .env dan yaratish: pjsip_sun.conf (ikki SIP hisob) va extensions_sun.conf (dialplan).

Mavjud sozlama hech qachon o'chirilmaydi: pjsip.conf / extensions.conf ga faqat "#include" qatori qo'shiladi
(Adamari bor bo'lsa transport-udp uniki bo'ladi). Faqat butunlay izohdan iborat (namuna) fayl asos bilan yoziladi.

    python -m sunop.asterisk_conf --env .env --out /etc/asterisk      (deploy/sozla.sh chaqiradi)
    python -m sunop.asterisk_conf --env .env --print                  (faqat ko'rsatish, hech narsa yozmaydi)
    python -m sunop.asterisk_conf --modules /etc/asterisk/modules.conf (keraksiz modullarga noload, idempotent)

.env: SIP_IN_SERVER, SIP_IN_USER, SIP_IN_PASS (kiruvchi liniya) va ixtiyoriy SIP_OUT_SERVER, SIP_OUT_USER,
SIP_OUT_PASS (chiquvchi liniya alohida hisob bo'lsa; bo'lmasa ikkala yo'nalish bitta hisobdan), PUBLIC_IP (NAT).
"""

import argparse
import os
import shutil
import sys
from pathlib import Path

MARK = "; SUN-HIGHTECH AI operator"


def _clean(v) -> str:
    return (v or "").strip().strip('"').strip("'")


def _esc(v: str) -> str:
    """Asterisk .conf: ';' izoh boshlanishi — parolda bo'lsa '\\;' qilib yoziladi."""
    return v.replace(";", "\\;")


def _write_private(path: Path, text: str, mode: int = 0o640) -> None:
    """Parolli fayl birinchi baytidan yopiq bo'lsin (avval 0644 yaratib, keyin chmod emas)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        if hasattr(os, "fchmod"):                # Windows'da yo'q (u yerda Asterisk ham yo'q — faqat sinov)
            os.fchmod(fd, mode)
        os.write(fd, text.encode())
    finally:
        os.close(fd)


def lines_from_env(env: dict) -> list[dict]:
    """[{name, server, domain, user, password}] — 1 yoki 2 ta liniya."""
    def one(prefix: str, name: str) -> dict | None:
        server = _clean(env.get(f"{prefix}_SERVER")) or _clean(env.get("SIP_IN_SERVER"))
        user, pw = _clean(env.get(f"{prefix}_USER")), _clean(env.get(f"{prefix}_PASS"))
        if not (server and user and pw):
            return None
        return {"name": name, "server": server, "domain": server.split(":")[0], "user": user, "password": pw}

    lines = []
    inbound = one("SIP_IN", "sun-in")
    if inbound:
        lines.append(inbound)
    out = one("SIP_OUT", "sun-out")
    if out and (not inbound or out["user"] != inbound["user"] or out["server"] != inbound["server"]):
        lines.append(out)
    return lines


def render_pjsip(env: dict, with_transport: bool) -> str:
    lines = lines_from_env(env)
    if not lines:
        raise ValueError(".env da SIP_IN_SERVER, SIP_IN_USER, SIP_IN_PASS yo'q")
    # Provayder OPTIONS'ga javob bermasa kontakt "Unavailable" bo'lib, chiquvchi qo'ng'iroq ketmaydi — SIP_QUALIFY=0
    qualify = _clean(env.get("SIP_QUALIFY")) or "60"
    rtp_timeout = _clean(env.get("SIP_RTP_TIMEOUT")) or "30"
    rtp_timeout = rtp_timeout if rtp_timeout.isdigit() else "30"
    out = [f"{MARK} — SIP liniyalari. deploy/sozla.sh .env dan yaratadi, qo'lda o'zgartirmang.", ""]
    if with_transport:
        out += ["[transport-udp]", "type=transport", "protocol=udp", "bind=0.0.0.0:5060"]
        pub = _clean(env.get("PUBLIC_IP"))
        if pub:
            out += [f"external_media_address={pub}", f"external_signaling_address={pub}",
                    "local_net=10.0.0.0/8", "local_net=172.16.0.0/12", "local_net=192.168.0.0/16"]
        out.append("")
    for ln in lines:
        n = ln["name"]
        role = "kiruvchi" if n == "sun-in" else "chiquvchi"
        out += [
            f"; ── {role} liniya: {ln['user']}@{ln['server']} ──",
            f"[{n}]", "type=registration", "transport=transport-udp", f"outbound_auth={n}-auth",
            f"server_uri=sip:{ln['server']}", f"client_uri=sip:{ln['user']}@{ln['server']}",
            f"contact_user={ln['user']}", "expiration=300", "retry_interval=30", "forbidden_retry_interval=120",
            "max_retries=10000", "line=yes", f"endpoint={n}",
            # standart "yes": bitta auth rad etilsa — reload'gacha qayta urinmaydi; standart 0: fatal 4xx/5xx dan
            # keyin registratsiya butunlay to'xtaydi (POYDEVOR 2.2)
            "auth_rejection_permanent=no", "fatal_retry_interval=60", "",
            f"[{n}-auth]", "type=auth", "auth_type=userpass", f"username={_esc(ln['user'])}",
            f"password={_esc(ln['password'])}", "",
            f"[{n}]", "type=aor", f"contact=sip:{ln['server']}", f"qualify_frequency={qualify}", "",
            f"[{n}]", "type=endpoint", "transport=transport-udp",
            # Ikkala liniyaga kelgan qo'ng'iroq ham botga (chiquvchi hisobga kimdir qayta qo'ng'iroq qilsa ham)
            "context=sun-kiruvchi", "disallow=all", "allow=alaw,ulaw", f"outbound_auth={n}-auth", f"aors={n}",
            f"from_user={ln['user']}", f"from_domain={ln['domain']}", "direct_media=no", "rtp_symmetric=yes",
            "force_rport=yes", "rewrite_contact=yes", "dtmf_mode=rfc4733",
        ]
        if rtp_timeout != "0":
            # media o'lsa (provayder RTP yubormay qo'ysa) qo'ng'iroqni shuncha soniyada uzadi; aks holda bot
            # MAX_CALL_SECS gacha jimlikka gapirib turadi (POYDEVOR 3.1). SIP_RTP_TIMEOUT=0 — o'chiq
            out += ["; media o'lsa qo'ng'iroqni uzadi (SIP_RTP_TIMEOUT, 0 — o'chiq)", f"rtp_timeout={rtp_timeout}"]
        out.append("")
    return "\n".join(out)


def render_extensions(env: dict) -> str:
    port = _clean(env.get("BRIDGE_PORT")) or "9093"
    calls = _clean(env.get("CALLS_DIR")) or "/var/lib/asterisk/calls_sun"
    uuid_expr = "${SHELL(cat /proc/sys/kernel/random/uuid | tr -d '\\n')}"
    # Mijoz go'shakni qo'yganda Asterisk 0x00 HANGUP yubormaydi, faqat TCP'ni yopadi — bot sababni shu fayldan
    # o'qiydi (audiosocket.pop_hangup_cause): "", 0, 16 — oddiy yakun; boshqasi — liniya/provayder uzdi
    hangup = (f'exten => h,1,ExecIf($["${{CALL_UUID}}" != ""]?'
              f'Set(FILE({calls}/${{CALL_UUID}}.cause)=${{HANGUPCAUSE}}))')
    return f"""{MARK} — dialplan. deploy/sozla.sh yaratadi.

[sun-kiruvchi]
exten => s,1,Goto(sun-bot-kiruvchi,s,1)
exten => _.,1,Goto(sun-bot-kiruvchi,s,1)

[sun-bot-kiruvchi]
exten => s,1,NoOp(SUN kiruvchi: ${{CALLERID(num)}})
 same => n,Answer()
 same => n,Set(CALL_UUID={uuid_expr})
 ; raqam botga fayl orqali (FILTER — faqat raqamlar, shell injection bo'lmasin)
 same => n,Set(FILE({calls}/${{CALL_UUID}})=in|${{FILTER(0-9+,${{CALLERID(num)}})}}||)
 same => n,AudioSocket(${{CALL_UUID}},127.0.0.1:{port})
 same => n,Hangup()
{hangup}

; sun_dialer.py call-file'i: mijoz ko'targach shu yerga keladi (SUN_PHONE, SUN_LEAD, SUN_JOB — call-file Setvar)
[sun-chiquvchi]
exten => s,1,NoOp(SUN chiquvchi: ${{SUN_PHONE}} lid ${{SUN_LEAD}})
 same => n,Set(CALL_UUID={uuid_expr})
 same => n,Set(FILE({calls}/${{CALL_UUID}})=out|${{FILTER(0-9,${{SUN_PHONE}})}}|${{FILTER(0-9,${{SUN_LEAD}})}}|${{FILTER(0-9a-f,${{SUN_JOB}})}})
 same => n,AudioSocket(${{CALL_UUID}},127.0.0.1:{port})
 same => n,Hangup()
{hangup}
"""


def has_transport(text: str) -> bool:
    """Asosiy pjsip.conf da faol (izohsiz) UDP transport bormi (masalan Adamari'niki)."""
    in_section = False
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip()
        if line.startswith("["):
            in_section = line.startswith("[transport-udp]")
        elif in_section and line.replace(" ", "") == "type=transport":
            return True
    return False


def _ensure_include(path: Path, include: str, base: str) -> str:
    """Asosiy faylga #include qo'shadi. Fayl yo'q yoki bizniki bo'lmagan namuna bo'lsa — 'base' bilan yoziladi."""
    text = path.read_text() if path.exists() else ""
    line = f"#include {include}"
    if line in text:
        return "include bor"
    if base:
        if path.exists() and not (path.parent / (path.name + ".orig")).exists():
            shutil.copy(path, path.parent / (path.name + ".orig"))
        path.write_text(base + "\n" + line + "\n")
        return "yangidan yozildi (.orig zaxira)"
    path.write_text(text.rstrip("\n") + f"\n\n{MARK}\n{line}\n")
    return "include qo'shildi"


def _has_active(text: str) -> bool:
    """Faylda izohdan tashqari biror qator bormi (Ubuntu namunasi — hammasi izoh)."""
    return any(line.split(";", 1)[0].strip() for line in (text or "").splitlines())


# Keraksiz modullar (hujum yuzasi): chan_sip 5060 ga bog'lana olmasa ham yuklanadi, IAX2 [guest] parolsiz edi,
# pbx_lua/ael demo kontekstlari (POYDEVOR 2.3, 2.12)
NOLOAD_MODULES = (
    "chan_sip.so", "chan_iax2.so", "pbx_lua.so", "pbx_ael.so", "chan_motif.so", "chan_unistim.so", "res_xmpp.so",
    "app_voicemail_imap.so", "app_voicemail_odbc.so", "res_config_ldap.so", "cdr_radius.so", "cel_radius.so",
)


def _section_of(line: str) -> str | None:
    """'[modules]' -> 'modules' (izohsiz qism bo'yicha); bo'lim sarlavhasi bo'lmasa None."""
    s = line.split(";", 1)[0].strip()
    if s.startswith("[") and "]" in s:
        return s[1:s.index("]")].strip().lower()
    return None


def _noload_name(line: str) -> str | None:
    """'noload => chan_sip.so ; izoh' -> 'chan_sip.so'; boshqa qator — None."""
    s = line.split(";", 1)[0].strip()
    if not s.lower().startswith("noload"):
        return None
    rest = s[len("noload"):].lstrip()
    if rest.startswith("=>"):
        rest = rest[2:]
    elif rest.startswith("="):
        rest = rest[1:]
    else:
        return None
    return rest.strip() or None


def ensure_noload(path, modules=NOLOAD_MODULES) -> list[str]:
    """modules.conf: "noload => X" qatorlari [modules] bo'limiga, "autoload=" dan keyin (bo'lim bo'lmasa yaratiladi).
    Boshqa bo'limlarga (masalan fayl oxiridagi [global]) tushib qolgan nusxalar o'chiriladi — Asterisk ularni
    e'tiborsiz qoldiradi (POYDEVOR 2.3: setup_vps.sh xatosi). Takror ishga tushirish hech narsani o'zgartirmaydi.
    Qaytaradi: o'zgarishlar ro'yxati (bo'sh — fayl o'zgarmadi)."""
    path = Path(path)
    text = path.read_text() if path.exists() else ""
    lines = text.splitlines()
    wanted = list(dict.fromkeys(modules))
    changes: list[str] = []
    out: list[str] = []
    section = None
    present: set[str] = set()                    # [modules] ichida allaqachon bor
    for ln in lines:
        sec = _section_of(ln)
        if sec is not None:
            section = sec
            out.append(ln)
            continue
        name = _noload_name(ln)
        if name in wanted:
            if section != "modules":
                changes.append(f"[{section or '-'}] ostidan olib tashlandi: {name}")
                continue
            if name in present:                  # [modules] ichida takror
                changes.append(f"takror olib tashlandi: {name}")
                continue
            present.add(name)
        out.append(ln)
    missing = [m for m in wanted if m not in present]
    if missing:
        block = [f"noload => {m}" for m in missing]
        start = next((i for i, ln in enumerate(out) if _section_of(ln) == "modules"), None)
        if start is None:                        # [modules] yo'q — yaratiladi (autoload'siz Asterisk hech narsa yuklamaydi)
            while out and not out[-1].strip():
                out.pop()
            out += ([""] if out else []) + ["[modules]", "autoload=yes"] + block
        else:
            end = next((i for i in range(start + 1, len(out)) if _section_of(out[i]) is not None), len(out))
            at = next((i + 1 for i in range(start + 1, end)
                       if out[i].split(";", 1)[0].strip().replace(" ", "").lower().startswith("autoload=")), None)
            if at is None:                       # autoload yo'q — bo'limdagi oxirgi faol qatordan keyin
                at = start + 1
                for i in range(start + 1, end):
                    if out[i].split(";", 1)[0].strip():
                        at = i + 1
            out[at:at] = block
        changes += [f"qo'shildi: {m}" for m in missing]
    if changes:
        if path.exists() and not (path.parent / (path.name + ".orig")).exists():
            shutil.copy(path, path.parent / (path.name + ".orig"))
        path.write_text("\n".join(out) + "\n")   # mavjud fayl egasi/huquqi saqlanadi (O_TRUNC)
    return changes


def write_all(env: dict, out_dir: str) -> list[str]:
    """Hech qachon mavjud sozlamani o'chirmaydi: asosiy fayllarga faqat #include qo'shiladi. Faqat butunlay bo'sh
    (izohlardan iborat) fayl asosiy qism bilan yoziladi (zaxira .orig)."""
    out = Path(out_dir)
    report = []
    main_pjsip = out / "pjsip.conf"
    main_text = main_pjsip.read_text() if main_pjsip.exists() else ""
    shared = has_transport(main_text)            # Adamari (yoki boshqa tizim) transporti bor
    _write_private(out / "pjsip_sun.conf", render_pjsip(env, with_transport=not shared))
    report.append(f"pjsip_sun.conf: {len(lines_from_env(env))} liniya, "
                  f"transport: {'mavjud (umumiy)' if shared else 'bizniki'}")
    base_pjsip = "" if _has_active(main_text) else f"{MARK}\n[global]\ntype=global\nuser_agent=SunHightech\n"
    report.append("pjsip.conf: " + _ensure_include(main_pjsip, "pjsip_sun.conf", base_pjsip))
    (out / "extensions_sun.conf").write_text(render_extensions(env))
    main_ext = out / "extensions.conf"
    ext_text = main_ext.read_text() if main_ext.exists() else ""
    base_ext = "" if _has_active(ext_text) else f"{MARK}\n[general]\nstatic=yes\nwriteprotect=yes\n"
    report.append("extensions.conf: " + _ensure_include(main_ext, "extensions_sun.conf", base_ext))
    rtp = out / "rtp.conf"
    if not rtp.exists() or "rtpstart" not in rtp.read_text():
        rtp.write_text("[general]\nrtpstart=10000\nrtpend=20000\n")
        report.append("rtp.conf: 10000-20000")
    return report


def main():
    from dotenv import dotenv_values

    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default=".env")
    ap.add_argument("--out", default="/etc/asterisk")
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--modules", metavar="MODULES_CONF",
                    help="faqat modules.conf: keraksiz modullarga noload ([modules] bo'limida)")
    a = ap.parse_args()
    if a.modules:
        changes = ensure_noload(a.modules)
        for line in changes or ["o'zgarish yo'q (noload qatorlari joyida)"]:
            print(f"  modules.conf: {line}")
        return
    env = {k: v or "" for k, v in dotenv_values(a.env).items()}
    # SIP_IN_SERVER/USER (kalitsiz) sozlamalar.env'da bo'lishi mumkin (Claude yozadi) — .env yonidagi faylni
    # ham o'qiymiz, faqat bo'sh bo'lmagan qiymatlar bilan to'ldiramiz (.env dagi qiymat, agar bo'lsa, ustun qoladi).
    soz_path = Path(a.env).resolve().with_name("sozlamalar.env")
    if soz_path.exists():
        for k, v in dotenv_values(soz_path).items():
            if v and not env.get(k):
                env[k] = v
    try:
        if a.print:
            print(render_pjsip(env, with_transport=True).replace(_clean(env.get("SIP_IN_PASS")) or "\0", "******")
                  .replace(_clean(env.get("SIP_OUT_PASS")) or "\0", "******"))
            print(render_extensions(env))
            return
        for line in write_all(env, a.out):
            print("  " + line)
    except ValueError as e:
        sys.exit(f"  XATO: {e}")


if __name__ == "__main__":
    main()
