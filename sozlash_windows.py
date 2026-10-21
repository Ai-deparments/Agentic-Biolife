"""
Windows'da sinov uchun sozlash (1_SOZLASH.bat chaqiradi). Telefon (SIP) kerak emas — bot bilan matn orqali
gaplashib, skriptni va Odoo'ga yozishni tekshirish uchun.

  1. Gemini va Odoo kalitlarini so'raydi (ekranda ko'rinmaydi) va .env ga yozadi — kalitlar faqat shu kompyuterda
  2. Tarmoqsiz sinovlar
  3. Gemini kaliti ishlayaptimi, qaysi modellar ochiq (ishlaganini sozlamalar.env ga yozadi)
  4. Odoo ulanishi, bosqichlar, foydalanuvchilar va maydonlar -> odoo_tekshir_natija.txt (kalitsiz — Claude o'qiydi)
  5. Lid qaysi bosqichga tushishini so'raydi (Enter — Claude natija faylidan o'zi sozlaydi)

.env — faqat kalitlar va ulanish. sozlamalar.env — kalitsiz sozlamalar (Claude ham yozadi, .env dan ustun).

Qayta ishga tushirsangiz — kiritilganlar saqlanadi, Enter bosib o'tib ketaverasiz.
"""

import getpass
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV = HERE / ".env"
SOZ = HERE / "sozlamalar.env"
PY = sys.executable
NATIJA = HERE / "odoo_tekshir_natija.txt"

GEMINI_CHECK = r'''
import sys
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from google import genai
from google.genai import types
from sunop.config import GOOGLE_API_KEY, LIVE_MODEL
c = genai.Client(api_key=GOOGLE_API_KEY)
cfg = types.GenerateContentConfig(automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
ok = []
for m in ("gemini-3.5-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash"):
    try:
        r = c.models.generate_content(model=m, contents="Faqat bitta so'z bilan javob ber: salom", config=cfg)
        print(f"  ✅ {m}: {(r.text or '').strip()[:30]}")
        ok.append(m)
    except Exception as e:
        print(f"  ❌ {m}: {str(e)[:160]}")
try:
    c.models.get(model=LIVE_MODEL)
    print(f"  ✅ {LIVE_MODEL} (telefon uchun) mavjud")
except Exception as e:
    print(f"  ⚠ {LIVE_MODEL} (telefon uchun): {str(e)[:160]}")
print("ISHLAGAN=" + ",".join(ok))
'''


def read_env() -> dict:
    """Amaldagi qiymatlar: .env, ustidan sozlamalar.env (dasturdagi kabi)."""
    out = {}
    for path in (ENV, SOZ):
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                m = re.match(r"^\s*([A-Z0-9_]+)\s*=\s*(.*)$", line)
                if m and (m.group(2).strip() or path == ENV):
                    out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


SOZ_HEADER = ("# Kalitsiz sozlamalar (bosqich, mas'ul, model...) — 1_SOZLASH.bat va Claude yozadi, .env dagidan ustun.\n"
              "# Bu yerga kalit va parol YOZILMAYDI: ular faqat .env da.\n")


def set_env(key: str, value: str, path: Path | None = None) -> None:
    path = path or ENV
    text = path.read_text(encoding="utf-8") if path.exists() else (SOZ_HEADER if path == SOZ else "")
    line = f"{key}={value}"
    if re.search(rf"^\s*#?\s*{key}\s*=.*$", text, flags=re.M):
        text = re.sub(rf"^\s*#?\s*{key}\s*=.*$", lambda _: line, text, count=1, flags=re.M)
    else:
        text = text.rstrip("\n") + ("\n" if text else "") + f"{line}\n"
    path.write_text(text, encoding="utf-8")


def ask(label: str, current: str = "", secret: bool = False, default: str = "") -> str:
    if current:
        hint = " [bor — Enter: o'zgarmaydi]" if secret else f" [{current} — Enter: o'zgarmaydi]"
    elif default:
        hint = f" [{default}]"
    else:
        hint = " [Enter: o'tkazib yuborish]"
    if secret:
        print("  (yozganingiz ekranda ko'rinmaydi: kalitni joylang — Ctrl+V yoki sichqonchaning o'ng tugmasi — va Enter)")
    prompt = f"  {label}{hint}: "
    value = (getpass.getpass(prompt) if secret else input(prompt)).strip()
    return value or current or default


def run(args: list, capture: bool = False) -> tuple[int, str]:
    print(flush=True)
    res = subprocess.run([PY, *args], cwd=HERE, capture_output=capture, text=True, encoding="utf-8",
                         errors="replace")
    out = (res.stdout or "") + (res.stderr or "") if capture else ""
    return res.returncode, out


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not ENV.exists():
        shutil.copy(HERE / ".env.example", ENV)
    env = read_env()
    print("\n  KUMUSH NUR AI operator — Windows'da sinov uchun sozlash")
    print("  Kalitlar faqat shu kompyuterdagi .env fayliga yoziladi. Ularni chatga yozmang.\n")

    print("  ── 1. VoiceLab (voicelab.uz → API keys) — operator STT, LLM va TTS uchun shuni ishlatadi ──")
    print("  (ruxsatlar: LLM, Speech to text, Realtime STT, Text to speech, Realtime TTS, Voices — read)")
    vkey = ask("VoiceLab API kaliti (vlk_...)", env.get("VOICELAB_API_KEY", ""), secret=True)
    if vkey:
        set_env("VOICELAB_API_KEY", vkey)

    print("\n  ── 1b. Gemini (ixtiyoriy: VoiceLab kaliti bo'lsa kerak emas — Enter) ──")
    key = ask("Gemini API kaliti", env.get("GOOGLE_API_KEY", ""), secret=True)
    if key:
        set_env("GOOGLE_API_KEY", key)

    # KUMUSH: Odoo ishlatilmaydi (murojaatlar — dashboard'da). Sun'ning Odoo savollari (standart manzili Sun'ning
    # CRM'i edi) olib tashlandi: Kumush qo'ng'iroqlari boshqa kompaniya CRM'iga tushib qolmasin
    print("\n  ── 2. Odoo — KUMUSH NUR'da ishlatilmaydi (murojaatlar dashboard'da), o'tkazildi ──")
    if not (HERE / "data" / "katalog.json").exists():
        print("\n  ── 2b. Lokal katalog: 5000 ta sintetik mahsulot (tools_dev/dev_katalog.py) ──")
        code, out = run(["tools_dev/dev_katalog.py"], capture=True)
        print(out.strip())

    print("\n  ── 3. Tarmoqsiz sinovlar ──")
    code, _ = run(["-m", "tests"])
    print("  " + ("✅ sinovlar o'tdi" if code == 0 else "⚠ ba'zi sinovlar o'tmadi — natijani Claude'ga ko'rsating"))

    env = read_env()
    if env.get("VOICELAB_API_KEY"):
        print("\n  ── 3b. VoiceLab: ovoz, LLM, STT haqiqatan ishlaydimi ──")
        code, out = run(["sun_operator.py", "--tekshir"], capture=True)
        print(out)
    if env.get("GOOGLE_API_KEY"):
        print("\n  ── 4. Gemini kaliti ──")
        code, out = run(["-c", GEMINI_CHECK], capture=True)
        print("\n".join(ln for ln in out.splitlines() if not ln.startswith("ISHLAGAN=")))
        ok = next((ln.split("=", 1)[1] for ln in out.splitlines() if ln.startswith("ISHLAGAN=")), "")
        models = [m for m in ok.split(",") if m]
        if models:
            set_env("CHAT_MODEL", models[0], SOZ)
            lite = [m for m in models if "lite" in m]
            set_env("ANALYSIS_MODEL", (lite or models)[0], SOZ)
            print(f"  -> matnli sinov: {models[0]}, tahlil: {(lite or models)[0]}")
        else:
            print("  ❌ Gemini kaliti ishlamadi — kalitni tekshiring (billing yoki bepul limit)")

    if env.get("ODOO_API_KEY"):
        print("\n  ── 5. Odoo ulanishi ──")
        code, out = run(["odoo_tekshir.py"], capture=True)
        print(out)
        NATIJA.write_text(out, encoding="utf-8")
        if code == 0 and "Ulandi" in out:
            print(f"  (natija saqlandi: {NATIJA.name} — kalit yo'q, Claude'ga ko'rsatsa bo'ladi)")
            print("\n  Suhbatdan keyin lid qaysi bosqichga tushsin? Yuqoridagi ro'yxatdan ID yoki nom yozing.")
            print("  Bilmasangiz — hammasiga Enter bosing: Claude natija faylini o'qib, o'zi sozlaydi.")
            for seg, label in (("B2C", "Uy (B2C)"), ("B2B", "Biznes (B2B)"), ("B2G", "Davlat (B2G)"),
                               ("NOANIQ", "Segment aniqlanmagan")):
                v = ask(f"{label} ->", env.get(f"ODOO_BOSQICH_{seg}", ""))
                if v:
                    set_env(f"ODOO_BOSQICH_{seg}", v, SOZ)
            code, out = run(["odoo_tekshir.py"], capture=True)
            NATIJA.write_text(out, encoding="utf-8")
            print("\n".join(ln for ln in out.splitlines() if "ODOO_BOSQICH" in ln) or "  (bosqich berilmadi)")
        else:
            print("  ❌ Odoo'ga ulanmadi — login, API kalit va baza nomini tekshiring (xato yuqorida)")

    print("""
  ── Tayyor. Keyingi qadam ──
  2_BOT_BILAN_GAPLASHISH.bat   — mijoz bo'lib yozasiz, bot skript bo'yicha javob beradi (kiruvchi qo'ng'iroq kabi)
  3_CHIQUVCHI_SINOV.bat        — bot zayavka bo'yicha o'zi boshlaydi (chiquvchi qo'ng'iroq kabi)
  4_ODOO_SINOV_LID.bat         — Odoo'da SINOV lidi yaratadi (keyin o'chirib tashlang)
  5_AVTO_SINOV.bat             — AI "mijoz" bot bilan 7 xil vaziyatda o'zi gaplashadi (Odoo'ga yozmaydi)

  Suhbatlar sinov_natijalari papkasiga yoziladi. Claude'ga "tayyor" deb yozing — odoo_tekshir_natija.txt va
  suhbatlarni o'zi o'qiydi, qolgan sozlamalarni (bosqich, mas'ul, maydonlar) sozlamalar.env ga o'zi yozadi.
""")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n  to'xtatildi")
