"""
Telefonsiz sinov: bot (Madina) bilan MATN orqali gaplashish — xuddi shu prompt, skript va tool'lar (BIOLIFE: hisobla,
buyurtma_saqla, murojaat_saqla, operator_ulash). SIP liniya hali yo'q paytda narx, aksiya, buyurtma oqimi (o'qib
berish, tasdiq) va murojaatlarni (dashboard) tekshirish uchun. Narxlar — kompaniya/mahsulotlar.json.

    python sun_chat.py                    # kiruvchi qo'ng'iroq kabi
    python sun_chat.py --raqam 901234567  # mijoz raqami (buyurtma va murojaatlar shu raqam bilan yoziladi)

Chiqish: "/tugat" (yoki Ctrl+C) — keyin AI tahlil. Buyurtma va murojaatlar data/biolife.db ga yoziladi (dashboard'da
ko'rinadi); GURUH_TG_TOKEN sozlangan bo'lsa ular kompaniya Telegram guruhiga HAQIQATAN ketadi — lokal sinovda bo'sh
qoldiring. Odoo (Sun'dan) Biolife'da o'chiq.
Suhbat sinov_natijalari/ papkasiga .md bo'lib saqlanadi (Claude o'qishi uchun).
"""

import json
import sys
import time
from datetime import date, timedelta

from sunop import matn, tahlil
from sunop.config import GOOGLE_API_KEY, OPERATOR, VOICELAB_API_KEY


def _arg(flag: str) -> str:
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if len(sys.argv) > i + 1 and not sys.argv[i + 1].startswith("--"):
            return sys.argv[i + 1]
    return ""


def main():
    rt = None
    try:
        rt = _main()
    finally:
        if rt is not None:
            rt.close()


def _main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    voicelab = OPERATOR == "voicelab"
    if voicelab and not VOICELAB_API_KEY:
        sys.exit("VOICELAB_API_KEY .env da yo'q — avval 1_SOZLASH.bat")
    if not voicelab and not GOOGLE_API_KEY:
        sys.exit("GOOGLE_API_KEY .env da yo'q — avval 1_SOZLASH.bat")
    out = "--chiquvchi" in sys.argv
    name = _arg("--chiquvchi")
    phone = _arg("--raqam") or "998900000000"     # --odoo bilan lid shu raqamga yoziladi
    lead_ctx = {"ism": name, "sorov": "Qurilish mollari bo'yicha so'rov",
                "sana": (date.today() - timedelta(days=1)).isoformat()}
    rt = client = None
    if voicelab:                                   # telefondagi VoiceLab operatorining o'sha "miyasi"
        from sunop.vl_matn import VLMatnSuhbat, VLRuntime
        rt = VLRuntime()
        s = VLMatnSuhbat(rt, "out" if out else "in", phone, lead_ctx if out else None)
        print(f"  VoiceLab: {s.model}")
    else:
        from google import genai
        client = genai.Client(api_key=GOOGLE_API_KEY)
        s = matn.MatnSuhbat(client, "out" if out else "in", phone, lead_ctx if out else None)
    path = matn.new_path("chiquvchi" if out else "kiruvchi")
    title = f"Qo'lda sinov — {'chiquvchi' if out else 'kiruvchi'} ({time.strftime('%Y-%m-%d %H:%M')})"
    bot = s.persona.name
    try:
        print(f"\n  🤖 {bot}: {s.start()}\n")
        while not s.ended:
            try:
                user = input("  👤 Siz: ").strip()
            except EOFError:
                break
            if not user:
                continue
            if user == "/tugat":
                break
            print(f"  🤖 {bot}: {s.reply(user) or '(jim)'}\n")
    except KeyboardInterrupt:
        pass
    except matn.KvotaTugadi as e:
        s.errors.append(f"Gemini limiti: {str(e)[:300]}")
        print("\n  ❌ Gemini limiti tugadi (bepul kalit bo'lsa kunlik so'rovlar soni oz). AI Studio'da billing yoqing "
              "yoki ertaga urinib ko'ring.")
    except Exception as e:
        s.errors.append(f"{type(e).__name__}: {str(e)[:500]}")
        print(f"\n  ❌ Xato: {type(e).__name__}: {str(e)[:500]}")
    s.save(path, title)
    print(f"\n  📄 Suhbat saqlandi: {path}")

    rec = s.record()
    print("\n  Qo'ng'iroq xulosasi:", json.dumps(s.ctx.lead, ensure_ascii=False))
    for turi, m in (getattr(s.ctx, "murojaatlar", None) or {}).items():         # dashboard'dagi yozuvlar
        print(f"  📝 murojaat #{m.get('id')} ({turi}): {json.dumps(m.get('mazmun'), ensure_ascii=False)[:300]}")
    try:
        analysis = s.analyze() if voicelab else matn.tahlil_qil(client, rec)
    except Exception as e:
        analysis = None
        print(f"  ⚠ AI tahlil bo'lmadi: {type(e).__name__}: {str(e)[:300]}")
    data = tahlil.merge(s.ctx.lead, s.ctx.calc, analysis)
    print("  Tahlil + birlashtirilgan:", json.dumps(data, ensure_ascii=False, indent=1))
    extra = {"AI tahlil": analysis, "Odoo'ga yoziladigan ma'lumot (birlashtirilgan)": data}
    s.save(path, title, extra)

    from sunop import odoo_sync
    if not odoo_sync.configured() or not any(t["user_text"] for t in rec["turns"]):
        return rt
    want = "--odoo" in sys.argv
    if not want:
        try:
            want = input("\n  Natijani Odoo'ga yozaymi? (ha / yo'q): ").strip().lower().startswith("h")
        except (EOFError, KeyboardInterrupt):
            want = False
    if not want:
        return rt
    if "--raqam" not in sys.argv:
        try:
            raqam = input("  Lid qaysi raqam bilan yozilsin? (Enter — 998900000000, sinov raqami): ").strip()
        except (EOFError, KeyboardInterrupt):
            raqam = ""
        if raqam:
            rec["phone"] = raqam
    try:
        res = odoo_sync.push(rec, data)
    except Exception as e:
        extra["Odoo xato"] = f"{type(e).__name__}: {str(e)[:500]}"
        s.save(path, title, extra)
        print(f"  ❌ Odoo'ga yozilmadi: {type(e).__name__}: {str(e)[:500]}")
        return rt
    extra["Odoo natija"] = res
    s.save(path, title, extra)
    print(f"  ☁️  Odoo: lid {res['lead_id']} ({'yangi' if res['yangi'] else 'yangilandi'}), bosqich "
          f"{res.get('bosqich') or '-'}, maydonlar {res.get('maydonlar') or '-'}, faoliyat "
          f"{res.get('activity_id') or '-'} — Odoo'da ko'ring (sinov bo'lsa, keyin o'chirib tashlang)")
    return rt


if __name__ == "__main__":
    main()
