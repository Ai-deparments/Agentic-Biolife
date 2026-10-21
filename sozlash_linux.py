"""
Linux/WSL'da .env'ni parollarni ekranda ko'rsatmasdan to'ldirish uchun (nano'da adashib qolmaslik uchun).
Faqat kerakli kalit/parollarni so'raydi, qolganini (SIP server/user, bosqichlar...) tegmaydi — ular allaqachon
sozlamalar.env'da yoki .env.example'dagi standart qiymat bilan yetarli.

  venv/bin/python sozlash_linux.py
"""

import getpass
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = HERE / ".env"


def read_env() -> dict:
    out = {}
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\s*([A-Z0-9_]+)\s*=\s*(.*)$", line)
            if m:
                out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def set_env(key: str, value: str) -> None:
    text = ENV.read_text(encoding="utf-8") if ENV.exists() else ""
    line = f"{key}={value}"
    pat = re.compile(rf"^\s*#?\s*{key}\s*=.*$")
    out, done = [], False
    for ln in text.splitlines():
        if pat.match(ln):
            if not done:
                out.append(line)
                done = True
            # takroriy qatorlar o'chiriladi — aks holda dotenv oxirgisini (eski qiymatni) o'qiydi
            continue
        out.append(ln)
    if not done:
        out.append(line)
    _write_private(ENV, "\n".join(out) + "\n")


def _write_private(path: Path, text: str) -> None:
    """.env — kalit va parollar: birinchi baytidan faqat egasiga (0600), avval 0644 yaratib keyin chmod emas."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if hasattr(os, "fchmod"):                    # Windows'da yo'q
            os.fchmod(fd, 0o600)
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


def ensure_env() -> None:
    """.env yo'q bo'lsa — .env.example NUSXASI (namuna git'da qoladi, ko'chirilmaydi); huquqi doim 0600."""
    if ENV.exists():
        os.chmod(ENV, 0o600)
        return
    example = HERE / ".env.example"
    _write_private(ENV, example.read_text(encoding="utf-8") if example.exists() else "")


def ask(label: str, current: str = "", secret: bool = False, default: str = "") -> str:
    if current:
        hint = " [bor — Enter: o'zgarmaydi]" if secret else f" [{current} — Enter: o'zgarmaydi]"
    elif default:
        hint = f" [{default}]"
    else:
        hint = " [Enter: o'tkazib yuborish]"
    if secret:
        print("  (yozganingiz ekranda ko'rinmaydi — bu normal, xatolik emas)")
    prompt = f"  {label}{hint}: "
    value = (getpass.getpass(prompt) if secret else input(prompt)).strip()
    return value or current or default


def main():
    ensure_env()

    env = read_env()
    print("\n  SUN-HIGHTECH — .env to'ldirish (Linux/WSL)")
    print("  Kalit va parollar faqat shu kompyuterdagi .env fayliga yoziladi.\n")

    print("  ── VoiceLab (STT + LLM + TTS — operator shu bilan ishlaydi) ──")
    print("  voicelab.uz → API keys; ruxsatlar: LLM, Speech to text, Realtime STT, Text to speech, Realtime TTS, "
          "Voices (read)")
    v = ask("VoiceLab API kaliti (vlk_...)", env.get("VOICELAB_API_KEY", ""), secret=True)
    if v:
        set_env("VOICELAB_API_KEY", v)

    print("\n  ── Gemini (ixtiyoriy: VoiceLab kaliti bo'lsa kerak emas — Enter) ──")
    v = ask("Gemini API kaliti (aistudio.google.com/apikey)", env.get("GOOGLE_API_KEY", ""), secret=True)
    if v:
        set_env("GOOGLE_API_KEY", v)

    print("\n  ── Odoo ──")
    v = ask("Odoo login (masalan operator5)", env.get("ODOO_USER", ""), default="operator5")
    if v:
        set_env("ODOO_USER", v)
    v = ask("Odoo API kaliti (Мой профиль -> Безопасность -> Новый ключ API)", env.get("ODOO_API_KEY", ""),
             secret=True)
    if v:
        set_env("ODOO_API_KEY", v)

    print("\n  ── SIP: KIRUVCHI liniya (mijozlar qo'ng'iroq qiladigan raqam, masalan 206) ──")
    old_srv = env.get("SIP_IN_SERVER", "")
    # hozirgi hisoblar: raqam -> parol (almashtirilsa ham parol qayta so'ralmaydi)
    known = {}
    for u, pw in ((env.get("SIP_OUT_USER", ""), env.get("SIP_OUT_PASS", "")),
                  (env.get("SIP_IN_USER", ""), env.get("SIP_IN_PASS", ""))):
        if u and pw:
            known[u] = pw
    old_in_user, old_in_pass = env.get("SIP_IN_USER", ""), env.get("SIP_IN_PASS", "")
    srv = ask("SIP server", old_srv, default="sunhitech.dcregocloud.uz").replace("sip:", "").strip().rstrip("/")
    set_env("SIP_IN_SERVER", srv)
    in_user = ask("Kiruvchi SIP login (ichki raqam)", old_in_user)
    in_pass = ask(f"{in_user} ning SIP paroli", known.get(in_user, ""), secret=True)
    if in_user:
        set_env("SIP_IN_USER", in_user)
    if in_pass:
        set_env("SIP_IN_PASS", in_pass)
        known[in_user] = in_pass

    print("\n  ── SIP: CHIQUVCHI liniya (bot o'zi qo'ng'iroq qiladigan raqam, masalan 300) ──")
    out_user = env.get("SIP_OUT_USER", "")
    if out_user == in_user:
        out_user = ""
    if not out_user and old_in_user and old_in_user != in_user and old_in_pass:
        yes = input(f"  Avvalgi {old_in_user} hisobi chiquvchi uchun ishlatilsinmi? [Y/n]: ").strip().lower()
        if yes in ("", "y", "ha", "h", "yes"):
            out_user = old_in_user
            print(f"  {old_in_user} — chiquvchi (parolni qayta yozish shart emas)")
    out_user = ask("Chiquvchi SIP login (bo'sh — kiruvchi bilan bir xil)", out_user)
    if out_user and out_user != in_user:
        out_pass = ask(f"{out_user} ning SIP paroli", known.get(out_user, ""), secret=True)
        set_env("SIP_OUT_SERVER", srv)
        set_env("SIP_OUT_USER", out_user)
        set_env("SIP_OUT_PASS", out_pass)
    else:
        out_user = in_user
        for k in ("SIP_OUT_SERVER", "SIP_OUT_USER", "SIP_OUT_PASS"):
            set_env(k, "")
    print(f"\n  ✔ KIRUVCHI: {in_user}    ✔ CHIQUVCHI: {out_user}")

    print("\n  ── Ogohlantirish (Telegram): bot yoki SIP ishlamay qolsa xabar keladi ──")
    print("  Token: @BotFather -> /newbot. Chat ID: botga yozing, keyin "
          "https://api.telegram.org/bot<TOKEN>/getUpdates dagi \"chat\" id")
    v = ask("Telegram bot tokeni", env.get("ALERT_TG_TOKEN", ""), secret=True)
    if v:
        set_env("ALERT_TG_TOKEN", v)
    v = ask("Telegram chat ID", env.get("ALERT_TG_CHAT", ""))
    if v:
        set_env("ALERT_TG_CHAT", v)
    print("\n  Keyingi qadam:  sudo bash deploy/sozla.sh   (ko'prik yangi raqamlar bilan qayta ishga tushadi)")

    print("\n  Tayyor. Tekshirish uchun:  python odoo_tekshir.py\n")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n  to'xtatildi")
        sys.exit(1)
